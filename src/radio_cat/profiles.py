#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""机型配置加载与数据文件读取。配置内容由 JSON 负责，代码不做结构校验。"""
from __future__ import annotations

import copy
import csv
import json
import sys
from pathlib import Path

from . import i18n

APP_DIR = Path(__file__).resolve().parent
PROFILE_DIR = APP_DIR / "profiles"

# 所有受支持的 Yaesu 机型外部 FRAM 均为 32 KiB（至少可用部分小于等于32 KiB）。
FRAM_ADDRESS_MIN = 0x0000
FRAM_ADDRESS_MAX = 0x7FFF

BUILTIN_PROFILE_DEFAULTS = {
    "cw_messages": {"slots": 5, "max_chars": 50},
}


def _localize(value):
    if isinstance(value, str):
        return i18n.tr(value) if value.startswith("$") else value
    if isinstance(value, list):
        return [_localize(item) for item in value]
    if isinstance(value, dict):
        return {key: _localize(item) for key, item in value.items()}
    return value


def get_rig_value(profile: dict | None, section: str, key: str, default=None):
    if isinstance(profile, dict):
        value = profile.get(section, {})
        if isinstance(value, dict) and value.get(key) is not None:
            return value[key]
    return default


def get_submodules(profile: dict | None) -> list[dict]:
    items = profile.get("submodules") if isinstance(profile, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def effective_ranges(ts: int, exp: bool, profile: dict | None = None,
                     mode_bits: int | None = None):
    power = profile.get("power", {}) if isinstance(profile, dict) else {}
    if mode_bits is not None:
        table = (power.get("mode_tables") or {}).get(str(mode_bits))
        if table:
            return table, f"mode=0x{int(mode_bits):02X}"
    if exp:
        return power.get("exp_table", []), "EXP=1"
    tables = power.get("ts_tables", {})
    return tables.get(str(ts), []), f"TS={ts}"


def pwr_bits_from_text(text: str, profile: dict | None = None) -> int:
    t = text.strip().upper()
    for label, bits in (get_rig_value(profile, "power", "levels", {}) or {}).items():
        if t == str(label).upper() or t == f"0X{int(bits):02X}":
            return int(bits)
    raise ValueError(i18n.tr('profile.unconfigured_power_level_0').format(repr(text)))


def fmt_ranges(segments) -> str:
    return " / ".join(f"{lo:g}-{hi:g}" for lo, hi in segments)


def load_rig_profiles() -> dict:
    profiles = []
    if PROFILE_DIR.exists():
        for path in sorted(PROFILE_DIR.glob("*.json")):
            try:
                item = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(item, dict):
                    raise ValueError(i18n.tr('profile.configuration_root_must_be_an_object'))
                item = _localize(item)
                for key, value in BUILTIN_PROFILE_DEFAULTS.items():
                    item.setdefault(key, copy.deepcopy(value))
                profiles.append(item)
            except (OSError, ValueError) as exc:
                print(i18n.tr('profile.warning_failed_to_load_config_0_1').format(path.name, exc), file=sys.stderr)
    profiles.sort(key=lambda item: item.get("name", item.get("id", "")))
    return {"format": "yaesu-hidden-cat-profiles", "version": 1, "profiles": profiles}


def _profile_data_path(profile: dict | None, key: str):
    rel = get_rig_value(profile, "data_files", key)
    if not rel:
        return None
    path = (APP_DIR / rel).resolve()
    try:
        path.relative_to(APP_DIR.resolve())
    except ValueError:
        return None
    return path


def load_fram_regions(profile: dict | None = None) -> list[dict]:
    path = _profile_data_path(profile, "fram_map")
    if not path or not path.exists():
        return []
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as fp:
        for row in csv.DictReader(fp):
            try:
                row["start_i"] = int(row["start"], 16)
                row["end_i"] = int(row["end"], 16)
                row["size_i"] = int(row["size"])
            except (KeyError, ValueError):
                continue
            rows.append(_localize(row))
    return rows


def load_service_items(profile: dict | None = None, variant: str | None = None) -> list[dict]:
    data_key = "service_items"
    for item in (get_rig_value(profile, "service_menu", "variants", []) or []):
        if variant and str(item.get("id", "")) == str(variant):
            data_key = str(item.get("data_key") or data_key)
            break
    path = _profile_data_path(profile, data_key)
    if not path or not path.exists():
        return []
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as fp:
        for row in csv.DictReader(fp):
            for key, value in list(row.items()):
                if str(value).strip().lower() == "null":
                    row[key] = ""
            try:
                row["n"] = int(row["code_dec"])
                row["item_addr"] = int(row["item_fram"], 16)
            except (KeyError, ValueError):
                continue
            band = str(row.get("band_mhz", "")).strip()
            row["band_mhz_f"] = float(band) if band else None
            row["label"] = str(row.get("label", "")).strip() or i18n.tr('profile.label_not_provided')
            rows.append(_localize(row))
    return rows
