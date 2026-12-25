#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
if [[ ! -e .env ]]; then
  command -v openssl >/dev/null
  password=$(openssl rand -hex 32)
  key=$(openssl rand -hex 32)
  (set -C; printf 'POSTGRES_PASSWORD=%s\nAFQ_TOKEN=%s\nAFQ_PORT=8888\nAFQ_DEV_MODE=1\nAFQ_CPUS=2\nAFQ_MEMORY=4g\n' "$password" "$key" >.env)
fi
docker compose version
docker compose config --quiet
if [[ "${1:-}" == "--config-only" ]]; then echo "Compose config OK"; exit 0; fi
date -u
df -h .
docker info --format 'Docker {{.ServerVersion}} | CPUs {{.NCPU}} | RAM {{.MemTotal}} bytes'
for name in AFQ_API_PASSWORD AFQ_WORKER_PASSWORD; do
  if ! grep -q "^${name}=" .env; then
    credential=$(openssl rand -hex 32)
    printf '\n%s=%s\n' "$name" "$credential" >>.env
  fi
done
docker compose config --quiet
if [[ "${1:-}" == "--offline" ]]; then
  docker compose up -d --no-build --pull never --wait --wait-timeout 240
else
  docker compose build api
  docker compose up -d --no-build --wait --wait-timeout 240
fi
base="http://$(docker compose port api 8000)"
[[ "$base" == http://127.0.0.1:* ]]
curl --noproxy '*' -fsS "$base/health/ready" | grep -q '"ready":true'
curl --noproxy '*' -fsS "$base/" | grep -q 'id="app"'
docker compose exec -T worker python -m afq doctor
if [[ "${1:-}" == "--verify" ]]; then
  docker compose exec -T worker python -m pytest -q -p no:cacheprovider
  docker compose exec -T api python -m afq.smoke
fi
echo "Ready $base | Simulation only"
