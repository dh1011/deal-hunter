"""The dashboard page: big numbers, gauges and icons, very few words."""

import html
import os
import time
from string import Template
from urllib.parse import urlparse

from . import ai, db
from .slack import channel, money

e = html.escape

EXAMPLES = [
    ("🔊", "Echo Dot < $45", "Watch https://www.amazon.com/dp/B09B8V1LZ3 and tell me if it drops under $45"),
    ("📺", "4K TV < $700", "Ping me when a 4K TV drops under $700"),
    ("🎧", "AirPods < $180", "Tell me when AirPods Pro drop under $180"),
    ("💬", "Best deal?", "Which of my deals is the best buy right now?"),
]

R = 26                       # gauge radius
CIRC = 2 * 3.14159265 * R


def ago(ts: float | None) -> str:
    if not ts:
        return "—"
    s = int(time.time() - ts)
    return "now" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h" if s < 86400 else f"{s // 86400}d"


def short(v: float, cur: str) -> str:
    """$78 rather than $78.00 when it's a whole number; used where space is tight."""
    return f"{cur}{v:,.0f}" if abs(v - round(v)) < 0.005 or v >= 100 else f"{cur}{v:,.2f}"


def trend(points: list[dict], target: float) -> str:
    if len(points) < 2:
        return ""
    vals = [p["price"] for p in points]
    lo, hi = min(vals + [target]), max(vals + [target])
    span = (hi - lo) or 1
    w, h = 240, 36
    xy = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - (v - lo) / span * h:.1f}" for i, v in enumerate(vals))
    ty = h - (target - lo) / span * h
    return (f'<svg class="trend" viewBox="-3 -3 {w + 6} {h + 6}" preserveAspectRatio="none" aria-label="Price over time">'
            f'<line x1="0" x2="{w}" y1="{ty:.1f}" y2="{ty:.1f}" class="tgt"/>'
            f'<polyline points="{xy}" class="ln"/></svg>')


def status(w: dict) -> tuple[str, str, str, float]:
    """(css class, gauge centre, badge, progress 0..1 towards the target)."""
    now, target, cur = w["last_price"], w["target_price"], w["currency"]
    if now is None:
        if w["last_error"]:
            return "trouble", "⚠️", "Retrying", 0
        if w["kind"] == "feed" and w["last_checked"]:
            return "waiting", "🔎", "Searching", 0
        return "waiting", "⏳", "Starting", 0
    if now <= target:
        under = target - now
        return "hit", "🎯", (f"🎉 {short(under, cur)} under" if under >= 0.5 else "🎉 Hit!"), 1
    start = db.max_price(w["id"]) or now
    progress = 0 if start <= target else max(0.04, min(0.96, (start - now) / (start - target)))
    gap = short(now - target, cur)
    return "waiting", f"-{gap}", f"{gap} to go", progress


def gauge(center: str, progress: float) -> str:
    dash = CIRC * progress
    return (f'<svg class="gauge" viewBox="0 0 64 64" aria-hidden="true">'
            f'<circle cx="32" cy="32" r="{R}" class="g-bg"/>'
            + (f'<circle cx="32" cy="32" r="{R}" class="g-fg" stroke-dasharray="{dash:.1f} {CIRC:.1f}"/>' if progress else '')
            + f'<text x="32" y="33" class="g-tx{" emo" if not center.startswith("-") else ""}">{e(center)}</text></svg>')


def site(url: str) -> str:
    return urlparse(url).netloc.removeprefix("www.")


def card(w: dict, verdicts: dict[int, str]) -> str:
    cls, center, badge, progress = status(w)
    cur = w["currency"]
    sub = (f'🔎 {e(site(w["url"]))} · “{e(w["keywords"])}”' if w["kind"] == "feed" else f'🛒 {e(site(w["url"]))}')
    v = verdicts.get(w["id"])
    tip = e(w["last_error"] or "")
    now = money(w["last_price"], cur) if w["last_price"] is not None else "—"
    name = e(w["name"] or "Item")
    return f"""
<article class="item {cls}">
  <div class="item-top">
    {gauge(center, progress)}
    <div class="item-id">
      <a class="item-name" href="{e(w['url'])}" target="_blank" rel="noopener">{name}</a>
      <span class="sub">{sub}</span>
      <span class="badge" title="{tip}">{badge}</span>
    </div>
  </div>
  <div class="prices">
    <div title="{'Best deal found' if w['kind'] == 'feed' else 'Price now'}"><span class="lbl">Now</span><span class="big">{now}</span></div>
    <div class="goal" title="Your target price"><span class="lbl">🎯 Goal</span><span class="big target">{money(w['target_price'], cur)}</span></div>
  </div>
  {trend(db.history(w['id']), w['target_price']) if w['kind'] == 'page' else ''}
  {f'<p class="verdict" title="{e(v)}">🤖 {e(v)}</p>' if v else ''}
  <div class="item-foot">
    <span class="when" title="Last checked">🕒 {ago(w['last_checked'])}</span>
    <details class="change"><summary class="icon" title="Change goal" aria-label="Change goal">✏️</summary>
      <form method="post" action="/watches/{w['id']}/target">
        <span class="money-in">🎯 {e(cur)}<input name="target_price" type="number" step="0.01" min="0.01"
          value="{w['target_price']:.2f}" inputmode="decimal" aria-label="New goal price"></span>
        <button class="small">Save</button></form></details>
    <form method="post" action="/watches/{w['id']}/check"><button class="icon" title="Check now" aria-label="Check now">↻</button></form>
    <form method="post" action="/watches/{w['id']}/delete" onsubmit="return confirm('Remove {name}?')">
      <button class="icon danger" title="Remove" aria-label="Remove">🗑</button></form>
  </div>
</article>"""


def hit_tile(a: dict) -> str:
    cur = a["currency"]
    under = a["target"] - a["price"]
    return f"""
<a class="tile" href="{e(a['url'])}" target="_blank" rel="noopener" title="{e(a['verdict'])}">
  <span class="t-price">{money(a['price'], cur)}</span>
  <span class="t-name">{e(a['title'])}</span>
  <span class="t-meta"><span class="pill">{'🎉 ' + short(under, cur) + ' under' if under >= 0.5 else '🎉 Hit'}</span> 🎯 {short(a['target'], cur)} · {ago(a['created_at'])}</span>
</a>"""


def render() -> str:
    watches = db.list_watches()
    alerts = db.recent_alerts(6)
    verdicts: dict[int, str] = {}
    for a in alerts:
        if a["verdict"] and a["watch_id"] not in verdicts:
            verdicts[a["watch_id"]] = a["verdict"]

    chat = db.recent_chat(12)
    last = next((m for m in reversed(chat) if m["role"] != "you"), None)
    reply = (f'<div class="reply" id="agent"><img src="/static/logo.png" alt="" class="avatar"><p>{e(last["text"])}</p></div>'
             if last else "")
    history = ""
    if len(chat) > 2:
        history = ('<details class="history"><summary>💬 History</summary>' + "".join(
            f'<p class="msg {"you" if m["role"] == "you" else "me"}">{"🙂" if m["role"] == "you" else "🎯"} {e(m["text"])}</p>'
            for m in chat[:-1]) + "</details>")

    hit_count = sum(1 for w in watches if w["last_price"] is not None and w["last_price"] <= w["target_price"])
    slack_on = channel() != "log"
    interval = os.environ.get("CHECK_INTERVAL_MINUTES", "30")
    stats = "".join(f'<div class="stat" title="{t}"><span class="s-ic">{i}</span><span class="s-v">{v}</span><span class="s-l">{l}</span></div>'
                    for i, v, l, t in (
                        ("👀", len(watches), "watching", "Items on your list"),
                        ("🎯", hit_count, "at goal", "Items at or under your goal price"),
                        ("⏱", f"{interval}m", "checks", f"Prices are checked every {interval} minutes"),
                        ("🔔", "Slack" if slack_on else "Here", "alerts",
                         "Alerts go to Slack" if slack_on else "Alerts show on this page (Slack not connected)")))

    cards = "".join(card(w, verdicts) for w in watches) or """<div class="empty"><img src="/static/logo.png" alt="">
<p>Nothing yet. Tap an example ↑</p></div>"""

    return PAGE.substitute(
        examples="".join(f'<button type="button" class="chip" data-msg="{e(msg)}">{icon} {e(label)}</button>'
                         for icon, label, msg in EXAMPLES),
        reply=reply, history=history, stats=stats,
        hits=(f'<section class="hits"><h2>🎉 Deals</h2><div class="tiles">{"".join(hit_tile(a) for a in alerts)}</div></section>'
              if alerts else ""),
        cards=cards,
        brain_note="" if ai.enabled() else '<p class="notice">⚠️ Assistant off. Use ➕ below.</p>')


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
  :root:not([data-theme="light"]) .logo-bg { background:#f6f1ea; border-radius:50%; padding:3px }
}
:root[data-theme="dark"] {
  --bg:#121814; --card:#1a221d; --ink:#eef2ec; --muted:#9aa59c; --line:#2b362f;
  --green:#3fbf78; --green-2:#55d08b; --green-soft:#1d3426; --gold:#f6c33c; --gold-soft:#3a3016; --gold-ink:#f6d27a;
  --red:#f08a76; --shadow:none;
}
:root[data-theme="dark"] .logo-bg { background:#f6f1ea; border-radius:50%; padding:3px }
* { box-sizing:border-box }
body { margin:0; background:var(--bg); color:var(--ink); font:17px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif }
main { max-width:1040px; margin:0 auto; padding:18px 16px 56px }
a { color:var(--green) }
button { font:inherit; cursor:pointer }

header { display:flex; align-items:center; gap:12px; margin:2px 0 16px }
header img { width:48px; height:48px }
header h1 { margin:0; font-size:26px; letter-spacing:-.02em }

.ask-card { background:var(--card); border:1px solid var(--line); border-radius:20px; padding:18px; box-shadow:var(--shadow) }
.ask { display:flex; gap:10px }
.ask input { flex:1; min-width:0; font:inherit; font-size:19px; padding:15px 16px; border-radius:14px;
  border:2px solid var(--line); background:var(--bg); color:var(--ink) }
.ask input:focus { outline:none; border-color:var(--green) }
.go { background:var(--green); color:#fff; border:0; border-radius:14px; padding:0 24px; font-weight:800; font-size:19px; white-space:nowrap }
.go:hover { background:var(--green-2) }
.go[disabled] { opacity:.7; cursor:wait }
.chips { display:flex; flex-wrap:wrap; gap:8px; margin-top:12px }
.chip { border:1px solid var(--line); background:var(--bg); color:var(--ink); border-radius:999px; padding:7px 14px; font-size:15px }
.chip:hover { border-color:var(--green); color:var(--green) }
.reply { display:flex; gap:10px; align-items:flex-start; margin-top:14px; padding:12px 14px; background:var(--green-soft); border-radius:16px }
.reply .avatar { width:30px; height:30px; flex:none }
.reply p { margin:2px 0 0 }
.history { margin-top:8px; font-size:15px }
.history summary { color:var(--muted); cursor:pointer; width:max-content }
.msg { margin:6px 0 0; padding:7px 12px; border-radius:12px; background:var(--bg) }
.msg.me { background:var(--green-soft) }
.notice { margin:12px 0 0; padding:10px 14px; border-radius:12px; background:var(--gold-soft); color:var(--gold-ink) }

.stats { display:grid; grid-template-columns:repeat(4, 1fr); gap:10px; margin-top:14px }
.stat { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:10px 12px; display:grid;
  grid-template-columns:auto 1fr; column-gap:10px; align-items:center }
.s-ic { grid-row:span 2; font-size:24px }
.s-v { font-size:22px; font-weight:800; line-height:1.1 }
.s-l { font-size:13px; color:var(--muted) }

.hits { margin-top:18px }
h2 { font-size:20px; margin:0 0 10px }
.tiles { display:grid; grid-template-columns:repeat(auto-fill, minmax(220px, 1fr)); gap:12px }
.tile { display:flex; flex-direction:column; gap:4px; text-decoration:none; color:var(--ink); background:var(--gold-soft);
  border:2px solid var(--gold); border-radius:16px; padding:12px 14px }
.tile:hover { filter:brightness(1.03) }
.t-price { font-size:26px; font-weight:800; color:var(--green); letter-spacing:-.01em }
.t-name { font-weight:600; font-size:15px; line-height:1.3; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden }
.t-meta { font-size:13px; color:var(--muted); margin-top:auto }
.pill { display:inline-block; background:var(--gold); color:#3d2b00; font-weight:700; border-radius:999px; padding:1px 8px; margin-right:4px }

.list-head { display:flex; align-items:center; justify-content:space-between; margin:24px 0 10px }
.list-head h2 { margin:0 }
.icon-btn { background:var(--card); border:1px solid var(--line); color:var(--ink); border-radius:999px; padding:6px 14px; font-size:15px }
.icon-btn:hover { border-color:var(--green); color:var(--green) }
.items { display:grid; grid-template-columns:repeat(auto-fill, minmax(290px, 1fr)); gap:14px }
.item { background:var(--card); border:1px solid var(--line); border-radius:18px; padding:16px; box-shadow:var(--shadow);
  display:flex; flex-direction:column; gap:10px }
.item.hit { border:2px solid var(--gold); background:linear-gradient(var(--gold-soft), var(--card) 55%) }
.item-top { display:flex; gap:12px; align-items:center }
.gauge { width:64px; height:64px; flex:none }
.g-bg { fill:none; stroke:var(--line); stroke-width:7 }
.g-fg { fill:none; stroke:var(--green); stroke-width:7; stroke-linecap:round; transform:rotate(-90deg); transform-origin:32px 32px }
.item.hit .g-fg { stroke:var(--gold) }
.g-tx { font:800 13px system-ui,sans-serif; fill:var(--ink); text-anchor:middle; dominant-baseline:middle }
.g-tx.emo { font-size:22px }
.item-id { min-width:0; display:flex; flex-direction:column; gap:2px; align-items:flex-start }
.item-name { font-weight:700; font-size:17px; color:var(--ink); text-decoration:none; line-height:1.25;
  display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden }
.item-name:hover { text-decoration:underline }
.sub { color:var(--muted); font-size:13px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; max-width:100% }
.badge { font-size:13px; font-weight:700; border-radius:999px; padding:1px 9px; background:var(--line); color:var(--ink); margin-top:2px }
.item.hit .badge { background:var(--gold); color:#3d2b00 }
.item.trouble .badge { background:color-mix(in srgb, var(--red) 18%, transparent); color:var(--red) }
.prices { display:flex; justify-content:space-between; gap:12px }
.prices .goal { text-align:right }
.lbl { display:block; font-size:13px; color:var(--muted) }
.big { font-size:27px; font-weight:800; font-variant-numeric:tabular-nums; letter-spacing:-.01em }
.big.target { color:var(--green) }
.item.hit .prices div:first-child .big { color:var(--green) }
.trend { width:100%; height:36px }
.trend .ln { fill:none; stroke:var(--green); stroke-width:2.5; vector-effect:non-scaling-stroke }
.trend .tgt { stroke:var(--gold); stroke-width:2; stroke-dasharray:5 4; vector-effect:non-scaling-stroke }
.verdict { margin:0; font-size:14px; color:var(--muted); display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden }
.item-foot { display:flex; flex-wrap:wrap; align-items:center; gap:6px; margin-top:auto; padding-top:8px; border-top:1px solid var(--line) }
.when { color:var(--muted); font-size:14px; margin-right:auto }
.item-foot form { margin:0 }
.icon { width:38px; height:38px; display:inline-grid; place-items:center; border-radius:12px; border:1px solid var(--line);
  background:var(--bg); color:var(--ink); font-size:17px; padding:0; cursor:pointer; list-style:none }
.icon:hover { border-color:var(--green); color:var(--green) }
.icon.danger:hover { border-color:var(--red) }
.change summary::-webkit-details-marker { display:none }
.change[open] { order:5; flex-basis:100% }
.change[open] summary { display:none }
.change form { display:flex; gap:8px; align-items:center }
.money-in { display:inline-flex; align-items:center; gap:6px; font-weight:700 }
.money-in input { width:120px; font:inherit; padding:7px 10px; border-radius:10px; border:1px solid var(--line); background:var(--bg); color:var(--ink) }
.small { background:var(--green); color:#fff; border:0; border-radius:10px; padding:8px 16px; font-weight:700 }

.empty { grid-column:1/-1; text-align:center; padding:32px 16px; border:2px dashed var(--line); border-radius:20px; color:var(--muted) }
.empty img { width:64px; opacity:.85 }
.empty p { margin:6px 0 0; font-size:18px }

.footer { margin-top:24px; display:grid; gap:10px }
.box { background:var(--card); border:1px solid var(--line); border-radius:16px; padding:12px 16px }
.box > summary { cursor:pointer; font-weight:700 }
.box[open] > summary { margin-bottom:12px }
.seg { display:inline-flex; border:1px solid var(--line); border-radius:12px; overflow:hidden; margin-bottom:12px }
.seg label { padding:8px 14px; cursor:pointer; font-size:15px }
.seg input { display:none }
.seg label:has(input:checked) { background:var(--green); color:#fff }
.form-grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(200px, 1fr)); gap:10px }
.form-grid input { width:100%; font:inherit; padding:11px 12px; border-radius:10px; border:1px solid var(--line); background:var(--bg); color:var(--ink) }
.wide { grid-column:1/-1 }
.feedonly { display:none } form.feed .feedonly { display:block } form.feed .pageonly { display:none }
.adv { margin-top:10px; font-size:14px; color:var(--muted) }
.box code { font-size:14px }
.box ul { margin:0; padding-left:20px; font-size:15px; color:var(--muted) }

@media (max-width:640px) {
  body { font-size:16px }
  .ask { flex-direction:column }
  .go { padding:14px }
  .stats { grid-template-columns:repeat(2, 1fr) }
  .big { font-size:24px }
}
</style></head><body><main>

<header><img src="/static/logo.png" alt="" class="logo-bg"><h1>Deal Hunter</h1></header>

<section class="ask-card">
  <form method="post" action="/agent" class="ask" id="askform">
    <input name="message" id="message" required autocomplete="off"
           placeholder="🔎 Paste a link or type: AirPods under $$180" aria-label="What do you want to buy, and for how much?">
    <button class="go" id="go">🎯 Hunt</button>
  </form>
  <div class="chips">$examples</div>
  $brain_note
  $reply
  $history
</section>

<div class="stats">$stats</div>

$hits

<div class="list-head">
  <h2>👀 Watching</h2>
  <form method="post" action="/check-all"><button class="icon-btn" title="Check every price now">↻ Check all</button></form>
</div>
<div class="items">$cards</div>

<div class="footer">
  <details class="box"><summary>➕ Add manually</summary>
  <form method="post" action="/watches" id="add">
    <div class="seg">
      <label><input type="radio" name="kind" value="page" checked>🛒 Link</label>
      <label><input type="radio" name="kind" value="feed">🔎 Search deals</label>
    </div>
    <div class="form-grid">
      <input class="wide pageonly" name="url" type="url" placeholder="🔗 https://www.amazon.com/dp/…" aria-label="Product link">
      <input class="wide feedonly" name="keywords" placeholder="🔎 4k tv" aria-label="Words in the deal title">
      <input name="target_price" type="number" step="0.01" min="0.01" required placeholder="🎯 Goal price" inputmode="decimal" aria-label="Goal price">
      <input name="name" placeholder="🏷 Name (optional)" aria-label="Name">
    </div>
    <details class="adv"><summary>⚙️ Advanced</summary>
      <div class="form-grid" style="margin-top:8px">
        <input class="feedonly" name="feed_url" aria-label="Deal feed URL"
          value="https://slickdeals.net/newsearch.php?mode=frontpage&amp;searcharea=deals&amp;searchin=first&amp;rss=1">
        <input class="pageonly" name="selector" placeholder="CSS selector for the price" aria-label="CSS selector">
        <input name="currency" value="$$" maxlength="4" aria-label="Currency symbol">
      </div></details>
    <p style="margin:12px 0 0"><button class="small">🎯 Start</button></p>
  </form></details>

  <details class="box"><summary>💬 Slack</summary>
    <ul>
      <li><code>/deals 4K TV under $$700</code></li>
      <li><code>/deals list</code></li>
      <li><code>/deals check</code></li>
    </ul></details>
</div>
</main>
<script>
(function () {
  var box = document.getElementById('message'), form = document.getElementById('askform'), go = document.getElementById('go');
  document.querySelectorAll('.chip').forEach(function (c) {
    c.addEventListener('click', function () { box.value = c.dataset.msg; box.focus(); });
  });
  form.addEventListener('submit', function () { go.disabled = true; go.textContent = '⏳'; });
  var add = document.getElementById('add');
  add.querySelectorAll('input[name=kind]').forEach(function (r) {
    r.addEventListener('change', function () { add.className = r.value; });
  });
  add.addEventListener('submit', function (ev) {
    if (add.kind.value === 'feed') { add.url.value = add.feed_url.value; }
    else if (!add.url.value) { ev.preventDefault(); add.url.focus(); add.url.reportValidity && add.url.setCustomValidity('Paste the product link'); add.url.reportValidity(); add.url.setCustomValidity(''); }
  });
})();
</script>
</body></html>""")
