"""Public live goals board (no sign-in)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

LiveStatus = Literal["LIVE", "HT", "FT", "UPCOMING", "POSTPONED", "SUSPENDED", "CANCELLED"]
Verdict = Literal["ON_TRACK", "OFF_TRACK", "RIGHT", "WRONG"]


class LiveForecast(BaseModel):
    """The model's pre-match forecast (system-made, issued before kick-off)."""

    outcome: str  # HOME | DRAW | AWAY
    probabilities: dict[str, float]
    confidence_label: str
    issued_at: datetime


class LiveMatchOut(BaseModel):
    id: int
    competition_code: str
    competition: str
    home: str
    away: str
    kickoff_at: datetime
    status: LiveStatus
    # Estimated match clock ("~23'", "45+'", "~67'", "90+'"). The free feed has no clock,
    # so it is worked out from kick-off and the end of half-time: approximate by design.
    clock: str | None = None
    home_score: int | None
    away_score: int | None
    ht_home: int | None
    ht_away: int | None
    forecast: LiveForecast | None
    # Why there is no forecast, in plain words (not covered, held back, not issued in time).
    forecast_note: str | None
    verdict: Verdict | None


class LiveBoardOut(BaseModel):
    available: bool  # False when live scores are not set up on the server
    stale: bool  # True when the feed is unreachable and the last good copy is shown
    updated_at: datetime
    matches: list[LiveMatchOut]
