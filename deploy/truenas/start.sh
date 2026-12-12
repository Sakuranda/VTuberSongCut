#!/bin/sh
# Run as the service account, directly or once per minute from crontab.
set -eu
umask 077
base="$HOME/songcut"
cd "$base"
mkdir -p run cache data
[ ! -e run/disabled ] || exit 0
exec 9>>run/studio.lock
flock -n -E 75 9 || {
    status=$?
    [ "$status" -eq 75 ] && exit 0
    exit "$status"
}

export PATH="$base/.venv/bin:$base/bin:$PATH"
export PYTHONPATH="$base/app/services/studio"
export PYTHONUNBUFFERED=1
export XDG_CACHE_HOME="$base/cache"
export SONGCUT_ROOT="$base/app"
export SONGCUT_DATA="$base/data"
. ./service.env
if [ "${SONGCUT_SERVER:-0}" = 1 ] && [ "${SONGCUT_TRUSTED_LAN:-0}" = 1 ]; then
    unset SONGCUT_SERVER_USERNAME SONGCUT_SERVER_PASSWORD
fi

# Only the detached shell keeps fd 9. FFmpeg, model workers and Codex must
# never keep the lock after the API exits. The PID belongs to the actual API.
nohup setsid sh -c '
    umask 077
    rm -f run/studio.pid
    .venv/bin/python -m studio.api 9>&- &
    pid=$!
    printf "%s\n" "$pid" > run/studio.pid
    wait "$pid"
    status=$?
    rm -f run/studio.pid
    exit "$status"
' </dev/null >>run/studio.log 2>&1 &
