#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""备份/恢复与文件操作，不依赖界面与 CAT 传输层。"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from . import i18n
from .core import BACKUP_FORMAT, BACKUP_VERSION
from .profiles import FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX, get_rig_value
from .transport import CatError, HiddenCat



def load_json(path) -> dict:
    with open(path, "r", encoding="utf-8") as fp:
        value = json.load(fp)
    if not isinstance(value, dict):
        raise ValueError(i18n.tr("file.json_root_must_be_an_object"))
    return value


def _atomic_write(path, data, mode: str) -> None:
    target = Path(path)
    temp = target.with_name(target.name + ".tmp")
    try:
        with open(temp, mode, encoding=None if "b" in mode else "utf-8",
                  newline=None if "b" in mode else "\n") as fp:
            fp.write(data)
        os.replace(temp, target)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_json(path, value: dict, *, indent: int = 2) -> None:
    _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=indent) + "\n", "w")


def load_bytes(path) -> bytes:
    with open(path, "rb") as fp:
        return fp.read()


def save_bytes(path, value: bytes) -> None:
    _atomic_write(path, value, "wb")


# 外部 FRAM 导出使用 TI-TXT：@地址 + 十六进制字节 + q，地址随文件保存。
FRAM_TI_TXT_LINE = 16


def pack_fram_ti_txt(known: bytearray, data: bytearray,
                     line_bytes: int = FRAM_TI_TXT_LINE) -> str:
    if len(known) != len(data):
        raise ValueError(i18n.tr('file.ti_txt_packing_requires_known_and_data_to_have_t'))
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
    text = str(text).lstrip("\ufeff")
    runs, current, buf = [], None, bytearray()

    def flush():
        if current is None:
            return
        if not buf:
            raise ValueError(i18n.tr('file.segment_0x_0_has_no_data').format(format(current, '04X')))
        if current + len(buf) - 1 > FRAM_ADDRESS_MAX:
            raise ValueError(i18n.tr('file.segment_0x_0_is_outside_the_fram_range').format(format(current, '04X')))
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
                raise ValueError(i18n.tr('file.invalid_ti_txt_address_line_0').format(repr(raw)))
            current = int(value, 16)
            if current > FRAM_ADDRESS_MAX:
                raise ValueError(i18n.tr('file.address_outside_the_fram_range_0x_0').format(format(current, '04X')))
            buf = bytearray()
            continue
        if current is None:
            raise ValueError(i18n.tr('file.ti_txt_data_is_missing_a_preceding_address_line'))
        for token in line.split():
            if len(token) != 2 or any(c not in "0123456789ABCDEFabcdef" for c in token):
                raise ValueError(i18n.tr('file.invalid_ti_txt_byte_0').format(repr(token)))
            buf.append(int(token, 16))
    flush()
    if not runs:
        raise ValueError(i18n.tr('file.ti_txt_contains_no_data'))
    return runs


def _iso_now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def make_backup(cat: HiddenCat, opts: dict, progress=None, cancel=None) -> dict:
    data = {}
    steps = [k for k in ("ve", "fd", "kt", "pe", "table", "e0", "e8", "jp", "mem", "spard")
             if opts.get(k)]
    total = len(steps) or 1
    if not steps:
        data["backup"] = {"error": i18n.tr("file.no_backup_sections_selected")}
    for si, s in enumerate(steps):
        if cancel is not None and cancel.is_set():
            raise CatError(i18n.tr('file.cancelled'))
        if progress:
            progress(si, total, i18n.tr('file.collecting_0').format(s))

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
                start = get_rig_value(cat.profile, "settings_table", "start_addr")
                end = get_rig_value(cat.profile, "settings_table", "end_addr")
                if start is None or end is None:
                    raise CatError(i18n.tr('file.this_model_profile_has_no_settings_table_fram_ra'))
                tb = cat.read_fram(
                    int(start), int(end),
                    progress=(lambda a, b: progress(si, total, i18n.tr('file.settings_table_0_1').format(a, b), a, b)
                              if progress else None),
                    cancel=cancel, strict=True)
                data["settings_table"] = {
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
                    progress=(lambda a, b: progress(si, total, i18n.tr('file.external_fram_0_1').format(a, b), a, b)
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
                errors.append(i18n.tr("file.device_reported_unsupported_negative_respons").format(prefix))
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


def _restore(cat: HiddenCat, start: int, data: bytes, progress, cancel,
             verify: bool | None) -> int:
    cat.write_fram(start, data, progress=progress, cancel=cancel)
    if verify is None:
        verify = cat._sp_mode() == "single_byte"
    if verify:
        back = cat.read_fram(start, start + len(data) - 1, cancel=cancel, strict=True)
        if back != data:
            bad = [i for i, (a, b) in enumerate(zip(data, back)) if a != b]
            raise CatError(i18n.tr('file.write_back_verification_failed_0_mismatches_e_g_').format(len(bad), bad[:8]))
    return len(data)


def restore_table(cat: HiddenCat, table: bytes, progress=None, cancel=None,
                  verify: bool | None = None) -> int:
    start = get_rig_value(cat.profile, "settings_table", "start_addr")
    expected_len = get_rig_value(cat.profile, "settings_table", "length")
    if start is None or expected_len is None:
        raise CatError(i18n.tr('file.this_model_profile_has_no_restorable_settings_ta'))
    if len(table) != int(expected_len):
        raise ValueError(i18n.tr('file.settings_table_length_must_be_0_bytes_received_1').format(expected_len, len(table)))
    return _restore(cat, int(start), table, progress, cancel, verify)


def restore_fram(cat: HiddenCat, start: int, mem: bytes, progress=None, cancel=None,
                 verify: bool | None = None) -> int:
    if not mem:
        raise ValueError(i18n.tr('file.fram_restore_data_must_not_be_empty'))
    return _restore(cat, start, mem, progress, cancel, verify)


