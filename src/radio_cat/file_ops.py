#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backup/restore and filesystem-oriented operations, separate from UI and CAT transport."""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from .core import (
    BACKUP_FORMAT, BACKUP_VERSION, CatError, HiddenCat,
    FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX,
    get_rig_value,
)



def load_json(path) -> dict:
    """Read a UTF-8 JSON file with a context-managed file handle."""
    with open(path, "r", encoding="utf-8") as fp:
        value = json.load(fp)
    if not isinstance(value, dict):
        raise ValueError("JSON root must be an object")
    return value


def save_json(path, value: dict, *, indent: int = 2) -> None:
    """Atomically write a UTF-8 JSON object."""
    target = Path(path)
    temp = target.with_name(target.name + ".tmp")
    try:
        with open(temp, "w", encoding="utf-8", newline="\n") as fp:
            json.dump(value, fp, ensure_ascii=False, indent=indent)
            fp.write("\n")
        os.replace(temp, target)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def load_bytes(path) -> bytes:
    with open(path, "rb") as fp:
        return fp.read()


def save_bytes(path, value: bytes) -> None:
    target = Path(path)
    temp = target.with_name(target.name + ".tmp")
    try:
        with open(temp, "wb") as fp:
            fp.write(value)
        os.replace(temp, target)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


# 外部 FRAM 导出使用 TI-TXT：@地址 + 十六进制字节 + q，地址随文件保存。
FRAM_TI_TXT_LINE = 16


def pack_fram_ti_txt(known: bytearray, data: bytearray,
                     line_bytes: int = FRAM_TI_TXT_LINE) -> str:
    """把已知字节按连续区间打包为 TI-TXT 文本。"""
    if len(known) != len(data):
        raise ValueError("TI-TXT 打包要求 known 与 data 长度一致")
    runs, start = [], None
    for addr, flag in enumerate(known):
        if flag and start is None:
            start = addr
        elif not flag and start is not None:
            runs.append((start, addr))
            start = None
    if start is not None:
        runs.append((start, len(known)))
    lines = []
    for lo, hi in runs:
        lines.append(f"@{lo:04X}")
        for off in range(lo, hi, line_bytes):
            chunk = data[off:min(off + line_bytes, hi)]
            lines.append(" ".join(f"{b:02X}" for b in chunk))
    lines.append("q")
    return "\n".join(lines) + "\n"


def parse_fram_ti_txt(text: str) -> list[tuple[int, bytes]]:
    """解析 TI-TXT，返回 (地址, 数据) 区间列表。"""
    text = str(text).lstrip("\ufeff")
    runs, current, buf = [], None, bytearray()

    def flush():
        if current is None:
            return
        if not buf:
            raise ValueError(f"@0x{current:04X} 段没有数据")
        if current + len(buf) - 1 > FRAM_ADDRESS_MAX:
            raise ValueError(f"@0x{current:04X} 段超出 FRAM 范围")
        runs.append((current, bytes(buf)))

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.lower() == "q":
            break
        if line.startswith("@"):
            flush()
            value = line[1:].strip()
            if not value or any(c not in "0123456789ABCDEFabcdef" for c in value):
                raise ValueError(f"无效的 TI-TXT 地址行: {raw!r}")
            current = int(value, 16)
            if current > FRAM_ADDRESS_MAX:
                raise ValueError(f"地址超出 FRAM 范围: 0x{current:04X}")
            buf = bytearray()
            continue
        if current is None:
            raise ValueError("TI-TXT 数据前缺少 @ 地址行")
        for token in line.split():
            if len(token) != 2 or any(c not in "0123456789ABCDEFabcdef" for c in token):
                raise ValueError(f"无效的 TI-TXT 字节: {token!r}")
            buf.append(int(token, 16))
    flush()
    if not runs:
        raise ValueError("TI-TXT 中没有数据")
    return runs


def _iso_now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def make_backup(cat: HiddenCat, opts: dict, progress=None, cancel=None) -> dict:
    """按 opts 采集数据并返回备份字典。opts 键见 GUI。"""
    data = {}
    steps = []
    if opts.get("ve"):
        steps.append("ve")
    if opts.get("fd"):
        steps.append("fd")
    if opts.get("kt"):
        steps.append("kt")
    if opts.get("pe"):
        steps.append("pe")
    if opts.get("table"):
        steps.append("table")
    if opts.get("e0"):
        steps.append("e0")
    if opts.get("e8"):
        steps.append("e8")
    if opts.get("jp"):
        steps.append("jp")
    if opts.get("mem"):
        steps.append("mem")
    if opts.get("spard"):
        steps.append("spard")

    total = len(steps) or 1
    if not steps:
        data["backup"] = {"error": "No backup sections selected"}
    for si, s in enumerate(steps):
        if cancel is not None and cancel.is_set():
            raise CatError("已取消")
        if progress:
            progress(si, total, f"采集 {s} …")

        if s == "ve":
            try:
                r = cat.ve()
                data["ve"] = {"raw_hex": r.hex(),
                              "text": r.decode("latin-1")}
            except CatError as e:
                data["ve"] = {"error": str(e)}

        elif s == "fd":
            fd = {}
            for x in (0, 1, 2):
                try:
                    r = cat.fd_read(x)
                    fd[str(x)] = {"raw_hex": r.hex()}
                except CatError as e:
                    fd[str(x)] = {"error": str(e)}
            data["fd"] = fd

        elif s == "kt":
            try:
                data["kt"] = {"raw_hex": cat.kt_read().hex()}
            except CatError as e:
                data["kt"] = {"error": str(e)}

        elif s == "pe":
            pe = {}
            positions = get_rig_value(cat.profile, "pe_calibration", "selector_positions", None)
            if positions:
                ranges = [[int(v) for v in pos] for pos in positions]
            else:
                selectors = [int(v) for v in get_rig_value(cat.profile, "pe_calibration", "selectors", [])]
                ranges = [selectors, selectors, selectors]
            for s0 in ranges[0]:
                for s1 in ranges[1]:
                    for m in ranges[2]:
                        key = f"{s0}{s1}{m}"
                        try:
                            r = cat.pe_read(int(s0), int(s1), int(m))
                            pe[key] = {"raw_hex": r.hex()} if r else {"ok": False}
                        except CatError as e:
                            pe[key] = {"error": str(e)}
            data["pe"] = pe

        elif s == "table":
            try:
                tb = cat.read_settings_table(
                    progress=(lambda a, b: progress(si, total, f"设置表 {a}/{b}", a, b)
                              if progress else None),
                    cancel=cancel)
                data["settings_table"] = {
                    "base": (f"0x{get_rig_value(cat.profile, 'settings_table', 'base_addr'):04X}"
                             if get_rig_value(cat.profile, "settings_table", "base_addr") is not None else None),
                    "start_addr": (f"0x{get_rig_value(cat.profile, 'settings_table', 'start_addr'):04X}"
                                   if get_rig_value(cat.profile, "settings_table", "start_addr") is not None else None),
                    "end_addr": (f"0x{get_rig_value(cat.profile, 'settings_table', 'end_addr'):04X}"
                                 if get_rig_value(cat.profile, "settings_table", "end_addr") is not None else None),
                    "bytes": len(tb),
                    "hex": tb.hex(),
                }
            except CatError as e:
                data["settings_table"] = {"error": str(e)}

        elif s == "spard":
            try:
                r = cat.spa_rd()
                data["spard"] = {"raw_hex": r.hex(), "len": len(r)}
            except CatError as e:
                data["spard"] = {"error": str(e)}

        elif s == "e0":
            try:
                r = cat.e0()
                data["e0"] = {"len": len(r), "hex": r.hex()}
            except CatError as e:
                data["e0"] = {"error": str(e)}

        elif s == "e8":
            try:
                r = cat.e8()
                data["e8"] = {"len": len(r), "hex": r.hex()}
            except CatError as e:
                data["e8"] = {"error": str(e)}

        elif s == "jp":
            try:
                data["jp"] = {"raw_hex": cat.jp_read().hex()}
            except CatError as e:
                data["jp"] = {"error": str(e)}

        elif s == "mem":
            start = opts.get("mem_start", FRAM_ADDRESS_MIN)
            end = opts.get("mem_end", FRAM_ADDRESS_MAX)
            try:
                mb = cat.read_fram(
                    start, end, cancel=cancel, strict=True,
                    progress=(lambda a, b: progress(si, total, f"外部 FRAM {a}/{b}", a, b)
                              if progress else None))
                data["mem"] = {
                    "space": "external_fram",
                    "start": f"0x{start:04X}", "end": f"0x{end:04X}",
                    "bytes": len(mb), "hex": mb.hex(),
                }
            except Exception as e:
                data["mem"] = {"error": str(e)}

    errors = []
    def collect_errors(prefix, value):
        if isinstance(value, dict):
            if "error" in value:
                errors.append(f"{prefix}: {value['error']}")
            elif value.get("ok") is False:
                errors.append(f"{prefix}: device reported unsupported/negative response")
            else:
                for key, child in value.items():
                    collect_errors(f"{prefix}.{key}" if prefix else str(key), child)
    collect_errors("", data)
    return {
        "format": BACKUP_FORMAT,
        "format_version": BACKUP_VERSION,
        "created": _iso_now(),
        "model": {
            "id": cat.profile.get("id"),
            "name": cat.profile.get("name"),
            "firmware": (data.get("ve", {}) or {}).get("text")
                        if isinstance(data.get("ve"), dict) else None,
        },
        "complete": not errors,
        "scope": opts.get("scope", "selected_sections"),
        "sections": list(steps),
        "errors": errors,
        "transport": {"port": cat.link.port, "baud": cat.link.baud},
        "data": data,
    }


def restore_table(cat: HiddenCat, table: bytes, progress=None, cancel=None,
                  verify=True) -> int:
    """按当前机型配置长度逐字节写回设置表(SPw)，返回写入字节数。"""
    start = get_rig_value(cat.profile, "settings_table", "start_addr")
    expected_len = get_rig_value(cat.profile, "settings_table", "length")
    if start is None or expected_len is None:
        raise CatError("当前机型未配置可恢复的设置表")
    if len(table) != int(expected_len):
        raise ValueError(f"设置表长度必须为 {expected_len} 字节，收到 {len(table)}")
    start = int(start)
    total = len(table)
    for i, addr in enumerate(range(start, start + total)):
        if cancel is not None and cancel.is_set():
            raise CatError("已取消")
        cat.spw_table(addr, table[i])
        if progress and (i % 8 == 0 or i == total - 1):
            progress(i + 1, total)
    if verify:
        back = cat.read_settings_table(cancel=cancel)
        if back != table:
            bad = [i for i in range(total) if back[i] != table[i]]
            raise CatError(f"写回校验失败，{len(bad)} 处不一致，例如偏移 {bad[:8]}")
    return total


def restore_fram(cat: HiddenCat, start: int, mem: bytes, progress=None, cancel=None,
                 verify: bool = True) -> int:
    """按机型 SP 宽度写回外部 FRAM，并按字节回读校验。"""
    if not mem:
        raise ValueError("FRAM 恢复数据不能为空")
    cat.write_fram(start, mem, progress=progress, cancel=cancel)
    if verify:
        back = cat.read_fram(start, start + len(mem) - 1, cancel=cancel, strict=True)
        if back != mem:
            bad = [i for i, (expected, actual) in enumerate(zip(mem, back)) if expected != actual]
            raise CatError(f"FRAM 写回校验失败，{len(bad)} 处不一致，例如偏移 {bad[:8]}")
    return len(mem)


