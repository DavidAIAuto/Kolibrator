import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import tools as ai_tools
from app.ai.service import ChatTurn, LLMUnavailable, chat_sse, generate_explanation
from app.api.deps import CurrentUser
from app.core.exceptions import AppError, NotFoundError
from app.db.repositories import predictions as prepo
from app.db.session import SessionLocal, get_db
from app.schemas.prediction import AIExplanation

router = APIRouter(prefix="/ai", tags=["ai"])


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=50)
    prediction_id: uuid.UUID | None = None


class LLMUnavailableError(AppError):
    status_code = 503
    code = "llm_unavailable"


@router.post(
    "/chat",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat(body: ChatRequest, _: CurrentUser) -> StreamingResponse:
    turns = [ChatTurn(role=m.role, content=m.content) for m in body.messages]

    async def stream() -> AsyncIterator[str]:
        # Own session: request-scoped dependencies may close before streaming finishes.
        async with SessionLocal() as session:
            evidence: dict[str, Any] | None = None
            if body.prediction_id:
                p = await prepo.get_prediction(session, body.prediction_id)
                if p is not None:
                    evidence = p.evidence_pack_json

            async def execute(name: str, raw: Any) -> tuple[str, bool]:
                return await ai_tools.execute_tool(session, name, raw)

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
    _: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    refresh: bool = False,
) -> AIExplanation:
    p = await prepo.get_prediction(db, prediction_id)
    if p is None:
        raise NotFoundError("Prediction not found")
    if p.ai_explanation_json and not refresh:
        return AIExplanation.model_validate(p.ai_explanation_json)
    try:
        expl, audit = await generate_explanation(p.evidence_pack_json)
    except LLMUnavailable as exc:
        raise LLMUnavailableError(str(exc)) from exc
    await prepo.set_explanation(db, p, {**expl.model_dump(), "_verification": audit})
    await db.commit()
    return expl
