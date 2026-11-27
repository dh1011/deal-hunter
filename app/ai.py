"""The agent's brain: one LLM, reached through a Sprites connector.

On a Sprite, LLM_BASE_URL points at the connector gateway
(https://api.sprites.dev/v1/gateway/openai/<connection-id>/v1). The gateway attaches the
API key, so the app never holds it. Anywhere else, set LLM_API_KEY as well.
"""

import json
import logging
import os
import re
import time

import httpx

log = logging.getLogger("deal-hunter")


def enabled() -> bool:
    return bool(os.environ.get("LLM_MODEL") and (os.environ.get("LLM_BASE_URL") or os.environ.get("LLM_API_KEY")))


async def llm_json(prompt: str, system: str = "") -> dict | None:
    """Ask for a JSON object. Returns None when the LLM is off or the answer is unusable."""
    if not enabled():
        return None
    base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    headers = {}
    if key := os.environ.get("LLM_API_KEY"):
        headers["Authorization"] = f"Bearer {key}"
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            r = await client.post(f"{base}/chat/completions", headers=headers, json={
                "model": os.environ["LLM_MODEL"], "messages": messages,
                "response_format": {"type": "json_object"}})
            r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"] or ""
        m = re.search(r"\{.*\}", content, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:
        log.warning("LLM call failed: %s", f"{type(e).__name__}: {e}"[:300])
        return None


async def read_price(page_text: str, name: str):
    out = await llm_json(
        f"This is the visible text of a product page for '{name}'. What is the current price a shopper "
        "pays for the main item right now (sale price if on sale, not the crossed-out list price, not "
        'shipping, not a monthly plan)? Reply with JSON only: {"price": <number or null>}\n\n' + page_text)
    return out.get("price") if out else None


async def verdict(title: str, price: float, target: float, cur: str, history: list[dict]) -> str:
    """One short line telling the owner whether this is worth buying now."""
    if history:
        vals = [h["price"] for h in history]
        days = max(1, round((time.time() - history[0]["checked_at"]) / 86400))
        stats = (f"Price history over {days} day(s), {len(vals)} checks: lowest {cur}{min(vals):.2f}, "
                 f"highest {cur}{max(vals):.2f}, first seen {cur}{vals[0]:.2f}.")
    else:
        stats = "No price history yet (this came from a deal feed post)."
    out = await llm_json(
        f"Item: {title}\nPrice now: {cur}{price:.2f}\nOwner's target: {cur}{target:.2f}\n{stats}\n\n"
        "In one short sentence (max 20 words), tell the owner whether to buy now or wait, and why. "
        'Be concrete, no hype. JSON: {"verdict": "..."}',
        system="You are a frugal, honest shopping assistant during Black Friday week.")
    return (out or {}).get("verdict", "").strip()


PLANNER = """You are Deal Hunter, a personal shopping agent that watches prices for its owner and pings them
when a price hits their target. Turn the owner's message into exactly one action.

Actions (JSON):
- {"action": "watch_page", "url": "<product url>", "target_price": <number>, "name": "<short name or empty>"}
  when they give a product page URL. Only set name if they said what the product is; otherwise use "".
- {"action": "watch_feed", "keywords": "<words that must appear in a deal post>", "target_price": <number>,
   "name": "<short name>"} when they name a kind of product without a URL. Keywords: 1-3 lowercase words that
   every matching deal title would contain; add -word to exclude (e.g. "-refurbished") if they ask.
- {"action": "set_target", "id": <watch id>, "target_price": <number>}
- {"action": "remove", "id": <watch id>}
- {"action": "check"} to check every watch now.
- {"action": "answer"} for questions, using the watches and alerts below.

Every action MUST include "reply": a short, friendly message to the owner (max 2 sentences) saying what you did or answering
the question. If a needed number (like a target price) is missing, use "answer" and ask for it."""


async def plan(message: str, watches: list[dict], alerts: list[dict], delivery: str = "Slack") -> dict | None:
    ws = "\n".join(
        f"#{w['id']} {w['name']} ({w['kind']}{', keywords ' + w['keywords'] if w['kind'] == 'feed' else ''}): "
        f"now {w['last_price']}, target {w['target_price']}" for w in watches) or "(none)"
    al = "\n".join(f"- {a['title']} at {a['price']} (target {a['target']}) {a['verdict']}" for a in alerts) or "(none)"
    return await llm_json(f"Alerts are delivered to: {delivery}. Only mention Slack if alerts go there.\n\n"
                          f"Watches:\n{ws}\n\nRecent alerts:\n{al}\n\nOwner: {message}", system=PLANNER)


async def judge_posts(name: str, keywords: str, posts: list[tuple[str, str]]) -> list[tuple[bool, float | None]] | None:
    """For each deal post: is it really the thing the owner wants, and what does that item cost?
    Keyword matches catch accessories and store-wide roundups; this filters them out."""
    listing = "\n".join(f"{i}. {t}\n   {s[:300]}" for i, (t, s) in enumerate(posts))
    out = await llm_json(
        f"The owner wants: {name} (keywords: {keywords}).\nDeal posts:\n{listing}\n\n"
        "For each post, decide if it is a deal on that kind of product itself (not an accessory, not a "
        "different product, not a store-wide sale roundup), and give the price of that product in the post. "
        'JSON: {"posts": [{"i": <index>, "relevant": true|false, "price": <number or null>}]}')
    if not out or not isinstance(out.get("posts"), list):
        return None
    res: list[tuple[bool, float | None]] = [(False, None)] * len(posts)
    for p in out["posts"]:
        try:
            i = int(p["i"])
            price = float(p["price"]) if p.get("price") not in (None, "") else None
            if 0 <= i < len(posts):
                res[i] = (bool(p.get("relevant")) and bool(price and price > 0), price)
        except (KeyError, TypeError, ValueError):
            continue
    return res
