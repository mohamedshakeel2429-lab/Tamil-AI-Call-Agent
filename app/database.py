import json
import sqlite3
from pathlib import Path

from app.config import settings


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def _transcript_turns(payload: dict):
    """Yield transcript containers used by Exotel, without assuming one wrapper shape."""
    for event in _as_list(payload.get("events")):
        if not isinstance(event, dict):
            continue
        event_data = event.get("event_data")
        if isinstance(event_data, dict):
            for turn in _as_list(event_data.get("transcripts")):
                if isinstance(turn, dict):
                    yield turn
            # Some webhook versions provide the segments directly in event_data.
            if event_data.get("transcript_segments") or event_data.get("segments"):
                yield event_data
    for turn in _as_list(payload.get("transcripts")):
        if isinstance(turn, dict):
            yield turn


def _safe_payload_shape(payload: dict) -> str:
    """Store structure only; never persist caller text, phone numbers, or auth headers."""
    event_shapes = []
    for event in _as_list(payload.get("events")):
        if not isinstance(event, dict):
            continue
        event_data = event.get("event_data")
        event_data = event_data if isinstance(event_data, dict) else {}
        turns = _as_list(event_data.get("transcripts"))
        first_turn = turns[0] if turns and isinstance(turns[0], dict) else {}
        segments = _as_list(first_turn.get("transcript_segments"))
        if not segments:
            segments = _as_list(event_data.get("transcript_segments")) or _as_list(event_data.get("segments"))
        first_segment = segments[0] if segments and isinstance(segments[0], dict) else {}
        event_shapes.append({
            "event_type": event.get("event_type"),
            "event_data_keys": sorted(str(k) for k in event_data.keys()),
            "transcripts_kind": type(event_data.get("transcripts")).__name__,
            "transcript_count": len(turns),
            "transcript_keys": sorted(str(k) for k in first_turn.keys()),
            "segment_count": len(segments),
            "segment_keys": sorted(str(k) for k in first_segment.keys()),
        })
    return json.dumps({
        "top_keys": sorted(str(k) for k in payload.keys()),
        "event_shapes": event_shapes,
    }, ensure_ascii=False)


def connect() -> sqlite3.Connection:
    path = Path(settings.database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize() -> None:
    with connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY,
                caller_number TEXT,
                source TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('started', 'completed')),
                language TEXT NOT NULL DEFAULT 'unknown',
                transcript TEXT,
                summary TEXT,
                duration_seconds INTEGER,
                created_at TEXT NOT NULL,
                completed_at TEXT
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS exotel_voice_calls (
                session_id TEXT PRIMARY KEY,
                call_sid TEXT,
                conversation_id TEXT,
                caller_number TEXT,
                landing_number TEXT,
                bot_name TEXT,
                started_at TEXT,
                ended_at TEXT,
                status TEXT NOT NULL DEFAULT 'in_progress',
                transcript TEXT NOT NULL DEFAULT '',
                summary TEXT,
                whatsapp_status TEXT NOT NULL DEFAULT 'pending',
                whatsapp_error TEXT,
                telegram_status TEXT NOT NULL DEFAULT 'pending',
                telegram_error TEXT,
                updated_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS exotel_transcript_segments (
                session_id TEXT NOT NULL REFERENCES exotel_voice_calls(session_id) ON DELETE CASCADE,
                segment_key TEXT NOT NULL,
                sequence INTEGER NOT NULL DEFAULT 0,
                speaker TEXT NOT NULL,
                text TEXT NOT NULL,
                start_timestamp TEXT,
                end_timestamp TEXT,
                PRIMARY KEY (session_id, segment_key)
            )"""
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(exotel_voice_calls)")}
        if "telegram_status" not in columns:
            conn.execute(
                "ALTER TABLE exotel_voice_calls ADD COLUMN telegram_status TEXT NOT NULL DEFAULT 'pending'"
            )
        if "telegram_error" not in columns:
            conn.execute("ALTER TABLE exotel_voice_calls ADD COLUMN telegram_error TEXT")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS exotel_webhook_events (
                event_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                trigger_reason TEXT,
                received_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )"""
        )


def store_exotel_event(
    *,
    session_id: str,
    call_sid: str | None,
    conversation_id: str | None,
    caller_number: str | None,
    landing_number: str | None,
    bot_name: str | None,
    started_at: str | None,
    ended_at: str | None,
    status: str,
    trigger_reason: str | None,
    payload: dict,
    received_at: str,
) -> None:
    metadata = payload.get("metadata") or {}
    call_sid = call_sid or metadata.get("call_sid")
    with connect() as conn:
        conn.execute(
            """INSERT INTO exotel_voice_calls (
                session_id, call_sid, conversation_id, caller_number, landing_number,
                bot_name, started_at, ended_at, status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                call_sid = COALESCE(excluded.call_sid, exotel_voice_calls.call_sid),
                conversation_id = COALESCE(excluded.conversation_id, exotel_voice_calls.conversation_id),
                caller_number = COALESCE(excluded.caller_number, exotel_voice_calls.caller_number),
                landing_number = COALESCE(excluded.landing_number, exotel_voice_calls.landing_number),
                bot_name = COALESCE(excluded.bot_name, exotel_voice_calls.bot_name),
                started_at = COALESCE(exotel_voice_calls.started_at, excluded.started_at),
                ended_at = COALESCE(excluded.ended_at, exotel_voice_calls.ended_at),
                status = CASE WHEN excluded.status = 'completed' THEN 'completed'
                              ELSE exotel_voice_calls.status END,
                updated_at = excluded.updated_at""",
            (session_id, call_sid, conversation_id, caller_number, landing_number,
             bot_name, started_at, ended_at, status, received_at),
        )
        event_id = None
        for event in _as_list(payload.get("events")):
            if not isinstance(event, dict):
                continue
            event_id = event.get("event_id") or event_id
            for turn in _transcript_turns({"events": [event]}):
                turn_status = str(turn.get("status") or "completed").strip().lower()
                if turn_status in {"inprogress", "in_progress", "partial", "processing"}:
                    continue
                sequence = int(turn.get("sequence") or 0)
                segments = _as_list(turn.get("transcript_segments")) or _as_list(turn.get("segments"))
                for segment in segments:
                    if not isinstance(segment, dict):
                        continue
                    text = " ".join(str(
                        segment.get("text") or segment.get("transcript") or segment.get("utterance") or ""
                    ).split())
                    if not text:
                        continue
                    speaker = str(segment.get("speaker") or segment.get("role") or "unknown")
                    start = segment.get("start_timestamp") or segment.get("start_time")
                    end = segment.get("end_timestamp") or segment.get("end_time")
                    segment_key = f"{sequence}|{speaker}|{start or ''}|{end or ''}|{text}"
                    conn.execute(
                        """INSERT OR IGNORE INTO exotel_transcript_segments
                           (session_id, segment_key, sequence, speaker, text, start_timestamp, end_timestamp)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (session_id, segment_key, sequence, speaker, text, start, end),
                    )
        if event_id:
            conn.execute(
                """INSERT INTO exotel_webhook_events
                   (event_id, session_id, trigger_reason, received_at, payload_json)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(event_id) DO UPDATE SET
                       session_id = excluded.session_id,
                       trigger_reason = excluded.trigger_reason,
                       received_at = excluded.received_at,
                       payload_json = excluded.payload_json""",
                # Store only payload structure. Transcript text remains in the segment table.
                (event_id, session_id, trigger_reason, received_at, _safe_payload_shape(payload)),
            )
        segments = conn.execute(
            """SELECT speaker, text FROM exotel_transcript_segments
               WHERE session_id = ?
               ORDER BY CASE WHEN start_timestamp IS NULL THEN 1 ELSE 0 END,
                        start_timestamp, sequence, segment_key""",
            (session_id,),
        ).fetchall()
        transcript = "\n".join(f"{row['speaker']}: {row['text']}" for row in segments)
        conn.execute(
            "UPDATE exotel_voice_calls SET transcript = ?, updated_at = ? WHERE session_id = ?",
            (transcript, received_at, session_id),
        )


def get_exotel_voice_call(session_id: str):
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM exotel_voice_calls WHERE session_id = ?", (session_id,)
        ).fetchone()


def list_exotel_voice_calls(limit: int):
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM exotel_voice_calls ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()


def claim_telegram_send(session_id: str) -> bool:
    with connect() as conn:
        cursor = conn.execute(
            """UPDATE exotel_voice_calls SET telegram_status = 'sending'
               WHERE session_id = ? AND telegram_status IN ('pending', 'failed', 'not_configured')
                 AND status = 'completed' AND transcript <> ''""",
            (session_id,),
        )
        return cursor.rowcount == 1


def update_exotel_final_report(
    session_id: str, summary: str, telegram_status: str, error: str | None = None
) -> None:
    from datetime import datetime, timezone
    updated_at = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        conn.execute(
            """UPDATE exotel_voice_calls SET summary = ?, telegram_status = ?,
               telegram_error = ?, updated_at = ? WHERE session_id = ?""",
            (summary, telegram_status, error, updated_at, session_id),
        )

