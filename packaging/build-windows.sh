#!/usr/bin/env bash
# Build the Windows executable on Linux through Wine using Nuitka.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"
PREFIX="${WINEPREFIX:-$BUILD/wineprefix}"
PYVER="${PYVER:-3.12.10}"
PYDIR='C:\Python312'

export WINEPREFIX="$PREFIX"
export WINEARCH=win64
export WINEDEBUG="${WINEDEBUG:--all}"
export TMPDIR="$BUILD/tmp"
mkdir -p "$BUILD/windows" "$TMPDIR"

if ! command -v wine >/dev/null 2>&1 || ! command -v winepath >/dev/null 2>&1; then
    echo "error: wine/winepath not found" >&2
    exit 1
fi

# Reuse the downloaded installer when it is already in build/windows/.
INST="$BUILD/windows/python-$PYVER-amd64.exe"
if [ ! -f "$INST" ]; then
    curl -sSL -o "$INST" \
        "https://www.python.org/ftp/python/$PYVER/python-$PYVER-amd64.exe"
fi

if [ ! -f "$PREFIX/drive_c/Python312/python.exe" ]; then
    wine "$INST" /quiet InstallAllUsers=0 "TargetDir=$PYDIR" \
        Include_tcltk=1 Include_pip=1 Include_test=0 PrependPath=0 Shortcuts=0
fi

# Wine 9 的 kernel32 未实现 CopyFile2；CPython 3.12 的 shutil.copy2 会直接调用它，
# 导致 pip 在准备构建元数据时被 abort。写一个 sitecustomize 隐藏该符号，
# 让 shutil 回退到 CopyFileW。放在 stdlib 目录，隔离的构建环境也会加载。
SITE_CUSTOM="$PREFIX/drive_c/Python312/Lib/sitecustomize.py"
if ! grep -q "wine-copyfile2-shim" "$SITE_CUSTOM" 2>/dev/null; then
    mkdir -p "$(dirname "$SITE_CUSTOM")"
    cat >> "$SITE_CUSTOM" <<'EOS'
# wine-copyfile2-shim
try:
    import _winapi
    if hasattr(_winapi, "CopyFile2"):
        del _winapi.CopyFile2
except Exception:
    pass
EOS
fi

# 有些子进程带 -S 启动，不会加载 sitecustomize；直接改 shutil.copy2 的条件，
# 让它走 CopyFileW 回退路径。
SHUTIL="$PREFIX/drive_c/Python312/Lib/shutil.py"
if ! grep -q "wine-copyfile2-shim" "$SHUTIL" 2>/dev/null; then
    sed -i 's/if hasattr(_winapi, "CopyFile2"):/if False:  # wine-copyfile2-shim/' "$SHUTIL"
fi
grep -q "wine-copyfile2-shim" "$SHUTIL" || {
    echo "error: 无法为 Wine 应用 CopyFile2 兼容补丁" >&2
    exit 1
}

if ! wine "$PYDIR\\python.exe" -c "import nuitka" >/dev/null 2>&1; then
    # --no-build-isolation 避免 pip 在临时隔离环境里再起一个解释器；
    # setuptools/wheel 先装好，Nuitka 直接从源码安装。
    wine "$PYDIR\\python.exe" -m pip install -q --no-warn-script-location \
        setuptools wheel
    wine "$PYDIR\\python.exe" -m pip install -q --no-warn-script-location \
        --no-build-isolation nuitka zstandard pyserial
fi

# Wine 给出的 Windows 路径按 ANSI 代码页编码，项目路径含中文时会被转成乱码，
# Nuitka 找不到源目录。构建统一放在纯 ASCII 的临时目录，产物再复制回 dist/。
STAGE="${WIN_STAGE:-/tmp/yhc-win-stage}"
rm -rf "$STAGE"
mkdir -p "$STAGE"
rsync -a --exclude .git --exclude build --exclude dist \
    --exclude __pycache__ --exclude '*backup*.json' "$ROOT/" "$STAGE/"

STAGE_WIN="$(winepath -w "$STAGE")"
STAGE_SRC="$(winepath -w "$STAGE/src")"
PROFILES_WIN="$(winepath -w "$STAGE/src/radio_cat/profiles")"
DATA_WIN="$(winepath -w "$STAGE/src/radio_cat/data")"
LANG_WIN="$(winepath -w "$STAGE/src/radio_cat/lang")"

EXCLUDES=(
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
for mod in "${EXCLUDES[@]}"; do
    EXCLUDE_ARGS+=("--nofollow-import-to=$mod")
done

wine "$PYDIR\\python.exe" -m nuitka \
    --onefile \
    --mingw64 \
    --enable-plugin=tk-inter \
    --include-data-dir="$PROFILES_WIN=radio_cat/profiles" \
    --include-data-dir="$DATA_WIN=radio_cat/data" \
    --include-data-dir="$LANG_WIN=radio_cat/lang" \
    "${EXCLUDE_ARGS[@]}" \
    --python-flag=-OO \
    --lto=yes \
    --experimental=force-dependencies-pefile \
    --assume-yes-for-downloads \
    --remove-output \
    --windows-console-mode=force \
    --output-dir="$STAGE_WIN\\dist" \
    --output-filename=yaesu-hidden-cat \
    --company-name="patchWorkHAM" \
    --product-name="Yaesu hidden CAT" \
    --file-version="2.0" \
    --product-version="2.0" \
    "$STAGE_SRC\\main.py"

mkdir -p "$ROOT/dist"
cp "$STAGE/dist/yaesu-hidden-cat.exe" "$ROOT/dist/"
rm -rf "$STAGE"
echo "built: $ROOT/dist/yaesu-hidden-cat.exe"
