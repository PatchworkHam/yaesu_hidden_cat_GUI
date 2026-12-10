#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多语言支持。"""
from __future__ import annotations

import json
import locale
import os
import threading
from pathlib import Path

LANG_DIR = Path(__file__).resolve().parent / "lang"
LANGUAGES: tuple[str, ...] = ()
LANGUAGE = "en"

_lock = threading.RLock()
_current: dict[str, str] = {}
_fallback: dict[str, str] | None = None


class _TrStr(str):
    """附带 i18n 键的字符串，用于界面切换语言时精确重译。"""
    __slots__ = ("i18n_key",)

    def __new__(cls, value: str, key: str):
        obj = super().__new__(cls, value)
        obj.i18n_key = key
        return obj

    def __getnewargs__(self):
        # 保留 str 子类的 copy/pickle 能力（否则缺少构造参数会抛 TypeError）。
        return (str(self), self.i18n_key)


def _flatten(data: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in data.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            out.update(_flatten(value, name))
        elif isinstance(value, str):
            out[name] = value
    return out


def _load(name: str) -> dict[str, str]:
    try:
        data = json.loads((LANG_DIR / f"{name}.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return _flatten(data) if isinstance(data, dict) else {}


def _system_language() -> str:
    tag = ""
    try:
        value = locale.getlocale()
        if value and value[0]:
            tag = value[0]
    except Exception:
        pass
    if not tag:
        tag = os.environ.get("LC_ALL") or os.environ.get("LANG") or ""
    text = str(tag).lower()
    if text.startswith("zh") or "chinese" in text:
        return "zh_CN" if (LANG_DIR / "zh_CN.json").exists() else "en"
    return "en"


def init() -> str:
    global LANGUAGES
    LANGUAGES = tuple(sorted(path.stem for path in LANG_DIR.glob("*.json")))
    name = _system_language()
    if name not in LANGUAGES:
        name = "en" if "en" in LANGUAGES else (LANGUAGES[0] if LANGUAGES else "en")
    return set_language(name)


def set_language(name: str) -> str:
    global LANGUAGE, _current, _fallback
    with _lock:
        if name not in LANGUAGES:
            name = "en" if "en" in LANGUAGES else (LANGUAGES[0] if LANGUAGES else "en")
        _current = _load(name)
        _fallback = None
        LANGUAGE = name
    return LANGUAGE


def _ensure_fallback() -> dict[str, str]:
    global _fallback
    with _lock:
        if _fallback is None:
            _fallback = _current if LANGUAGE == "en" else _load("en")
        return _fallback


def tr(key: str) -> str:
    if not isinstance(key, str):
        return key
    if key.startswith("$"):
        key = key[1:]
    with _lock:
        value = _current.get(key)
        if value is None:
            fallback = _ensure_fallback()
            value = fallback.get(key) if fallback else None
    return _TrStr(value if value is not None else key, key)
