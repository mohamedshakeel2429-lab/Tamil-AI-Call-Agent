import httpx

from app.config import settings


def fallback_summary(transcript: str) -> str:
    compact = " ".join(transcript.split())
    limit = 600
    if len(compact) > limit:
        compact = compact[:limit].rsplit(" ", 1)[0] + "…"
    return f"Summary model is not configured. Call notes from transcript: {compact}"


async def summarize(transcript: str) -> str:
    if not settings.groq_api_key:
        return fallback_summary(transcript)

    prompt = (
        "Create a concise call report for Nexo Engineering from this phone transcript. "
        "Use these headings: Caller name, Caller number, Language, Enquiry, Requirements, "
        "Callback or follow-up, Summary. Keep the summary in the caller's language when practical. "
        "Do not invent information. Mark missing details as Not provided.\n\n"
        f"Transcript:\n{transcript}"
    )
    async with httpx.AsyncClient(timeout=settings.groq_timeout_seconds) as client:
        response = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            json={
                "model": settings.groq_model,
                "messages": [
                    {
                        "role": "system",
                        "content": "You write accurate, concise business call reports. Do not invent details.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
                "max_tokens": 700,
            },
        )
        response.raise_for_status()
        choices = response.json().get("choices", [])
        result = choices[0].get("message", {}).get("content", "").strip() if choices else ""
        return result or fallback_summary(transcript)

