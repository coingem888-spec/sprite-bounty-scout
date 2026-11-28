#!/bin/sh
# Bounty Scout — run the agent service. Stdlib only, no install step.
#   ./run.sh                 listens on $PORT (default 8080)
#   PORT=9000 ./run.sh       custom port
# On a Sprite the same command is used as the persistent service:
#   sprite-env services create bounty-scout --cmd "python3 scout.py" --http-port 8080
set -e
cd "$(dirname "$0")"
exec python3 scout.py
