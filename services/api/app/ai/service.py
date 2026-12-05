"""LLM client abstraction, grounded chat with read-only tools, and verified explanations.

The LLM never produces or alters probabilities: it receives the PredictionEvidencePack
(read-only) and tool results, and every number it writes next to a probability keyword
is checked by ai/verifier.py.
"""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

import anthropic
import openai
from anthropic.types.beta import BetaMessageParam
from pydantic import BaseModel

from app.ai.prompts import ANALYST_SYSTEM_PROMPT, EXPLANATION_INSTRUCTIONS, correction_prompt
from app.ai.verifier import explanation_text, verify_text
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.schemas.prediction import AIExplanation

log = get_logger(__name__)

Role = Literal["user", "assistant"]
ToolExecutor = Callable[[str, Any], Awaitable[tuple[str, bool]]]
MAX_TOOL_ROUNDS = 6
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass(frozen=True)
class ChatTurn:
    role: Role
    content: str


@dataclass(frozen=True)
class StreamEvent:
    event: Literal["token", "tool", "refusal", "verification", "error", "done"]
    data: dict[str, Any]


class ExplanationDraft(BaseModel):
    executive_summary: str
    supporting_drivers: list[str]
    conflicting_signals: list[str]
    data_limitations: list[str]
    invalidation_triggers: list[str]


AI_UNAVAILABLE = "The AI assistant is not available right now. Please try again later."


class LLMUnavailable(Exception):
    pass


class LLMClient(Protocol):
    def stream_chat(
        self,
        system: str,
        messages: list[BetaMessageParam],
        tools: list[dict[str, Any]],
        execute: ToolExecutor,
    ) -> AsyncIterator[StreamEvent]: ...

    async def explain(self, system: str, messages: list[BetaMessageParam]) -> ExplanationDraft: ...


class AnthropicLLMClient:
    def __init__(self, settings: Settings) -> None:
        if settings.anthropic_api_key is None:
            raise LLMUnavailable("ANTHROPIC_API_KEY is not configured")
        self.model = settings.llm_model_name
        self.client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value()
        )

    async def stream_chat(
        self,
        system: str,
        messages: list[BetaMessageParam],
        tools: list[dict[str, Any]],
        execute: ToolExecutor,
    ) -> AsyncIterator[StreamEvent]:
        msgs: list[Any] = list(messages)
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                async with self.client.beta.messages.stream(
                    model=self.model,
                    max_tokens=16000,
                    system=system,
                    messages=msgs,
                    tools=cast(Any, tools),
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                ) as stream:
                    async for text in stream.text_stream:
                        yield StreamEvent("token", {"text": text})
                    final = await stream.get_final_message()
                if final.stop_reason == "refusal":
                    yield StreamEvent("refusal", {"detail": "The model declined this request."})
                    break
                msgs.append({"role": "assistant", "content": final.content})
                if final.stop_reason == "pause_turn":
                    continue
                uses = [b for b in final.content if b.type == "tool_use"]
                if final.stop_reason != "tool_use" or not uses:
                    break
                results: list[dict[str, Any]] = []
                for b in uses:
                    yield StreamEvent("tool", {"name": b.name})
                    out, is_err = await execute(b.name, b.input)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": b.id,
                            "content": out,
                            "is_error": is_err,
                        }
                    )
                msgs.append({"role": "user", "content": results})
            yield StreamEvent("done", {})
        except anthropic.RateLimitError:
            yield StreamEvent(
                "error",
                {
                    "code": "LLM_RATE_LIMITED",
                    "detail": "The AI service is busy right now. Please try again in a minute.",
                },
            )
        except anthropic.APIStatusError as exc:
            log.warning("llm_api_error", status=exc.status_code)
            yield StreamEvent(
                "error",
                {
                    "code": "LLM_ERROR",
                    "detail": "The AI service had a problem answering. Please try again.",
                },
            )
        except anthropic.APIConnectionError:
            yield StreamEvent(
                "error",
                {
                    "code": "LLM_UNREACHABLE",
                    "detail": "Could not reach the AI service. Please try again.",
                },
            )

    async def explain(self, system: str, messages: list[BetaMessageParam]) -> ExplanationDraft:
        resp = await self.client.beta.messages.parse(
            model=self.model,
            max_tokens=8000,
            system=system,
            messages=messages,
            output_format=ExplanationDraft,
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            raise LLMUnavailable("The model declined to produce an explanation")
        return resp.parsed_output


def openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic tool definitions → OpenAI Responses API function tools."""
    return [
        {
            "type": "function",
            "name": t["name"],
            "description": t.get("description", ""),
            "parameters": t["input_schema"],
        }
        for t in tools
    ]


def openai_input(messages: list[BetaMessageParam]) -> list[dict[str, Any]]:
    """Plain-text chat turns (the only shape callers build) → Responses API input items."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if not isinstance(m["content"], str):
            raise TypeError("OpenAI client only accepts plain-text turns from callers")
        out.append({"role": m["role"], "content": m["content"]})
    return out


class OpenAILLMClient:
    """Same contract as AnthropicLLMClient, on the OpenAI Responses API."""

    def __init__(self, settings: Settings) -> None:
        if settings.openai_api_key is None or not settings.openai_api_key.get_secret_value():
            raise LLMUnavailable("OPENAI_API_KEY is not configured")
        self.model = settings.openai_model_name
        self.client = openai.AsyncOpenAI(api_key=settings.openai_api_key.get_secret_value())

    async def stream_chat(
        self,
        system: str,
        messages: list[BetaMessageParam],
        tools: list[dict[str, Any]],
        execute: ToolExecutor,
    ) -> AsyncIterator[StreamEvent]:
        items: list[Any] = openai_input(messages)
        fn_tools = openai_tools(tools)
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                async with self.client.responses.stream(
                    model=self.model,
                    instructions=system,
                    input=items,
                    tools=cast(Any, fn_tools),
                    max_output_tokens=16000,
                ) as stream:
                    async for event in stream:
                        if event.type == "response.output_text.delta":
                            yield StreamEvent("token", {"text": event.delta})
                    final = await stream.get_final_response()
                if any(
                    c.type == "refusal"
                    for o in final.output
                    if o.type == "message"
                    for c in o.content
                ):
                    yield StreamEvent("refusal", {"detail": "The model declined this request."})
                    break
                # Echo every output item (incl. reasoning) back so the next round has context.
                items += [o.model_dump(exclude_none=True) for o in final.output]
                calls = [o for o in final.output if o.type == "function_call"]
                if not calls:
                    break
                for c in calls:
                    yield StreamEvent("tool", {"name": c.name})
                    try:
                        args = json.loads(c.arguments or "{}")
                    except json.JSONDecodeError:
                        out, is_err = json.dumps({"error": "arguments were not valid JSON"}), True
                    else:
                        out, is_err = await execute(c.name, args)
                    items.append(
                        {
                            "type": "function_call_output",
                            "call_id": c.call_id,
                            "output": out if not is_err else f"ERROR: {out}",
                        }
                    )
            yield StreamEvent("done", {})
        except openai.RateLimitError:
            yield StreamEvent(
                "error",
                {
                    "code": "LLM_RATE_LIMITED",
                    "detail": "The AI service is busy right now. Please try again in a minute.",
                },
            )
        except openai.APIStatusError as exc:
            log.warning("llm_api_error", provider="openai", status=exc.status_code)
            yield StreamEvent(
                "error",
                {
                    "code": "LLM_ERROR",
                    "detail": "The AI service had a problem answering. Please try again.",
                },
            )
        except openai.APIConnectionError:
            yield StreamEvent(
                "error",
                {
                    "code": "LLM_UNREACHABLE",
                    "detail": "Could not reach the AI service. Please try again.",
                },
            )

    async def explain(self, system: str, messages: list[BetaMessageParam]) -> ExplanationDraft:
        resp = await self.client.responses.parse(
            model=self.model,
            instructions=system,
            input=cast(Any, openai_input(messages)),
            text_format=ExplanationDraft,
            max_output_tokens=8000,
        )
        if resp.output_parsed is None:
            raise LLMUnavailable("The model declined to produce an explanation")
        return resp.output_parsed


def get_llm_client(settings: Settings | None = None) -> LLMClient:
    s = settings or get_settings()
    if s.llm_provider == "anthropic":
        return AnthropicLLMClient(s)
    if s.llm_provider == "openai":
        return OpenAILLMClient(s)
    raise LLMUnavailable(f"LLM provider '{s.llm_provider}' is not implemented yet")


def format_sse(ev: StreamEvent) -> str:
    return f"event: {ev.event}\ndata: {json.dumps(ev.data, default=str)}\n\n"


def evidence_message(evidence: dict[str, Any]) -> str:
    return (
        "Evidence pack for the prediction under discussion (read-only, the single source of "
        "numerical truth):\n<evidence_pack>\n"
        + json.dumps(evidence, default=str)
        + "\n</evidence_pack>"
    )


async def chat_sse(
    turns: list[ChatTurn],
    execute: ToolExecutor,
    tools: list[dict[str, Any]],
    evidence: dict[str, Any] | None = None,
    client: LLMClient | None = None,
) -> AsyncIterator[str]:
    try:
        llm = client or get_llm_client()
    except LLMUnavailable as exc:
        # The reason (e.g. a missing key) is for operators; users get a plain message.
        log.warning("llm_unavailable", reason=str(exc))
        yield format_sse(
            StreamEvent("error", {"code": "LLM_UNAVAILABLE", "detail": AI_UNAVAILABLE})
        )
        return
    messages: list[Any] = []
    for i, t in enumerate(turns):
        content = t.content
        if i == 0 and evidence is not None and t.role == "user":
            content = evidence_message(evidence) + "\n\n" + content
        messages.append({"role": t.role, "content": content})

    tool_outputs: list[Any] = []

    async def recording_execute(name: str, raw: Any) -> tuple[str, bool]:
        out, err = await execute(name, raw)
        if not err:
            tool_outputs.append(json.loads(out))
        return out, err

    text: list[str] = []
    async for ev in llm.stream_chat(ANALYST_SYSTEM_PROMPT, messages, tools, recording_execute):
        if ev.event == "token":
            text.append(ev.data["text"])
        if ev.event == "done":
            check = verify_text("".join(text), evidence or {}, tool_outputs)
            if not check.ok:
                yield format_sse(
                    StreamEvent(
                        "verification",
                        {
                            "notice": check.notice(),
                            "violations": [v.token for v in check.violations],
                        },
                    )
                )
        yield format_sse(ev)


async def generate_explanation(
    evidence: dict[str, Any], client: LLMClient | None = None
) -> tuple[AIExplanation, dict[str, Any]]:
    """Structured explanation, verified; one corrective re-prompt on violation.
    Returns (explanation, audit metadata)."""
    llm = client or get_llm_client()
    msgs: list[BetaMessageParam] = [
        {"role": "user", "content": evidence_message(evidence) + "\n\n" + EXPLANATION_INSTRUCTIONS}
    ]
    draft = await llm.explain(ANALYST_SYSTEM_PROMPT, msgs)
    check = verify_text(explanation_text(draft.model_dump()), evidence)
    audit: dict[str, Any] = {
        "attempts": 1,
        "violations_first_pass": [v.token for v in check.violations],
    }
    if not check.ok:
        msgs += [
            {"role": "assistant", "content": draft.model_dump_json()},
            {"role": "user", "content": correction_prompt([v.token for v in check.violations])},
        ]
        draft = await llm.explain(ANALYST_SYSTEM_PROMPT, msgs)
        check = verify_text(explanation_text(draft.model_dump()), evidence)
        audit["attempts"] = 2
    expl = AIExplanation(**draft.model_dump())
    if not check.ok:
        expl.data_limitations = [*expl.data_limitations, check.notice()]
    audit["violations_final"] = [v.token for v in check.violations]
    return expl, audit
