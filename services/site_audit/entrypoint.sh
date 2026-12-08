#!/bin/sh
# Prompt Rank listens on 127.0.0.1 inside this container only; the Site Audit is the one
# process reachable from the backend. Prompt Rank is restarted if it ever exits.
set -e

(while true; do python /app/prompt_rank.py; echo "prompt_rank exited, restarting" >&2; sleep 2; done) &

exec python /app/app.py
