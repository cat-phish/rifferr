#!/bin/sh
# `rifferr` in the image (PACKAGING-8). Started as root (the entrypoint, or
# `docker exec -it rifferr rifferr passwd`), it drops to PUID/PGID first, so files in
# /config never end up owned by root. Started as another user (compose `user:`), it runs
# as that user.
umask "${UMASK:-022}"
if [ "$(id -u)" = 0 ]; then
    . /usr/local/lib/rifferr/ids.sh
    # Staying root needs no switch (and setpriv --clear-groups needs CAP_SETGID).
    [ "$PUID:$PGID" = 0:0 ] && exec /opt/rifferr/bin/rifferr "$@"
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups \
        /opt/rifferr/bin/rifferr "$@"
fi
exec /opt/rifferr/bin/rifferr "$@"
