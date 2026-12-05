import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import tools as ai_tools
from app.ai.service import (
    AI_UNAVAILABLE,
    ChatTurn,
    LLMUnavailable,
    chat_sse,
    generate_explanation,
)
from app.api.deps import CurrentUser
from app.core import ratelimit
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import get_logger
from app.db.repositories import predictions as prepo
from app.db.session import SessionLocal, get_db
from app.schemas.prediction import AIExplanation

# Every chat turn or fresh explanation is a paid LLM call: cap each user per hour.
AI_PER_USER = (60, 3600)

router = APIRouter(prefix="/ai", tags=["ai"])
log = get_logger(__name__)


# Every character is paid LLM input: bound one message and the whole conversation.
MAX_MESSAGE_CHARS = 4000
MAX_CONVERSATION_CHARS = 24000


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=30)
    prediction_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _bounded(self) -> "ChatRequest":
        if sum(len(m.content) for m in self.messages) > MAX_CONVERSATION_CHARS:
            raise ValueError("conversation too long; start a new chat")
        if self.messages[-1].role != "user":
            raise ValueError("the last message must come from the user")
        return self


class LLMUnavailableError(AppError):
    status_code = 503
    code = "llm_unavailable"


@router.post(
    "/chat",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat(body: ChatRequest, user: CurrentUser) -> StreamingResponse:
    await ratelimit.hit(f"aq:ai:{user.id}", AI_PER_USER, what="AI requests")
    turns = [ChatTurn(role=m.role, content=m.content) for m in body.messages]

    async def stream() -> AsyncIterator[str]:
        # Own session: request-scoped dependencies may close before streaming finishes.
        async with SessionLocal() as session:
            evidence: dict[str, Any] | None = None
            if body.prediction_id:
                p = await prepo.get_prediction(session, body.prediction_id, user.id)
                if p is not None:
                    evidence = p.evidence_pack_json

            async def execute(name: str, raw: Any) -> tuple[str, bool]:
                return await ai_tools.execute_tool(session, name, raw, user_id=user.id)

            async for chunk in chat_sse(turns, execute, ai_tools.anthropic_tools(), evidence):
                yield chunk

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/predictions/{prediction_id}/explain", response_model=AIExplanation)
async def explain(
    prediction_id: uuid.UUID,
    user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    refresh: bool = False,
) -> AIExplanation:
    p = await prepo.get_prediction(db, prediction_id, user.id)
    if p is None:
        raise NotFoundError("Prediction not found")
    if p.ai_explanation_json and not refresh:
        return AIExplanation.model_validate(p.ai_explanation_json)
    await ratelimit.hit(f"aq:ai:{user.id}", AI_PER_USER, what="AI requests")
    try:
        expl, audit = await generate_explanation(p.evidence_pack_json)
    except LLMUnavailable as exc:
        log.warning("llm_unavailable", reason=str(exc))  # operator detail stays in the log
        raise LLMUnavailableError(AI_UNAVAILABLE) from exc
    await prepo.set_explanation(db, p, {**expl.model_dump(), "_verification": audit})
    await db.commit()
    return expl
