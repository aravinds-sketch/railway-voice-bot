"""
Railway Voice Bot - Production AI Voice Assistant with Call Logging

Features:
- Real-time voice AI via Plivo WebSocket
- Speech-to-text (Deepgram)
- LLM responses (OpenAI GPT-4o-mini)
- Text-to-speech (OpenAI with mulaw conversion)
- Call logging to PostgreSQL
- Retry logic with exponential backoff
- Graceful error handling
"""

import asyncio
import json
import base64
import os
import logging
import random
import uuid
from datetime import datetime
from typing import Optional
try:
    import audioop
except ImportError:
    import audioop_lts as audioop

from aiohttp import web, ClientTimeout, ClientError
import aiohttp
import asyncpg

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
log = logging.getLogger(__name__)

# =============================================================================
# Configuration
# =============================================================================

PORT = int(os.getenv("PORT", 8080))

# API Keys
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
DEEPGRAM_API_KEY = os.getenv("DEEPGRAM_API_KEY")

# Database (Neon Postgres from Week 1)
DATABASE_URL = os.getenv("DATABASE_URL")

# Retry configuration
MAX_RETRIES = 3
API_TIMEOUTS = {
    "stt": ClientTimeout(total=10),
    "llm": ClientTimeout(total=15),
    "tts": ClientTimeout(total=15),
}

SYSTEM_PROMPT = """You are a friendly AI phone assistant for Sunshine Medical Center.

CRITICAL RULES FOR PHONE CALLS:
- Keep ALL responses to 1-2 sentences maximum
- Speak naturally and conversationally
- Don't use lists or bullet points

You can help with:
- Scheduling appointments (Mon-Fri 8am-5pm, Sat 9am-1pm)
- Clinic location: 123 Health Street, Suite 100
- General questions about the clinic

For emergencies, say: "Please hang up and call 911 for emergencies."
"""

FALLBACK_MESSAGES = {
    "stt_error": "I'm sorry, I had trouble hearing you. Could you please repeat that?",
    "llm_error": "I'm having a moment. Could you say that again?",
    "general_error": "I apologize, something went wrong. Please try again.",
}

# =============================================================================
# Database - Call Logging
# =============================================================================

db_pool: Optional[asyncpg.Pool] = None


async def init_db():
    """Initialize database connection pool and create tables."""
    global db_pool

    if not DATABASE_URL:
        log.warning("[DB] DATABASE_URL not set - call logging disabled")
        return

    try:
        db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
        log.info("[DB] Connected to PostgreSQL")

        # Create tables if they don't exist
        async with db_pool.acquire() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS voice_calls (
                    id SERIAL PRIMARY KEY,
                    call_id VARCHAR(100) UNIQUE,
                    started_at TIMESTAMP DEFAULT NOW(),
                    ended_at TIMESTAMP,
                    duration_seconds INTEGER,
                    status VARCHAR(50) DEFAULT 'in_progress'
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS call_messages (
                    id SERIAL PRIMARY KEY,
                    call_id VARCHAR(100) REFERENCES voice_calls(call_id),
                    timestamp TIMESTAMP DEFAULT NOW(),
                    role VARCHAR(20),
                    content TEXT,
                    audio_bytes INTEGER
                )
            """)
            log.info("[DB] Tables ready")
    except Exception as e:
        log.error(f"[DB] Connection failed: {e}")
        db_pool = None


async def log_call_start(call_id: str):
    """Log when a call starts."""
    if not db_pool:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO voice_calls (call_id) VALUES ($1) ON CONFLICT (call_id) DO NOTHING",
                call_id
            )
    except Exception as e:
        log.error(f"[DB] Error logging call start: {e}")


async def log_message(call_id: str, role: str, content: str, audio_bytes: int = 0):
    """Log a message in the conversation."""
    if not db_pool:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO call_messages (call_id, role, content, audio_bytes) VALUES ($1, $2, $3, $4)",
                call_id, role, content, audio_bytes
            )
    except Exception as e:
        log.error(f"[DB] Error logging message: {e}")


async def log_call_end(call_id: str):
    """Log when a call ends."""
    if not db_pool:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute("""
                UPDATE voice_calls
                SET ended_at = NOW(),
                    status = 'completed',
                    duration_seconds = EXTRACT(EPOCH FROM (NOW() - started_at))::INTEGER
                WHERE call_id = $1
            """, call_id)
    except Exception as e:
        log.error(f"[DB] Error logging call end: {e}")


# =============================================================================
# Retry Helper
# =============================================================================

async def retry_with_backoff(func, max_retries: int = MAX_RETRIES, base_delay: float = 0.5):
    """Execute function with exponential backoff retry logic."""
    last_exception = None

    for attempt in range(max_retries):
        try:
            return await func()
        except (asyncio.TimeoutError, ClientError) as e:
            last_exception = e
            log.warning(f"[RETRY] Attempt {attempt + 1}/{max_retries} failed: {e}")
        except Exception as e:
            last_exception = e
            log.warning(f"[RETRY] Attempt {attempt + 1}/{max_retries} error: {e}")

        if attempt < max_retries - 1:
            delay = base_delay * (2 ** attempt) + random.uniform(0, 0.5)
            await asyncio.sleep(delay)

    raise last_exception


# =============================================================================
# Voice Bot Class
# =============================================================================

class VoiceBot:
    def __init__(self, call_id: str):
        self.call_id = call_id
        self.conversation = [{"role": "system", "content": SYSTEM_PROMPT}]

    async def transcribe(self, audio_data: bytes) -> Optional[str]:
        """Transcribe mulaw audio using Deepgram."""
        if len(audio_data) < 1000:
            return None

        url = "https://api.deepgram.com/v1/listen?model=nova-2&smart_format=true&encoding=mulaw&sample_rate=8000&channels=1"
        headers = {"Authorization": f"Token {DEEPGRAM_API_KEY}", "Content-Type": "audio/raw"}

        async def _do_transcribe():
            async with aiohttp.ClientSession(timeout=API_TIMEOUTS["stt"]) as session:
                async with session.post(url, headers=headers, data=audio_data) as resp:
                    if resp.status == 200:
                        result = await resp.json()
                        transcript = result.get("results", {}).get("channels", [{}])[0].get("alternatives", [{}])[0].get("transcript", "")
                        return transcript.strip() if transcript else None
                    else:
                        raise Exception(f"STT error: {resp.status}")

        try:
            transcript = await retry_with_backoff(_do_transcribe, max_retries=2)
            if transcript:
                await log_message(self.call_id, "user", transcript, len(audio_data))
            return transcript
        except Exception as e:
            log.error(f"[STT] Failed: {e}")
            return None

    async def get_response(self, text: str) -> str:
        """Get AI response from OpenAI."""
        if not text or len(text.strip()) < 2:
            return FALLBACK_MESSAGES["general_error"]

        self.conversation.append({"role": "user", "content": text})
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
        payload = {"model": "gpt-4o-mini", "messages": self.conversation, "max_tokens": 100}

        async def _do_get_response():
            async with aiohttp.ClientSession(timeout=API_TIMEOUTS["llm"]) as session:
                async with session.post(url, headers=headers, json=payload) as resp:
                    if resp.status == 200:
                        result = await resp.json()
                        response = result["choices"][0]["message"]["content"]
                        self.conversation.append({"role": "assistant", "content": response})
                        return response
                    else:
                        raise Exception(f"LLM error: {resp.status}")

        try:
            response = await retry_with_backoff(_do_get_response, max_retries=2)
            await log_message(self.call_id, "assistant", response)
            return response
        except Exception as e:
            log.error(f"[LLM] Failed: {e}")
            if self.conversation and self.conversation[-1]["role"] == "user":
                self.conversation.pop()
            return FALLBACK_MESSAGES["llm_error"]

    async def text_to_speech_mulaw(self, text: str) -> bytes:
        """Convert text to mulaw audio using OpenAI TTS."""
        if not text or len(text.strip()) < 1:
            return b""

        url = "https://api.openai.com/v1/audio/speech"
        headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
        payload = {"model": "tts-1", "voice": "nova", "input": text, "response_format": "pcm"}

        async def _do_tts():
            async with aiohttp.ClientSession(timeout=API_TIMEOUTS["tts"]) as session:
                async with session.post(url, headers=headers, json=payload) as resp:
                    if resp.status == 200:
                        pcm = await resp.read()
                        if len(pcm) % 2 != 0:
                            pcm = pcm[:-1]
                        pcm_8k = audioop.ratecv(pcm, 2, 1, 24000, 8000, None)[0]
                        mulaw = audioop.lin2ulaw(pcm_8k, 2)
                        return mulaw
                    else:
                        raise Exception(f"TTS error: {resp.status}")

        try:
            return await retry_with_backoff(_do_tts, max_retries=2)
        except Exception as e:
            log.error(f"[TTS] Failed: {e}")
            return b""


# =============================================================================
# HTTP Handlers
# =============================================================================

async def health(request):
    """Health check endpoint."""
    return web.json_response({
        "status": "ok",
        "service": "voice-bot",
        "version": "2.0.0",
        "database": "connected" if db_pool else "not configured"
    })


async def answer_call(request):
    """Plivo webhook - return XML to start audio streaming."""
    try:
        host = request.host
        ws_url = f"wss://{host}/media-stream" if ("railway" in host or "ngrok" in host) else f"ws://{host}/media-stream"
        log.info(f"[CALL] Incoming call - WebSocket URL: {ws_url}")

        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Stream streamTimeout="86400" keepCallAlive="true" bidirectional="true" contentType="audio/x-mulaw;rate=8000">{ws_url}</Stream>
</Response>"""
        return web.Response(text=xml, content_type="application/xml")
    except Exception as e:
        log.error(f"[CALL] Error: {e}")
        return web.Response(text='<?xml version="1.0"?><Response></Response>', content_type="application/xml")


async def get_call_logs(request):
    """API endpoint to retrieve call logs."""
    if not db_pool:
        return web.json_response({"error": "Database not configured"}, status=503)

    try:
        async with db_pool.acquire() as conn:
            # Get recent calls
            calls = await conn.fetch("""
                SELECT call_id, started_at, ended_at, duration_seconds, status
                FROM voice_calls
                ORDER BY started_at DESC
                LIMIT 50
            """)

            result = []
            for call in calls:
                # Get messages for this call
                messages = await conn.fetch("""
                    SELECT role, content, timestamp
                    FROM call_messages
                    WHERE call_id = $1
                    ORDER BY timestamp
                """, call['call_id'])

                result.append({
                    "call_id": call['call_id'],
                    "started_at": call['started_at'].isoformat() if call['started_at'] else None,
                    "ended_at": call['ended_at'].isoformat() if call['ended_at'] else None,
                    "duration_seconds": call['duration_seconds'],
                    "status": call['status'],
                    "messages": [
                        {"role": m['role'], "content": m['content'], "timestamp": m['timestamp'].isoformat()}
                        for m in messages
                    ]
                })

            return web.json_response({"calls": result})
    except Exception as e:
        log.error(f"[API] Error fetching logs: {e}")
        return web.json_response({"error": str(e)}, status=500)


# =============================================================================
# WebSocket Handler
# =============================================================================

async def send_audio_safe(ws, audio: bytes) -> bool:
    """Safely send audio to WebSocket."""
    if not audio:
        return False

    msg = {
        "event": "playAudio",
        "media": {
            "contentType": "audio/x-mulaw",
            "sampleRate": 8000,
            "payload": base64.b64encode(audio).decode("utf-8")
        }
    }
    try:
        await ws.send_str(json.dumps(msg))
        return True
    except Exception as e:
        log.error(f"[WS] Send error: {e}")
        return False


async def media_stream(request):
    """Handle bidirectional audio streaming."""
    ws = web.WebSocketResponse(protocols=['audio.drachtio.org'])
    try:
        await ws.prepare(request)
    except Exception as e:
        log.error(f"[WS] Prepare failed: {e}")
        return ws

    # Generate unique call ID
    call_id = str(uuid.uuid4())[:8]
    log.info(f"[WS] Connected - Call ID: {call_id}")

    await log_call_start(call_id)

    bot = VoiceBot(call_id)
    audio_buffer = bytearray()
    silence_count = 0
    is_speaking = False
    greeting_sent = False
    consecutive_errors = 0

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue

                event = data.get("event")

                if event == "start":
                    log.info(f"[WS] Stream started - Call: {call_id}")

                    if not greeting_sent:
                        greeting_sent = True
                        greeting = "Hello! Thanks for calling Sunshine Medical Center. How can I help you?"
                        log.info(f"[AI] Greeting: {greeting}")

                        await log_message(call_id, "assistant", greeting)
                        audio = await bot.text_to_speech_mulaw(greeting)
                        if audio:
                            await send_audio_safe(ws, audio)

                elif event == "media":
                    try:
                        payload = data.get("media", {}).get("payload", "")
                        if not payload:
                            continue

                        chunk = base64.b64decode(payload)
                        audio_buffer.extend(chunk)

                        # VAD
                        pcm = audioop.ulaw2lin(bytes(chunk), 2)
                        rms = audioop.rms(pcm, 2)
                        if rms > 500:
                            is_speaking = True
                            silence_count = 0
                        else:
                            silence_count += 1

                    except Exception as e:
                        log.warning(f"[VAD] Error: {e}")
                        continue

                    # Process after silence
                    if is_speaking and silence_count > 40:
                        is_speaking = False

                        if len(audio_buffer) > 4000:
                            log.info(f"[STT] Processing {len(audio_buffer)} bytes")

                            try:
                                transcript = await bot.transcribe(bytes(audio_buffer))

                                if transcript:
                                    log.info(f"[USER] {transcript}")
                                    consecutive_errors = 0

                                    response = await bot.get_response(transcript)
                                    log.info(f"[AI] {response}")

                                    audio = await bot.text_to_speech_mulaw(response)
                                    if audio:
                                        await send_audio_safe(ws, audio)
                                    else:
                                        consecutive_errors += 1

                            except Exception as e:
                                log.error(f"[PROCESS] Error: {e}")
                                consecutive_errors += 1

                        audio_buffer.clear()
                        silence_count = 0

                        if consecutive_errors >= 5:
                            log.error(f"[WS] Too many errors, closing")
                            break

                elif event == "stop":
                    log.info(f"[WS] Stop - Call: {call_id}")
                    break

            elif msg.type in (web.WSMsgType.ERROR, web.WSMsgType.CLOSED):
                break

    except Exception as e:
        log.error(f"[WS] Error: {e}")
    finally:
        await log_call_end(call_id)
        if not ws.closed:
            await ws.close()
        log.info(f"[WS] Closed - Call: {call_id}")

    return ws


# =============================================================================
# Application Setup
# =============================================================================

async def on_startup(app):
    """Initialize services on startup."""
    await init_db()
    log.info(f"Voice Bot ready on port {PORT}")


async def on_cleanup(app):
    """Cleanup on shutdown."""
    global db_pool
    if db_pool:
        await db_pool.close()
        log.info("[DB] Connection closed")


def create_app():
    """Create and configure the application."""
    app = web.Application()

    # Routes
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_route("*", "/answer", answer_call)
    app.router.add_get("/media-stream", media_stream)
    app.router.add_get("/api/calls", get_call_logs)

    # Lifecycle hooks
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    return app


if __name__ == "__main__":
    print(f"""
╔════════════════════════════════════════════════════╗
║         Railway Voice Bot v2.0.0                   ║
╠════════════════════════════════════════════════════╣
║  Port: {PORT:<6}                                    ║
║  Features:                                         ║
║  - Real-time voice AI (Deepgram + OpenAI)          ║
║  - Call logging to PostgreSQL                      ║
║  - Retry with exponential backoff                  ║
║  - Error handling with circuit breaker             ║
╚════════════════════════════════════════════════════╝
""")
    app = create_app()
    web.run_app(app, host="0.0.0.0", port=PORT)
