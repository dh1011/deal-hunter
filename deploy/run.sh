#!/bin/bash
# Service entrypoint on the sprite: settings live in .env next to the code.
cd /home/sprite/deal-hunter
set -a; [ -f .env ] && . ./.env; set +a
exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers --forwarded-allow-ips '*'
