"""The hunting loop: fetch every watch, record the price, alert on Slack when a target is hit."""

import asyncio
import logging
import os
import random
import re
import time

import feedparser
import httpx

from . import ai, db
from urllib.parse import urlparse

from .extract import extract_price, prices_in_text, product_title
from .slack import deal_blocks, money, notify

log = logging.getLogger("deal-hunter")

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def page_decision(price: float, target: float, alerted_price: float | None) -> tuple[bool, float | None]:
    """Alert once when the price reaches the target, again only if it drops further.
    Once the price climbs back above target the watch re-arms."""
    if price > target:
        return False, None
    if alerted_price is None or price < alerted_price:
        return True, price
    return False, alerted_price


async def send_alert(w: dict, title: str, url: str, price: float, was: float | None = None,
                     extra: str = "") -> None:
    """Ask the agent for a buy/wait verdict, ping Slack, and keep a record."""
    hist = db.history(w["id"]) if w["kind"] == "page" else []
    verdict = await ai.verdict(title, price, w["target_price"], w["currency"], hist) if ai.enabled() else ""
    text, blocks = deal_blocks(title, url, price, w["target_price"], w["currency"], was, extra, verdict)
    delivered = await notify(text, blocks)
    db.add_alert(w["id"], title, url, price, w["target_price"], w["currency"], verdict, delivered)


def keyword_match(keywords: str, text: str) -> bool:
    """All words must appear; quote a phrase to keep it together; prefix -word to exclude."""
    text = text.lower()
    terms = re.findall(r'-?"[^"]+"|\S+', keywords.lower())
    for t in terms:
        neg = t.startswith("-")
        t = t.lstrip("-").strip('"')
        if not t:
            continue
        if (t in text) == neg:
            return False
    return True


async def fetch(client: httpx.AsyncClient, url: str) -> str:
    r = await client.get(url)
    r.raise_for_status()
    return r.text


async def check_page(client, w) -> dict:
    html = await fetch(client, w["url"])
    price, method = await extract_price(html, w["selector"], w["name"])
    if not w["name"]:  # name it after what's actually on the page
        w["name"] = product_title(html) or urlparse(w["url"]).netloc
        db.update_watch(w["id"], name=w["name"])
    if price is None:
        raise ValueError("no price found on page (try setting a CSS selector)")
    was = db.max_price(w["id"])
    db.add_history(w["id"], price)
    alert, alerted = page_decision(price, w["target_price"], w["alerted_price"])
    db.update_watch(w["id"], last_price=price, last_method=method, alerted_price=alerted)
    if alert:
        await send_alert(w, w["name"], w["url"], price, was)
    return {"price": price, "method": method, "alerted": alert}


async def check_feed(client, w) -> dict:
    raw = await fetch(client, w["url"])
    feed = feedparser.parse(raw)
    candidates = []  # (guid, title, summary, link)
    for e in feed.entries:
        title = e.get("title", "")
        summary = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", e.get("summary", ""))).strip()
        if keyword_match(w["keywords"], f"{title} {summary}"):
            candidates.append((e.get("id") or e.get("link") or title, title, summary, e.get("link", w["url"])))

    priced = []  # (guid, title, link, price)
    if ai.enabled():
        cache = db.judged(w["id"])
        todo = [c for c in candidates if c[0] not in cache][:20]
        if todo:
            verdicts = await ai.judge_posts(w["name"], w["keywords"], [(c[1], c[2]) for c in todo])
            if verdicts is not None:
                db.save_judged(w["id"], [(c[0], rel, p) for c, (rel, p) in zip(todo, verdicts)])
                cache = db.judged(w["id"])
        for guid, title, summary, link in candidates:
            if guid in cache:
                rel, p = cache[guid]
                if rel and p:
                    priced.append((guid, title, link, p))
            elif p := (prices_in_text(title) or [None])[0]:  # AI unavailable this round
                priced.append((guid, title, link, p))
    else:
        for guid, title, summary, link in candidates:
            if p := (prices_in_text(title) or prices_in_text(summary) or [None])[0]:
                priced.append((guid, title, link, p))

    hits = [x for x in priced if x[3] <= w["target_price"]]
    new = db.unseen_guids(w["id"], [h[0] for h in hits])
    for guid, title, link, price in hits:
        if guid in new:
            await send_alert(w, title, link, price, extra=f"From feed watch *{w['name']}*")
    db.mark_seen(w["id"], [x[0] for x in priced])
    lowest = min((x[3] for x in priced), default=None)
    if lowest is not None:
        db.add_history(w["id"], lowest)
    db.update_watch(w["id"], last_price=lowest, last_method="feed+ai" if ai.enabled() else "feed")
    return {"price": lowest, "matches": len(priced), "alerts": len(new)}


async def check_watch(w: dict, client: httpx.AsyncClient | None = None) -> dict:
    own = client is None
    client = client or httpx.AsyncClient(headers=HEADERS, timeout=25, follow_redirects=True)
    try:
        result = await (check_page if w["kind"] == "page" else check_feed)(client, w)
        db.update_watch(w["id"], last_checked=time.time(), last_error=None)
        log.info("checked #%s %s: %s", w["id"], w["name"], result)
        return result
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"[:300]
        db.update_watch(w["id"], last_checked=time.time(), last_error=msg)
        log.warning("check failed #%s %s: %s", w["id"], w["name"], msg)
        return {"error": msg}
    finally:
        if own:
            await client.aclose()


async def check_all() -> None:
    watches = db.list_watches(active_only=True)
    sem = asyncio.Semaphore(int(os.environ.get("CHECK_CONCURRENCY", "4")))
    async with httpx.AsyncClient(headers=HEADERS, timeout=25, follow_redirects=True) as client:
        async def one(w):
            async with sem:
                await asyncio.sleep(random.uniform(0, 2))  # don't hammer a retailer in a burst
                await check_watch(w, client)
        await asyncio.gather(*(one(w) for w in watches))


async def run_forever() -> None:
    minutes = float(os.environ.get("CHECK_INTERVAL_MINUTES", "30"))
    await asyncio.sleep(5)
    while True:
        started = time.time()
        try:
            await check_all()
        except Exception:
            log.exception("check round failed")
        await asyncio.sleep(max(30, minutes * 60 - (time.time() - started)))


def summary_line(w: dict) -> str:
    status = "✅ at target" if w["last_price"] is not None and w["last_price"] <= w["target_price"] else ""
    err = f" ⚠️ {w['last_error']}" if w["last_error"] else ""
    kind = f"feed «{w['keywords']}»" if w["kind"] == "feed" else "page"
    return (f"#{w['id']} {w['name']} ({kind}): now {money(w['last_price'], w['currency'])}, "
            f"target {money(w['target_price'], w['currency'])} {status}{err}")
