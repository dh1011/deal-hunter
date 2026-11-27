import asyncio

from app import ai, checker, db, main


def test_agent_watch_page_and_feed(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.invalid/v1")
    db.init()
    plans = iter([
        {"action": "watch_page", "url": "https://shop.example/echo", "target_price": 45, "name": "Echo Dot",
         "reply": "Watching the Echo Dot."},
        {"action": "watch_feed", "keywords": "4k tv", "target_price": 400, "name": "4K TV", "reply": "On it."},
        {"action": "set_target", "id": 1, "target_price": 30, "reply": "Target lowered."},
    ])

    async def fake_plan(*a):
        return next(plans)

    async def fake_check(w, client=None):
        return {"price": 39.99}

    monkeypatch.setattr(ai, "plan", fake_plan)
    monkeypatch.setattr(checker, "check_watch", fake_check)

    r1 = asyncio.run(main.run_agent("watch https://shop.example/echo under $45"))
    assert "Echo Dot" in r1 and "$39.99" in r1
    r2 = asyncio.run(main.run_agent("ping me when a 4K TV is under $400"))
    assert "Slickdeals and DealNews" in r2
    kinds = [w["kind"] for w in db.list_watches()]
    assert kinds == ["page", "feed", "feed"]
    asyncio.run(main.run_agent("lower the echo to 30"))
    assert db.get_watch(1)["target_price"] == 30
    assert [m["role"] for m in db.recent_chat()][:2] == ["you", "agent"]


FEED = """<?xml version="1.0"?><rss><channel><title>d</title>
<item><guid>tv</guid><title>Roku 85" 4K QLED TV for $600</title><description>4k tv</description></item>
<item><guid>roundup</guid><title>Roku Black Friday Deals: up to 52% off</title><description>4K TV sticks from $19</description></item>
<item><guid>mount</guid><title>Wall mount for 4K TV $25</title><description></description></item>
</channel></rss>"""


class FakeResp:
    text = FEED
    def raise_for_status(self): pass


class FakeClient:
    async def get(self, url): return FakeResp()


def test_feed_ai_filters_accessories(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "f.db"))
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.invalid/v1")
    db.init()
    sent, calls = [], []

    async def fake_judge(name, kw, posts):
        calls.append(len(posts))
        return [("TV for" in t, 600.0 if "TV for" in t else 19.0) for t, _ in posts]

    async def fake_alert(w, title, url, price, was=None, extra=""):
        sent.append((title, price))

    monkeypatch.setattr(ai, "judge_posts", fake_judge)
    monkeypatch.setattr(checker, "send_alert", fake_alert)
    wid = db.add_watch("feed", "4K TV", "https://feed.example", 700, keywords="4k tv")
    r = asyncio.run(checker.check_feed(FakeClient(), db.get_watch(wid)))
    assert r["price"] == 600 and sent == [('Roku 85" 4K QLED TV for $600', 600.0)]
    asyncio.run(checker.check_feed(FakeClient(), db.get_watch(wid)))
    assert calls == [3] and len(sent) == 1   # judged once, alerted once
