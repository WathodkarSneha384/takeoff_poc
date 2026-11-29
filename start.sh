#!/usr/bin/env bash
# Takeoff AI - start the app and share it with a free Cloudflare link (Mac / Linux)
set -e
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "First run: installing, this takes a few minutes..."
  python3 -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt matplotlib
else
  source .venv/bin/activate
  pip install -q -r requirements.txt
fi
[ -f .env ] || cp .env.example .env

echo "Starting Takeoff AI on http://localhost:8000 ..."
uvicorn app.main:app --host 127.0.0.1 --port 8000 &
APP=$!
trap 'kill $APP 2>/dev/null' EXIT
sleep 4

if ! command -v cloudflared >/dev/null; then
  echo
  echo "cloudflared is not installed, so the app is only on this computer: http://localhost:8000"
  echo "To share it:  brew install cloudflared   (Mac)   then run ./start.sh again."
  wait $APP
  exit 0
fi
echo
echo "Creating the share link. Look for a line ending in .trycloudflare.com - send that link."
echo "Press Ctrl+C to stop the app and the link."
echo
cloudflared tunnel --url http://localhost:8000
