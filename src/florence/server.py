"""HTTP API (docs/SPEC.md) + the web thread.

Bursts are answered from whoever calls `process_due` first: the 1 s background
loop when running locally, or the next poll on a serverless host. Both paths
claim work with a compare-and-set, so nothing is answered twice."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, clock, db, scheduler, store
from .seed import seed

log = logging.getLogger("florence")
WEB = Path(__file__).resolve().parents[2] / "web"
MAX_TEXT = 4000
MAX_IMAGE_BYTES = 3_000_000
ADMIN_ENABLED = os.environ.get("FLORENCE_ADMIN", "1") == "1"


class MessageIn(BaseModel):
    client_msg_id: str | None = Field(default=None, max_length=100)
    kind: str = Field(default="text", pattern="^(text|photo)$")
    body: str = Field(default="", max_length=MAX_TEXT)
    image_b64: str | None = None


class ReactionIn(BaseModel):
    message_id: int
    reaction: str = Field(pattern="^(love|like|dislike|laugh|emphasize|question)$")


class ClockIn(BaseModel):
    now: str | None = None


def tick_all() -> None:
    agent.process_due()
    scheduler.tick()


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    db.connect()
    stop = asyncio.Event()

    async def loop():
        while not stop.is_set():
            try:
                await asyncio.to_thread(tick_all)
            except Exception:
                log.exception("background tick failed")
            await asyncio.sleep(1.0)

    task = asyncio.create_task(loop()) if os.environ.get("FLORENCE_BACKGROUND", "1") == "1" else None
    yield
    stop.set()
    if task:
        task.cancel()


app = FastAPI(title="florence", lifespan=lifespan)


@app.post("/api/messages")
def post_message(m: MessageIn):
    body = m.body.strip()
    meta = {}
    if m.kind == "photo":
        if not m.image_b64 or not re.match(r"^data:image/(jpeg|png|webp);base64,", m.image_b64):
            raise HTTPException(400, "photo must be a jpeg/png/webp data url")
        raw = base64.b64decode(m.image_b64.split(",", 1)[1] + "==", validate=False)
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "photo too large")
        meta["image_url"] = m.image_b64
    elif not body:
        raise HTTPException(400, "empty message")
    mid, dup = store.add_message("in", body, kind=m.kind, meta=meta, client_msg_id=m.client_msg_id, status="delivered")
    return {"message_id": mid, "duplicate": dup}


@app.post("/api/typing")
def typing():
    store.kv_set("typing_at", time.time())
    return {"ok": True}


@app.post("/api/reactions")
def react(r: ReactionIn):
    msg = store.get_message(r.message_id)
    if not msg:
        raise HTTPException(404, "no such message")
    with db.tx() as c:
        c.execute("DELETE FROM reactions WHERE message_id = ?", (r.message_id,))  # one tapback per message, like iMessage
        c.execute("INSERT INTO reactions (message_id, reaction, created_at) VALUES (?,?,?)",
                  (r.message_id, r.reaction, clock.iso(clock.now())))
    return {"ok": True}


@app.get("/api/thread")
def thread(after: int = 0):
    if os.environ.get("FLORENCE_BACKGROUND", "1") != "1":
        tick_all()  # serverless: the poll is the clock
    return {"messages": store.list_messages(after), "typing": agent.is_busy()}


@app.get("/api/log")
def get_log():
    rows = db.conn().execute("SELECT DISTINCT entry_id FROM entries").fetchall()
    out = []
    for r in rows:
        h = store.history(r["entry_id"])
        cur = h[0]
        if cur["status"] == "retracted" or cur["type"] == "question":
            continue
        out.append({**cur, "history": h[1:]})
    out.sort(key=lambda e: e["when"]["start"] or "", reverse=True)
    meds = store.med_history()
    return {"entries": out, "meds": meds,
            "questions": [q["evidence"] for q in store.active_entries(types=("question",))]}


@app.get("/onepager/{pid}", response_class=HTMLResponse)
def onepager(pid: str):
    from .onepager import get_onepager

    page = get_onepager(pid)
    if not page:
        raise HTTPException(404, "not found")
    return HTMLResponse(page)


def _admin():
    if not ADMIN_ENABLED:
        raise HTTPException(403, "admin disabled")


@app.post("/api/admin/clock")
def set_clock(c: ClockIn):
    _admin()
    clock.set_now(datetime.fromisoformat(c.now.replace("Z", "+00:00")) if c.now else None)
    return {"now": clock.iso(clock.now())}


@app.post("/api/admin/tick")
def admin_tick():
    _admin()
    agent.process_due(force=True)
    return {"sent": scheduler.tick()}


@app.post("/api/admin/reset")
def admin_reset():
    _admin()
    db.reset()
    return {"ok": True}


@app.post("/api/admin/seed")
def admin_seed():
    _admin()
    db.reset()
    return seed()


@app.get("/api/health")
def health():
    return {"ok": True, "now": clock.iso(clock.now()), "extractor": "llm" if __import__("florence.extract").extract.llm_available() else "rules"}


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


app.mount("/", StaticFiles(directory=WEB), name="web")


@app.exception_handler(Exception)
async def unhandled(_, exc: Exception):
    log.exception("unhandled: %s", exc)
    return JSONResponse({"error": "something went wrong"}, status_code=500)


def main() -> None:
    import uvicorn
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(level=logging.INFO)
    uvicorn.run("florence.server:app", host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
