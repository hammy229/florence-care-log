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
import secrets
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, clock, db, scheduler, store
from .seed import seed

log = logging.getLogger("florence")
WEB = Path(__file__).resolve().parents[2] / "web"
MAX_TEXT = 4000
MAX_IMAGE_BYTES = 3_000_000
MAX_BODY_BYTES = 5_000_000
MAX_MESSAGES = 5000
THREAD_PAGE = 300
MAGIC = {"jpeg": (b"\xff\xd8\xff",), "png": (b"\x89PNG\r\n\x1a\n",), "webp": (b"RIFF",)}
ADMIN_ENABLED = os.environ.get("FLORENCE_ADMIN", "1") == "1"


class MessageIn(BaseModel):
    client_msg_id: str | None = Field(default=None, max_length=100)
    kind: str = Field(default="text", pattern="^(text|photo)$")
    body: str = Field(default="", max_length=MAX_TEXT)
    image_b64: str | None = Field(default=None, max_length=4_200_000)


class ReactionIn(BaseModel):
    message_id: int
    reaction: str = Field(pattern="^(love|like|dislike|laugh|emphasize|question)$")


class ClockIn(BaseModel):
    now: str | None = None


def tick_all() -> None:
    agent.process_due()
    scheduler.tick()
    scheduler.checkin()


def multi() -> bool:
    return os.environ.get("FLORENCE_MULTI", "1") == "1"


def tick_everyone() -> None:
    """Background loop: the default family, then every demo family, each in its own context."""
    tick_all()
    if not multi():
        return
    for fid in db.open_families():
        token = db.family.set(fid)
        try:
            tick_all()
        except Exception:
            log.exception("tick failed for a family")
        finally:
            db.family.reset(token)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    db.connect()
    stop = asyncio.Event()

    async def loop():
        while not stop.is_set():
            try:
                await asyncio.to_thread(tick_everyone)
            except Exception:
                log.exception("background tick failed")
            await asyncio.sleep(1.0)

    task = asyncio.create_task(loop()) if os.environ.get("FLORENCE_BACKGROUND", "1") == "1" else None
    yield
    stop.set()
    if task:
        task.cancel()


app = FastAPI(title="florence", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

CSP_APP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self'; "
           "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
CSP_PAGE = "default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; img-src data:; base-uri 'none'; frame-ancestors 'none'"


COOKIE = "florence_family"


def _seed_new_family() -> None:
    if not store.list_messages():
        seed()


@app.middleware("http")
async def guard(request: Request, call_next):
    size = request.headers.get("content-length")
    if size and size.isdigit() and int(size) > MAX_BODY_BYTES:
        return JSONResponse({"error": "too large"}, status_code=413)
    path = request.url.path
    # Each browser gets its own copy of the demo family, so testers never see or reset each other's thread.
    # Opening the page makes one; API calls without the cookie (scripts, curl) use the default family.
    new_fid, token = None, None
    if multi():
        fid = request.cookies.get(COOKIE, "")
        opened = db.open_family(fid) if fid else None
        if opened is None and path == "/":
            new_fid = secrets.token_hex(8)
            opened = db.open_family(new_fid)
            fid = new_fid if opened else None
        if opened:
            token = db.family.set(fid)
            if opened[1]:
                await asyncio.to_thread(_seed_new_family)
    try:
        resp: Response = await call_next(request)
    finally:
        if token is not None:
            db.family.reset(token)
    if new_fid and fid == new_fid:
        resp.set_cookie(COOKIE, new_fid, max_age=60 * 60 * 24 * 30, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    resp.headers["Content-Security-Policy"] = CSP_PAGE if path.startswith("/onepager/") else CSP_APP
    if path.startswith(("/api/", "/onepager/")):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/messages")
def post_message(m: MessageIn):
    body = m.body.strip()
    meta = {}
    if m.kind == "photo":
        mt = re.match(r"^data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/]+={0,2})$", m.image_b64 or "")
        if not mt:
            raise HTTPException(400, "photo must be a jpeg/png/webp data url")
        try:
            raw = base64.b64decode(mt.group(2), validate=True)
        except ValueError:
            raise HTTPException(400, "photo is not valid base64") from None
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "photo too large")
        if not raw.startswith(MAGIC[mt.group(1)]) or (mt.group(1) == "webp" and raw[8:12] != b"WEBP"):
            raise HTTPException(400, "that file isn't the image type it says it is")
        meta["image_b64"] = m.image_b64
    elif not body:
        raise HTTPException(400, "empty message")
    if db.conn().execute("SELECT COUNT(*) n FROM messages").fetchone()["n"] >= MAX_MESSAGES:
        raise HTTPException(429, "this demo thread is full; reset it from the demo panel")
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
    if after == 0:  # first load: the latest page, not the whole history
        top = db.conn().execute("SELECT COALESCE(MAX(id), 0) m FROM messages").fetchone()["m"]
        after = max(0, top - THREAD_PAGE)
    msgs = store.list_messages(after, limit=THREAD_PAGE)
    for m in msgs:  # photos are fetched separately so every poll stays small
        if m["meta"].pop("image_b64", None):
            m["meta"]["image_url"] = f"/api/media/{m['id']}"
    return {"messages": msgs, "typing": agent.is_busy()}


@app.get("/api/media/{mid}")
def media(mid: int):
    m = store.get_message(mid)
    data = (m or {}).get("meta", {}).get("image_b64")
    mt = re.match(r"^data:(image/(?:jpeg|png|webp));base64,(.+)$", data or "")
    if not mt:
        raise HTTPException(404, "not found")
    return Response(base64.b64decode(mt.group(2)), media_type=mt.group(1))


@app.get("/api/log")
def get_log():
    rows = db.conn().execute("SELECT DISTINCT entry_id FROM entries").fetchall()
    out = []
    for r in rows:
        h = store.history(r["entry_id"])
        cur = h[0]
        if cur["status"] == "retracted" or cur["type"] == "question":
            continue
        def clean(e):  # her original words as the quote; the correction is its own field
            ev, _, corr = e["evidence"].partition(" | correction: ")
            return {**e, "evidence": ev, "correction": corr.split(" | correction: ")[-1] or None}
        out.append({**clean(cur), "history": [clean(x) for x in h[1:]]})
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


def _admin(request: Request):
    """Demo controls are open on purpose (testers move the clock), but need a custom header,
    which a cross-site form or no-cors fetch can't send. That blocks CSRF from other pages."""
    if not ADMIN_ENABLED:
        raise HTTPException(403, "admin disabled")
    if request.headers.get("x-florence-demo") != "1":
        raise HTTPException(403, "demo header missing")


@app.post("/api/admin/clock")
def set_clock(c: ClockIn, request: Request):
    _admin(request)
    if c.now:
        try:
            t = datetime.fromisoformat(c.now.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(400, "not a date") from None
        if t.tzinfo is None:
            raise HTTPException(400, "include a time zone")
        real = datetime.now(t.tzinfo)
        if abs((t - real).days) > 730:
            raise HTTPException(400, "keep the demo clock within 2 years of today")
        clock.set_now(t)
    else:
        clock.set_now(None)
    return {"now": clock.iso(clock.now())}


@app.post("/api/admin/tick")
def admin_tick(request: Request):
    _admin(request)
    agent.process_due(force=True)
    return {"sent": scheduler.tick(), "checkin": scheduler.checkin()}


@app.post("/api/admin/reset")
def admin_reset(request: Request):
    _admin(request)
    db.reset()
    return {"ok": True}


@app.post("/api/admin/seed")
def admin_seed(request: Request):
    _admin(request)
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
