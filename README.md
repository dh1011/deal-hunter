<p align="center">
  <img src="app/static/logo.png" width="110" alt="">
</p>

<h1 align="center">Deal Hunter</h1>

<p align="center">
  <b>A little agent that watches prices for me</b> 🎯<br>
  Tell it what you want in plain words. When a price hits your goal, it lets you know,<br>
  with a quick tip on whether to buy now or wait. 🛍️
</p>

<p align="center">
  <a href="demo/deal-hunter-demo.mp4">🎬 Demo video</a> ·
  <a href="#-what-it-does">✨ Features</a> ·
  <a href="#-how-it-uses-sprites">🪁 How it works</a> ·
  <a href="#-try-it-locally">🚀 Try it</a> ·
  <a href="https://fly.io/hacksgiving/">🦃 Hacksgiving 2026</a>
</p>

<p align="center">
  <img src="demo/screenshot.png" width="820" alt="Deal Hunter dashboard">
</p>

<p align="center"><sub>Built for <b>Fly.io Hacksgiving 2026</b>, running on a <a href="https://fly.io/sprites">Fly.io Sprite</a>.</sub></p>

## ✨ What it does

- 💬 **Just ask.** "AirPods under $180", "Ping me when a 4K TV drops under $700", or paste a product
  link with a price.
- 🔗 **Watches product pages.** It reads the price straight from the page.
- 🔎 **Searches deal sites.** No link? It looks through Slickdeals and DealNews for you, and skips
  accessories and other noise.
- 🎉 **Shows your deals.** Anything that hits your goal shows up as a gold tile on the dashboard.
- 🤖 **Gives a tip.** Each deal comes with a one-line "buy now or wait" from the AI.
- 🤫 **Doesn't spam.** One alert when a price hits your goal, another only if it drops even further.
- 🙋 **Answers questions.** "Which of my deals is the best buy right now?"

## 🪁 How it uses Sprites

```
 You ── dashboard ──▶ Deal Hunter (on a Sprite: FastAPI + scheduler + SQLite)
                           │  🔒 no API keys on the Sprite
                           ▼
             Sprites connector gateway
                           │  adds the stored key
                           ▼
                    OpenAI (gpt-5.4-mini)
```

- 🏠 **Lives on a Sprite.** The app runs as a Sprites service, and its memory (SQLite) stays on the
  Sprite's disk.
- 🔌 **Talks to OpenAI through a Sprites connector.** The connector adds the API key, so the key never
  sits on the Sprite.

## 🚀 Try it locally

```bash
uv venv && uv pip install -r requirements.txt
LLM_MODEL=gpt-5.4-mini LLM_API_KEY=sk-... .venv/bin/uvicorn app.main:app --port 8080
```

Then open http://localhost:8080 👀

🧪 Tests: `uv pip install pytest && .venv/bin/python -m pytest -q`

<details>
<summary>☁️ <b>Deploy to a Sprite</b></summary>

You need a Sprites API token (Fly.io dashboard → Sprites → Tokens).

1. Create a sprite and copy the code over:

   ```bash
   API=https://api.sprites.dev/v1/sprites; AUTH="Authorization: Bearer $SPRITES_TOKEN"
   curl -XPOST $API -H "$AUTH" -H 'content-type: application/json' -d '{"name":"deal-hunter","url_settings":{"auth":"public"}}'
   tar czf dh.tgz app deploy requirements.txt
   curl -XPUT "$API/deal-hunter/fs/write?path=/home/sprite/dh.tgz&workingDir=/home/sprite" -H "$AUTH" --data-binary @dh.tgz
   ```

2. On the sprite, install it and start the service:

   ```bash
   mkdir -p ~/deal-hunter/data && tar xzf ~/dh.tgz -C ~/deal-hunter && cd ~/deal-hunter
   uv venv .venv && uv pip install --python .venv -r requirements.txt
   cp deploy/env.example .env && chmod 600 .env   # then fill it in
   chmod +x deploy/run.sh
   sprite-env services create web --cmd /home/sprite/deal-hunter/deploy/run.sh --dir /home/sprite/deal-hunter --http-port 8080
   ```

3. Create the OpenAI connector, then put its connection id into `LLM_BASE_URL` in `.env`:

   ```bash
   curl -XPOST https://api.sprites.dev/v1/oauth/connections/api_key -H "$AUTH" -H 'content-type: application/json' -d '{
     "provider": "openai", "api_key": "sk-...",
     "access_policy": {"name_prefix": "deal-hunter", "allowed_endpoints": ["/v1/chat/completions", "/v1/models"]}}'
   ```

💤 Sprites sleep when idle, and checks only run while it's awake. A cron job that calls
`POST /api/check-all` every 30 minutes wakes it up, checks every price, and lets it sleep again.

</details>

<details>
<summary>⚙️ <b>Settings</b></summary>

| Variable | What it does |
|---|---|
| `ADMIN_PASSWORD` | 🔒 Password for the dashboard (any username) |
| `LLM_MODEL` | 🤖 e.g. `gpt-5.4-mini` (the AI is off without it) |
| `LLM_BASE_URL` | 🔌 On a Sprite, the connector gateway URL |
| `LLM_API_KEY` | 🔑 Only when not using a connector |
| `CHECK_INTERVAL_MINUTES` | ⏱️ How often to check prices (default `30`) |
| `DB_PATH` | 💾 SQLite file (default `data/deals.db`) |

</details>

## 📝 Good to know

- 🛒 Some stores block bots (Best Buy, REI, LEGO, Newegg, B&H and others). Apple Store pages and the
  Slickdeals and DealNews feeds work well, and Amazon works if you don't check too often.
- 🙏 Please keep check intervals reasonable and respect each site's terms.
