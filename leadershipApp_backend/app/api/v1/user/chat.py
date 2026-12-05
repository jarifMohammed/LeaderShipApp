import asyncio
import json
import logging
import uuid
from enum import Enum
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator

from app.api.dependencies.auth import require_chat_agreement, require_current_agreement
from app.core.agreements import CURRENT_AGREEMENT_VERSION
from app.models.user import User
from app.services.chat_history_service import ChatHistoryService
from app.workflows.chat_workflow import ChatWorkflow, get_chat_workflow
from app.core.locks import ConversationLock

router = APIRouter(prefix="/chat", tags=["User Chat"])
logger = logging.getLogger(__name__)


class ChatRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None
    stream: bool = False

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        message = value.strip()
        if not message:
            raise ValueError("message must not be blank")
        return message

    @field_validator("conversation_id", mode="before")
    @classmethod
    def validate_conversation_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            if not value:
                return None
        try:
            return str(uuid.UUID(str(value)))
        except (ValueError, TypeError) as exc:
            raise ValueError("conversation_id must be a valid UUID") from exc


class ChatResponse(BaseModel):
    response: str
    conversation_id: str
    message_id: str
    metadata: dict


class ConversationResponse(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int


class MessageResponse(BaseModel):
    id: str
    role: str
    content: str
    created_at: str
    metadata: Optional[dict] = None


@router.post("/", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    current_user: User = Depends(require_chat_agreement),
    http_request: Request = None,
    response: Response = None,
):
    workflow = get_chat_workflow()
    agreement_update_required = bool(
        getattr(getattr(http_request, "state", None), "agreement_update_required", False)
    )

    # Per-conversation atomic concurrency lock
    lock_target = request.conversation_id or f"user_{current_user.id}_new"
    conv_lock = ConversationLock(lock_target)
    acquired = await conv_lock.acquire()
    if not acquired:
        raise HTTPException(
            status_code=409,
            detail="Jess is still responding to your previous message.",
        )

    if request.stream:
        stream_headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
        if agreement_update_required:
            stream_headers["X-Agreement-Update-Required"] = CURRENT_AGREEMENT_VERSION
        return StreamingResponse(
            _stream_response(
                workflow,
                current_user,
                request,
                lock=conv_lock,
                http_request=http_request,
            ),
            media_type="text/event-stream",
            headers=stream_headers,
        )

    try:
        result = await workflow.process_message(
            user_id=str(current_user.id),
            message=request.message,
            conversation_id=request.conversation_id,
        )
        metadata = dict(result.get("metadata", {}))
        if agreement_update_required:
            metadata["agreement_update_required"] = True
            metadata["required_agreement_version"] = CURRENT_AGREEMENT_VERSION
            if response is not None:
                response.headers["X-Agreement-Update-Required"] = CURRENT_AGREEMENT_VERSION

        return ChatResponse(
            response=result["response"],
            conversation_id=result["conversation_id"],
            message_id=metadata.get("message_id", ""),
            metadata=metadata,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("Chat request failed for user %s: %s", current_user.id, e)
        raise HTTPException(
            status_code=500,
            detail="The chat service is temporarily unavailable. Please try again.",
        )
    finally:
        await conv_lock.release()


class StreamState(str, Enum):
    CONNECTING = "connecting"
    STREAMING = "streaming"
    DISCONNECTED = "disconnected"
    ERROR = "error"
    TERMINAL = "terminal"


async def _stream_response(
    workflow: ChatWorkflow,
    current_user: User,
    request: ChatRequest,
    heartbeat_interval: float = 15.0,
    lock: Optional[ConversationLock] = None,
    http_request: Optional[Request] = None,
):
    stream_state = StreamState.CONNECTING
    stream_aiter = None
    fetch_task: Optional[asyncio.Task] = None

    try:
        stream_aiter = workflow.process_message_stream(
            user_id=str(current_user.id),
            message=request.message,
            conversation_id=request.conversation_id,
        ).__aiter__()
        stream_state = StreamState.STREAMING

        while True:
            fetch_task = asyncio.create_task(stream_aiter.__anext__())
            while True:
                done, _ = await asyncio.wait([fetch_task], timeout=heartbeat_interval)
                if done:
                    try:
                        event = fetch_task.result()
                        fetch_task = None
                        yield f"data: {event}\n\n"
                    except StopAsyncIteration:
                        fetch_task = None
                        stream_state = StreamState.TERMINAL
                        yield "data: [DONE]\n\n"
                        return
                    break
                if http_request is not None and await http_request.is_disconnected():
                    stream_state = StreamState.DISCONNECTED
                    logger.info(
                        "SSE client disconnected for user %s in conversation %s",
                        current_user.id,
                        request.conversation_id or "new",
                    )
                    return
                # Keep-alive heartbeat comment to prevent proxy / load balancer idle timeouts
                yield ": ping\n\n"

    except (asyncio.CancelledError, GeneratorExit):
        stream_state = StreamState.DISCONNECTED
        raise
    except Exception as e:
        stream_state = StreamState.ERROR
        logger.exception(
            "Chat stream failed while streaming a response for user %s in conversation %s: %s",
            current_user.id,
            request.conversation_id or "new",
            e,
        )
        yield (
            "data: "
            f"{json.dumps({'type': 'error', 'content': 'The chat service is temporarily unavailable. Please try again.'})}"
            "\n\n"
        )
        stream_state = StreamState.TERMINAL
        yield "data: [DONE]\n\n"
    finally:
        if fetch_task is not None and not fetch_task.done():
            fetch_task.cancel()
            await asyncio.gather(fetch_task, return_exceptions=True)
        if stream_aiter is not None and hasattr(stream_aiter, "aclose"):
            try:
                await stream_aiter.aclose()
            except Exception:
                pass
        if lock:
            await lock.release()
        logger.debug("SSE stream closed in state=%s", stream_state.value)


@router.get("/conversations", response_model=List[ConversationResponse])
async def get_conversations(
    current_user: User = Depends(require_current_agreement),
    chat_history_service: ChatHistoryService = Depends(),
):
    try:
        conversations = await chat_history_service.get_user_conversations(
            user_id=str(current_user.id)
        )

        return [
            ConversationResponse(
                id=conv["id"],
                title=conv["title"],
                created_at=conv["created_at"],
                updated_at=conv["updated_at"],
                message_count=conv["message_count"],
            )
            for conv in conversations
        ]
    except Exception:
        logger.warning("Conversation listing failed for user %s", current_user.id)
        raise HTTPException(status_code=500, detail="Unable to fetch conversations")


@router.get("/conversations/{conversation_id}/messages", response_model=List[MessageResponse])
async def get_conversation_messages(
    conversation_id: str,
    current_user: User = Depends(require_current_agreement),
    chat_history_service: ChatHistoryService = Depends(),
):
    try:
        messages = await chat_history_service.get_conversation_messages(
            conversation_id=conversation_id,
            user_id=str(current_user.id),
        )
        return messages
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.warning("Message listing failed for user %s", current_user.id)
        raise HTTPException(status_code=500, detail="Unable to fetch messages")


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    current_user: User = Depends(require_current_agreement),
    chat_history_service: ChatHistoryService = Depends(),
):
    try:
        deleted = await chat_history_service.delete_conversation(
            conversation_id=conversation_id,
            user_id=str(current_user.id),
        )

        if not deleted:
            raise HTTPException(status_code=404, detail="Conversation not found")

        return {"message": "Conversation deleted successfully"}
    except ValueError:
        raise HTTPException(status_code=400, detail="conversation_id must be a valid UUID")
    except HTTPException:
        raise
    except Exception:
        logger.warning("Conversation deletion failed for user %s", current_user.id)
        raise HTTPException(status_code=500, detail="Unable to delete conversation")
