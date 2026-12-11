#!/usr/bin/env bash
set -euo pipefail
cd "$1"
service=$2
image=$3
exec 9>.prosloop-deploy.lock
flock -n 9
current=$(docker compose ps -q "$service")
[[ -n "$current" && "$current" != *$'\n'* ]] || { echo "Expected one running Compose service"; exit 1; }
docker inspect -f '{{range .Mounts}}{{println .Destination .RW}}{{end}}' "$current" | grep -qx '/data true'
previous=$(docker inspect -f '{{.Image}}' "$current")
tag=$(docker inspect -f '{{.Config.Image}}' "$current")
[[ "$tag" == prosloop:current ]] || { echo "Configure the service image as prosloop:current first"; exit 1; }
docker image inspect "$image" >/dev/null
docker tag "$previous" prosloop:previous
start() {
  docker tag "$1" prosloop:current || return 1
  docker compose up -d --no-deps --pull never --no-build --force-recreate "$service" || return 1
  for attempt in {1..20}; do
    if docker compose exec -T "$service" python -c '
import os, urllib.request, urllib.parse
host = urllib.parse.urlsplit(os.environ["SALES_ORIGIN"]).netloc
url = "http://127.0.0.1:" + os.getenv("SALES_PORT", "8000") + "/healthz"
urllib.request.urlopen(urllib.request.Request(url, headers={"Host": host}), timeout=3).close()
' 2>/dev/null; then return 0; fi
    sleep 3
  done
  return 1
}
if ! start "$image"; then
  echo 'Release failed. Restoring previous image.'
  start "$previous" || echo 'Rollback failed. Inspect the service immediately.' >&2
  exit 1
fi
