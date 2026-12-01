#!/bin/sh
# Smoke test for the Docker image (F-PACKAGING PACKAGING-13):
#   scripts/smoke_image.sh rifferr:dev
# Starts the image on a temp /config with PUID/PGID 1234, waits for a healthy status,
# checks /healthz, the no-password 503, and that /config belongs to 1234:1234.
set -eu
image="$1"
name="rifferr-smoke-$$"
config="$(mktemp -d)"
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    # The entrypoint chowned it to PUID 1234: remove it from inside a container.
    docker run --rm -v "$(dirname "$config"):/t" --entrypoint rm "$image" \
        -rf "/t/$(basename "$config")" 2>/dev/null || true
}
trap cleanup EXIT

docker run -d --name "$name" -e PUID=1234 -e PGID=1234 -v "$config:/config" "$image" >/dev/null
status=starting
for _ in $(seq 60); do
    status="$(docker inspect -f '{{.State.Health.Status}}' "$name")"
    [ "$status" = healthy ] && break
    [ "$status" = unhealthy ] && break
    sleep 2
done
if [ "$status" != healthy ]; then
    docker logs "$name"
    echo "health status: $status" >&2
    exit 1
fi
get() { docker exec "$name" /opt/rifferr/bin/python -c "
import urllib.request, urllib.error, sys
try:
    r = urllib.request.urlopen('http://127.0.0.1:8765$1', timeout=4); print(r.status, r.read().decode())
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode())"; }
get /healthz | grep -q '^200 .*"version"' || { echo "healthz failed" >&2; exit 1; }
get / | grep -q '^503 .*rifferr passwd' || { echo "no 503 before a password" >&2; exit 1; }
docker logs "$name" 2>&1 | grep -q "waiting for a password" || { echo "no password hint in the log" >&2; exit 1; }
owner="$(docker exec "$name" stat -c '%u:%g' /config)"
[ "$owner" = 1234:1234 ] || { echo "/config owner $owner, expected 1234:1234" >&2; exit 1; }
proc="$(docker top "$name" -o pid,uid,args | awk '/rifferr serve/ && !/awk/ {print $2; exit}')"
[ "$proc" = 1234 ] || { echo "rifferr serve runs as uid $proc, expected 1234" >&2; exit 1; }
docker stop -t 30 "$name" >/dev/null
code="$(docker inspect -f '{{.State.ExitCode}}' "$name")"
[ "$code" = 0 ] || { echo "stopped with exit code $code" >&2; exit 1; }

# PACKAGING-14: unset PUID/PGID default to 0 under rootless Docker, else 1000.
if docker info -f '{{.SecurityOptions}}' | grep -q rootless; then want=0:0; else want=1000:1000; fi
docker rm -f "$name" >/dev/null
docker run -d --name "$name" -v "$config:/config" "$image" >/dev/null
for _ in $(seq 30); do
    docker logs "$name" 2>&1 | grep -q "waiting for a password" && break
    sleep 1
done
owner="$(docker exec "$name" stat -c '%u:%g' /config/rifferr.db)"
[ "$owner" = "$want" ] || { echo "default IDs: rifferr.db owner $owner, expected $want" >&2; exit 1; }
echo "ok: $image"
