"""The dashboard page. Written for people who just want to know: is it cheap yet?"""

import html
import os
import time
from string import Template

from . import ai, db
from .slack import channel, money

e = html.escape

EXAMPLES = [
    ("🔊", "Echo Dot under $45", "Watch https://www.amazon.com/dp/B09B8V1LZ3 and tell me if it drops under $45"),
    ("📺", "A 4K TV under $700", "Ping me when a 4K TV drops under $700"),
    ("🎧", "AirPods Pro under $180", "Tell me when AirPods Pro drop under $180"),
    ("💬", "What's my best deal?", "Which of my deals is the best buy right now?"),
]


def ago(ts: float | None) -> str:
    if not ts:
        return "not checked yet"
    s = int(time.time() - ts)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} hr ago"
    return f"{s // 86400} days ago"


def trend(points: list[dict], target: float) -> str:
    """A tiny price chart with the target as a dashed line."""
    if len(points) < 2:
        return ""
    vals = [p["price"] for p in points]
    lo, hi = min(vals + [target]), max(vals + [target])
    span = (hi - lo) or 1
    w, h = 240, 44
    xy = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - (v - lo) / span * h:.1f}" for i, v in enumerate(vals))
    ty = h - (target - lo) / span * h
    return (f'<svg class="trend" viewBox="-3 -3 {w + 6} {h + 6}" preserveAspectRatio="none" aria-label="Price over time">'
            f'<line x1="0" x2="{w}" y1="{ty:.1f}" y2="{ty:.1f}" class="tgt"/>'
            f'<polyline points="{xy}" class="ln"/></svg>')


def status(w: dict) -> tuple[str, str, float]:
    """(css class, plain-English status, progress 0..1 towards the target)."""
    now, target, cur = w["last_price"], w["target_price"], w["currency"]
    if now is None:
        if w["last_error"]:
            return "trouble", "Couldn't read the price this time. I'll keep trying.", 0
        if w["kind"] == "feed" and w["last_checked"]:
            return "waiting", "No matching deals yet. I'm keeping an eye out.", 0
        return "waiting", "Getting the first price…", 0
    if now <= target:
        saved = f" — {money(target - now, cur)} under your price" if target - now >= 0.01 else ""
        return "hit", f"🎯 It hit your price{saved}!", 1
    gap = now - target
    start = db.max_price(w["id"]) or now
    progress = 0 if start <= target else max(0.04, min(0.96, (start - now) / (start - target)))
    return "waiting", f"{money(gap, cur)} to go", progress


def card(w: dict, verdicts: dict[int, str]) -> str:
    cls, text, progress = status(w)
    cur = w["currency"]
    if w["kind"] == "feed":
        where = f'Searching {e(_site(w["url"]).removeprefix("on ") or "deal sites")} for “{e(w["keywords"])}”'
    else:
        where = e(_site(w["url"]))
    verdict = verdicts.get(w["id"])
    tip = f' title="{e(w["last_error"])}"' if w["last_error"] else ""
    now_label = "Best deal found" if w["kind"] == "feed" else "Price now"
    return f"""
<article class="item {cls}">
  <div class="item-top">
    <a class="item-name" href="{e(w['url'])}" target="_blank" rel="noopener">{e(w['name'] or 'Item')}</a>
    <span class="where">{where}</span>
  </div>
  <div class="prices">
    <div><span class="lbl">{now_label}</span><span class="big">{money(w['last_price'], cur) if w['last_price'] is not None else '—'}</span></div>
    <div class="yours"><span class="lbl">Your price</span><span class="big target">{money(w['target_price'], cur)}</span></div>
  </div>
  <div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{round(progress * 100)}">
    <span style="width:{progress * 100:.0f}%"></span></div>
  <p class="state"{tip}>{text}</p>
  {trend(db.history(w['id']), w['target_price']) if w['kind'] == 'page' else ''}
  {_take(verdict)}
  <div class="item-foot">
    <span class="when">Checked {ago(w['last_checked'])}</span>
    <details class="change"><summary>Edit price</summary>
      <form method="post" action="/watches/{w['id']}/target">
        <label>Tell me when it's under <span class="money-in">{e(cur)}
          <input name="target_price" type="number" step="0.01" min="0.01" value="{w['target_price']:.2f}" inputmode="decimal"></span></label>
        <button class="small">Save</button></form></details>
    <form method="post" action="/watches/{w['id']}/check"><button class="link">Check now</button></form>
    <form method="post" action="/watches/{w['id']}/delete" onsubmit="return confirm('Stop watching {e(w['name'] or 'this')}?')">
      <button class="link danger">Remove</button></form>
  </div>
</article>"""


def _vline(a: dict) -> str:
    return f'<span class="verdict-line">{e(a["verdict"])}</span>' if a["verdict"] else ""


def _take(v: str | None) -> str:
    return f'<p class="verdict"><b>My take:</b> {e(v)}</p>' if v else ""


def _site(url: str) -> str:
    from urllib.parse import urlparse
    host = urlparse(url).netloc.removeprefix("www.")
    return f"on {host}" if host else ""


def _msg(m: dict) -> str:
    you = m["role"] == "you"
    return f'<p class="msg {"you" if you else "me"}"><b>{"You" if you else "Deal Hunter"}</b>{e(m["text"])}</p>'


def render() -> str:
    watches = db.list_watches()
    alerts = db.recent_alerts(6)
    verdicts: dict[int, str] = {}
    for a in alerts:
        if a["verdict"] and a["watch_id"] not in verdicts:
            verdicts[a["watch_id"]] = a["verdict"]

    chat = db.recent_chat(12)
    last_reply = next((m for m in reversed(chat) if m["role"] != "you"), None)
    last_ask = next((m for m in reversed(chat) if m["role"] == "you"), None)
    reply = ""
    if last_reply:
        asked = f'<p class="asked">You asked: “{e(last_ask["text"])}”</p>' if last_ask else ""
        reply = (f'<div class="reply" id="agent"><img src="/static/logo.png" alt="" class="avatar">'
                 f'<div>{asked}<p>{e(last_reply["text"])}</p></div></div>')
    history = ""
    if len(chat) > 2:
        history = ('<details class="history"><summary>Earlier conversation</summary>' + "".join(
            _msg(m) for m in chat[:-2]) + "</details>")

    hits = [a for a in alerts]
    hit_html = "".join(f"""
<li><a href="{e(a['url'])}" target="_blank" rel="noopener">{e(a['title'])}</a>
  <span class="deal-price">{money(a['price'], a['currency'])}</span>
  <span class="muted">your price {money(a['target'], a['currency'])} · {ago(a['created_at'])}</span>
  {_vline(a)}</li>""" for a in hits)

    via = channel()
    if via == "log":
        bell = "Deals show up on this page. (Slack isn't connected yet.)"
    else:
        bell = "I'll message you on Slack when a price is right."
    interval = os.environ.get("CHECK_INTERVAL_MINUTES", "30")
    brain = "on" if ai.enabled() else "off"

    cards = "".join(card(w, verdicts) for w in watches)
    if not cards:
        cards = """<div class="empty"><img src="/static/logo.png" alt="">
<h3>Your list is empty</h3><p>Type something you want above, or tap one of the examples.</p></div>"""

    return PAGE.substitute(
        examples="".join(f'<button type="button" class="chip" data-msg="{e(msg)}">{icon} {e(label)}</button>'
                         for icon, label, msg in EXAMPLES),
        reply=reply, history=history,
        hits=(f'<section class="hits"><h2>🎯 Prices that hit your target</h2><ul>{hit_html}</ul></section>'
              if hits else ""),
        cards=cards, count=len(watches), plural="" if len(watches) == 1 else "s",
        bell=e(bell), interval=e(interval), brain_note="" if brain == "on" else
        '<p class="notice">The assistant is switched off, so typing requests won\'t work. Use “Add it myself” below.</p>')


PAGE = Template("""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Deal Hunter</title>
<link rel="icon" type="image/png" href="/static/favicon.png">
<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">
<meta name="theme-color" content="#0f6b3a">
<style>
:root {
  --bg:#f6f1ea; --card:#fffdf9; --ink:#1f2a22; --muted:#6d756e; --line:#e6ddd0;
  --green:#0f6b3a; --green-2:#14864a; --green-soft:#e3f1e8; --gold:#f4b400; --gold-soft:#fff4cf; --gold-ink:#7a5600;
  --red:#b3412e; --shadow:0 1px 2px rgba(31,42,34,.06), 0 6px 20px rgba(31,42,34,.06);
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg:#121814; --card:#1a221d; --ink:#eef2ec; --muted:#9aa59c; --line:#2b362f;
    --green:#3fbf78; --green-2:#55d08b; --green-soft:#1d3426; --gold:#f6c33c; --gold-soft:#3a3016; --gold-ink:#f6d27a;
    --red:#f08a76; --shadow:none;
  }
  :root:not([data-theme="light"]) header img, :root:not([data-theme="light"]) .reply .avatar,
  :root:not([data-theme="light"]) .empty img { background:#f6f1ea; border-radius:50%; padding:3px }
}
:root[data-theme="dark"] header img, :root[data-theme="dark"] .reply .avatar,
:root[data-theme="dark"] .empty img { background:#f6f1ea; border-radius:50%; padding:3px }
:root[data-theme="dark"] {
  --bg:#121814; --card:#1a221d; --ink:#eef2ec; --muted:#9aa59c; --line:#2b362f;
  --green:#3fbf78; --green-2:#55d08b; --green-soft:#1d3426; --gold:#f6c33c; --gold-soft:#3a3016; --gold-ink:#f6d27a;
  --red:#f08a76; --shadow:none;
}
* { box-sizing:border-box }
body { margin:0; background:var(--bg); color:var(--ink); font:17px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif }
main { max-width:1040px; margin:0 auto; padding:20px 16px 64px }
a { color:var(--green) }
button { font:inherit; cursor:pointer }
.muted { color:var(--muted) }

header { display:flex; align-items:center; gap:14px; margin:4px 0 22px }
header img { width:56px; height:56px; border-radius:50% }
header h1 { margin:0; font-size:28px; letter-spacing:-.02em; line-height:1.1 }
header p { margin:2px 0 0; color:var(--muted); font-size:16px }

.ask-card { background:var(--card); border:1px solid var(--line); border-radius:20px; padding:22px; box-shadow:var(--shadow) }
.ask-card h2 { margin:0 0 4px; font-size:22px }
.ask-card .hint { margin:0 0 14px; color:var(--muted) }
.ask { display:flex; gap:10px }
.ask input { flex:1; min-width:0; font:inherit; font-size:18px; padding:14px 16px; border-radius:14px;
  border:2px solid var(--line); background:var(--bg); color:var(--ink) }
.ask input:focus { outline:none; border-color:var(--green) }
.go { background:var(--green); color:#fff; border:0; border-radius:14px; padding:0 22px; font-weight:700; font-size:18px; white-space:nowrap }
.go:hover { background:var(--green-2) }
.go[disabled] { opacity:.7; cursor:wait }
.chips { display:flex; flex-wrap:wrap; gap:8px; margin-top:14px }
.chips span { color:var(--muted); font-size:15px; align-self:center; margin-right:2px }
.chip { border:1px solid var(--line); background:var(--bg); color:var(--ink); border-radius:999px; padding:7px 14px; font-size:15px }
.chip:hover { border-color:var(--green); color:var(--green) }
.reply { display:flex; gap:12px; margin-top:18px; padding:14px 16px; background:var(--green-soft); border-radius:16px }
.reply .avatar { width:36px; height:36px; flex:none }
.reply p { margin:0 }
.reply .asked { color:var(--muted); font-size:15px; margin-bottom:4px }
.history { margin-top:10px; font-size:15px }
.history summary { color:var(--muted); cursor:pointer }
.msg { margin:8px 0 0; padding:8px 12px; border-radius:12px; background:var(--bg) }
.msg.me { background:var(--green-soft) }
.msg b { display:block; font-size:13px; color:var(--muted) }
.notice { margin:12px 0 0; padding:10px 14px; border-radius:12px; background:var(--gold-soft); color:var(--gold-ink) }

.hits { margin-top:22px; background:var(--gold-soft); border:2px solid var(--gold); border-radius:20px; padding:16px 20px }
.hits h2 { margin:0 0 8px; font-size:20px; color:var(--gold-ink) }
.hits ul { list-style:none; margin:0; padding:0 }
.hits li { padding:10px 0; border-top:1px solid color-mix(in srgb, var(--gold) 40%, transparent); display:flex; flex-wrap:wrap; gap:4px 12px; align-items:baseline }
.hits li:first-child { border-top:0 }
.hits a { font-weight:600; color:var(--ink) }
.deal-price { font-weight:800; color:var(--green); font-size:19px }
.hits .muted { font-size:15px }
.verdict-line { flex-basis:100%; font-size:15px }

.list-head { display:flex; align-items:baseline; justify-content:space-between; gap:12px; margin:30px 0 12px; flex-wrap:wrap }
.list-head h2 { margin:0; font-size:22px }
.list-head form button { background:none; border:1px solid var(--line); color:var(--ink); border-radius:999px; padding:6px 14px; font-size:15px }
.list-head form button:hover { border-color:var(--green); color:var(--green) }
.items { display:grid; grid-template-columns:repeat(auto-fill, minmax(300px, 1fr)); gap:16px }
.item { background:var(--card); border:1px solid var(--line); border-radius:18px; padding:18px; box-shadow:var(--shadow);
  display:flex; flex-direction:column; gap:10px }
.item.hit { border:2px solid var(--gold); background:linear-gradient(var(--gold-soft), var(--card) 60%) }
.item-name { font-weight:700; font-size:18px; color:var(--ink); text-decoration:none; line-height:1.3 }
.item-name:hover { text-decoration:underline }
.where { display:block; color:var(--muted); font-size:14px; margin-top:2px }
.prices { display:flex; justify-content:space-between; gap:12px }
.prices .yours { text-align:right }
.lbl { display:block; font-size:13px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em }
.big { font-size:28px; font-weight:800; font-variant-numeric:tabular-nums; letter-spacing:-.01em }
.big.target { color:var(--green) }
.item.hit .prices div:first-child .big { color:var(--green) }
.bar { height:10px; background:var(--line); border-radius:999px; overflow:hidden }
.bar span { display:block; height:100%; background:var(--green); border-radius:999px }
.item.hit .bar span { background:var(--gold) }
.state { margin:0; font-weight:600 }
.item.hit .state { color:var(--gold-ink) }
.item.trouble .state { color:var(--red); font-weight:500 }
.trend { width:100%; height:44px }
.trend .ln { fill:none; stroke:var(--green); stroke-width:2.5; vector-effect:non-scaling-stroke }
.trend .tgt { stroke:var(--gold); stroke-width:2; stroke-dasharray:5 4; vector-effect:non-scaling-stroke }
.verdict { margin:0; font-size:15px; padding:8px 12px; background:var(--bg); border-radius:10px }
.item-foot { display:flex; flex-wrap:wrap; align-items:center; gap:4px 16px; margin-top:auto; padding-top:8px;
  border-top:1px solid var(--line); font-size:14px }
.when { color:var(--muted); flex-basis:100%; font-size:14px }
.item-foot form:last-child { margin-left:auto }
.item-foot form { margin:0 }
.link { background:none; border:0; padding:4px 0; color:var(--green); font-weight:600 }
.link.danger { color:var(--muted) } .link.danger:hover { color:var(--red) }
.change summary { color:var(--green); font-weight:600; cursor:pointer; list-style:none }
.change summary::-webkit-details-marker { display:none }
.change[open] { flex-basis:100%; order:5 }
.change form { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-top:8px }
.money-in { display:inline-flex; align-items:center; gap:4px }
.money-in input { width:110px; font:inherit; padding:6px 10px; border-radius:10px; border:1px solid var(--line); background:var(--bg); color:var(--ink) }
.small { background:var(--green); color:#fff; border:0; border-radius:10px; padding:7px 14px; font-weight:600 }

.empty { grid-column:1/-1; text-align:center; padding:36px 16px; border:2px dashed var(--line); border-radius:20px; color:var(--muted) }
.empty img { width:72px; opacity:.85 }
.empty h3 { margin:8px 0 4px; color:var(--ink) }
.empty p { margin:0 }

.footer { margin-top:30px; display:grid; gap:12px }
.box { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:14px 18px }
.box > summary { cursor:pointer; font-weight:700 }
.box[open] > summary { margin-bottom:12px }
.howto { display:flex; flex-wrap:wrap; gap:8px 22px; color:var(--muted); font-size:15px }
.howto b { color:var(--ink) }
.form-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(220px, 1fr)); gap:12px }
.form-grid label { font-size:15px; font-weight:600; display:block }
.form-grid .help { font-weight:400; color:var(--muted); font-size:13px }
.form-grid input, .form-grid select { width:100%; margin-top:4px; font:inherit; padding:10px 12px; border-radius:10px;
  border:1px solid var(--line); background:var(--bg); color:var(--ink) }
.wide { grid-column:1/-1 }
.feedonly { display:none } form.feed .feedonly { display:block } form.feed .pageonly { display:none }
.box code { font-size:14px }
.box ul { margin:0; padding-left:20px; color:var(--muted); font-size:15px }

@media (max-width:600px) {
  body { font-size:16px }
  .ask { flex-direction:column }
  .go { padding:14px }
  header h1 { font-size:24px }
  .big { font-size:24px }
}
</style></head><body><main>

<header>
  <img src="/static/logo.png" alt="Deal Hunter logo">
  <div><h1>Deal Hunter</h1><p>Tell me what you want. I'll tell you when the price is right.</p></div>
</header>

<section class="ask-card">
  <h2>What do you want to buy?</h2>
  <p class="hint">Paste a link to the product, or just describe it, and say the most you want to pay.</p>
  <form method="post" action="/agent" class="ask" id="askform">
    <input name="message" id="message" required autocomplete="off"
           placeholder="e.g. Tell me when AirPods Pro drop under $$180" aria-label="What do you want to buy?">
    <button class="go" id="go">Start hunting</button>
  </form>
  <div class="chips"><span>Try:</span>$examples</div>
  $brain_note
  $reply
  $history
</section>

$hits

<div class="list-head">
  <h2>Your list <span class="muted">($count item$plural)</span></h2>
  <form method="post" action="/check-all"><button>↻ Check all prices now</button></form>
</div>
<div class="items">$cards</div>

<div class="footer">
  <div class="box howto">
    <span>⏱ I check every <b>$interval minutes</b></span>
    <span>🔔 $bell</span>
    <span>🛑 I only ping you once per price drop</span>
  </div>

  <details class="box"><summary>➕ Add it myself (without typing a sentence)</summary>
  <form method="post" action="/watches" id="add">
    <div class="form-grid">
      <label>What kind?
        <select name="kind" onchange="this.form.className=this.value">
          <option value="page">A product page I have a link for</option>
          <option value="feed">Search deal websites for me</option></select></label>
      <label class="wide pageonly">Product link <span class="help">copy it from your browser's address bar</span>
        <input name="url" type="url" placeholder="https://www.amazon.com/dp/…"></label>
      <label class="wide feedonly">What to look for <span class="help">words that would be in the deal's title</span>
        <input name="keywords" placeholder="4k tv"></label>
      <label>Tell me when it's under
        <input name="target_price" type="number" step="0.01" min="0.01" required placeholder="199.99" inputmode="decimal"></label>
      <label>Nickname <span class="help">optional</span>
        <input name="name" placeholder="New headphones"></label>
    </div>
    <details style="margin-top:12px"><summary class="muted">Advanced</summary>
      <div class="form-grid" style="margin-top:10px">
        <label class="feedonly">Deal feed address <span class="help">leave as is to search Slickdeals</span>
          <input name="feed_url" value="https://slickdeals.net/newsearch.php?mode=frontpage&amp;searcharea=deals&amp;searchin=first&amp;rss=1"></label>
        <label class="pageonly">Price element (CSS selector) <span class="help">only if the price is read wrong</span>
          <input name="selector" placeholder=".price-now"></label>
        <label>Currency symbol <input name="currency" value="$$" maxlength="4"></label>
      </div></details>
    <p style="margin:14px 0 0"><button class="small" style="padding:10px 18px">Start watching</button></p>
  </form></details>

  <details class="box"><summary>💬 Use it from Slack</summary>
    <ul>
      <li><code>/deals ping me when a 4K TV is under $$700</code> — ask anything, like on this page</li>
      <li><code>/deals list</code> — see your list</li>
      <li><code>/deals check</code> — check all prices now</li>
    </ul></details>
</div>
</main>
<script>
(function () {
  var box = document.getElementById('message'), form = document.getElementById('askform'), go = document.getElementById('go');
  document.querySelectorAll('.chip').forEach(function (c) {
    c.addEventListener('click', function () { box.value = c.dataset.msg; box.focus(); });
  });
  form.addEventListener('submit', function () { go.disabled = true; go.textContent = 'Looking…'; });
  var add = document.getElementById('add');
  add.addEventListener('submit', function (e) {
    if (add.kind.value === 'feed') { add.url.value = add.feed_url.value; }
    else if (!add.url.value) { e.preventDefault(); alert('Paste the product link first.'); add.url.focus(); }
  });
})();
</script>
</body></html>""")
