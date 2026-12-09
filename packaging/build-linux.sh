#!/usr/bin/env bash
# Build the Linux executable with Nuitka (Python -> C -> native binary).

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
VENV="${VENV:-$BUILD/venv-linux}"
DIST="$ROOT/dist"

export PIP_CACHE_DIR="$BUILD/pip-cache"
export NUITKA_CACHE_DIR="$BUILD/nuitka-cache"
export TMPDIR="$BUILD/tmp"
mkdir -p "$BUILD" "$PIP_CACHE_DIR" "$NUITKA_CACHE_DIR" "$TMPDIR" "$DIST"

PY="${PYTHON:-python3}"
if [ ! -x "$VENV/bin/python" ]; then
    "$PY" -m venv "$VENV"
    "$VENV/bin/python" -m pip install -q --upgrade pip
fi
"$VENV/bin/python" -m pip install -q nuitka patchelf zstandard pyserial


UNUSED=(
    asyncio concurrent multiprocessing decimal doctest lib2to3 pydoc pydoc_data
    unittest test distutils ensurepip setuptools pkg_resources pip venv sqlite3
    ssl _ssl hashlib _hashlib hmac secrets bz2 _bz2 lzma _lzma
    email http xml xmlrpc
    _aix_support _osx_support antigravity this idlelib turtle turtledemo
    tkinter.test tkinter.tix tkinter.dnd curses dbm cgi cgitb sndhdr imghdr
    xdrlib plistlib sunau aifc wave chunk mailbox mailcap ftplib imaplib
    poplib smtplib nntplib telnetlib pdb bdb profile pstats timeit trace
    pickletools pickle _pyio difflib tarfile configparser dataclasses
)
EXCLUDE_ARGS=()
for mod in "${UNUSED[@]}"; do
    EXCLUDE_ARGS+=("--nofollow-import-to=$mod")
done

export PATH="$VENV/bin:$PATH"

"$VENV/bin/python" -m nuitka \
    --onefile \
    --enable-plugin=tk-inter \
    --include-data-dir="$ROOT/src/radio_cat/profiles=radio_cat/profiles" \
    --include-data-dir="$ROOT/src/radio_cat/data=radio_cat/data" \
    --include-data-dir="$ROOT/src/radio_cat/lang=radio_cat/lang" \
    "${EXCLUDE_ARGS[@]}" \
    --python-flag=-OO \
    --lto=yes \
    --assume-yes-for-downloads \
    --remove-output \
    --output-dir="$DIST" \
    --output-filename=yaesu-hidden-cat \
    "$ROOT/src/main.py"

echo "built: $DIST/yaesu-hidden-cat"
