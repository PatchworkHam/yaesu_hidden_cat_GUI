#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""External model profile loading, validation and model-specific data files."""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PROFILE_DIR = APP_DIR / "profiles"
PROFILES_PATH = PROFILE_DIR

# 所有受支持的 Yaesu 机型外部 FRAM 均为 32 KiB。
FRAM_ADDRESS_MIN = 0x0000
FRAM_ADDRESS_MAX = 0x7FFF

# CW 槽位（所有机型一致，内置默认值）。
BUILTIN_PROFILE_DEFAULTS = {
    "cw_messages": {"slots": 5, "max_chars": 50},
}


def get_rig_value(profile: dict | None, section: str, key: str, default=None):
    """Read an external profile value; missing/unknown model data never gets inferred."""
    if isinstance(profile, dict):
        value = profile.get(section, {})
        if isinstance(value, dict) and key in value and value[key] is not None:
            return value[key]
    return default


def effective_ranges(ts: int, exp: bool, profile: dict | None = None,
                     mode_bits: int | None = None):
    power = profile.get("power", {}) if isinstance(profile, dict) else {}
    if mode_bits is not None:
        mode_tables = power.get("mode_tables", {})
        if isinstance(mode_tables, dict):
            table = mode_tables.get(str(mode_bits), mode_tables.get(mode_bits))
            if table:
                return table, f"mode=0x{int(mode_bits):02X}"
    if exp:
        return power.get("exp_table", []), "EXP=1"
    tables = power.get("ts_tables", {})
    return tables.get(str(ts), tables.get(ts, [])), f"TS={ts}"


def pwr_bits_from_text(text: str, profile: dict | None = None) -> int:
    t = text.strip().upper()
    levels = get_rig_value(profile, "power", "levels", {})
    for label, bits in levels.items():
        if t == str(label).upper() or t.startswith(str(label).upper() + " (0X") or t == f"0X{int(bits):02X}":
            return int(bits)
    raise ValueError(f"Power level is not configured for this model: {text!r}")


def fmt_ranges(segments) -> str:
    """把 [(低, 高), ...] 格式化为 “低-高 / 低-高” 的 MHz 文本。"""
    return " / ".join(f"{lo:g}-{hi:g}" for lo, hi in segments)


def validate_profile(item: dict) -> None:
    """Validate safe structural invariants without inventing missing model values."""
    pid = str(item.get("id", "")).strip()
    if not pid or not re.fullmatch(r"[A-Za-z0-9_-]+", pid):
        raise ValueError("profile id must contain only letters, digits, underscore or hyphen")
    if not str(item.get("name", "")).strip():
        raise ValueError("profile name is required")
    serial_cfg = item.get("serial", {})
    if not isinstance(serial_cfg, dict):
        raise ValueError("serial must be an object")
    fram = item.get("fram", {})
    if not isinstance(fram, dict):
        raise ValueError("fram must be an object")
    sp_mode = fram.get("sp_mode", "pair")
    if sp_mode not in ("pair", "single_byte"):
        raise ValueError("fram.sp_mode must be pair or single_byte")
    fram_pair = fram.get("config_pair_addr")
    power_pair = item.get("power", {}).get("config_pair_addr") if isinstance(item.get("power"), dict) else None
    for label, value in (("fram.config_pair_addr", fram_pair),
                         ("power.config_pair_addr", power_pair)):
        if value is not None and (not isinstance(value, int) or not 0 <= value <= 0xFFFF):
            raise ValueError(f"{label} must be an integer 0..0xFFFF or null")
    if fram_pair is not None and power_pair is not None and fram_pair != power_pair:
        raise ValueError("power.config_pair_addr must match fram.config_pair_addr")
    for section, field in (("dumps", "e0_length"), ("dumps", "e8_length"),
                           ("settings_table", "length")):
        value = item.get(section, {}).get(field)
        if value is not None and (not isinstance(value, int) or value <= 0):
            raise ValueError(f"{section}.{field} must be a positive integer or null")
    for section in ("capabilities", "responses", "power", "settings_table", "dumps"):
        if section in item and not isinstance(item[section], dict):
            raise ValueError(f"{section} must be an object")
    power_cfg = item.get("power", {})
    if isinstance(power_cfg, dict):
        model = power_cfg.get("model", "bitfield")
        if model not in ("bitfield", "region_continuous", "region_slots"):
            raise ValueError("power.model must be bitfield, region_continuous or region_slots")
        if power_cfg.get("ac_write") is not None:
            _validate_ac_write(power_cfg.get("ac_write"), power_cfg.get("levels", {}))


def _validate_ac_write(ac, levels) -> None:
    """Validate an optional power-limit (AC) write block without inventing values.

    items/targets 全空表示“未配置”（模板占位就是这个形态），直接放行；
    只要填了其中一项就必须成套：条目要有 label 与 FRAM 地址，目标值与条目等长。
    """
    if not isinstance(ac, dict):
        raise ValueError("power.ac_write must be an object")
    items = ac.get("items")
    targets = ac.get("targets")
    if not items and not targets:
        return
    if not isinstance(items, list) or not items:
        raise ValueError("power.ac_write.items must be a non-empty list")
    for entry in items:
        if not isinstance(entry, dict):
            raise ValueError("each power.ac_write item must be an object")
        if not str(entry.get("label", "")).strip():
            raise ValueError("power.ac_write item label is required")
        try:
            addr = int(str(entry.get("addr", "")), 16)
        except ValueError:
            raise ValueError("power.ac_write item addr must be a FRAM hex address")
        if not 0 <= addr <= 0xFFFF:
            raise ValueError("power.ac_write item addr must be within 0x0000-0xFFFF")
    if not isinstance(targets, dict) or not targets:
        raise ValueError("power.ac_write.targets must be a non-empty object")
    level_labels = {str(k) for k in levels} if isinstance(levels, dict) else set()
    for label, values in targets.items():
        if level_labels and str(label) not in level_labels:
            raise ValueError(f"power.ac_write target {label!r} has no matching power level")
        if not isinstance(values, list) or len(values) != len(items):
            raise ValueError("power.ac_write target list length must match items")
        for value in values:
            if not isinstance(value, int) or not 0 <= value <= 0xFF:
                raise ValueError(f"power.ac_write target {value!r} is out of the 0-255 range")


def load_rig_profiles() -> dict:
    """Load all independent model JSON files from profiles/*.json."""
    profiles = []
    if PROFILE_DIR.exists():
        for path in sorted(PROFILE_DIR.glob("*.json")):
            try:
                with path.open(encoding="utf-8") as fp:
                    item = json.load(fp)
                if not isinstance(item, dict):
                    raise ValueError("profile root must be an object")
                for key, value in BUILTIN_PROFILE_DEFAULTS.items():
                    item.setdefault(key, json.loads(json.dumps(value)))
                validate_profile(item)
                profiles.append(item)
            except (OSError, ValueError) as exc:
                print(f"Warning: model profile {path.name} could not be loaded: {exc}", file=sys.stderr)
    profiles.sort(key=lambda item: item.get("name", item.get("id", "")))
    return {"format": "yaesu-hedden-cat-profiles", "version": 1, "profiles": profiles}


def save_rig_profiles(obj: dict) -> None:
    """Save each profile as an independent JSON file; never overwrite other models."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    for item in obj.get("profiles", []):
        validate_profile(item)   # 结构不合法的配置直接拒绝
        pid = str(item.get("id", "")).strip()
        path = PROFILE_DIR / f"{pid}.json"
        with path.open("w", encoding="utf-8") as fp:
            json.dump(item, fp, ensure_ascii=False, indent=2)
            fp.write("\n")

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
    """Load optional model-specific FRAM labels from the selected profile."""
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
            except Exception:
                continue
            rows.append(row)
    return rows


def load_service_items(profile: dict | None = None, variant: str | None = None) -> list[dict]:
    """Load optional model-specific service menu mapping.

    Some models ship more than one service table (for example FTX-1 has a
    195-item 100 W table and a 255-item 10 W table).  The variant selects the
    profile-declared data file; without a variant the default mapping is used.
    """
    data_key = "service_items"
    if variant:
        for item in (get_rig_value(profile, "service_menu", "variants", []) or []):
            if str(item.get("id", "")) == str(variant):
                data_key = str(item.get("data_key") or "service_items")
                break
    path = _profile_data_path(profile, data_key)
    if not path or not path.exists():
        return []
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as fp:
        for row in csv.DictReader(fp):
            # CSV 模板的默认值 null 表示“未填”，按空值处理
            for key, value in list(row.items()):
                if str(value).strip().lower() == "null":
                    row[key] = ""
            try:
                row["n"] = int(row["code_dec"])
                row["item_addr"] = int(row["item_fram"], 16)
                row["apply_addr"] = int(row["apply_fram"], 16)
            except Exception:
                continue
            band_text = str(row.get("band_mhz", "")).strip()
            try:
                row["band_mhz_f"] = float(band_text) if band_text else None
            except ValueError:
                row["band_mhz_f"] = None
            # Empty labels are deliberately shown as missing evidence, never invented.
            if not str(row.get("label", "")).strip():
                row["label"] = "标签未提供"
            rows.append(row)
    return rows


