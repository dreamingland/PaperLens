from __future__ import annotations

import asyncio
import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.db import get_db
from app.llm.client import LLMError, LLMResponse, TEXT_PROVIDER, stream_chat
from app.services.chat_service import (
    clear_chat,
    get_chat,
    prepare_chat,
    save_assistant_message,
)
from app.services.llm_log import log_llm_response
from app.db import db_session

router = APIRouter(prefix="/papers", tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("/{paper_id}/chat")
def read_chat(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    paper = conn.execute("SELECT id FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if paper is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return get_chat(conn, paper_id)


@router.delete("/{paper_id}/chat")
def delete_chat(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    paper = conn.execute("SELECT id FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if paper is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    clear_chat(conn, paper_id)
    return {"ok": True}


@router.post("/{paper_id}/chat/stream")
async def chat_stream(paper_id: str, payload: ChatRequest) -> StreamingResponse:
    try:
        prepared = await asyncio.to_thread(prepare_chat, paper_id, payload.message)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"准备问答上下文失败：{exc}") from exc

    async def generator():
        yield _sse({"type": "meta", "user_message_id": prepared["user_message_id"]})
        pieces: list[str] = []
        usage = {
            "provider": TEXT_PROVIDER,
            "model": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 0,
            "latency_ms": 0,
        }
        try:
            async for event in stream_chat(
                prepared["messages"], provider=TEXT_PROVIDER, max_tokens=3500, temperature=0.3
            ):
                if event["type"] == "delta":
                    pieces.append(event["text"])
                    yield _sse({"type": "delta", "text": event["text"]})
                elif event["type"] == "usage":
                    usage.update(
                        {key: event.get(key) for key in usage if key in event}
                    )
            answer = "".join(pieces)
            message_id, citations = save_assistant_message(
                thread_id=prepared["thread_id"],
                paper_id=paper_id,
                content=answer,
                status="complete",
                model=usage.get("model"),
                token_in=usage.get("prompt_tokens") or 0,
                token_out=usage.get("completion_tokens") or 0,
            )
            response = LLMResponse(
                content=answer,
                provider=usage.get("provider") or TEXT_PROVIDER,
                model=usage.get("model") or "unknown",
                prompt_tokens=usage.get("prompt_tokens") or 0,
                completion_tokens=usage.get("completion_tokens") or 0,
                latency_ms=usage.get("latency_ms") or 0,
                prompt_cache_hit_tokens=usage.get("prompt_cache_hit_tokens") or 0,
                prompt_cache_miss_tokens=usage.get("prompt_cache_miss_tokens") or 0,
            )
            with db_session() as conn:
                log_llm_response(
                    conn, response, purpose="chat", paper_id=paper_id
                )
                conn.commit()
            yield _sse(
                {
                    "type": "done",
                    "message_id": message_id,
                    "citations": citations,
                }
            )
        except LLMError as exc:
            partial = "".join(pieces)
            message_id, _ = save_assistant_message(
                thread_id=prepared["thread_id"],
                paper_id=paper_id,
                content=partial,
                status="error",
                model=usage.get("model"),
                token_in=usage.get("prompt_tokens") or 0,
                token_out=usage.get("completion_tokens") or 0,
            )
            yield _sse(
                {
                    "type": "error",
                    "message": str(exc),
                    "message_id": message_id,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            partial = "".join(pieces)
            message_id, _ = save_assistant_message(
                thread_id=prepared["thread_id"],
                paper_id=paper_id,
                content=partial,
                status="error",
                model=usage.get("model"),
                token_in=usage.get("prompt_tokens") or 0,
                token_out=usage.get("completion_tokens") or 0,
            )
            yield _sse(
                {
                    "type": "error",
                    "message": f"{type(exc).__name__}: {exc}",
                    "message_id": message_id,
                }
            )

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
