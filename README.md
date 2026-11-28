# <img src="app/static/logo.png" width="40" align="center"> Deal Hunter

A personal shopping agent that lives on a [Fly.io Sprite](https://fly.io/sprites). Tell it what you
want in plain English. It watches product pages and deal feeds, and alerts you only when a price hits
your target, with a short buy-or-wait verdict.

Built for Fly.io Hacksgiving 2026.

![Deal Hunter dashboard](demo/screenshot.png)

Demo video: [demo/deal-hunter-demo.mp4](demo/deal-hunter-demo.mp4)

## What it does

- **Talk to it.** "Watch https://www.amazon.com/dp/B09B8V1LZ3 and tell me if it drops under $45",
  "Ping me when a 4K TV drops under $700", "Which of my deals is the best buy right now?". The agent
  turns each message into an action: watch a page, watch deal feeds, change a target, remove, check,
  or answer.
- **Reads prices from real pages.** It tries schema.org JSON-LD, price meta tags, known retailer
  elements, or your CSS selector. If those fail, the LLM reads the page text.
- **Searches deal feeds when there's no link.** It matches Slickdeals and DealNews posts by keyword.
  The LLM then checks each new match once and drops accessories, other products and store-wide sale
  roundups, so a "$19 TV mount" never counts as a 4K TV deal.
- **Doesn't spam you.** One alert when a price reaches the target, another only if it drops further.
  If the price goes back above the target, the watch re-arms. Each feed post alerts at most once.
- **Gives a verdict.** Every alert gets a one-line buy-or-wait take based on the price history.
- **Alerts on the dashboard.** Deals that hit their goal show up as gold tiles under 🎉 Deals.
- **Slack (optional, untested).** The code can post alerts through the Sprites Slack (Bot) connector
  or an incoming webhook, and answer a `/deals` slash command. The live demo doesn't use Slack, so
  this path hasn't been tried end to end.

## How it uses Sprites

```
 You ── dashboard / Slack ──▶ Deal Hunter (service on a Sprite: FastAPI + scheduler + SQLite)
                                   │ no API keys on the Sprite
                                   ▼
                     Sprites connector gateway (api.sprites.dev/v1/gateway/…)
                          │ adds the stored credential       │
                          ▼                                  ▼
                   OpenAI (gpt-5.4-mini)              Slack (Bot)
```

- **Runs on a Sprite** as a Sprites service: it restarts on wake, and its SQLite memory lives on the
  Sprite's disk.
- **OpenAI connector.** `LLM_BASE_URL` points at
  `https://api.sprites.dev/v1/gateway/openai/<connection-id>/v1`. The gateway attaches the API key,
  and the connector's access policy only lets Sprites named `deal-hunter*` call the chat and models
  endpoints. A leaked Sprite can't leak the key.
- **Slack (Bot) connector.** Optional and untested: `SLACK_GATEWAY_URL` + `SLACK_CHANNEL`, and alerts
  are posted with `chat.postMessage` through the gateway.

## Deploy to a Sprite

Requires a Sprites API token (`org/org-id/token-id/value`, from the Fly.io dashboard → Sprites →
Tokens).

1. Create a sprite and copy the code to `/home/sprite/deal-hunter`:

   ```bash
   API=https://api.sprites.dev/v1/sprites; AUTH="Authorization: Bearer $SPRITES_TOKEN"
   curl -XPOST $API -H "$AUTH" -H 'content-type: application/json' -d '{"name":"deal-hunter","url_settings":{"auth":"public"}}'
   tar czf dh.tgz app deploy requirements.txt
   curl -XPUT "$API/deal-hunter/fs/write?path=/home/sprite/dh.tgz&workingDir=/home/sprite" -H "$AUTH" --data-binary @dh.tgz
   ```

2. On the sprite (`sprite console`, or the exec API), install and register the service:

   ```bash
   mkdir -p ~/deal-hunter/data && tar xzf ~/dh.tgz -C ~/deal-hunter && cd ~/deal-hunter
   uv venv .venv && uv pip install --python .venv -r requirements.txt
   cp deploy/env.example .env && chmod 600 .env   # then fill it in
   chmod +x deploy/run.sh
   sprite-env services create web --cmd /home/sprite/deal-hunter/deploy/run.sh --dir /home/sprite/deal-hunter --http-port 8080
   ```

3. Create the OpenAI connector and put its connection id into `LLM_BASE_URL` in `.env`:

   ```bash
   curl -XPOST https://api.sprites.dev/v1/oauth/connections/api_key -H "$AUTH" -H 'content-type: application/json' -d '{
     "provider": "openai", "api_key": "sk-...",
     "access_policy": {"name_prefix": "deal-hunter", "allowed_endpoints": ["/v1/chat/completions", "/v1/models"]}}'
   ```

4. For Slack, add a **Slack (Bot)** connector in the dashboard (Sprites → Connectors), allow the
   sprite, and set `SLACK_GATEWAY_URL` / `SLACK_CHANNEL`.

To change settings, edit `.env` and run `sprite-env services restart web`. A running service's
config can't be changed with `PUT /services/{name}`; delete it and create it again instead.

Sprites sleep when idle and wake on the next request. Scheduled checks only run while the sprite is
awake. Rather than keeping it awake all the time, have a cron job somewhere call `POST /api/check-all`
(with the basic-auth password) every 30 minutes: that wakes the sprite, checks every watch, and lets
it go back to sleep.

## Run locally

```bash
uv venv && uv pip install -r requirements.txt
LLM_MODEL=gpt-5.4-mini LLM_API_KEY=sk-... .venv/bin/uvicorn app.main:app --reload --port 8080
```

Tests: `uv pip install pytest && .venv/bin/python -m pytest -q`.

## Configuration

| Variable | Purpose |
|---|---|
| `ADMIN_PASSWORD` | HTTP basic auth for the dashboard and API (any username). `/healthz` and `/slack/command` stay open; the latter checks Slack's request signature. |
| `LLM_MODEL` | e.g. `gpt-5.4-mini`. The agent is off without it. |
| `LLM_BASE_URL` | OpenAI-compatible base URL; on a Sprite, the connector gateway URL |
| `LLM_API_KEY` | only when not using a connector |
| `SLACK_GATEWAY_URL`, `SLACK_CHANNEL` | Slack (Bot) connector delivery |
| `SLACK_WEBHOOK_URL` | alternative: incoming webhook |
| `SLACK_SIGNING_SECRET` | enables the `/deals` slash command |
| `CHECK_INTERVAL_MINUTES` | default `30` |
| `CHECK_CONCURRENCY` | default `4` |
| `DB_PATH` | SQLite file, default `data/deals.db` |
| `DISABLE_SCHEDULER` | `1` turns off the background checks (useful for tests) |

Alerts with no Slack configured are kept on the dashboard (🎉 Deals) and in the log.

## Slack commands (untested)

```
/deals add <url> <target> [name]
/deals feed <rss-url> <target> <keywords…>
/deals list
/deals target <id> <price>
/deals remove <id>
/deals check
/deals ping me when a 4K TV is under $400      ← anything else goes to the agent
```

## API

```
POST   /api/agent                   {"message": "..."} → {"reply": "..."}
GET    /api/watches                 watches with price history
POST   /api/watches                 {"url", "target_price", "kind": "page"|"feed", "name", "keywords", "selector", "currency"}
POST   /api/watches/{id}/check
DELETE /api/watches/{id}
POST   /api/check-all
POST   /api/test-slack
```

## Notes

Some retailers block automated requests: Best Buy and REI time out, LEGO, Back Market, Newegg and
B&H return 403, and Allbirds returns 429. Amazon pages work from a Sprite but may start blocking an IP
that checks too often. Apple Store product pages and the Slickdeals and DealNews feeds work. Keep
check intervals reasonable and respect each site's terms.

The repo also has a `Dockerfile` and `fly.toml` for running it on a regular Fly Machine instead.
