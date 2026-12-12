#!/bin/sh
# Validate and register an existing AutoSlicer checkpoint. Never rewrite service.env.
set -eu
umask 077
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: $0 CHECKPOINT [NAME]" >&2
    exit 2
fi
case "$1" in
    /*) checkpoint=$1 ;;
    *) checkpoint=$PWD/$1 ;;
esac
base="$HOME/songcut"
cd "$base"
export PATH="$base/.venv/bin:$base/bin:$PATH"
export PYTHONPATH="$base/app/services/studio"
export XDG_CACHE_HOME="$base/cache"
export SONGCUT_ROOT="$base/app"
export SONGCUT_DATA="$base/data"
. ./service.env
exec .venv/bin/python - "$checkpoint" "${2:-}" <<'PY'
from pathlib import Path
import sys

from studio.config import Settings
from studio.model_library import ModelLibrary
from studio.store import Store

settings = Settings.load()
library = ModelLibrary(settings, Store(settings.data / "studio.sqlite3"))
source = Path(sys.argv[1])
model = library.register_file(source, sys.argv[2] or source.stem)
print(model.id)
PY
