#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Serial transport and CAT command layer.

This module contains no Tkinter or filesystem code so other programs can import
SerialLink / HiddenCat directly. Model-specific values still come from profiles.
"""
from __future__ import annotations

import threading
import time

try:
    import serial
    from serial.tools import list_ports
except Exception:  # pyserial 未安装
    serial = None
    list_ports = None

from .profiles import FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX, get_rig_value

__all__ = [
    "serial", "list_ports",
    "CatError", "CatNotOpen", "CatTimeout",
    "sp_frame", "sp_data_byte", "hexs", "ascii_view", "hexs_ascii",
    "SerialLink", "HiddenCat",
]


# ------------------------------------------------------------------ 异常
class CatError(Exception):
    pass

class CatNotOpen(CatError):
    pass

class CatTimeout(CatError):
    pass

# ------------------------------------------------------------------ 帧构造
def sp_frame(body: bytes) -> bytes:
    """构造 SP 二进制帧。"""
    head = b"SP" + bytes(body)
    chk = sum(head) & 0xFF
    return head + bytes([chk]) + b";"


def sp_data_byte(reply: bytes, sp_mode: str) -> int:
    """SPR/SPr 回包的数据字节：单字节在 [5]，成对在 [6]。"""
    return reply[5] if str(sp_mode).lower() == "single_byte" else reply[6]


def hexs(b: bytes, sep: str = " ") -> str:
    """把字节串格式化为大写十六进制文本。

    sep 为字节之间的分隔符，空串表示不加分隔。单字符分隔走 bytes.hex() 快速路径。
    """
    if len(sep) == 1:
        return b.hex(sep).upper()
    s = b.hex()
    return (sep.join(s[i:i + 2] for i in range(0, len(s), 2)) if sep else s).upper()


def ascii_view(b: bytes) -> str:
    """字节串的可读 ASCII 视图；不可打印字符显示为 '.'。"""
    return "".join(chr(x) if 0x20 <= x <= 0x7E else "." for x in b)


def hexs_ascii(b: bytes, sep: str = " ") -> str:
    """十六进制文本后附可读 ASCII 视图，例如 “41 49 30 3B  |AI0;|”。"""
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
        # True when connect-time AI0; must be undone with AI1; on close.
        self.restore_ai_on_close = False

    @property
    def is_open(self) -> bool:
        return self.ser is not None and getattr(self.ser, "is_open", False)

    def open(self, port: str, baud: int, stopbits: int, *,
             bytesize: int, parity: str, flow_control_mode: str,
             tcp: bool = False):
        if serial is None:
            raise CatError("未安装 pyserial，请先 `pip install pyserial`")
        if stopbits not in (1, 2):
            raise ValueError("停止位必须是 1 或 2")
        if bytesize not in (5, 6, 7, 8):
            raise ValueError("数据位必须是 5、6、7 或 8")
        parity = str(parity).upper()
        if parity not in ("N", "E", "O", "M", "S"):
            raise ValueError("校验位必须为 N/E/O/M/S")
        if flow_control_mode is None:
            raise ValueError("流控模式必须由机型配置明确指定")
        mode = str(flow_control_mode).lower()
        if mode not in ("none", "rtscts", "xonxoff", "dsrdtr"):
            raise ValueError("不支持的流控模式")
        self.close()
        target = port.strip()
        if tcp:
            if target.startswith("tcp://"):
                target = "socket://" + target[len("tcp://"):]
            elif "://" not in target:
                host, _, port_text = target.rpartition(":")
                if not host or not port_text.isdigit() or not 0 < int(port_text) < 65536:
                    raise ValueError("TCP 端点须为 host:port")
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
        """Close the port; return True if AI1; was sent to restore AI state."""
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
        """连接的显示文本：TCP 或本地串口参数。"""
        if not self.is_open:
            return "未连接"
        if self.is_tcp:
            return f"TCP {self.port}"
        return (f"{self.port} @ {self.baud} {self.bytesize}{self.parity}{self.stopbits}"
                f" / {self.flow_control_mode}")

    def write(self, data: bytes):
        if not self.is_open:
            raise CatNotOpen("串口未打开")
        with self.lock:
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
        """读取当前已到达的字节；没有数据就等待最多一个串口超时。"""
        try:
            n = self.ser.in_waiting or 1
        except Exception:
            n = 1
        return self._read_some(n)

    def read_exact(self, n: int, timeout: float) -> bytes:
        if not self.is_open:
            raise CatNotOpen("串口未打开")
        end = time.monotonic() + timeout
        buf = self._rx
        while len(buf) < n and time.monotonic() < end:
            chunk = self._read_some(n - len(buf))
            if chunk:
                buf += chunk
        if len(buf) < n:
            out = bytes(buf)
            buf.clear()
            raise CatTimeout(f"期望 {n} 字节，仅收到 {len(out)}；已收: {hexs(out)}")
        out = bytes(buf[:n])
        del buf[:n]                       # 多收的字节留在缓冲区给下一次读取
        return out

    def read_until(self, term: bytes, timeout: float) -> bytes:
        """读到 term 为止（包含 term）；超时返回已收内容。"""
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
        """收完 seconds 窗口内的全部字节。"""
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
        """Apply an external model profile; no model defaults are embedded."""
        self.profile = dict(profile or {})
        self.ve_magic = str(self.profile.get("ve_magic", "")).strip().upper()
        # One externally configured model/service code is shared by JP and ZZ.
        # Command names/prefixes are generic protocol syntax, not per-model data.
        code = str(self.profile.get("service_code", "")).strip().upper()
        if code and (len(code) != 4 or any(c not in "0123456789ABCDEF" for c in code)):
            raise ValueError("service_code 必须是 4 位十六进制字符")
        self.jp_prefix = "JP" + code if code else ""
        self.zz_prefix = "PE" + code if code else ""

    # ---- AI（Auto Information） ----
    def ai_read(self) -> bytes:
        """发送 AI;，返回短窗口内的原始回包（AI0; / AI1;）。"""
        self.link.write(b"AI;")
        return self.link.drain(0.4)

    def ai_set(self, enabled: bool) -> bytes:
        """发送 AI0; / AI1; 并返回短窗口内的原始回包。"""
        self.link.write(b"AI1;" if enabled else b"AI0;")
        return self.link.drain(0.3)

    def prepare_serial_session(self) -> None:
        """连接后检查 AI 自动信息；若已开启则关闭，并安排断开时恢复。"""
        r = self.ai_read()
        if b"AI1" in r:
            self.ai_set(False)
            self.link.restore_ai_on_close = True
            self.log("检测到 AI 自动信息已开启，已发送 AI0; 关闭；断开时自动恢复 AI1;")
        elif b"AI0" in r:
            self.log("AI 自动信息当前为关闭（AI0;）")
        else:
            self.log(f"AI 状态未识别（回包: {hexs(r) if r else '无'}）；不修改")

    # ---- 底层 ----
    def _t_for(self, nbytes: int, base: float = 0.6) -> float:
        baud = self.link.baud or 1
        return base + nbytes * 10.0 / baud

    def _ascii(self, cmd: str, expect=None, timeout=None):
        """expect=None→读到 ';'；expect=-1→读固定窗口；expect=int→读恰好 n 字节。"""
        self.link.write(cmd.encode("ascii") + b";")
        if expect == -1:
            return self.link.drain(timeout or 0.25)
        if expect is None:
            return self.link.read_until(b";", timeout or self._t_for(32, 0.5))
        return self.link.read_exact(expect, timeout or self._t_for(expect, 0.6))

    def _sp(self, body: bytes, expect, timeout=None) -> bytes:
        self.link.write(sp_frame(body))
        if expect == -1:
            return self.link.drain(timeout or 0.25)
        if expect is None:
            return self.link.read_until(b";", timeout or self._t_for(32, 0.5))
        return self.link.read_exact(expect, timeout or self._t_for(expect, 0.6))

    def _sp_mode(self) -> str:
        """Return the profile-declared SP access width: pair or single_byte."""
        mode = str(get_rig_value(self.profile, "fram", "sp_mode", "pair")).lower()
        return mode if mode in ("pair", "single_byte") else "pair"

    def sp_data(self, reply: bytes) -> int:
        """按当前 SP 宽度取回包数据字节。"""
        return sp_data_byte(reply, self._sp_mode())

    # ---- ID / VE ----
    def id_read(self) -> bytes:
        """Standard CAT ID query; response length is configured per model."""
        n = get_rig_value(self.profile, "responses", "id_length")
        return self._ascii("ID", expect=int(n) if n else None)

    def ve(self) -> bytes:
        """VE version query using the selected profile's magic string and response length."""
        n = get_rig_value(self.profile, "responses", "ve_length")
        if not self.ve_magic:
            raise CatError("当前机型配置缺少 VE 魔术串")
        if isinstance(n, int) and n > 0:
            r = self._ascii("VE" + self.ve_magic, expect=n,
                            timeout=self._t_for(n, 1.0))
        else:
            r = self._ascii("VE" + self.ve_magic, expect=None, timeout=2.0)
        return r

    def ve_selector(self, selector: int) -> bytes:
        """Read one VE selector (VE0..VE3) for models that expose multiple."""
        sel = int(selector)
        if not 0 <= sel <= 9:
            raise ValueError("VE 选择子必须为 0–9")
        n = get_rig_value(self.profile, "responses", "ve_length")
        return self._ascii(f"VE{sel}", expect=int(n) if isinstance(n, int) and n > 0 else None)

    # ---- FD ----
    def fd_read(self, x: int) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "fd_read", False):
            raise CatError("当前机型配置未启用 FD 读取")
        if x not in (0, 1, 2):
            raise ValueError("FD 通道必须为 0/1/2")
        n = get_rig_value(self.profile, "responses", "fd_length")
        return self._ascii(f"FD00{x}", expect=int(n) if isinstance(n, int) and n > 0 else None)

    def fd_write(self, hex8: str) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "fd_write", False):
            raise CatError("当前机型配置未声明支持 FD 命令")
        h = hex8.strip().upper()
        if len(h) != 8 or any(c not in "0123456789ABCDEF" for c in h):
            raise ValueError("FD 写需要 8 个十六进制字符")
        return self._ascii("FD0020" + h, expect=-1)

    # ---- KT ----
    def kt_read(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "kt_read", False):
            raise CatError("当前机型配置未启用 KT 读取")
        n = get_rig_value(self.profile, "responses", "kt_length")
        return self._ascii("KT", expect=int(n) if isinstance(n, int) and n > 0 else None)

    def kt_clear(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "kt_write", False):
            raise CatError("当前机型配置未启用 KT 写入/清空")
        return self._ascii("KT0", expect=-1)

    def kt_remaining(self) -> int:
        """读 KT 回包的“剩余空间”字段（2 位十六进制）。"""
        r = self.kt_read()
        if r[:2] != b"KT" or len(r) < 6:
            raise CatError(f"KT 回包异常: {hexs(r)}")
        try:
            return int(r[3:5].decode("ascii"), 16)
        except ValueError as exc:
            raise CatError(f"KT 剩余空间解析失败: {hexs(r)}") from exc

    def kt_write(self, text: str) -> bytes:
        if not text:
            raise ValueError("文本为空")
        if any(ord(ch) > 0x7F for ch in text):
            raise ValueError("KT 文本只接受 ASCII 字符")
        text = text.upper()  # CAT 解析器默认把字母大写化
        if len(text) > 30:
            raise ValueError("文本超过 30 字符上限")
        for ch in text:
            code = ord(ch)
            if not (0x20 <= code <= 0x5F or code == 0x7D):
                raise ValueError(
                    f"含非法字符 {ch!r}（固件允许 0x20–0x5F 或 0x7D；字母会转大写）")
        remaining = self.kt_remaining()
        if len(text) > remaining:
            raise ValueError(
                f"文本 {len(text)} 字符，超过缓冲剩余 {remaining} 字符")
        return self._ascii("KT1" + text, expect=-1)

    # ---- KM: 键控消息存储（5 槽，每槽 ≤50 字符） ----
    def _km_slots(self) -> int:
        return int(get_rig_value(self.profile, "cw_messages", "slots", 5))

    def _km_check_slot(self, slot: int) -> int:
        slot = int(slot)
        if not 1 <= slot <= self._km_slots():
            raise ValueError(f"CW 槽位必须为 1–{self._km_slots()}")
        return slot

    def _km_max_chars(self) -> int:
        return int(get_rig_value(self.profile, "cw_messages", "max_chars", 50))

    def km_read(self, slot: int) -> str:
        slot = self._km_check_slot(slot)
        r = self._ascii(f"KM{slot}", expect=None,
                        timeout=self._t_for(self._km_max_chars() + 6, 0.5))
        tag = str(slot).encode()
        if (len(r) < 3 + len(tag) or r[:2] != b"KM" or r[-1:] != b";"
                or r[2:2 + len(tag)] != tag):
            raise CatError(f"KM 回包异常: {hexs(r)}")
        # 固件回包会带消息终止符 0x7D（显示为 '}'）；它不是消息内容。
        text = r[2 + len(tag):-1].decode("latin-1")
        return text.split("}", 1)[0].rstrip(" ")

    def km_write(self, slot: int, text: str) -> bytes:
        slot = self._km_check_slot(slot)
        if any(ord(ch) > 0x7F for ch in text):
            raise ValueError("CW 消息只接受 ASCII 字符")
        text = text.upper().rstrip("}")
        limit = self._km_max_chars()
        if len(text) > limit:
            raise ValueError(f"CW 消息超过 {limit} 字符上限")
        for ch in text:
            code = ord(ch)
            if not (0x20 <= code <= 0x5F):
                raise ValueError(f"含非法字符 {ch!r}（固件允许 0x20–0x5F）")
        # 固件用 0x7D 作为消息终止符；发送它才能让计数等于实际字符数。
        # 50 字符刚好填满槽时不能再加终止符（固件会拒绝 52 字节参数）。
        suffix = "}" if len(text) < limit else ""
        return self._ascii(f"KM{slot}{text}{suffix}", expect=-1)

    # ---- EK ----
    def ek(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "ek", False):
            raise CatError("当前机型配置未启用 EK")
        return self._ascii("EK", expect=-1)

    # ---- EO ----
    def eo(self, a: int, sign: str, b: int, ddd: int) -> bytes:
        if a not in (0, 1, 2) or b not in (0, 1, 2):
            raise ValueError("a/b 必须为 0/1/2")
        if sign not in "+-":
            raise ValueError("符号必须为 + 或 -")
        if not (0 <= ddd <= 999):
            raise ValueError("数值得在 000–999")
        return self._ascii(f"EO{a}{sign}{b}{ddd:03d}", expect=-1)

    # ---- PE ----
    def _pe_allowed_positions(self):
        """Return the three per-position selector sets for PE A/B/C."""
        positions = get_rig_value(self.profile, "pe_calibration", "selector_positions", None)
        if positions:
            return [{str(v) for v in pos} for pos in positions]
        selectors = {str(v) for v in get_rig_value(self.profile, "pe_calibration", "selectors", [])}
        return [selectors, selectors, selectors]

    def pe_read(self, s0: int, s1: int, m: int):
        if not get_rig_value(self.profile, "capabilities", "pe_calibration", False):
            raise CatError("当前机型配置未启用 PE 校准")
        allowed = self._pe_allowed_positions()
        if any(str(x) not in allowed[i] for i, x in enumerate((s0, s1, m))):
            raise ValueError("PE 选择子不在当前机型配置范围内")
        n = int(get_rig_value(self.profile, "responses", "pe_length"))
        self.link.write(f"PE{s0}{s1}{m}".encode("ascii") + b";")
        r = self.link.read_until(b";", self._t_for(n, 0.6))
        if r == b"?;":
            return None
        if len(r) != n:
            raise CatTimeout(f"PE 回包长度 {len(r)}，期望 {n}；已收: {hexs(r)}")
        return r

    def pe_write_raw(self, params: str) -> bytes:
        """Send a PE write only when the selected profile explicitly enables it.

        The value field is 3 characters: either sign + 2 hex (LEVEL) or 3 hex
        (FREQ/BWTH).  Selector positions are validated per A/B/C, so A=1 is not
        sent to models that only accept A=0/2.
        """
        if not get_rig_value(self.profile, "capabilities", "pe_calibration", False):
            raise CatError("当前机型配置未启用 PE 校准写入")
        p = params.strip().upper()
        if len(p) != 6:
            raise ValueError("PE 写参数必须为 6 字符：3 位选择子 + 3 位值")
        allowed = self._pe_allowed_positions()
        if any(c not in allowed[i] for i, c in enumerate(p[:3])):
            raise ValueError("PE 选择子不在当前机型配置范围内")
        value = p[3:]
        signed = len(value) == 3 and value[0] in "+-" and all(c in "0123456789ABCDEF" for c in value[1:])
        unsigned = len(value) == 3 and all(c in "0123456789ABCDEF" for c in value)
        if not (signed or unsigned):
            raise ValueError("PE 值必须为 +XX、-XX 或 XXX（3 字符）")
        return self._ascii("PE" + p, expect=-1)

    # ---- E0 / E8 ----
    def e0(self) -> bytes:
        n = get_rig_value(self.profile, "dumps", "e0_length")
        if not isinstance(n, int) or n <= 0:
            raise CatError("当前机型配置未提供已确认的 E0 转储长度")
        return self._ascii("E0", expect=n, timeout=self._t_for(n, 1.5))

    def e8(self) -> bytes:
        n = get_rig_value(self.profile, "dumps", "e8_length")
        if not isinstance(n, int) or n <= 0:
            raise CatError("当前机型配置未提供已确认的 E8 转储长度")
        return self._ascii("E8", expect=n, timeout=self._t_for(n, 3.0))

    # ---- FRAM 单字节读写（SPW 成对写，写后固件重载设置块） ----
    def read_fram_byte(self, addr: int) -> int:
        """读外部 FRAM 单字节；单字节模式下直接读该地址。"""
        if self._sp_mode() == "single_byte":
            return self.spr(int(addr))[5]
        base = int(addr) & ~1
        return self.spr(base)[5 + (int(addr) & 1)]

    def write_fram_byte(self, addr: int, value: int) -> bytes:
        """写外部 FRAM 单字节；单字节模式下直接写该地址。"""
        if self._sp_mode() == "single_byte":
            return self.spw(int(addr), int(value))
        base = int(addr) & ~1
        pair = list(self.spr(base)[5:7])
        pair[int(addr) & 1] = int(value) & 0xFF
        return self.spw(base, pair[0], pair[1])

    # ---- JP ----
    def jp_read(self) -> bytes:
        """JP 读取：JP 前缀 + 空参数，回包长度由当前机型配置定义。"""
        n = get_rig_value(self.profile, "responses", "jp_length")
        if not self.jp_prefix:
            raise CatError("当前机型配置缺少 JP 前缀")
        return self._ascii(self.jp_prefix, expect=int(n) if isinstance(n, int) and n > 0 else None,
                           timeout=2.0 if not n else None)

    def jp_write(self, hex8: str) -> bytes:
        """Write JP only when explicitly enabled by the selected profile."""
        if not get_rig_value(self.profile, "capabilities", "jp_write", False):
            raise CatError("当前机型配置未启用 JP 写入")
        h = hex8.strip().upper()
        if len(h) != 8 or any(c not in "0123456789ABCDEF" for c in h):
            raise ValueError("JP 写需要 8 个十六进制字符")
        v = int(h[:4], 16)
        w = int(h[4:], 16)
        if (v ^ w) != 0xFFFF:
            raise ValueError(f"两字必须互补：0x{v:04X} ^ 0x{w:04X} != 0xFFFF")
        return self._ascii(self.jp_prefix + h, expect=-1)

    def region_read(self) -> tuple[int, dict]:
        """Read the 16-bit region/TS code through JP and return (code, parsed)."""
        info = self.parse_jp(self.jp_read())
        code = info.get("v_hex")
        if not code:
            raise CatError(f"JP 回包中没有区域码: {info.get('raw_hex', '')}")
        return int(code, 16), info

    def region_write(self, code: int) -> bytes:
        """Write a 16-bit region/TS code through JP (profile must enable jp_write)."""
        if not 0 <= int(code) <= 0xFFFF:
            raise ValueError("区域码必须为 0x0000–0xFFFF")
        value = int(code)
        return self.jp_write(f"{value:04X}{value ^ 0xFFFF:04X}")

    # ---- ZZ ----
    def zz(self, value: int) -> None:
        if not get_rig_value(self.profile, "capabilities", "service_mode", False):
            raise CatError("当前机型配置未启用服务模式命令")
        configured_value = get_rig_value(self.profile, "service_mode", "enter_value")
        if configured_value is None or int(value) != int(configured_value):
            raise CatError("只允许发送当前配置明确声明的服务模式入口值")
        if not self.zz_prefix:
            raise CatError("当前机型配置缺少 ZZ 前缀")
        self.link.write(f"ZZ{self.zz_prefix}{int(value):02X}".encode() + b";")
        time.sleep(0.3)

    # ---- SP 子协议 ----
    @staticmethod
    def _validate_sp_read(r: bytes, prefix: bytes, addr: int) -> bytes:
        """验证 SP 读回包的命令、地址、长度、校验和及结束符。"""
        expected_addr = addr.to_bytes(2, "big")
        if (len(r) != 9 or r[:3] != prefix or r[3:5] != expected_addr
                or r[7] != (sum(r[:7]) & 0xFF) or r[8:] != b";"):
            raise CatError(
                f"{prefix.decode('ascii')} 读回包校验失败 "
                f"(地址 0x{addr:04X}): {hexs(r)}")
        return r

    @staticmethod
    def _require_ack(r: bytes, command: str) -> bytes:
        """验证应返回 ACK 的 SP 写命令，避免把 NACK/异常回包当作成功。"""
        if r != b"A;":
            raise CatError(f"{command} 写入未确认: {hexs(r)}")
        return r

    def spw(self, addr: int, d0: int, d1: int | None = None) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "fram_raw_write", False):
            raise CatError("当前机型配置未启用 FRAM 写入")
        if not (FRAM_ADDRESS_MIN <= addr <= FRAM_ADDRESS_MAX):
            raise ValueError(f"地址须在外部 FRAM 范围内 (0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X})")
        if self._sp_mode() == "single_byte":
            data = d0 if d1 is None else d1
            self.link.write(sp_frame(bytes([0x57, addr >> 8, addr & 0xFF, data & 0xFF])))
            return b""
        if d1 is None:
            raise ValueError("成对 SPW 写入需要两个数据字节")
        r = self._sp(bytes([0x57, addr >> 8, addr & 0xFF, d0 & 0xFF, d1 & 0xFF]), 2)
        return self._require_ack(r, "SPW")

    def spr(self, addr: int) -> bytes:
        if not (FRAM_ADDRESS_MIN <= addr <= FRAM_ADDRESS_MAX):
            raise ValueError(f"地址须在外部 FRAM 范围内 (0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X})")
        if self._sp_mode() == "single_byte":
            r = self._sp(bytes([0x52, addr >> 8, addr & 0xFF]), 8)
            expected_addr = addr.to_bytes(2, "big")
            if (r[:3] != b"SPR" or r[3:5] != expected_addr
                    or r[6] != (sum(r[:6]) & 0xFF) or r[7:] != b";"):
                raise CatError(f"SPR 单字节读回包校验失败 (地址 0x{addr:04X}): {hexs(r)}")
            return r
        r = self._sp(bytes([0x52, addr >> 8, addr & 0xFF]), 9)
        return self._validate_sp_read(r, b"SPR", addr)

    def spw_table(self, addr: int, data: int, pad: int = 0x00) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "settings_table", False):
            raise CatError("当前机型配置未启用设置表写入")
        start = get_rig_value(self.profile, "settings_table", "start_addr")
        end = get_rig_value(self.profile, "settings_table", "end_addr")
        if start is None or end is None or not (int(start) <= addr <= int(end)):
            raise ValueError("当前机型未配置此设置表地址，或地址超出范围")
        if self._sp_mode() == "single_byte":
            return self.spw(addr, data)
        r = self._sp(bytes([0x77, addr >> 8, addr & 0xFF, pad & 0xFF, data & 0xFF]), 2)
        return self._require_ack(r, "SPw")

    def spr_table(self, addr: int) -> bytes:
        start = get_rig_value(self.profile, "settings_table", "start_addr")
        end = get_rig_value(self.profile, "settings_table", "end_addr")
        if addr != 0xFFFF and (start is None or end is None or not (int(start) <= addr <= int(end))):
            raise ValueError("当前机型未配置此设置表地址，或地址超出范围")
        if self._sp_mode() == "single_byte":
            return self.spr(addr)
        r = self._sp(bytes([0x72, addr >> 8, addr & 0xFF]), 9)
        return self._validate_sp_read(r, b"SPr", addr)

    def spm(self, which: str) -> bytes:
        w = which.strip().upper()
        if w == "TR":
            if not get_rig_value(self.profile, "capabilities", "spm_tr", False):
                raise CatError("当前机型配置未声明支持 SPMTR")
            n = int(get_rig_value(self.profile, "responses", "spm_tr_length", 0))
            if n <= 0: raise CatError("当前机型配置未提供 SPM TR 回包长度")
            return self._sp(b"MTR", n)
        if w == "T2" or w == "2":
            if not get_rig_value(self.profile, "capabilities", "spm_t2", False):
                raise CatError("当前机型配置未声明支持 SPMT2")
            n = int(get_rig_value(self.profile, "responses", "spm_t2_length", 0))
            if n <= 0: raise CatError("当前机型配置未提供 SPM T2 回包长度")
            return self._sp(b"MT2", n)
        raise ValueError("SPM 参数为 TR 或 T2")

    def spn_read(self) -> bytes:
        n = int(get_rig_value(self.profile, "responses", "spn_length", 0))
        if n <= 0:
            raise CatError("当前机型配置未提供 SPN 回包长度")
        return self._sp(b"N\xff\xff", n)

    def spn_write(self, value: int) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "service_mode", False) or not get_rig_value(self.profile, "capabilities", "service_menu", False):
            raise CatError("当前机型配置未启用带项目映射的 SPN 写入")
        count = get_rig_value(self.profile, "service_menu", "item_count")
        if not isinstance(count, int) or count <= 0:
            raise CatError("当前机型配置未提供服务菜单项目数")
        if not (0 <= value < count):
            raise ValueError(f"SPN 写值须小于 {count}")
        return self._sp(bytes([0x4E, value >> 8, value & 0xFF]), 2)

    def spa_we(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "spa_we", False):
            raise CatError("当前机型配置未声明支持 SPAWE")
        return self._sp(b"AWE", 2)

    def spa_rd(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "spa_rd", False):
            raise CatError("当前机型配置未声明支持 SPARD")
        table_len = get_rig_value(self.profile, "settings_table", "length")
        if not isinstance(table_len, int) or table_len <= 0:
            raise CatError("当前机型配置未提供 SPARD 设置表长度")
        response_len = 5 + table_len + 2
        return self._sp(b"ARD", response_len, timeout=self._t_for(response_len, 1.2))

    def spa_cl(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "spa_cl", False):
            raise CatError("当前机型配置未声明支持 SPACL")
        return self._sp(b"ACL", 2)

    def spa_et(self) -> bytes:
        if not get_rig_value(self.profile, "capabilities", "spa_et", False):
            raise CatError("当前机型配置未声明支持 SPAET")
        return self._sp(b"AET", 2)

    def spsdr(self, b0: int, b1: int) -> bytes:
        """SPSDR：读取 SDR 相关的 9 字节数据帧。"""
        if not get_rig_value(self.profile, "capabilities", "spsdr", False):
            raise CatError("当前机型配置未声明支持 SPSDR")
        return self._sp(bytes([0x53, 0x44, 0x52, b0 & 0xFF, b1 & 0xFF]), 9)

    # ---- 配置字节 / FRAM 批量 ----
    def read_config_pair(self) -> tuple[int, int, bytes]:
        """读取 配置字节对 配置对，返回 (b0, b1, 原始回包)。"""
        addr = get_rig_value(self.profile, "fram", "config_pair_addr")
        if addr is None:
            raise CatError("当前机型配置未提供配置对地址")
        r = self.spr(int(addr))
        if r[:3] != b"SPR" or len(r) < 9:
            raise CatError(f"SPR 配置读取异常: {hexs(r)}")
        return r[5], r[6], r

    def write_config_pair(self, b0: int, b1: int) -> bytes:
        """写入配置字节对。"""
        if not (0 <= b0 <= 0xFF and 0 <= b1 <= 0xFF):
            raise ValueError("配置字节必须在 0x00–0xFF")
        addr = get_rig_value(self.profile, "fram", "config_pair_addr")
        if addr is None:
            raise CatError("当前机型配置未提供配置对地址")
        return self.spw(int(addr), b0, b1)

    def write_fram(self, start: int, data: bytes, progress=None,
                   cancel=None, verify=False) -> int:
        """把 bytes 逐 2 字节写入外部 FRAM。

        奇数长度时与相邻字节配对写入，并保留未被请求的相邻字节原值；
        最后一字节落在 FRAM 上限时改为与前一个字节配对，避免越界。
        """
        min_addr = FRAM_ADDRESS_MIN
        max_addr = FRAM_ADDRESS_MAX
        if not (min_addr <= start <= max_addr):
            raise ValueError("FRAM 起始地址超出外部 FRAM 范围")
        if start + len(data) - 1 > max_addr:
            raise ValueError("写入范围超过外部 FRAM 上限")
        if not data:
            return 0
        if self._sp_mode() == "single_byte":
            total = len(data)
            for i, value in enumerate(data):
                if cancel is not None and cancel.is_set():
                    raise CatError("已取消")
                self.spw(start + i, value)
                if progress and (i % 32 == 0 or i == total - 1):
                    progress(i + 1, total)
            if verify:
                back = self.read_fram(start, start + len(data) - 1, strict=True)
                if back != data:
                    raise CatError("FRAM 写后回读不一致")
            return len(data)
        total = (len(data) + 1) // 2
        for k in range(total):
            if cancel is not None and cancel.is_set():
                raise CatError("已取消")
            i = k * 2
            if i + 1 < len(data):
                self.spw(start + i, data[i], data[i + 1])
            elif start + i < max_addr:
                # 最后一个奇数字节：读取并保留其后的相邻字节。
                d1 = self.spr(start + i + 1)[5]
                self.spw(start + i, data[i], d1)
            elif i > 0:
                # 最后一个字节正好在 FRAM 上限：与前一个数据字节配对。
                self.spw(start + i - 1, data[i - 1], data[i])
            elif start > min_addr:
                # 只有上限处一个字节：保留前一个字节，写回一对。
                prev = self.spr(start - 1)[5]
                self.spw(start - 1, prev, data[i])
            else:
                raise ValueError("FRAM 上限处的单字节无法安全成对写入")
            if progress and (k % 32 == 0 or k == total - 1):
                progress(k + 1, total)
        if verify:
            back = self.read_fram(start, start + len(data) - 1, strict=True)
            if back != data:
                raise CatError("FRAM 写后回读不一致")
        return len(data)

    def spa_table(self) -> bytes:
        """SPARD table read: validate and return the profile-defined table bytes."""
        r = self.spa_rd()
        table_len = get_rig_value(self.profile, "settings_table", "length")
        if not isinstance(table_len, int) or table_len <= 0:
            raise CatError("当前机型未配置 SPARD 设置表长度")
        if len(r) < 5 + table_len + 2:
            raise CatError(f"SPARD 回包过短: {len(r)}")
        table = r[5:5 + table_len]
        chk = sum(r[:5 + table_len]) & 0xFF
        if r[5 + table_len] != chk:
            raise CatError(f"SPARD 校验失败: 期望 {chk:02X}，收到 {r[5 + table_len]:02X}")
        return table

    @staticmethod
    def parse_jp(r: bytes) -> dict:
        """解析 JP 回包（FTDX10 25 字节 / FT-891 15 字节），返回可读字段。"""
        out = {"raw_hex": r.hex(), "length": len(r)}
        # FTDX10 JP 回 25 字节（含 0x2F0 区 5 字节）；FT-891 回 15 字节。
        # 两种格式都以“6 字节前缀 + 4 hex v + 4 hex ~v”开头，故 >=14 即可解析。
        if len(r) >= 14:
            # JP 回包是 ASCII：当前前缀 + 参数字段 + ';'
            out["head"] = r[:6].decode("latin-1", "replace")
            vh = r[6:10].decode("ascii", "replace").upper()
            wh = r[10:14].decode("ascii", "replace").upper()
            out["v_hex"], out["w_hex"] = vh, wh
            try:
                out["v"] = int(vh, 16)
                out["w"] = int(wh, 16)
                out["complement"] = ((out["v"] ^ out["w"]) == 0xFFFF)
            except ValueError:
                out["complement"] = None
            out["extra_hex"] = r[14:24].decode("ascii", "replace").upper().rstrip(";")
        return out

    # ---- 组合读取 ----
    def read_fram(self, start: int, end: int, progress=None, cancel=None,
                  quiet=True, strict=False):
        """用 SPR 读 [start,end]（含）的外部 FRAM 地址空间，返回 bytes。

        strict=True 时任何一帧读失败都会抛错；备份/编辑器应使用严格模式，
        避免把读失败静默填成 0xFF 后误当成真实数据。
        """
        min_addr = FRAM_ADDRESS_MIN
        max_addr = FRAM_ADDRESS_MAX
        if not (min_addr <= start <= end <= max_addr):
            raise ValueError(f"FRAM 读取范围须在 0x{min_addr:04X}–0x{max_addr:04X} 内")
        buf = bytearray()
        if self._sp_mode() == "single_byte":
            total = end - start + 1
            for i, addr in enumerate(range(start, end + 1)):
                if cancel is not None and cancel.is_set():
                    raise CatError("已取消")
                try:
                    buf.append(self.spr(addr)[5])
                except CatError:
                    if strict:
                        raise
                    buf.append(0xFF)        # 非严格模式：读失败以 0xFF 填充
                if progress and (i % 32 == 0 or i == total - 1):
                    progress(i + 1, total)
            return bytes(buf)
        total = (end - start + 1 + 1) // 2
        n = 0
        for addr in range(start, end + 1, 2):
            if cancel is not None and cancel.is_set():
                raise CatError("已取消")
            try:
                r = self.spr(addr)
                buf += r[5:7]
            except CatError:
                if strict:
                    raise
                buf += b"\xff\xff"          # 非严格模式：读失败以 0xFF 填充
            n += 1
            if progress and (n % 32 == 0 or n == total):
                progress(n, total)
        return bytes(buf[: end - start + 1])

    def read_settings_table(self, progress=None, cancel=None) -> bytes:
        buf = bytearray()
        start = get_rig_value(self.profile, "settings_table", "start_addr")
        end = get_rig_value(self.profile, "settings_table", "end_addr")
        if start is None or end is None:
            raise CatError("当前机型配置未提供设置表地址范围")
        start, end = int(start), int(end)
        total = end - start + 1
        for i, addr in enumerate(range(start, end + 1)):
            if cancel is not None and cancel.is_set():
                raise CatError("已取消")
            r = self.spr_table(addr)
            buf.append(self.sp_data(r))
            if progress and (i % 16 == 0 or i == total - 1):
                progress(i + 1, total)
        return bytes(buf)
