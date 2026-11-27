"""Record the demo video of the live agent with Playwright.

    DEMO_URL=https://<sprite>.sprites.app/ DEMO_PASSWORD=... python demo/record.py out_dir
    (optional) DEMO_RESOLVE=<public ip>  when local DNS can't resolve *.sprites.app

Start from an empty watchlist so the agent builds it on camera.
"""

import asyncio
import os
import sys
from urllib.parse import urlparse

from playwright.async_api import async_playwright

URL = os.environ["DEMO_URL"]
PASSWORD = os.environ["DEMO_PASSWORD"]
OUT = sys.argv[1] if len(sys.argv) > 1 else "demo-out"
W, H = 1280, 800

CAPTION = """(t) => {
  let d = document.getElementById('__cap');
  if (!d) {
    d = document.createElement('div'); d.id = '__cap';
    Object.assign(d.style, {position: 'fixed', left: '50%', bottom: '26px', transform: 'translateX(-50%)',
      background: 'rgba(28,18,10,.92)', color: '#fff', padding: '14px 22px', borderRadius: '14px',
      font: '600 20px/1.35 system-ui, sans-serif', maxWidth: '1060px', textAlign: 'center', zIndex: 99999,
      boxShadow: '0 8px 30px rgba(0,0,0,.35)', transition: 'opacity .25s'});
    document.body.appendChild(d);
  }
  d.textContent = t; d.style.opacity = t ? 1 : 0;
}"""

CARD = """<!doctype html><html><head><meta charset="utf-8"><style>
body {{ margin:0; height:100vh; display:flex; align-items:center; justify-content:center;
  background:radial-gradient(circle at 30% 20%, #e9773d, #8a3b12 55%, #2b1408); color:#fff;
  font-family:system-ui, sans-serif; }}
.c {{ max-width:980px; padding:40px }} h1 {{ font-size:64px; margin:0 0 12px; letter-spacing:-.02em }}
p {{ font-size:26px; line-height:1.45; margin:10px 0; opacity:.95 }} .s {{ font-size:20px; opacity:.8 }}
ul {{ font-size:24px; line-height:1.7; padding-left:28px }}
</style></head><body><div class="c">{body}</div></body></html>"""

TITLE = CARD.format(body="""<h1>🦃 Deal Hunter</h1>
<p>A personal shopping agent that lives on a <b>Fly.io Sprite</b>.</p>
<p>Tell it what you want. It watches prices and pings you only when one hits your target.</p>
<p class="s">Built for Fly.io Hacksgiving 2026</p>""")

END = CARD.format(body="""<h1>How it works</h1>
<ul>
<li>Runs as a service on a <b>Fly.io Sprite</b>, with its memory in SQLite on the Sprite's disk</li>
<li>Thinks with GPT-5.4 mini through the <b>Sprites OpenAI connector</b>; the API key never touches the Sprite</li>
<li>Reads prices from product pages and deal feeds; the AI drops accessories and fake matches</li>
<li>One alert per real drop, never repeats, each with a buy-or-wait verdict</li>
</ul>
<p class="s">🦃 Deal Hunter · Fly.io Hacksgiving 2026</p>""")

STEPS = [
    ("Watch https://www.amazon.com/dp/B09B8V1LZ3 and tell me if it drops under $45",
     "I paste a product link and a target. That's all.",
     "It read the price ($39.99), saw it's under my target, and alerted me with its own buy-or-wait verdict."),
    ("Ping me when a 4K TV drops under $700",
     "No link? It searches deal feeds for me instead…",
     "…and the AI drops accessories and store-wide noise, so only real TV deals count."),
    ("Which of my deals is the best buy right now?",
     "I can also just ask it things.",
     "It answers from what it's actually watching."),
]


async def cap(page, text, secs=0.0):
    await page.evaluate(CAPTION, text)
    if secs:
        await page.wait_for_timeout(int(secs * 1000))


async def main():
    host = urlparse(URL).hostname
    args = [f"--host-resolver-rules=MAP {host} {os.environ['DEMO_RESOLVE']}"] if os.environ.get("DEMO_RESOLVE") else []
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=args)
        ctx = await browser.new_context(viewport={"width": W, "height": H}, color_scheme="light",
                                        http_credentials={"username": "owner", "password": PASSWORD},
                                        record_video_dir=OUT, record_video_size={"width": W, "height": H})
        # Bigger text so the app reads well in a 1280x800 video.
        await ctx.add_init_script("document.addEventListener('DOMContentLoaded', () => {"
                                  " if (location.protocol.startsWith('http')) document.body.style.zoom = '1.22'; })")
        page = await ctx.new_page()
        await page.set_content(TITLE)
        await page.wait_for_timeout(5000)

        await page.goto(URL, wait_until="networkidle")
        await cap(page, "This is my agent's dashboard. It runs on a Fly.io Sprite.", 3.5)
        await page.hover(".status")
        await cap(page, "Its brain is GPT-5.4 mini through a Sprites OpenAI connector, so the API key never touches the Sprite.", 5)

        for message, before, after in STEPS:
            box = page.locator("input[name=message]")
            await cap(page, before)
            await box.click()
            await box.press_sequentially(message, delay=38)
            await page.wait_for_timeout(600)
            async with page.expect_navigation(timeout=180_000):
                await page.click(".ask button")
                await page.wait_for_timeout(300)
                await cap(page, "🤖 Thinking…")
            await page.wait_for_load_state("networkidle")
            await page.evaluate("document.querySelector('.chat').scrollTop = 1e6")
            await cap(page, after, 6.5)

        await page.locator("table").scroll_into_view_if_needed()
        await page.mouse.wheel(0, 500)
        await cap(page, "Everything is re-checked every 30 minutes. It pings again only if a price drops further.", 5.5)
        await cap(page, "")

        await page.set_content(END)
        await page.wait_for_timeout(7000)
        await ctx.close()
        print(await page.video.path())
        await browser.close()


asyncio.run(main())
