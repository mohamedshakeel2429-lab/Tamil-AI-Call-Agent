from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException

from app.config import settings
from app.database import connect, initialize
from app.schemas import CallComplete, CallReport, CallStart
from app.summarizer import summarize
from app.webhooks import router as webhooks_router
from app.webhooks import require_admin_token


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def to_report(row) -> CallReport:
    return CallReport.model_validate(dict(row))


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize()
    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.include_router(webhooks_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "transcript_parser": "exotel-v2"}


@app.post("/calls", response_model=CallReport, status_code=201)
def start_call(payload: CallStart, authorization: str | None = Header(default=None)) -> CallReport:
    require_admin_token(authorization)
    call_id = uuid4()
    created_at = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO calls (id, caller_number, source, status, created_at) VALUES (?, ?, ?, 'started', ?)",
            (str(call_id), payload.caller_number, payload.source, created_at),
        )
        row = conn.execute("SELECT * FROM calls WHERE id = ?", (str(call_id),)).fetchone()
    return to_report(row)


@app.post("/calls/{call_id}/complete", response_model=CallReport)
async def complete_call(
    call_id: UUID, payload: CallComplete, authorization: str | None = Header(default=None)
) -> CallReport:
    require_admin_token(authorization)
    with connect() as conn:
        row = conn.execute("SELECT * FROM calls WHERE id = ?", (str(call_id),)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Call not found")
    if row["status"] == "completed":
        raise HTTPException(status_code=409, detail="Call is already completed")

    summary = await summarize(payload.transcript)
    completed_at = now_iso()
    with connect() as conn:
        conn.execute(
            """UPDATE calls SET status='completed', language=?, transcript=?, summary=?,
               duration_seconds=?, completed_at=? WHERE id=?""",
            (payload.language, payload.transcript, summary, payload.duration_seconds, completed_at, str(call_id)),
        )
        updated = conn.execute("SELECT * FROM calls WHERE id = ?", (str(call_id),)).fetchone()
    return to_report(updated)


@app.get("/calls", response_model=list[CallReport])
def list_calls(limit: int = 50, authorization: str | None = Header(default=None)) -> list[CallReport]:
    require_admin_token(authorization)
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 200")
    with connect() as conn:
        rows = conn.execute("SELECT * FROM calls ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [to_report(row) for row in rows]


@app.get("/calls/{call_id}", response_model=CallReport)
def get_call(call_id: UUID, authorization: str | None = Header(default=None)) -> CallReport:
    require_admin_token(authorization)
    with connect() as conn:
        row = conn.execute("SELECT * FROM calls WHERE id = ?", (str(call_id),)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Call not found")
    return to_report(row)

