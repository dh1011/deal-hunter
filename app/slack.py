"""Slack: outgoing alerts through an incoming webhook, and request signing for the slash command."""

import hashlib
import hmac
import logging
import os
import time

import httpx

log = logging.getLogger("deal-hunter")


def money(v: float | None, cur: str = "$") -> str:
    return "?" if v is None else f"{cur}{v:,.2f}"


def channel() -> str:
    """Where alerts go: 'slack-connector', 'slack-webhook' or 'log'."""
    if os.environ.get("SLACK_GATEWAY_URL") and os.environ.get("SLACK_CHANNEL"):
        return "slack-connector"
    return "slack-webhook" if os.environ.get("SLACK_WEBHOOK_URL") else "log"


async def notify(text: str, blocks: list | None = None) -> str:
    """Send a message. Returns where it went ('slack-connector', 'slack-webhook', 'log' or 'failed').

    Preferred: the Sprites Slack (Bot) connector. SLACK_GATEWAY_URL is
    https://api.sprites.dev/v1/gateway/slack_bot/<connection-id>; the gateway adds the bot token.
    """
    via = channel()
    payload = {"text": text, **({"blocks": blocks} if blocks else {})}
    if via == "log":
        log.warning("no Slack configured; alert only logged: %s", text)
        return "log"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            if via == "slack-connector":
                r = await client.post(os.environ["SLACK_GATEWAY_URL"].rstrip("/") + "/chat.postMessage",
                                      json={"channel": os.environ["SLACK_CHANNEL"], **payload})
                ok = r.status_code < 300 and r.json().get("ok", False)
            else:
                r = await client.post(os.environ["SLACK_WEBHOOK_URL"], json=payload)
                ok = r.status_code < 300
    except Exception as e:
        log.error("Slack send failed: %s", e)
        return "failed"
    if not ok:
        log.error("Slack send failed %s: %s", r.status_code, r.text[:200])
        return "failed"
    return via


async def reply(response_url: str, text: str) -> None:
    """Follow-up message to a slash command (visible only to the person who ran it)."""
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(response_url, json={"response_type": "ephemeral", "text": text})


def deal_blocks(title: str, url: str, price: float, target: float, cur: str,
                was: float | None = None, extra: str = "", verdict: str = "") -> tuple[str, list]:
    saving = ""
    if was and was > price:
        saving = f"  ~{money(was, cur)}~  (−{(was - price) / was:.0%})"
    text = f"🦃 Deal hit: {title} is {money(price, cur)} (target {money(target, cur)})"
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text":
            f"*🦃 Deal alert: <{url}|{title}>*\n*{money(price, cur)}*{saving}\n"
            f"Your target: {money(target, cur)}" + (f"\n{extra}" if extra else "")
            + (f"\n🤖 _{verdict}_" if verdict else "")}},
        {"type": "actions", "elements": [
            {"type": "button", "text": {"type": "plain_text", "text": "Open deal"}, "url": url,
             "style": "primary"}]},
    ]
    return text, blocks


def verify_signature(body: bytes, timestamp: str | None, signature: str | None) -> bool:
    secret = os.environ.get("SLACK_SIGNING_SECRET")
    if not secret or not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    base = f"v0:{timestamp}:".encode() + body
    expected = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
