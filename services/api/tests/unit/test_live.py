import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.providers.footballdataorg import LiveMatch, parse_matches
from app.schemas.live import LiveMatchOut
from app.services import live
from app.services.live import FixtureRef, match_fixture, order_board, verdict_for

KO = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)


def _payload_match(**kw: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "id": 1,
        "utcDate": "2026-12-05T15:00:00Z",
        "status": "IN_PLAY",
        "minute": None,
        "competition": {"code": "PL", "name": "Premier League"},
        "homeTeam": {"name": "Chelsea FC", "shortName": "Chelsea"},
        "awayTeam": {"name": "Liverpool FC", "shortName": "Liverpool"},
        "score": {"fullTime": {"home": 1, "away": 0}, "halfTime": {"home": 0, "away": 0}},
    }
    m.update(kw)
    return m


def test_parse_live_payload() -> None:
    rows = parse_matches(
        {
            "matches": [
                _payload_match(),
                _payload_match(id=2, status="PAUSED"),
                _payload_match(id=3, status="FINISHED"),
                _payload_match(
                    id=4, status="TIMED", score={"fullTime": {"home": None, "away": None}}
                ),
                {"id": "broken"},  # malformed rows are skipped, not guessed
            ]
        }
    )
    assert [r.status for r in rows] == ["LIVE", "HT", "FT", "UPCOMING"]
    first = rows[0]
    assert (first.home, first.away, first.home_score, first.away_score) == (
        "Chelsea",
        "Liverpool",
        1,
        0,
    )
    assert first.minute is None and first.kickoff_at == KO and first.competition_code == "PL"
    assert rows[3].home_score is None


@pytest.mark.parametrize(
    ("status", "pick", "h", "a", "expected"),
    [
        ("LIVE", "HOME", 1, 0, "ON_TRACK"),
        ("HT", "HOME", 0, 0, "OFF_TRACK"),
        ("LIVE", "DRAW", 2, 2, "ON_TRACK"),
        ("FT", "AWAY", 0, 3, "RIGHT"),
        ("FT", "HOME", 1, 1, "WRONG"),
        ("UPCOMING", "HOME", None, None, None),
        ("FT", None, 1, 0, None),
        ("FT", "ABSTAIN", 1, 0, None),
    ],
)
def test_verdict(
    status: str, pick: str | None, h: int | None, a: int | None, expected: str | None
) -> None:
    assert verdict_for(status, pick, h, a) == expected


def _lm(home: str, away: str, code: str = "PL", ko: datetime = KO) -> LiveMatch:
    return LiveMatch(1, code, "x", home, away, ko, "LIVE", None, 0, 0, None, None)


def _ref(home: str, away: str, league: str = "E0", ko: datetime = KO) -> FixtureRef:
    return FixtureRef(uuid.uuid4(), league, home, away, ko, "SCHEDULED")


def test_match_fixture_links_by_league_time_and_both_teams() -> None:
    chelsea = _ref("Chelsea", "Liverpool")
    other = _ref("Arsenal", "Everton")
    assert match_fixture(_lm("Chelsea", "Liverpool"), [chelsea, other]) is chelsea
    assert match_fixture(_lm("Chelsea", "Liverpool", code="BL1"), [chelsea]) is None  # other league
    assert match_fixture(_lm("Chelsea", "Liverpool", code="WC"), [chelsea]) is None  # not covered
    far = _ref("Chelsea", "Liverpool", ko=KO + timedelta(days=3))
    assert match_fixture(_lm("Chelsea", "Liverpool"), [far]) is None  # different matchday


def test_match_fixture_refuses_teams_from_different_fixtures() -> None:
    a = _ref("Chelsea", "Everton")
    b = _ref("Arsenal", "Liverpool")
    assert match_fixture(_lm("Chelsea", "Liverpool"), [a, b]) is None


def _out(status: str, ko: datetime, comp: str = "PL") -> LiveMatchOut:
    return LiveMatchOut(
        id=int(ko.timestamp()) % 100000,
        competition_code=comp,
        competition=comp,
        home="h",
        away="a",
        kickoff_at=ko,
        status=status,
        home_score=None,
        away_score=None,
        ht_home=None,
        ht_away=None,  # type: ignore[arg-type]
        forecast=None,
        forecast_note=None,
        verdict=None,
    )


def test_board_order_live_upcoming_finished() -> None:
    rows = [
        _out("FT", KO - timedelta(hours=5)),
        _out("UPCOMING", KO + timedelta(hours=3)),
        _out("LIVE", KO),
        _out("FT", KO - timedelta(hours=2)),
        _out("UPCOMING", KO + timedelta(hours=1)),
        _out("POSTPONED", KO),
    ]
    got = [(r.status, r.kickoff_at) for r in order_board(rows)]
    assert [s for s, _ in got] == ["LIVE", "UPCOMING", "UPCOMING", "FT", "FT", "POSTPONED"]
    assert got[1][1] < got[2][1]  # soonest upcoming first
    assert got[3][1] > got[4][1]  # latest finished first


async def test_board_unavailable_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        live, "get_settings", lambda: SimpleNamespace(football_data_org_api_key=None)
    )
    board = await live.build_board(None, KO)  # type: ignore[arg-type]
    assert board.available is False and board.matches == []


async def test_final_score_written_back_once() -> None:
    fx = SimpleNamespace(
        status="SCHEDULED",
        home_score_ft=None,
        away_score_ft=None,
        home_score_ht=None,
        away_score_ht=None,
    )

    class Session:
        async def get(self, _model: Any, _id: Any) -> Any:
            return fx

    ref = _ref("Chelsea", "Liverpool")
    done = LiveMatch(1, "PL", "x", "Chelsea", "Liverpool", KO, "FT", None, 2, 1, 1, 0)
    assert await live._write_back_result(Session(), ref, done) is True  # type: ignore[arg-type]
    assert (fx.status, fx.home_score_ft, fx.away_score_ft, fx.home_score_ht) == ("FT", 2, 1, 1)
    in_play = LiveMatch(1, "PL", "x", "Chelsea", "Liverpool", KO, "LIVE", None, 1, 0, None, None)
    fx.status = "SCHEDULED"
    assert await live._write_back_result(Session(), ref, in_play) is False  # never mid-match


@pytest.mark.parametrize(
    ("names", "ours", "rival"),
    [
        (("PSG", "Paris Saint-Germain FC"), "Paris SG", "Lens"),  # via the official name
        (("Barça", "FC Barcelona"), "Barcelona", "Celta"),
        (("NEC", "NEC"), "Nijmegen", "Sparta Rotterdam"),  # via alias
        (("AZ", "AZ"), "AZ Alkmaar", "PSV Eindhoven"),
    ],
)
def test_match_fixture_uses_official_names_and_aliases(
    names: tuple[str, str], ours: str, rival: str
) -> None:
    league = "N1" if ours in ("Nijmegen", "AZ Alkmaar") else "F1" if ours == "Paris SG" else "SP1"
    code = {"N1": "DED", "F1": "FL1", "SP1": "PD"}[league]
    target = _ref(ours, "Visitors FC", league=league)
    decoy = _ref(rival, "Others FC", league=league)
    m = LiveMatch(
        9,
        code,
        "x",
        names[0],
        "Visitors",
        KO,
        "LIVE",
        None,
        0,
        0,
        None,
        None,
        home_names=names,
        away_names=("Visitors", "Visitors FC"),
    )
    assert match_fixture(m, [decoy, target]) is target


def test_live_endpoint_is_public(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.api.v1 import live as live_api
    from app.main import app
    from app.schemas.live import LiveBoardOut

    async def board(*_a: Any) -> LiveBoardOut:
        return LiveBoardOut(available=True, stale=False, updated_at=KO, matches=[])

    async def no_limit(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(live_api.live, "cached_board", board)
    monkeypatch.setattr(live_api.ratelimit, "hit", no_limit)
    r = TestClient(app).get("/api/v1/live/football")  # no Authorization header
    assert r.status_code == 200 and r.json()["available"] is True


@pytest.mark.parametrize(
    ("status", "elapsed", "restart_ago", "expected"),
    [
        ("LIVE", 0, None, "~1'"),
        ("LIVE", 23, None, "~23'"),
        ("LIVE", 47, None, "45+'"),  # first-half stoppage time
        ("LIVE", 60, None, "45+'"),  # restart not seen yet, still before the usual restart
        ("HT", 50, None, "HT"),
        ("LIVE", 70, 8, "~54'"),  # restart seen 8 min ago → 45 + 1 + 8
        ("LIVE", 84, None, "~67'"),  # restart missed: assume a 17-min break
        ("LIVE", 120, 50, "90+'"),
        ("FT", 120, None, None),
        ("UPCOMING", -10, None, None),
    ],
)
def test_estimated_clock(
    status: str, elapsed: int, restart_ago: int | None, expected: str | None
) -> None:
    now = KO + timedelta(minutes=elapsed)
    restart = now - timedelta(minutes=restart_ago) if restart_ago is not None else None
    assert live.estimate_clock(status, KO, now, restart) == expected


async def test_second_half_start_recorded_after_half_time() -> None:
    from fakeredis.aioredis import FakeRedis

    r = FakeRedis(decode_responses=True)
    first = LiveMatch(7, "PL", "x", "A", "B", KO, "LIVE", None, 0, 0, None, None)
    assert await live._second_half_start(r, first, KO + timedelta(minutes=20)) is None
    ht = LiveMatch(7, "PL", "x", "A", "B", KO, "HT", None, 0, 0, 0, 0)
    await live._second_half_start(r, ht, KO + timedelta(minutes=50))
    restart_at = KO + timedelta(minutes=63)
    assert await live._second_half_start(r, first, restart_at) == restart_at
    # Later observations keep the first restart time.
    assert await live._second_half_start(r, first, restart_at + timedelta(minutes=10)) == restart_at
