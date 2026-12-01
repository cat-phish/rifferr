#!/bin/sh
# `rifferr` in the image (PACKAGING-8). Started as root (the entrypoint, or
# `docker exec -it rifferr rifferr passwd`), it drops to PUID/PGID first, so files in
# /config never end up owned by root. Started as another user (compose `user:`), it runs
# as that user.
umask "${UMASK:-022}"
if [ "$(id -u)" = 0 ]; then
    exec setpriv --reuid="${PUID:-1000}" --regid="${PGID:-1000}" --clear-groups \
        /opt/rifferr/bin/rifferr "$@"
fi
exec /opt/rifferr/bin/rifferr "$@"
