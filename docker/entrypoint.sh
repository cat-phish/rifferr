#!/bin/sh
# Container start (PACKAGING-8, -9, -12): extra Python packages, the PUID/PGID user, the
# ownership of /config, then `rifferr` (docker/rifferr.sh drops root).
set -eu

if [ -n "${EXTRA_PIP_PACKAGES:-}" ]; then
    if [ "$(id -u)" != 0 ]; then
        echo "EXTRA_PIP_PACKAGES needs the container to start as root (drop compose 'user:'" \
            "and use PUID/PGID)" >&2
        exit 1
    fi
    echo "installing EXTRA_PIP_PACKAGES: $EXTRA_PIP_PACKAGES"
    # A failed install stops the container with pip's error (set -e).
    # shellcheck disable=SC2086 # a space-separated list on purpose
    /opt/rifferr/bin/pip install --no-cache-dir --disable-pip-version-check $EXTRA_PIP_PACKAGES
fi

if [ "$(id -u)" = 0 ]; then
    . /usr/local/lib/rifferr/ids.sh
    if [ "${rifferr_default_id:-}" = 0 ]; then
        echo "rootless Docker or Podman: PUID/PGID default to 0, container root, which is" \
            "your own user on the host (set PUID/PGID to override)"
    fi
    getent group "$PGID" >/dev/null || groupadd -g "$PGID" rifferr
    getent passwd "$PUID" >/dev/null \
        || useradd -u "$PUID" -g "$PGID" -d /config -M -s /usr/sbin/nologin rifferr
    # Only /config: never the music or the inboxes, which belong to the user's other tools.
    chown -R "$PUID:$PGID" /config
fi

# RIFFERR_ALLOWED_HOSTS: the names (with port) browsers use to reach the container, e.g.
# "nas:8765 music.example.com". Without one, only 127.0.0.1:8765 inside the container works.
if [ "${1:-}" = serve ]; then
    for host in $(printf '%s' "${RIFFERR_ALLOWED_HOSTS:-}" | tr ',' ' '); do
        set -- "$@" --allowed-host "$host"
    done
fi

exec /usr/local/bin/rifferr "$@"
