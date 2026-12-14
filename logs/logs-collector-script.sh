#!/usr/bin/env bash
set -Eeuo pipefail

cd /home/ubuntu/finops

echo "===== Cost collection started: $(date -Is) ====="

docker compose exec -T finops \
  python -m app.services.cost_collector

echo "===== Cost collection finished: $(date -Is) ====="

