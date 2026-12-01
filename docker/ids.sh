# Sourced by entrypoint.sh and rifferr.sh: default PUID/PGID (PACKAGING-14).
# Rootless Docker/Podman maps container root to the host user who runs Docker, so 0 keeps
# files theirs there; any other uid would map to an unnamed subordinate uid on the host.
if [ -z "${PUID:-}" ] || [ -z "${PGID:-}" ]; then
    read -r _ rifferr_host_root _ </proc/self/uid_map
    if [ "$rifferr_host_root" = 0 ]; then rifferr_default_id=1000; else rifferr_default_id=0; fi
    PUID="${PUID:-$rifferr_default_id}"
    PGID="${PGID:-$rifferr_default_id}"
    export PUID PGID
fi
