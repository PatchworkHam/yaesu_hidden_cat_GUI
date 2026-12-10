#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串口传输与 CAT 命令层。"""
from __future__ import annotations

import threading
import time

try:
    import serial
    from serial.tools import list_ports
except Exception:  # pyserial 未安装
    serial = None
    list_ports = None

from . import i18n
from .profiles import (FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX, get_rig_value,
                       get_submodules)

__all__ = [
    "serial", "list_ports",
    "CatError", "CatNotOpen", "CatTimeout",
    "sp_frame", "hexs", "ascii_view", "hexs_ascii",
    "SerialLink", "HiddenCat",
]


# ------------------------------------------------------------------ 异常
class CatError(Exception): pass
class CatNotOpen(CatError): pass
class CatTimeout(CatError): pass

# ------------------------------------------------------------------ 帧构造
def sp_frame(body: bytes) -> bytes:
    head = b"SP" + bytes(body)
    chk = sum(head) & 0xFF
    return head + bytes([chk]) + b";"


def hexs(b: bytes, sep: str = " ") -> str:
    if len(sep) == 1:
        return b.hex(sep).upper()
    s = b.hex()
    return (sep.join(s[i:i + 2] for i in range(0, len(s), 2)) if sep else s).upper()


def ascii_view(b: bytes) -> str:
    return "".join(chr(x) if 0x20 <= x <= 0x7E else "." for x in b)


def hexs_ascii(b: bytes, sep: str = " ") -> str:
    return f"{hexs(b, sep)}  |{ascii_view(b)}|"

# ============================================================ 串口链路
class SerialLink:
    def __init__(self):
        self.ser = None
        self._rx = bytearray()   # 收包缓冲：拆掉一次读取超出回包的字节
        self.lock = threading.RLock()
        self.port = None
        self.is_tcp = False
        self.baud = None
        self.stopbits = None
        self.bytesize = None
        self.parity = None
        self.flow_control_mode = None
        # 连接时发送 AI0 后置位；关闭时用 AI1 恢复。
        self.restore_ai_on_close = False

    @property
    def is_open(self) -> bool:
        return self.ser is not None and getattr(self.ser, "is_open", False)

    def open(self, port: str, baud: int, stopbits: int, *,
             bytesize: int, parity: str, flow_control_mode: str,
             tcp: bool = False):
        if serial is None:
            raise CatError(i18n.tr('transport.pyserial_is_not_installed_run_pip_install_pyseri'))
        if stopbits not in (1, 2):
            raise ValueError(i18n.tr('transport.stop_bits_must_be_1_or_2'))
        if bytesize not in (5, 6, 7, 8):
            raise ValueError(i18n.tr('transport.data_bits_must_be_5_6_7_or_8'))
        parity = str(parity).upper()
        if parity not in ("N", "E", "O", "M", "S"):
            raise ValueError(i18n.tr('transport.parity_must_be_n_e_o_m_s'))
        if flow_control_mode is None:
            raise ValueError(i18n.tr('transport.flow_control_mode_must_be_specified_by_the_model'))
        mode = str(flow_control_mode).lower()
        if mode not in ("none", "rtscts", "xonxoff", "dsrdtr"):
            raise ValueError(i18n.tr('transport.unsupported_flow_control_mode'))
        with self.lock:
            self.close()
            target = port.strip()
            if tcp:
                if target.startswith("tcp://"):
                    target = "socket://" + target[len("tcp://"):]
                elif "://" not in target:
                    host, _, port_text = target.rpartition(":")
                    if not host or not port_text.isdigit() or not 0 < int(port_text) < 65536:
                        raise ValueError(i18n.tr('transport.tcp_endpoint_must_be_host_port'))
                    target = "socket://" + target
                self.ser = serial.serial_for_url(target, baudrate=baud, timeout=0.05)
            else:
                self.ser = serial.Serial(
                    port=target, baudrate=baud, bytesize=bytesize, parity=parity,
                    stopbits=stopbits, timeout=0.05,
                    rtscts=(mode == "rtscts"), xonxoff=(mode == "xonxoff"),
                    dsrdtr=(mode == "dsrdtr"))
            self.port, self.baud, self.stopbits = target, baud, stopbits
            self.bytesize, self.parity, self.flow_control_mode = bytesize, parity, mode
            self.is_tcp = bool(tcp)

    def close(self) -> bool:
        restored = False
        with self.lock:
            if self.ser is not None:
                if self.restore_ai_on_close:
                    try:
                        self.ser.write(b"AI1;")
                        self.ser.flush()
                        time.sleep(0.1)
                        restored = True
                    except Exception:
                        pass
                    self.restore_ai_on_close = False
                try:
                    self.ser.close()
                except Exception:
                    pass
            self.ser = None
            self._rx.clear()
            self.is_tcp = False
        return restored

    def describe(self) -> str:
        if not self.is_open:
            return i18n.tr('transport.disconnected')
        if self.is_tcp:
            return f"TCP {self.port}"
        return (f"{self.port} @ {self.baud} {self.bytesize}{self.parity}{self.stopbits}"
                f" / {self.flow_control_mode}")

    def write(self, data: bytes):
        with self.lock:
            if not self.is_open:
                raise CatNotOpen(i18n.tr('transport.serial_port_is_not_open'))
            self._rx.clear()          # 上一条命令的残留字节不参与新回包
            self.ser.reset_input_buffer()
            self.ser.write(data)
            self.ser.flush()

    def _read_some(self, n: int) -> bytes:
        try:
            return self.ser.read(n)
        except Exception:
            return b""

    def _read_available(self) -> bytes:
        try:
            n = self.ser.in_waiting or 1
        except Exception:
            n = 1
        return self._read_some(n)

    def read_exact(self, n: int, timeout: float) -> bytes:
        with self.lock:
            if not self.is_open:
                raise CatNotOpen(i18n.tr('transport.serial_port_is_not_open'))
            end = time.monotonic() + timeout
            buf = self._rx
            while len(buf) < n and time.monotonic() < end:
                chunk = self._read_some(n - len(buf))
                if chunk:
                    buf += chunk
            if len(buf) < n:
                out = bytes(buf)
                buf.clear()
                raise CatTimeout(i18n.tr('transport.expected_0_bytes_received_only_1_received_2').format(n, len(out), hexs(out)))
            out = bytes(buf[:n])
            del buf[:n]                   # 多收的字节留在缓冲区给下一次读取
            return out

    def read_until(self, term: bytes, timeout: float) -> bytes:
        with self.lock:
            if not self.is_open:
                raise CatNotOpen(i18n.tr('transport.serial_port_is_not_open'))
            end = time.monotonic() + timeout
            buf = self._rx
            idx = buf.find(term)
            while idx < 0 and time.monotonic() < end:
                chunk = self._read_available()
                if chunk:
                    buf += chunk
                    idx = buf.find(term)
            if idx >= 0:
                stop = idx + len(term)
                out = bytes(buf[:stop])
                del buf[:stop]
                return out
            out = bytes(buf)
            buf.clear()
            return out

    def drain(self, seconds: float) -> bytes:
        with self.lock:
            if not self.is_open:
                return b""
            end = time.monotonic() + seconds
            buf = self._rx
            while time.monotonic() < end:
                chunk = self._read_available()
                if chunk:
                    buf += chunk
            out = bytes(buf)
            buf.clear()
            return out

# ============================================================ 协议封装
class HiddenCat:
    def __init__(self, link: SerialLink, log=None):
        self.link = link
        self.log = log or (lambda *a, **k: None)
        self.profile = {}
        self.ve_magic = ""
        self.jp_prefix = ""
        self.zz_prefix = ""

    def set_profile(self, profile: dict | None) -> None:
        self.profile = dict(profile or {})
        self.ve_magic = str(self.profile.get("ve_magic", "")).strip().upper()
        code = str(self.profile.get("service_code", "")).strip().upper()
        self.jp_prefix = "JP" + code if code else ""
        self.zz_prefix = "PE" + code if code else ""

    # ---- 底层 ----
    def _t_for(self, nbytes: int, base: float = 0.6) -> float:
        return base + nbytes * 10.0 / (self.link.baud or 1)

    def _read(self, expect, timeout: float) -> bytes:
        if expect == -1:
            return self.link.drain(timeout)
        if expect is None:
            return self.link.read_until(b";", timeout)
        return self.link.read_exact(int(expect), timeout)

    def _ascii(self, cmd: str, expect=None, timeout=None) -> bytes:
        with self.link.lock:
            self.link.write(cmd.encode("ascii") + b";")
            return self._read(expect, timeout or self._t_for(32, 0.6))

    def _sp(self, body: bytes, expect, timeout=None) -> bytes:
        with self.link.lock:
            self.link.write(sp_frame(body))
            return self._read(expect, timeout or self._t_for(32, 0.6))

    def _sp_mode(self) -> str:
        return "single_byte" if get_rig_value(self.profile, "fram", "sp_mode") == "single_byte" else "pair"

    @staticmethod
    def _ok(r: bytes, cmd: str) -> bytes:
        if r and b"?;" in r:
            raise CatError(i18n.tr('transport.0_rejected_1').format(cmd, hexs(r)))
        return r

    @staticmethod
    def _fram_check(start: int, size: int = 1) -> None:
        if size < 1 or not FRAM_ADDRESS_MIN <= start <= FRAM_ADDRESS_MAX \
                or start + size - 1 > FRAM_ADDRESS_MAX:
            raise ValueError(
                i18n.tr('transport.fram_address_range_must_be_0x_0_0x_1').format(format(FRAM_ADDRESS_MIN, '04X'), format(FRAM_ADDRESS_MAX, '04X')))

    # ---- AI ----
    def ai_read(self) -> bytes:
        self.link.write(b"AI;")
        return self.link.drain(0.4)

    def ai_set(self, enabled: bool) -> bytes:
        self.link.write(b"AI1;" if enabled else b"AI0;")
        return self.link.drain(0.3)

    def prepare_serial_session(self) -> None:
        r = self.ai_read()
        if b"AI1" in r:
            self.ai_set(False)
            self.link.restore_ai_on_close = True
            self.log(i18n.tr('transport.ai_auto_info_was_on_and_has_been_disabled_it_wil'))
        elif b"AI0" not in r:
            self.log(i18n.tr('transport.unrecognized_ai_state_0').format(hexs(r) if r else i18n.tr('transport.none')))

    # ---- ID / VE ----
    def id_read(self) -> bytes:
        return self._ascii("ID")

    def ve(self) -> bytes:
        if not self.ve_magic:
            raise CatError(i18n.tr('transport.profile_is_missing_the_ve_magic_string'))
        return self._ascii("VE" + self.ve_magic, timeout=2.0)

    # ---- FD / KT / KM / EK / EO ----
    def fd_read(self, x: int) -> bytes:
        return self._ascii(f"FD00{x}")

    def fd_write(self, hex8: str) -> bytes:
        h = hex8.strip().upper()
        if len(h) != 8 or any(c not in "0123456789ABCDEF" for c in h):
            raise ValueError(i18n.tr('transport.fd_write_requires_8_hexadecimal_characters'))
        return self._ok(self._ascii("FD0020" + h, expect=-1), "fd_write")

    def kt_read(self) -> bytes:
        return self._ascii("KT")

    def kt_clear(self) -> bytes:
        return self._ok(self._ascii("KT0", expect=-1), "kt_clear")

    def kt_remaining(self) -> int:
        r = self.kt_read()
        try:
            return int(r[3:5].decode("ascii"), 16)
        except (ValueError, IndexError):
            return 0

    def kt_write(self, text: str) -> bytes:
        if not text or any(ord(ch) > 0x7F for ch in text):
            raise ValueError(i18n.tr('transport.kt_text_accepts_ascii_characters_only'))
        text = text.upper()
        if len(text) > min(30, self.kt_remaining()):
            raise ValueError(i18n.tr('transport.kt_text_exceeds_the_limit_or_remaining_buffer'))
        if any(ch == ";" or not (0x20 <= ord(ch) <= 0x5F or ord(ch) == 0x7D) for ch in text):
            raise ValueError(i18n.tr('transport.kt_text_contains_invalid_characters'))
        return self._ok(self._ascii("KT1" + text, expect=-1), "kt_write")

    def _km_slots(self) -> int:
        return int(get_rig_value(self.profile, "cw_messages", "slots", 5))

    def _km_check_slot(self, slot: int) -> int:
        slot = int(slot)
        if not 1 <= slot <= self._km_slots():
            raise ValueError(i18n.tr('transport.cw_slot_must_be_between_1_and_0').format(self._km_slots()))
        return slot

    def _km_max_chars(self) -> int:
        return int(get_rig_value(self.profile, "cw_messages", "max_chars", 50))

    def km_read(self, slot: int) -> str:
        slot = self._km_check_slot(slot)
        self.link.write(f"KM{slot}".encode() + b";")
        r = self.link.read_until(b"}", self._t_for(self._km_max_chars() + 6, 0.5))
        body = r[2:]
        tag = str(slot).encode()
        if body.startswith(tag):
            body = body[len(tag):]
        self.link.read_until(b";", 0.2)
        return body.rstrip(b"}").decode("latin-1").rstrip(" ")

    def km_write(self, slot: int, text: str) -> bytes:
        slot = self._km_check_slot(slot)
        if any(ord(ch) > 0x7F for ch in text):
            raise ValueError(i18n.tr('transport.cw_messages_accept_ascii_characters_only'))
        text = text.upper().rstrip("}")
        limit = self._km_max_chars()
        if len(text) > limit:
            raise ValueError(i18n.tr('transport.cw_message_exceeds_the_0_character_limit').format(limit))
        if any(ch == ";" or not 0x20 <= ord(ch) <= 0x5F for ch in text):
            raise ValueError(i18n.tr('transport.cw_message_contains_invalid_characters'))
        suffix = "}" if len(text) < limit else ""
        return self._ok(self._ascii(f"KM{slot}{text}{suffix}", expect=-1), "km_write")

    def ek(self) -> bytes:
        return self._ok(self._ascii("EK", expect=-1), "ek")

    def eo(self, a: int, sign: str, b: int, ddd: int) -> bytes:
        if a not in (0, 1, 2) or b not in (0, 1, 2) or sign not in ("+", "-") or not 0 <= ddd <= 999:
            raise ValueError(i18n.tr('transport.eo_parameter_is_out_of_range'))
        return self._ok(self._ascii(f"EO{a}{sign}{b}{ddd:03d}", expect=-1), "eo")

    # ---- PE ----
    def _pe_positions(self):
        p = get_rig_value(self.profile, "pe_calibration", "selector_positions", None)
        if p:
            return [{str(v) for v in pos} for pos in p]
        s = {str(v) for v in (get_rig_value(self.profile, "pe_calibration", "selectors", []) or [])}
        return [s, s, s]

    def pe_read(self, s0: int, s1: int, m: int):
        r = self._ascii(f"PE{s0}{s1}{m}")
        return None if r in (b"?;", b"") else r

    def pe_write_raw(self, params: str) -> bytes:
        p = params.strip().upper()
        if len(p) != 6:
            raise ValueError(i18n.tr('transport.pe_write_requires_a_3_digit_selector_plus_a_3_di'))
        sel, value = p[:3], p[3:]
        if sel[2] == "1":
            if value not in ("000", "+00", "-00"):
                if not (value[0] in "+-" and value[1:].isdigit() and 1 <= int(value[1:]) <= (10 if value[0] == "+" else 20)):
                    raise ValueError(i18n.tr('transport.pe_level_value_is_out_of_range'))
        else:
            if not value.isdigit():
                raise ValueError(i18n.tr('transport.pe_value_must_be_3_decimal_digits'))
            n = int(value)
            if sel[2] == "0" and not 0 <= n <= {"0": 7, "1": 9, "2": 18}.get(sel[1], 18):
                raise ValueError(i18n.tr('transport.pe_freq_value_is_out_of_range'))
            if sel[2] == "2" and not 1 <= n <= 10:
                raise ValueError(i18n.tr('transport.pe_bwth_value_is_out_of_range'))
        return self._ok(self._ascii("PE" + p, expect=-1), "pe_write_raw")

    # ---- E0 / E8 ----
    def e0(self) -> bytes:
        n = get_rig_value(self.profile, "dumps", "e0_length")
        return self._ascii("E0", expect=n, timeout=self._t_for(n or 256, 1.5))

    def e8(self) -> bytes:
        n = get_rig_value(self.profile, "dumps", "e8_length")
        return self._ascii("E8", expect=n, timeout=self._t_for(n or 256, 3.0))

    # ---- FRAM 单字节 ----
    def read_fram_byte(self, addr: int) -> int:
        if self._sp_mode() == "single_byte":
            return self.spr(addr, strict=True)[5]
        return self.spr(addr & ~1, strict=True)[5 + (addr & 1)]

    def write_fram_byte(self, addr: int, value: int) -> bytes:
        if self._sp_mode() == "single_byte":
            r = self.spw(addr, value)
            reply = self.link.drain(0.03)
            if b"?;" in reply:
                raise CatError(i18n.tr('transport.spw_rejected_0x_0_1').format(format(addr, '04X'), hexs(reply)))
            back = self.read_fram_byte(addr)
            if back != (value & 0xFF):
                raise CatError(i18n.tr('transport.read_back_mismatch_after_write_0x_0_1_2').format(format(addr, '04X'), format(back, '02X'), format(value, '02X')))
            return r
        base = addr & ~1
        pair = list(self.spr(base, strict=True)[5:7])
        pair[addr & 1] = value & 0xFF
        return self.spw(base, pair[0], pair[1])

    # ---- JP / 地区 ----
    def jp_read(self) -> bytes:
        if not self.jp_prefix:
            raise CatError(i18n.tr('transport.profile_is_missing_the_jp_prefix'))
        return self._ascii(self.jp_prefix, timeout=2.0)

    def jp_write(self, hex8: str) -> bytes:
        if not self.jp_prefix:
            raise CatError(i18n.tr('transport.profile_is_missing_the_jp_prefix'))
        h = hex8.strip().upper()
        if len(h) != 8 or any(c not in "0123456789ABCDEF" for c in h):
            raise ValueError(i18n.tr('transport.jp_write_requires_8_hexadecimal_characters'))
        if int(h[:4], 16) ^ int(h[4:], 16) != 0xFFFF:
            raise ValueError(i18n.tr('transport.the_two_jp_words_must_be_complementary'))
        return self._ok(self._ascii(self.jp_prefix + h, expect=-1), "jp_write")

    def region_read(self) -> tuple[int | None, dict]:
        info = self.parse_jp(self.jp_read())
        try:
            return int(info["v_hex"], 16), info
        except (KeyError, ValueError):
            return None, info

    def region_write(self, code: int) -> bytes:
        return self.jp_write(f"{code:04X}{code ^ 0xFFFF:04X}")

    # ---- 子模块 ----
    @staticmethod
    def _mod_hex(value, default: int = 0) -> int:
        if value is None:
            return default
        return value if isinstance(value, int) else int(str(value), 16)

    def submodules(self) -> list[dict]:
        return get_submodules(self.profile)

    def module_by_id(self, module_id: str) -> dict:
        for mod in self.submodules():
            if str(mod.get("id")) == str(module_id):
                return mod
        raise CatError(i18n.tr('transport.profile_has_no_submodule_0').format(repr(module_id)))

    def module_forward(self, mod: dict, payload: str, expect=-1, timeout=None) -> bytes:
        fwd = mod.get("forward") or {}
        cmd = str(fwd.get("command", "")).strip().upper()
        direction = str(fwd.get("direction", "")).strip().upper()
        key = str(fwd.get("key", "")).strip().upper()
        text = str(payload).strip()
        if not text.endswith(";"):
            text += ";"
        if fwd.get("key_from_payload", True):
            if key and not text.upper().startswith(key):
                raise ValueError(i18n.tr('transport.forwarded_payload_must_start_with_0').format(key))
            line = cmd + direction + text
        else:
            line = cmd + direction + key + text
        self.link.write(line.encode("ascii"))
        r = self._read(expect, timeout or 0.8)
        if b"?;" in r:
            raise CatError(i18n.tr('transport.forward_rejected_0').format(line))
        return r

    def module_frame(self, mod: dict, op_name: str, *args: int) -> str:
        spec = (mod.get("ops") or {}).get(op_name) or {}
        name = str(spec.get("name", "")).strip().upper()
        prefix = str(mod.get("frame_prefix", "")).strip().upper()
        return prefix + name + "".join(f"{int(v):04X}" for v in args) + ";"

    def module_word_read(self, mod: dict, offset: int, timeout=None) -> dict:
        spec = (mod.get("ops") or {}).get("read_word") or {}
        payload = self.module_frame(mod, "read_word", int(offset))
        raw = self.module_forward(mod, payload, timeout=timeout or 0.8)
        prefix = (str(mod.get("frame_prefix", "")) + str(spec.get("name", ""))).upper().encode()
        value = None
        pos = raw.upper().find(prefix)
        if pos >= 0:
            digits = b""
            for ch in raw[pos + len(prefix):]:
                if ch in b"0123456789ABCDEFabcdef":
                    digits += bytes([ch])
                else:
                    break
            if len(digits) >= 4:
                value = int(digits[:4], 16)
        return {"payload": payload, "raw": raw, "value": value}

    def module_field_payloads(self, mod: dict, field: dict, value: int) -> list[str]:
        offset, size = int(field.get("offset", 0)), int(field.get("size", 1))
        big = str(field.get("endian", "big")).lower() != "little"
        v = int(value)
        return [self.module_frame(mod, "write_byte", offset + i,
                                  (v >> (8 * (size - 1 - i) if big else 8 * i)) & 0xFF)
                for i in range(size)]

    def module_write_field(self, mod: dict, field: dict, value: int) -> list[bytes]:
        return [self.module_forward(mod, p) for p in self.module_field_payloads(mod, field, value)]

    def class_flag_items(self) -> list[dict]:
        cf = get_rig_value(self.profile, "power", "class_flags", {}) or {}
        return [dict(item) for item in (cf.get("items") or []) if isinstance(item, dict)]

    def class_flags_read(self) -> dict:
        return {str(i.get("id") or i.get("name")): self.read_fram_byte(self._mod_hex(i.get("addr")))
                for i in self.class_flag_items()}

    def class_flags_write(self, item_id: str) -> dict:
        cf = get_rig_value(self.profile, "power", "class_flags", {}) or {}
        items = self.class_flag_items()
        on, off = int(cf.get("on", 1)), int(cf.get("off", 0))
        if not any(str(i.get("id") or i.get("name")) == str(item_id) for i in items):
            raise CatError(i18n.tr('transport.unknown_power_level_item_0').format(repr(item_id)))
        result = {}
        for item in items:
            key = str(item.get("id") or item.get("name"))
            if not cf.get("exclusive", True) and key != str(item_id):
                continue
            value = on if key == str(item_id) else off
            self.write_fram_byte(self._mod_hex(item.get("addr")), value)
            result[key] = value
        return result

    def class_flag_sync(self, item_id: str) -> dict:
        item = next((i for i in self.class_flag_items()
                     if str(i.get("id") or i.get("name")) == str(item_id)), {})
        sync = item.get("sync") or {}
        if not sync:
            return {"done": False}
        mod = self.module_by_id(str(sync.get("module")))
        field = next((f for f in (mod.get("fields") or []) if str(f.get("id")) == str(sync.get("field"))), {})
        value = int(str(sync.get("value")), 16)
        payloads = self.module_field_payloads(mod, field, value)
        time.sleep(0.2)  # 等内部链路从上一操作恢复；忙时 SPTWEX 会静默丢弃
        for payload in payloads:
            try:
                self.module_forward(mod, payload)
            except CatError as exc:
                return {"done": False, "module": str(mod.get("id")),
                        "module_name": mod.get("name", ""),
                        "field": str(field.get("name", "")), "value": value,
                        "payloads": payloads, "error": str(exc)}
        return {"done": True, "module": str(mod.get("id")), "module_name": mod.get("name", ""),
                "field": str(field.get("name", "")), "value": value, "payloads": payloads}

    # ---- ZZ / SP 子协议 ----
    def zz(self, value: int) -> None:
        if not self.zz_prefix:
            raise CatError(i18n.tr('transport.profile_is_missing_the_zz_prefix'))
        self.link.write(f"ZZ{self.zz_prefix}{int(value):02X}".encode() + b";")
        r = self.link.drain(0.3)
        if b"?;" in r:
            raise CatError(i18n.tr('transport.zz_rejected_0').format(hexs(r)))

    def spw(self, addr: int, d0: int, d1: int | None = None) -> bytes:
        single = self._sp_mode() == "single_byte"
        self._fram_check(addr, 1 if single else 2)
        if single:
            data = d0 if d1 is None else d1
            self.link.write(sp_frame(bytes([0x57, addr >> 8, addr & 0xFF, data & 0xFF])))
            return b""
        r = self._sp(bytes([0x57, addr >> 8, addr & 0xFF, d0 & 0xFF,
                            (d1 if d1 is not None else 0) & 0xFF]), 2)
        if r != b"A;":
            raise CatError(i18n.tr('transport.spw_not_confirmed_0').format(hexs(r)))
        return r

    def spr(self, addr: int, strict: bool = False) -> bytes:
        single = self._sp_mode() == "single_byte"
        self._fram_check(addr)
        size = 8 if single else 9
        r = self._sp(bytes([0x52, addr >> 8, addr & 0xFF]), size)
        if strict and not (r[:3] == b"SPR" and r[-1:] == b";"
                           and r[3:5] == addr.to_bytes(2, "big")
                           and len(r) == size and r[-2] == (sum(r[:-2]) & 0xFF)):
            raise CatError(i18n.tr('transport.spr_checksum_failed_0x_0_1').format(format(addr, '04X'), hexs(r)))
        return r

    def spm(self, which: str) -> bytes:
        return self._sp(b"MTR" if which.strip().upper() == "TR" else b"MT2", None)

    def _spn_cfg(self) -> dict:
        return get_rig_value(self.profile, "service_menu", "spn", {}) or {}

    def spn_read(self, index: int | None = None) -> bytes:
        cfg = self._spn_cfg()
        fmt, base = str(cfg.get("format", "h8")), int(cfg.get("index_base", 0) or 0)
        if fmt == "h8":
            return self._sp(b"N", None)
        if fmt == "h8_sentinel":
            return self._sp(b"N\xff\xff", None)
        return self._sp(b"NR" + (int(index) + base).to_bytes(2, "big"), None)

    def spn_write(self, index: int, value: int | None = None, save: bool = False) -> bytes:
        cfg = self._spn_cfg()
        fmt, base = str(cfg.get("format", "h8")), int(cfg.get("index_base", 0) or 0)
        if fmt in ("h8", "h8_sentinel"):
            r = self._sp(b"N" + int(index).to_bytes(2, "big"), None)
            if r != b"A;":
                raise CatError(i18n.tr('transport.spn_write_not_confirmed_0').format(hexs(r)))
            return r
        idx = (int(index) + base).to_bytes(2, "big")
        data = bytes([int(value or 0) & 0xFF])
        if save and cfg.get("save_rw"):
            if cfg.get("save_writes_value", True):
                return self._ok(self._sp(b"NS" + idx + data, -1), "spn_write")
            self._ok(self._sp(b"NW" + idx + data, -1), "spn_write")
            return self._ok(self._sp(b"NS" + idx, -1), "spn_write")
        return self._ok(self._sp(b"NW" + idx + data, -1), "spn_write")

    def _sp_ack(self, body: bytes, err_key: str) -> bytes:
        r = self._sp(body, 2)
        if r != b"A;":
            raise CatError(i18n.tr(err_key).format(hexs(r)))
        return r

    def spa_we(self) -> bytes:
        return self._sp_ack(b"AWE", 'transport.spa_we_not_confirmed_0')

    def spa_rd(self) -> bytes:
        n = int(get_rig_value(self.profile, "settings_table", "length", 0) or 0)
        return self._sp(b"ARD", 5 + n + 2, timeout=self._t_for(n, 1.2))

    def spa_cl(self) -> bytes:
        return self._sp_ack(b"ACL", 'transport.spa_cl_not_confirmed_0')

    def spa_et(self) -> bytes:
        return self._sp_ack(b"AET", 'transport.spa_et_not_confirmed_0')

    def spsdr(self, b0: int, b1: int) -> bytes:
        return self._sp(bytes([0x53, 0x44, 0x52, b0 & 0xFF, b1 & 0xFF]), 9)

    # ---- 配置字节 / 批量 ----
    def _config_pair_addr(self) -> int:
        addr = get_rig_value(self.profile, "fram", "config_pair_addr")
        if addr is None:
            raise CatError(i18n.tr('transport.profile_does_not_provide_config_pair_addresses'))
        return int(addr)

    def read_config_pair(self) -> tuple[int, int, bytes]:
        r = self.spr(self._config_pair_addr(), strict=True)
        return r[5], r[6], r

    def write_config_pair(self, b0: int, b1: int) -> bytes:
        return self.spw(self._config_pair_addr(), b0, b1)

    def write_fram(self, start: int, data: bytes, progress=None, cancel=None, verify=False) -> int:
        if not data:
            return 0
        self._fram_check(start, len(data))
        single = self._sp_mode() == "single_byte"
        total = len(data) if single else (len(data) + 1) // 2
        for k in range(total):
            if cancel is not None and cancel.is_set():
                raise CatError(i18n.tr('transport.cancelled'))
            if single:
                self.spw(start + k, data[k])
            else:
                i = k * 2
                if i + 1 < len(data):
                    self.spw(start + i, data[i], data[i + 1])
                elif start + i < FRAM_ADDRESS_MAX:
                    self.spw(start + i, data[i], self.spr(start + i + 1, strict=True)[5])
                elif i > 0:
                    self.spw(start + i - 1, data[i - 1], data[i])
                else:
                    prev = self.spr(start - 1, strict=True)[5]
                    self.spw(start - 1, prev, data[i])
            if progress and (k % 32 == 0 or k == total - 1):
                progress(k + 1, total)
        if verify and self.read_fram(start, start + len(data) - 1, strict=True) != data:
            raise CatError(i18n.tr('transport.fram_read_back_mismatch_after_write'))
        return len(data)

    def spa_table(self) -> bytes:
        r = self.spa_rd()
        n = int(get_rig_value(self.profile, "settings_table", "length", 0) or 0)
        if len(r) < 5 + n + 2:
            raise CatError(i18n.tr('transport.spard_response_too_short_0').format(len(r)))
        if r[5 + n] != (sum(r[:5 + n]) & 0xFF):
            raise CatError(i18n.tr('transport.spard_checksum_failed'))
        return r[5:5 + n]

    @staticmethod
    def parse_jp(r: bytes) -> dict:
        out = {"raw_hex": r.hex(), "length": len(r)}
        if len(r) >= 14:
            out["head"] = r[:6].decode("latin-1", "replace")
            vh, wh = r[6:10].decode("ascii", "replace").upper(), r[10:14].decode("ascii", "replace").upper()
            out["v_hex"], out["w_hex"] = vh, wh
            try:
                out["v"], out["w"] = int(vh, 16), int(wh, 16)
                out["complement"] = (out["v"] ^ out["w"]) == 0xFFFF
            except ValueError:
                out["complement"] = None
            out["extra_hex"] = r[14:24].decode("ascii", "replace").upper().rstrip(";")
        return out

    def read_fram(self, start: int, end: int, progress=None, cancel=None,
                  quiet=True, strict=False) -> bytes:
        if end < start:
            raise ValueError(i18n.tr('transport.end_address_must_not_be_less_than_start_address'))
        self._fram_check(start, end - start + 1)
        single = self._sp_mode() == "single_byte"
        step = 1 if single else 2
        total = (end - start + 1 + step - 1) // step
        buf = bytearray()
        for n, addr in enumerate(range(start, end + 1, step)):
            if cancel is not None and cancel.is_set():
                raise CatError(i18n.tr('transport.cancelled'))
            try:
                r = self.spr(addr, strict=strict)
                buf += r[5:6] if single else r[5:7]
            except CatError:
                if strict:
                    raise
                buf += b"\xff" if single else b"\xff\xff"
            if progress and (n % 32 == 0 or n == total - 1):
                progress(n + 1, total)
        return bytes(buf[:end - start + 1])
