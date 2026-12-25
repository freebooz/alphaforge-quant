#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
docker compose version
if [[ ! -e .env ]]; then
  (set -C; cat .env.example >.env)
fi
for name in POSTGRES_PASSWORD AFQ_API_PASSWORD AFQ_WORKER_PASSWORD AFQ_TOKEN; do
  key="^[[:space:]]*(export[[:space:]]+)?${name}[[:space:]]*="
  if ! grep -Eq "$key" .env; then
    credential=$(openssl rand -hex 32)
    printf '\n%s=%s\n' "$name" "$credential" >>.env
  elif grep -Eq "$key[[:space:]]*(\"\"|'')?[[:space:]]*(#.*)?$" .env; then
    credential=$(openssl rand -hex 32)
    tmp=$(mktemp .env.XXXXXXXX.tmp)
    AFQ_SECRET="$credential" awk -v key="$key" -v name="$name" '
      $0 ~ key && $0 ~ /=[[:space:]]*(""|\047\047)?[[:space:]]*(#.*)?$/ {print name "=" ENVIRON["AFQ_SECRET"]; next}
      {print}' .env >"$tmp"
    mv "$tmp" .env
  fi
done
docker compose config --quiet
if [[ "${1:-}" == "--config-only" ]]; then echo "Compose config OK"; exit 0; fi
date -u
df -h .
docker info --format 'Docker {{.ServerVersion}} | CPUs {{.NCPU}} | RAM {{.MemTotal}} bytes'
if [[ "${1:-}" == "--offline" ]]; then
  docker compose up -d --no-build --pull never --wait --wait-timeout 240
else
  docker compose build api
  docker compose up -d --no-build --wait --wait-timeout 240
fi
base="http://$(docker compose port api 8000)"
[[ "$base" == http://127.0.0.1:8888 ]]
curl --noproxy '*' -fsS "$base/health/ready" | grep -q '"ready":true'
curl --noproxy '*' -fsS "$base/" | grep -q 'afq-workbench'
docker compose exec -T worker python -m afq doctor
if [[ "${1:-}" == "--verify" ]]; then
  docker compose exec -T worker python -m pytest -q -p no:cacheprovider
  docker compose exec -T api python -m afq.smoke --read-only
fi
echo "Ready $base | Simulation only"
