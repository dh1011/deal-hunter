"""Web UI, JSON API and Slack slash command for the deal hunter."""

import asyncio
import base64
import hmac
import logging
import os
import shlex
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import ai, checker, db, ui
from .slack import channel, money, notify, reply, verify_signature

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("deal-hunter")
_tasks: set[asyncio.Task] = set()


def spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


@asynccontextmanager
async def lifespan(app):
    db.init()
    if os.environ.get("DISABLE_SCHEDULER") != "1":
        spawn(checker.run_forever())
    yield


app = FastAPI(title="Deal Hunter", lifespan=lifespan)

OPEN_PATHS = {"/healthz", "/slack/command"}


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    password = os.environ.get("ADMIN_PASSWORD")
    # Personal agent: everything is owner-only except the health check and Slack (signature-checked).
    if password and request.url.path not in OPEN_PATHS:
        auth = request.headers.get("authorization", "")
        ok = False
        if auth.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(auth[6:]).decode().partition(":")
                ok = hmac.compare_digest(given, password)
            except Exception:
                ok = False
        if not ok:
            return HTMLResponse("Login required", 401, {"WWW-Authenticate": 'Basic realm="deal-hunter"'})
    return await call_next(request)


# ---------- JSON API ----------

class WatchIn(BaseModel):
    kind: str = Field("page", pattern="^(page|feed)$")
    url: str
    target_price: float = Field(gt=0)
    name: str = ""
    keywords: str = ""
    selector: str = ""
    currency: str = "$"


def create_watch(w: WatchIn) -> int:
    if not w.url.startswith(("http://", "https://")):
        raise HTTPException(400, "url must start with http:// or https://")
    if w.kind == "feed" and not w.keywords.strip():
        raise HTTPException(400, "feed watches need keywords to match")
    # A page watch without a name gets one from the page title on its first check.
    return db.add_watch(w.kind, w.name.strip() or (w.keywords if w.kind == "feed" else ""),
                        w.url.strip(), w.target_price, w.keywords.strip(), w.selector.strip(), w.currency)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/watches")
def api_list():
    return [{**w, "history": db.history(w["id"])} for w in db.list_watches()]


@app.post("/api/watches", status_code=201)
async def api_add(w: WatchIn):
    wid = create_watch(w)
    result = await checker.check_watch(db.get_watch(wid))
    return {"id": wid, "first_check": result}


@app.delete("/api/watches/{wid}")
def api_delete(wid: int):
    if not db.delete_watch(wid):
        raise HTTPException(404)
    return {"deleted": wid}


@app.post("/api/watches/{wid}/check")
async def api_check(wid: int):
    w = db.get_watch(wid)
    if not w:
        raise HTTPException(404)
    return await checker.check_watch(w)


@app.post("/api/check-all")
async def api_check_all():
    spawn(checker.check_all())
    return {"started": True}


@app.post("/api/test-slack")
async def api_test_slack():
    via = await notify("🦃 Deal Hunter is connected. You'll hear from me when a price hits your target.")
    return {"sent": via}


# ---------- the agent ----------

DEFAULT_FEEDS = [
    ("Slickdeals", "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1"),
    ("DealNews", "https://www.dealnews.com/?rss=1&sort=time"),
]


async def run_agent(message: str) -> str:
    """Owner says something in plain English; the agent picks an action and does it."""
    db.add_chat("you", message)
    reply_text = await _run_agent(message)
    db.add_chat("agent", reply_text)
    return reply_text


async def _run_agent(message: str) -> str:
    if not ai.enabled():
        return "My AI connector isn't set up yet, so I only understand the /deals commands."
    delivery = "Slack" if channel() != "log" else "the owner's dashboard (Slack is not connected yet)"
    plan = await ai.plan(message, db.list_watches(), db.recent_alerts(5), delivery)
    if not plan or "action" not in plan:
        return "Sorry, I couldn't work that out. Try again with a product and a target price."
    act, said = plan["action"], str(plan.get("reply", "")).strip()
    try:
        if act == "watch_page":
            wid = create_watch(WatchIn(kind="page", url=plan["url"], target_price=float(plan["target_price"]),
                                       name=str(plan.get("name", ""))))
            r = await checker.check_watch(db.get_watch(wid))
            w = db.get_watch(wid)
            said = said or f"Watching {w['name']} for you, target {money(w['target_price'], w['currency'])}."
            if r.get("price") is None:
                return f"{said} I couldn't read the price yet ({r.get('error', 'unknown error')})."
            hit = " That's already under your target, so I sent you an alert." if r.get("alerted") else ""
            return f"{said} It's {money(r['price'], w['currency'])} right now.{hit}"
        if act == "watch_feed":
            target, kw = float(plan["target_price"]), str(plan["keywords"]).strip()
            name = str(plan.get("name") or kw)
            found = []
            for src, url in DEFAULT_FEEDS:
                wid = create_watch(WatchIn(kind="feed", url=url, target_price=target, keywords=kw,
                                           name=f"{name} · {src}"))
                r = await checker.check_watch(db.get_watch(wid))
                if r.get("price") is not None:
                    found.append(f"{src} {money(r['price'])}")
            now = ("Cheapest matching posts right now: " + ", ".join(found) + ".") if found else \
                "No matching posts right now; I'll keep looking."
            said = said or f"On it: I'll alert you when a {name} deal is under {money(target)}."
            return f"{said} Watching Slickdeals and DealNews for “{kw}”. {now}"
        if act == "set_target":
            wid = int(plan["id"])
            if not db.get_watch(wid):
                return f"I don't have a watch #{wid}."
            db.update_watch(wid, target_price=float(plan["target_price"]), alerted_price=None)
            return said or f"Target for #{wid} updated."
        if act == "remove":
            return said if db.delete_watch(int(plan["id"])) else "I couldn't find that watch."
        if act == "check":
            await checker.check_all()
            hits = [w for w in db.list_watches() if w["last_price"] is not None and w["last_price"] <= w["target_price"]]
            return f"Checked everything: {len(hits)} of your watches are at or under target."
    except (KeyError, ValueError, HTTPException) as e:
        detail = e.detail if isinstance(e, HTTPException) else str(e)
        return f"I couldn't do that: {detail}"
    return said or "OK."


class AgentIn(BaseModel):
    message: str


@app.post("/api/agent")
async def api_agent(body: AgentIn):
    return {"reply": await run_agent(body.message)}


@app.post("/agent")
async def form_agent(message: str = Form(...)):
    await run_agent(message)
    return RedirectResponse("/#agent", 303)


# ---------- HTML UI ----------

@app.post("/watches")
async def form_add(kind: str = Form("page"), url: str = Form(...), target_price: float = Form(...),
                   name: str = Form(""), keywords: str = Form(""), selector: str = Form(""),
                   currency: str = Form("$")):
    wid = create_watch(WatchIn(kind=kind, url=url, target_price=target_price, name=name,
                               keywords=keywords, selector=selector, currency=currency or "$"))
    await checker.check_watch(db.get_watch(wid))
    return RedirectResponse("/", 303)


@app.post("/watches/{wid}/delete")
def form_delete(wid: int):
    db.delete_watch(wid)
    return RedirectResponse("/", 303)


@app.post("/watches/{wid}/check")
async def form_check(wid: int):
    if w := db.get_watch(wid):
        await checker.check_watch(w)
    return RedirectResponse("/", 303)


@app.post("/watches/{wid}/target")
def form_target(wid: int, target_price: float = Form(...)):
    db.update_watch(wid, target_price=target_price, alerted_price=None)
    return RedirectResponse("/", 303)


@app.post("/check-all")
async def form_check_all():
    await checker.check_all()
    return RedirectResponse("/", 303)


@app.post("/test-slack")
async def form_test_slack():
    await api_test_slack()
    return RedirectResponse("/", 303)


STATIC = os.path.join(os.path.dirname(__file__), "static")
STATIC_FILES = {n: os.path.join(STATIC, n) for n in os.listdir(STATIC)} if os.path.isdir(STATIC) else {}


@app.get("/static/{name}")
def static_file(name: str):
    if name not in STATIC_FILES:
        raise HTTPException(404)
    return FileResponse(STATIC_FILES[name], headers={"Cache-Control": "public, max-age=86400"})


@app.get("/", response_class=HTMLResponse)
def index():
    return ui.render()


# ---------- Slack slash command ----------

HELP = ("*Deal Hunter* commands:\n"
        "• `/deals add <url> <target> [name]` watch a product page\n"
        "• `/deals feed <rss-url> <target> <keywords…>` watch a deal feed for matching posts\n"
        "• `/deals list` show what I'm watching\n"
        "• `/deals target <id> <price>` change a target\n"
        "• `/deals remove <id>` stop watching\n"
        "• `/deals check` check everything now\n"
        "• or just say it: `/deals ping me when a 4K TV is under $400`")


def ephemeral(text: str) -> JSONResponse:
    return JSONResponse({"response_type": "ephemeral", "text": text})


async def add_and_report(wid: int, response_url: str | None):
    w = db.get_watch(wid)
    result = await checker.check_watch(w)
    if not response_url:
        return
    if "error" in result:
        msg = f"Watching #{wid} *{w['name']}*, but the first check failed: {result['error']}"
    elif w["kind"] == "feed":
        msg = (f"Watching feed #{wid} for *{w['keywords']}* under {money(w['target_price'], w['currency'])}. "
               f"{result['matches']} matching posts right now.")
    else:
        msg = (f"Watching #{wid} *{w['name']}*: now {money(result['price'], w['currency'])}, "
               f"target {money(w['target_price'], w['currency'])}.")
    await reply(response_url, msg)


@app.post("/slack/command")
async def slack_command(request: Request):
    body = await request.body()
    if not verify_signature(body, request.headers.get("x-slack-request-timestamp"),
                            request.headers.get("x-slack-signature")):
        raise HTTPException(401, "bad Slack signature")
    form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
    response_url = form.get("response_url")
    try:
        args = shlex.split(form.get("text", ""))
    except ValueError:
        args = form.get("text", "").split()
    args = [a.strip("<>") for a in args]  # Slack wraps links as <https://…>
    cmd = args[0].lower() if args else "help"
    try:
        if cmd == "add" and len(args) >= 3:
            wid = create_watch(WatchIn(kind="page", url=args[1], target_price=float(args[2].lstrip("$")),
                                       name=" ".join(args[3:])))
            spawn(add_and_report(wid, response_url))
            return ephemeral(f"On it. Checking the price for #{wid}…")
        if cmd == "feed" and len(args) >= 4:
            wid = create_watch(WatchIn(kind="feed", url=args[1], target_price=float(args[2].lstrip("$")),
                                       keywords=" ".join(args[3:])))
            spawn(add_and_report(wid, response_url))
            return ephemeral(f"On it. Scanning the feed for #{wid}…")
        if cmd == "list":
            ws = db.list_watches()
            return ephemeral("\n".join(checker.summary_line(w) for w in ws) or "Not watching anything yet.")
        if cmd == "remove" and len(args) == 2:
            return ephemeral("Removed." if db.delete_watch(int(args[1].lstrip("#"))) else "No such watch.")
        if cmd == "target" and len(args) == 3:
            wid = int(args[1].lstrip("#"))
            if not db.get_watch(wid):
                return ephemeral("No such watch.")
            db.update_watch(wid, target_price=float(args[2].lstrip("$")), alerted_price=None)
            return ephemeral(f"Target for #{wid} set to {args[2]}.")
        if cmd == "check":
            spawn(checker.check_all())
            return ephemeral("Checking everything now. You'll get a ping if anything hits its target.")
    except (ValueError, HTTPException) as e:
        detail = e.detail if isinstance(e, HTTPException) else str(e)
        return ephemeral(f"Couldn't do that: {detail}\n\n{HELP}")
    if cmd != "help" and ai.enabled() and response_url:
        async def answer():
            await reply(response_url, await run_agent(form.get("text", "")))
        spawn(answer())
        return ephemeral("🤖 Thinking…")
    return ephemeral(HELP)
