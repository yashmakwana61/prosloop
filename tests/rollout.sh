#!/usr/bin/env bash
set -eu
root=$(mktemp -d)
trap 'rm -f "$root/.prosloop-deploy.lock" "$root/events"; rmdir "$root"' EXIT
flock() { :; }
sleep() { :; }
docker() {
  echo "$*" >> "$root/events"
  case "$*" in
    "compose ps"*) echo container ;;
    "inspect "*Mounts*) echo "/data true" ;;
    "inspect "*Config.Image*) echo prosloop:current ;;
    "inspect "*) echo sha256:old ;;
    "compose exec"*) [[ "$active" != prosloop:bad ]] ;;
    "tag "*) active=$2 ;;
  esac
}
export root
export -f docker flock sleep
bash deploy/rollout.sh "$root" prosloop prosloop:good
if bash deploy/rollout.sh "$root" prosloop prosloop:bad; then exit 1; fi
grep -qx 'tag sha256:old prosloop:current' "$root/events"
test "$(grep -c '^compose up ' "$root/events")" = 3
echo "Successful deployment and failed health check with rollback passed."
