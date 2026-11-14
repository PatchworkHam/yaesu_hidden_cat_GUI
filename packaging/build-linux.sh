#!/usr/bin/env bash
# Build the Linux onefile executable into dist/.
#
# Everything the build downloads or caches (virtualenv, pip cache, PyInstaller
# cache and intermediates) stays inside the project's build/ directory.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
VENV="${VENV:-$BUILD/venv-linux}"

export PIP_CACHE_DIR="$BUILD/pip-cache"
export PYINSTALLER_CONFIG_DIR="$BUILD/pyinstaller"
export TMPDIR="$BUILD/tmp"
mkdir -p "$BUILD" "$PIP_CACHE_DIR" "$PYINSTALLER_CONFIG_DIR" "$TMPDIR"

PY="${PYTHON:-python3}"
if [ ! -x "$VENV/bin/python" ]; then
    "$PY" -m venv "$VENV"
    "$VENV/bin/python" -m pip install -q --upgrade pip
    "$VENV/bin/python" -m pip install -q pyinstaller pyserial
fi

"$VENV/bin/python" -m PyInstaller --noconfirm --clean \
    --distpath "$ROOT/dist" --workpath "$BUILD/pyinstaller-work" \
    "$ROOT/packaging/yaesu_hedden_cat.spec"

# Some _tkinter builds link BLT; fail instead of producing a binary that only
# works on the build machine.
TKEXT="$("$VENV/bin/python" -c 'import _tkinter; print(_tkinter.__file__)')"
if grep -aq libBLT "$TKEXT" && ! "$VENV/bin/python" -m PyInstaller.utils.cliutils.archive_viewer \
        -l "$ROOT/dist/yaesu-hedden-cat" | grep -q libBLT; then
    echo "error: libBLT is required by _tkinter but missing from the archive" >&2
    exit 1
fi

echo "built: $ROOT/dist/yaesu-hedden-cat"
