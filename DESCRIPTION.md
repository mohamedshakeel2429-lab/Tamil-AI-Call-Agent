# Project description

**Nexo Engineering Call Assistant** is an inbound phone assistant and call-report service for Nexo Engineering. Exotel manages the live voice conversation in Tamil, Tanglish, or English. This FastAPI backend receives call transcripts and call-ending events, stores the report in SQLite, requests a summary from Groq, and sends the finished report to a configured Telegram chat.

## Main components

- **Exotel Voice Agent:** answers inbound calls and sends transcript and session-end events to the backend.
- **FastAPI backend:** authenticates webhooks, stores calls, and exposes protected report endpoints.
- **Groq:** summarizes completed call transcripts.
- **Telegram bot:** delivers call reports to the configured chat.
- **Render:** hosts the API and persistent SQLite storage when deployed from the included Blueprint.

## Short repository description

Inbound Exotel call assistant backend for Nexo Engineering with Groq summaries, SQLite reports, and Telegram notifications.
