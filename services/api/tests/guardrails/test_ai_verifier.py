"""LLM guardrails (§8): numeric fidelity, corrective re-prompt, abstention handling,
read-only tool contract. Uses a scripted fake LLM: no network, deterministic."""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest

from app.ai import tools as ai_tools
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.ai.service import (
    ExplanationDraft,
    StreamEvent,
    ToolExecutor,
    chat_sse,
    generate_explanation,
)
from app.ai.verifier import verify_text
from app.schemas.prediction import PredictionEvidencePack

EVIDENCE: dict[str, Any] = {
    "domain": "FOREX",
    "asset_label": "EUR/USD",
    "as_of_timestamp": "2026-11-21T12:00:00Z",
    "horizon": "1h",
    "freshness": "LIVE",
    "provider_timestamps": {},
    "missing_fields": [],
    "probabilities": {"DOWN": 0.2131, "RANGE": 0.2135, "UP": 0.5734},
    "model_confidence_score": 61.4,
    "data_quality_score": 0.9,
    "abstained": False,
    "abstention_reason": None,
    "top_drivers": [],
    "conflicting_signals": [],
    "invalidation_criteria": [],
    "domain_metrics": {"rsi14": 58.2, "value_table": [{"ev_pct": 12.5}]},
    "upcoming_catalysts": [],
    "news_headlines": [],
}

ABSTAINED = {
    **EVIDENCE,
    "probabilities": {},
    "abstained": True,
    "abstention_reason": "High-impact binary event within 2h: USD Non-Farm Payrolls",
}


# ------------------------------------------------------------------ verifier unit
@pytest.mark.parametrize(
    "text",
    [
        "The model assigns a 57.34% probability to UP.",
        "Roughly a 57% chance of an upside move.",  # rounded to displayed precision
        "UP probability is 57.3%.",
        "There is a 42.66% chance it does not close up.",  # complement of a probability
        "The best price implies EV of 12.5%.",
        "Data quality is high and the likelihood of RANGE is 21.35%.",
    ],
)
def test_traceable_figures_pass(text: str) -> None:
    assert verify_text(text, EVIDENCE).ok


@pytest.mark.parametrize(
    "text",
    [
        "The model gives a 72% probability of UP.",
        "We estimate the chance of a breakout at 35.5%.",
        "EV on the draw is about 9%.",
    ],
)
def test_fabricated_probabilities_are_flagged(text: str) -> None:
    res = verify_text(text, EVIDENCE)
    assert not res.ok and res.checked == 1
    assert "could not be matched" in res.notice()


def test_percentages_without_probability_keywords_are_ignored() -> None:
    res = verify_text("Revenue grew 15% while margins expanded 3.2%.", EVIDENCE)
    assert res.ok and res.checked == 0


def test_percentages_stated_in_engine_text_are_traceable() -> None:
    # The sports engine writes the model-vs-market gap only as text in conflicting_signals.
    pack = {"conflicting_signals": ["Model AWAY 33.4% vs de-vigged market 22.8% (+10.6%)"]}
    text = "The model's probability for the away win exceeds the market by +10.6%."
    assert verify_text(text, pack).ok
    # Strings do not open a loophole: figures absent from them are still flagged.
    assert not verify_text("The away win probability is 61.0%.", pack).ok


def test_tool_results_extend_the_allowed_set() -> None:
    text = "The active model's directional accuracy implies a 54.8% hit rate."
    assert not verify_text(text, EVIDENCE).ok
    assert verify_text(text, EVIDENCE, [{"directional_accuracy": 0.548}]).ok


# ------------------------------------------------------------------ fake LLM
class FakeLLM:
    def __init__(self, drafts: list[ExplanationDraft] | None = None, chat_text: str = "") -> None:
        self.drafts = list(drafts or [])
        self.chat_text = chat_text
        self.explain_calls: list[list[Any]] = []
        self.chat_calls: list[tuple[str, list[Any]]] = []

    async def explain(self, system: str, messages: list[Any]) -> ExplanationDraft:
        assert system == ANALYST_SYSTEM_PROMPT
        self.explain_calls.append(list(messages))
        return self.drafts.pop(0)

    async def stream_chat(
        self, system: str, messages: list[Any], tools: list[dict[str, Any]], execute: ToolExecutor
    ) -> AsyncIterator[StreamEvent]:
        self.chat_calls.append((system, messages))
        for word in self.chat_text.split(" "):
            yield StreamEvent("token", {"text": word + " "})
        yield StreamEvent("done", {})


def _draft(summary: str, limitations: list[str] | None = None) -> ExplanationDraft:
    return ExplanationDraft(
        executive_summary=summary,
        supporting_drivers=[],
        conflicting_signals=[],
        data_limitations=limitations or [],
        invalidation_triggers=[],
    )


async def test_clean_explanation_passes_first_time() -> None:
    llm = FakeLLM([_draft("UP is favoured with a 57.3% probability; confidence MODERATE.")])
    expl, audit = await generate_explanation(EVIDENCE, client=llm)
    assert audit["attempts"] == 1 and audit["violations_final"] == []
    assert "Not financial" in expl.disclaimer


async def test_hallucinated_explanation_is_reprompted_once() -> None:
    llm = FakeLLM(
        [
            _draft("UP has a 75% probability."),
            _draft("UP has a 57.3% probability."),
        ]
    )
    expl, audit = await generate_explanation(EVIDENCE, client=llm)
    assert audit["attempts"] == 2
    assert audit["violations_first_pass"] == ["75%"] and audit["violations_final"] == []
    correction = llm.explain_calls[1][-1]["content"]
    assert "75%" in correction and "evidence pack" in correction
    assert not any("Automated verification" in x for x in expl.data_limitations)


async def test_persistent_violation_appends_notice() -> None:
    llm = FakeLLM([_draft("UP has a 75% probability."), _draft("UP has an 80% chance.")])
    expl, audit = await generate_explanation(EVIDENCE, client=llm)
    assert audit["violations_final"] == ["80%"]
    assert any("Automated verification" in x for x in expl.data_limitations)


# ------------------------------------------------------------------ abstention
def test_abstained_pack_validates_without_probabilities() -> None:
    pack = PredictionEvidencePack.model_validate(ABSTAINED)
    assert pack.abstained and pack.probabilities == {}


def test_non_abstained_pack_must_sum_to_one() -> None:
    bad = {**EVIDENCE, "probabilities": {"UP": 0.7, "DOWN": 0.2}}
    with pytest.raises(ValueError, match=r"sum to 1\.0"):
        PredictionEvidencePack.model_validate(bad)


def test_system_prompt_requires_abstention_explanation_and_no_invention() -> None:
    p = ANALYST_SYSTEM_PROMPT.lower()
    assert "abstained" in p and "why no forecast was issued" in p
    # Written for non-experts: jargon is banned and must be translated.
    assert "plain english" in p and "brier score" in p and "avoid jargon" in p
    assert "do not estimate" in p and "invent" in p
    assert "real-money" in p


async def test_abstained_evidence_reaches_llm_and_any_invented_odds_are_flagged() -> None:
    llm = FakeLLM(
        chat_text="The system abstained because of Non-Farm Payrolls. "
        "I'd still put the chance of UP at 60% though."
    )

    async def no_tools(name: str, raw: Any) -> tuple[str, bool]:
        raise AssertionError("no tool expected")

    from app.ai.service import ChatTurn

    out = [
        chunk
        async for chunk in chat_sse(
            [ChatTurn("user", "Why no forecast?")],
            no_tools,
            [],
            ABSTAINED,
            client=llm,
        )
    ]
    sent = llm.chat_calls[0][1][0]["content"]
    assert '"abstained": true' in sent and "Non-Farm Payrolls" in sent
    events = [c.split("\n")[0] for c in out]
    assert "event: verification" in events
    ver = json.loads(next(c for c in out if c.startswith("event: verification")).split("data: ")[1])
    assert ver["violations"] == ["60%"]
    assert events[-1] == "event: done"


async def test_chat_without_llm_key_reports_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ai import service
    from app.core.config import Settings

    monkeypatch.setattr(
        service, "get_settings", lambda: Settings(llm_provider="anthropic", anthropic_api_key=None)
    )

    async def ex(n: str, r: Any) -> tuple[str, bool]:
        return "{}", False

    out = [c async for c in chat_sse([service.ChatTurn("user", "hi")], ex, [])]
    assert out and "LLM_UNAVAILABLE" in out[0]


# ------------------------------------------------------------------ tool contract
def test_exactly_the_five_read_only_tools_are_registered() -> None:
    names = [t["name"] for t in ai_tools.anthropic_tools()]
    assert names == [
        "get_prediction_evidence",
        "get_model_performance",
        "get_upcoming_catalysts",
        "search_recent_news",
        "compare_predictions",
    ]
    for t in ai_tools.anthropic_tools():
        assert t["eager_input_streaming"] is True
        assert t["input_schema"]["type"] == "object"


async def test_tool_inputs_are_validated_before_execution() -> None:
    nos: Any = None  # validation fails before any DB access
    out, err = await ai_tools.execute_tool(
        nos, "get_prediction_evidence", {"prediction_id": "nope"}, user_id=uuid.uuid4()
    )
    assert err and "INVALID_INPUT" in out
    out, err = await ai_tools.execute_tool(nos, "place_trade", {}, user_id=uuid.uuid4())
    assert err and "unknown tool" in out
    out, err = await ai_tools.execute_tool(
        nos, "compare_predictions", {"prediction_ids": []}, user_id=uuid.uuid4()
    )
    assert err


def test_evidence_timestamp_fixture_is_valid() -> None:
    assert PredictionEvidencePack.model_validate(EVIDENCE).as_of_timestamp == datetime(
        2026, 11, 21, 12, tzinfo=UTC
    )


# ------------------------------------------------------------------ OpenAI provider
def test_openai_selected_and_requires_key() -> None:
    from pydantic import SecretStr

    from app.ai import service
    from app.core.config import Settings

    client = service.get_llm_client(
        Settings(llm_provider="openai", openai_api_key=SecretStr("sk-test"), openai_model_name="m")
    )
    assert isinstance(client, service.OpenAILLMClient)
    assert client.model == "m"
    with pytest.raises(service.LLMUnavailable, match="OPENAI_API_KEY"):
        service.get_llm_client(Settings(llm_provider="openai", openai_api_key=SecretStr("")))


def test_openai_tool_and_message_conversion() -> None:
    from app.ai import service

    source = ai_tools.anthropic_tools()
    converted = service.openai_tools(source)
    assert converted
    for src, dst in zip(source, converted, strict=True):
        assert dst == {
            "type": "function",
            "name": src["name"],
            "description": src["description"],
            "parameters": src["input_schema"],
        }
    assert service.openai_input([{"role": "user", "content": "hi"}]) == [
        {"role": "user", "content": "hi"}
    ]
    with pytest.raises(TypeError):
        service.openai_input([{"role": "user", "content": [{"type": "text", "text": "x"}]}])


def test_model_performance_horizon_is_case_insensitive() -> None:
    # The model may write "1D"; the registry stores fx_lgbm_1d.
    assert ai_tools.GetModelPerformance(domain="FOREX", horizon=" 1D ").horizon == "1d"
