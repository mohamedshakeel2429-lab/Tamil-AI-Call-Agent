from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException

from app.config import settings
from app.database import (
    claim_telegram_send,
    get_exotel_voice_call,
    list_exotel_voice_calls,
    store_exotel_event,
    update_exotel_final_report,
)
from app.summarizer import summarize


router = APIRouter()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def require_webhook_token(authorization: str | None) -> None:
    if not settings.exotel_webhook_token:
        raise HTTPException(status_code=503, detail="Exotel webhook authentication is not configured")
    expected = f"Bearer {settings.exotel_webhook_token}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="Invalid webhook authorization")


def require_admin_token(authorization: str | None) -> None:
    if not settings.admin_api_token:
        raise HTTPException(status_code=503, detail="Report API authentication is not configured")
    if authorization != f"Bearer {settings.admin_api_token}":
        raise HTTPException(status_code=401, detail="Invalid report API authorization")


def store_payload(payload: dict[str, Any], session_state: str) -> str:
    session_id = payload.get("session_id") or payload.get("conversation_id")
    if not session_id:
        raise HTTPException(status_code=400, detail="Webhook payload is missing session_id")
    metadata = payload.get("metadata") or {}
    store_exotel_event(
        session_id=str(session_id),
        call_sid=metadata.get("call_sid") or payload.get("external_id"),
        conversation_id=payload.get("conversation_id"),
        caller_number=payload.get("contact_uri"),
        landing_number=payload.get("landing_number"),
        bot_name=payload.get("bot_name"),
        started_at=payload.get("start_time"),
        ended_at=payload.get("end_time"),
        status="completed" if session_state == "session_end" else "in_progress",
        trigger_reason=payload.get("trigger_reason"),
        payload=payload,
        received_at=utc_now(),
    )
    return str(session_id)


def report_text(row) -> str:
    return (
        "Nexo Engineering — New Call Report\n"
        f"Caller: {row['caller_number'] or 'Not provided'}\n"
        f"Language: See transcript\n"
        f"Call ID: {row['call_sid'] or row['session_id']}\n\n"
        f"Summary:\n{row['summary'] or 'Summary unavailable'}"
    )


async def send_telegram(text: str) -> None:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        raise RuntimeError("Telegram bot token or chat ID is missing")

    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    payload = {
        "chat_id": settings.telegram_chat_id,
        "text": text[:4000],
        "disable_web_page_preview": True,
    }
    async with httpx.AsyncClient(timeout=20) as client:
        try:
            response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            # Telegram embeds the bot token in the request URL; don't store or log it.
            raise RuntimeError(f"Telegram request failed ({type(exc).__name__})") from None
        if response.is_error:
            try:
                description = response.json().get("description", "")
            except ValueError:
                description = ""
            raise RuntimeError(
                f"Telegram API returned HTTP {response.status_code}"
                + (f": {description}" if description else "")
            )
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Telegram rejected the call report")


async def finalize_session(session_id: str) -> None:
    row = get_exotel_voice_call(session_id)
    if row is None or row["status"] != "completed" or not row["transcript"].strip():
        return

    try:
        summary = await summarize(row["transcript"])
    except Exception:
        from app.summarizer import fallback_summary
        summary = fallback_summary(row["transcript"])
    configured = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    if not configured:
        state = "sent" if row["telegram_status"] == "sent" else "not_configured"
        update_exotel_final_report(session_id, summary, state)
        return

    state = "sent" if row["telegram_status"] == "sent" else "pending"
    update_exotel_final_report(session_id, summary, state)
    if not claim_telegram_send(session_id):
        return
    try:
        refreshed = get_exotel_voice_call(session_id)
        await send_telegram(report_text(refreshed))
        update_exotel_final_report(session_id, summary, "sent")
    except Exception as exc:
        # Keep error details for local troubleshooting without exposing credentials.
        update_exotel_final_report(session_id, summary, "failed", str(exc)[:500])


def exotel_ack() -> dict[str, Any]:
    return {"http_code": 200, "response": {"data": {}}}


@router.post("/webhooks/exotel/transcripts")
async def exotel_transcripts(
    payload: dict[str, Any],
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    require_webhook_token(authorization)
    session_id = store_payload(payload, "session_in_progress")
    row = get_exotel_voice_call(session_id)
    if row is not None and row["status"] == "completed" and row["transcript"].strip():
        background_tasks.add_task(finalize_session, session_id)
    return exotel_ack()


@router.post("/webhooks/exotel/session-end")
async def exotel_session_end(
    payload: dict[str, Any],
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    require_webhook_token(authorization)
    session_id = store_payload(payload, "session_end")
    background_tasks.add_task(finalize_session, session_id)
    return exotel_ack()


@router.get("/reports")
def list_reports(limit: int = 50, authorization: str | None = Header(default=None)) -> list[dict[str, Any]]:
    require_admin_token(authorization)
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 200")
    return [dict(row) for row in list_exotel_voice_calls(limit)]


@router.get("/reports/{session_id}")
def get_report(session_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    require_admin_token(authorization)
    row = get_exotel_voice_call(session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return dict(row)


@router.post("/reports/{session_id}/send-telegram", status_code=202)
@router.post("/reports/{session_id}/send-whatsapp", status_code=202, include_in_schema=False)
async def resend_report_to_telegram(
    session_id: str,
    background_tasks: BackgroundTasks,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    require_admin_token(authorization)
    row = get_exotel_voice_call(session_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Report not found")
    if row["status"] != "completed" or not row["transcript"].strip():
        raise HTTPException(status_code=409, detail="Call report is not ready")
    background_tasks.add_task(finalize_session, session_id)
    return {"status": "queued"}
