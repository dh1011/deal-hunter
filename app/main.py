"""Web UI, JSON API and Slack slash command for the deal hunter."""

import asyncio
import base64
import hmac
import html
import logging
import os
import shlex
import time
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import ai, checker, db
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


def sparkline(points: list[dict], target: float) -> str:
    if len(points) < 2:
        return ""
    vals = [p["price"] for p in points]
    lo, hi = min(vals + [target]), max(vals + [target])
    span = (hi - lo) or 1
    w, h = 120, 30
    xy = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - (v - lo) / span * h:.1f}" for i, v in enumerate(vals))
    ty = h - (target - lo) / span * h
    return (f'<svg width="{w}" height="{h}" viewBox="-2 -2 {w + 4} {h + 4}" class="spark">'
            f'<line x1="0" x2="{w}" y1="{ty:.1f}" y2="{ty:.1f}" class="tgt"/>'
            f'<polyline points="{xy}" class="ln"/></svg>')


def ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    return f"{s}s ago" if s < 60 else f"{s // 60}m ago" if s < 3600 else f"{s // 3600}h ago"


@app.get("/", response_class=HTMLResponse)
def index():
    e = html.escape
    rows = []
    for w in db.list_watches():
        hit = w["last_price"] is not None and w["last_price"] <= w["target_price"]
        detail = f'keywords: <code>{e(w["keywords"])}</code>' if w["kind"] == "feed" else (
            f'via {e(w["last_method"] or "-")}' + (f' · <code>{e(w["selector"])}</code>' if w["selector"] else ""))
        err = f'<div class="err">{e(w["last_error"])}</div>' if w["last_error"] else ""
        rows.append(f"""
<tr class="{'hit' if hit else ''}">
  <td><span class="kind">{w['kind']}</span> <a href="{e(w['url'])}" target="_blank" rel="noopener">{e(w['name'])}</a>
      <div class="muted">{detail} · checked {ago(w['last_checked'])}</div>{err}</td>
  <td class="num">{money(w['last_price'], w['currency'])}</td>
  <td class="num"><form method="post" action="/watches/{w['id']}/target" class="inline">
      <input name="target_price" type="number" step="0.01" min="0.01" value="{w['target_price']:.2f}">
      </form></td>
  <td>{sparkline(db.history(w['id']), w['target_price'])}</td>
  <td class="acts">
    <form method="post" action="/watches/{w['id']}/check" class="inline"><button>Check</button></form>
    <form method="post" action="/watches/{w['id']}/delete" class="inline"
          onsubmit="return confirm('Stop watching this?')"><button class="ghost">✕</button></form>
  </td>
</tr>""")
    via = channel()
    slack = {"slack-connector": "Sprites connector", "slack-webhook": "webhook"}.get(via, "not connected (alerts kept here)")
    if ai.enabled():
        llm = e(os.environ["LLM_MODEL"]) + (" via Sprites connector" if "/gateway/" in os.environ.get("LLM_BASE_URL", "") else "")
    else:
        llm = "off"
    interval = os.environ.get("CHECK_INTERVAL_MINUTES", "30")
    empty = '<tr><td colspan="5" class="muted center">Nothing on the list yet. Add something you actually want.</td></tr>'
    chat = "".join(f'<div class="msg {m["role"]}"><b>{"You" if m["role"] == "you" else "🤖 Agent"}</b> {e(m["text"])}</div>'
                   for m in db.recent_chat()) or '<div class="muted">Try: “Ping me when a 4K TV drops under $400”</div>'
    alerts = "".join(f"""<div class="alert"><div><a href="{e(a['url'])}" target="_blank" rel="noopener">{e(a['title'])}</a></div>
      <div><b class="good">{money(a['price'], a['currency'])}</b> <span class="muted">target {money(a['target'], a['currency'])}
      · {ago(a['created_at'])} · sent to {e(a['delivered'])}</span></div>
      {f'<div class="verdict">🤖 {e(a["verdict"])}</div>' if a['verdict'] else ''}</div>"""
                     for a in db.recent_alerts(6)) or '<div class="muted">No deals have hit a target yet.</div>'
    return PAGE.format(rows="".join(rows) or empty, interval=e(interval), slack=slack,
                       slack_cls="ok" if via != "log" else "warn", llm=llm,
                       llm_cls="ok" if ai.enabled() else "warn", count=len(rows), chat=chat, alerts=alerts)


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Deal Hunter</title>
<style>
:root {{ --bg:#fbf6ef; --card:#fff; --ink:#2b2118; --muted:#8a7a6a; --line:#eadfd2; --accent:#c4541c;
        --accent2:#8a3b12; --ok:#2f7d4f; --hit:#fff1e4; --warn:#b7791f; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#1b1510; --card:#241c15; --ink:#f3e9dd; --muted:#a8957f;
        --line:#3a2e23; --accent:#e9773d; --accent2:#f0a070; --hit:#33231a; }} }}
* {{ box-sizing:border-box }}
body {{ margin:0; font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif; background:var(--bg); color:var(--ink) }}
main {{ max-width:1000px; margin:0 auto; padding:24px 16px 60px }}
h1 {{ margin:0; font-size:28px; letter-spacing:-.02em }}
h1 span {{ color:var(--accent) }}
.sub {{ color:var(--muted); margin:4px 0 20px }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin-bottom:16px; overflow-x:auto }}
.status {{ display:flex; gap:16px; flex-wrap:wrap; font-size:13px; color:var(--muted); align-items:center }}
.status b.ok {{ color:var(--ok) }} .status b.warn {{ color:var(--warn) }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:10px }}
label {{ font-size:12px; color:var(--muted); display:block }}
input, select {{ width:100%; padding:8px 10px; border:1px solid var(--line); border-radius:8px; background:var(--bg); color:var(--ink); font:inherit }}
button {{ padding:8px 14px; border:0; border-radius:8px; background:var(--accent); color:#fff; font:inherit; cursor:pointer }}
button.ghost {{ background:transparent; color:var(--muted); border:1px solid var(--line) }}
button:hover {{ filter:brightness(1.08) }}
table {{ width:100%; border-collapse:collapse; min-width:640px }}
th {{ text-align:left; font-size:12px; color:var(--muted); font-weight:600; padding:6px 8px; border-bottom:1px solid var(--line) }}
td {{ padding:10px 8px; border-bottom:1px solid var(--line); vertical-align:top }}
tr.hit td {{ background:var(--hit) }}
tr.hit td.num:nth-child(2) {{ color:var(--ok); font-weight:700 }}
.num {{ white-space:nowrap; font-variant-numeric:tabular-nums }}
.num input {{ width:100px }}
.muted {{ color:var(--muted); font-size:12px }} .center {{ text-align:center; padding:24px }}
.err {{ color:#c0392b; font-size:12px }}
.kind {{ font-size:10px; text-transform:uppercase; letter-spacing:.05em; background:var(--line); padding:2px 6px; border-radius:4px; color:var(--muted) }}
a {{ color:var(--accent2) }}
.inline {{ display:inline }} .acts {{ white-space:nowrap }}
.spark .ln {{ fill:none; stroke:var(--accent); stroke-width:2 }} .spark .tgt {{ stroke:var(--ok); stroke-dasharray:3 3 }}
.feedonly {{ display:none }} form.feed .feedonly {{ display:block }} form.feed .pageonly {{ display:none }}
code {{ font-size:12px }}
h2 {{ font-size:15px; margin:0 0 10px }}
.two {{ display:grid; grid-template-columns:1.2fr 1fr; gap:16px }} .two .card {{ margin-bottom:16px }}
@media (max-width:760px) {{ .two {{ grid-template-columns:1fr }} }}
.chat {{ display:flex; flex-direction:column; gap:8px; max-height:300px; overflow-y:auto; margin-bottom:10px }}
.msg {{ padding:8px 10px; border-radius:10px; background:var(--bg); font-size:14px }}
.msg.agent {{ background:var(--hit) }} .msg b {{ display:block; font-size:11px; color:var(--muted) }}
.ask {{ display:flex; gap:8px }}
.alert {{ padding:8px 0; border-bottom:1px solid var(--line); font-size:14px }} .alert:last-child {{ border:0 }}
.good {{ color:var(--ok) }} .verdict {{ font-size:13px; margin-top:2px }}
summary {{ cursor:pointer; font-weight:600 }} details[open] summary {{ margin-bottom:12px }}
.status b.ok {{ color:var(--ok) }}
</style></head><body><main>
<h1>🦃 Deal <span>Hunter</span></h1>
<p class="sub">Your personal shopping agent on a Fly.io Sprite. Tell it what you want; it watches prices and pings you only when one hits your target.</p>

<div class="card status">
  <span>Slack: <b class="{slack_cls}">{slack}</b></span>
  <span>AI: <b class="{llm_cls}">{llm}</b></span>
  <span>Checks every <b>{interval} min</b></span>
  <span>Watching <b>{count}</b></span>
  <form method="post" action="/check-all" class="inline"><button class="ghost">Check all now</button></form>
  <form method="post" action="/test-slack" class="inline"><button class="ghost">Send test ping</button></form>
</div>

<div class="two">
<div class="card" id="agent"><h2>Ask your agent</h2>
  <div class="chat">{chat}</div>
  <form method="post" action="/agent" class="ask" onsubmit="this.querySelector('button').textContent='Thinking…'">
    <input name="message" required autocomplete="off" placeholder="e.g. Watch the Echo Dot and tell me if it drops under $25">
    <button>Send</button></form>
</div>
<div class="card"><h2>Recent alerts</h2>{alerts}</div>
</div>

<details class="card"><summary>Add a watch manually</summary>
<form id="add" method="post" action="/watches">
  <div class="grid">
    <div><label>Type</label>
      <select name="kind" onchange="this.form.className=this.value">
        <option value="page">Product page</option><option value="feed">RSS / deal feed</option></select></div>
    <div style="grid-column:span 2"><label>URL</label><input name="url" type="url" required placeholder="https://…"></div>
    <div><label>Target price</label><input name="target_price" type="number" step="0.01" min="0.01" required placeholder="199.99"></div>
    <div><label>Name (optional)</label><input name="name" placeholder="Noise-cancelling headphones"></div>
    <div class="feedonly" style="grid-column:span 2"><label>Keywords (all must match, -word excludes)</label>
      <input name="keywords" placeholder='"wh-1000xm5" -refurbished'></div>
    <div class="pageonly"><label>CSS selector (optional)</label><input name="selector" placeholder=".price-now"></div>
    <div><label>Currency</label><input name="currency" value="$" maxlength="4"></div>
  </div>
  <p style="margin:12px 0 0"><button>Start watching</button></p>
</form></details>

<div class="card"><table>
  <thead><tr><th>Item</th><th>Now</th><th>Target</th><th>Trend</th><th></th></tr></thead>
  <tbody>{rows}</tbody>
</table></div>
<p class="muted">Slack slash command: <code>/deals add &lt;url&gt; &lt;target&gt; [name]</code>,
<code>/deals feed &lt;feed-url&gt; &lt;target&gt; &lt;keywords…&gt;</code>, <code>/deals list</code>,
<code>/deals remove &lt;id&gt;</code>, <code>/deals check</code>. Enter a new target and press Enter to change it.</p>
</main></body></html>"""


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
