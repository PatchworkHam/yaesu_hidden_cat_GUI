# -*- coding: utf-8 -*-
"""Tkinter UI for Yaesu Hedden CAT; presentation layer only."""
import datetime
import json
import queue
import re
import shutil
import subprocess
import sys
import threading

from ..core import *  # shared protocol API
from ..file_ops import (make_backup, restore_table, restore_fram, load_json, save_json,
                        load_bytes, save_bytes, pack_fram_ti_txt, parse_fram_ti_txt)

_CONFIDENCE_CN = {"confirmed": "已确认", "inferred": "推断", "unknown": "未确认"}
_FRAM_ADDR_RE = re.compile(r"^(?:0[xX])?([0-9A-Fa-f]{1,4})$")
_FRAM_BYTE_RE = re.compile(r"^[0-9A-Fa-f]{1,2}$")

def _system_file(save: bool, **kw):
    """选择文件：Linux 用 zenity；其他系统或不可用时用 Tk 默认对话框。"""
    if sys.platform.startswith("linux") and shutil.which("zenity"):
        args = ["zenity", "--file-selection"]
        if save:
            args.append("--save")
            if kw.get("initialfile"):
                args += ["--filename", kw["initialfile"]]
        try:
            r = subprocess.run(args, capture_output=True, text=True)
            if r.returncode == 0:
                path = r.stdout.strip()
                ext = kw.get("defaultextension") or ""
                if save and ext and path and not path.lower().endswith(ext.lower()):
                    path += ext
                return path
            if r.returncode == 1:
                return ""
        except OSError:
            pass
    from tkinter import filedialog
    return (filedialog.asksaveasfilename if save else filedialog.askopenfilename)(**kw)


def launch_gui(verbose: bool = False):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext


    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.verbose = bool(verbose)
            self.title(APP_TITLE)
            self.geometry("1280x850")
            self.minsize(1040, 700)
            self._setup_style()

            self.link = SerialLink()
            self.cat = HiddenCat(self.link)
            self.logq = queue.Queue()
            self.uiq = queue.Queue()   # 后台线程 → 主线程的 UI 回调队列
            self.busy = False
            self.cancel = threading.Event()
            self._last_enabled_tab = None
            self._tab_guard = False
            self.last_backup = None
            self.detected_device_id = "未查询"
            self.detected_version = "未查询"

            # Model-specific values and optional maps are loaded exclusively from external profiles.
            self.profile_data = load_rig_profiles()
            selected_profile = (self.profile_data["profiles"][0]
                                if self.profile_data.get("profiles") else {})
            self.current_profile_id = selected_profile.get("id", "")
            self.active_profile = dict(selected_profile)
            menu = dict(self.active_profile.get("service_menu", {}) or {})
            variants = menu.get("variants") or []
            self.service_variant = (str(menu.get("default_variant") or
                                       (variants[0].get("id") if variants else "")) or None)
            self.service_items = load_service_items(selected_profile, self.service_variant)
            if variants:
                menu["item_count"] = len(self.service_items)
                self.active_profile["service_menu"] = menu
            self.cat.set_profile(self.active_profile)
            self.fram_regions = load_fram_regions(selected_profile)
            self.cal_table = b""       # 设置表缓存（服务菜单使用）
            self.cfg_pair = None       # 配置字节对 最近一次读取值
            # FRAM 全表缓存：现有值 / 待写值 / 已加载标记，按字节地址索引。
            self.fram_current = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_new = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_known = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_dirty = set()
            self.km_loaded = {}
            self.var_backup_ack = tk.BooleanVar(value=False)  # 写前“已备份”确认
            self.dashboard_state = {}
            self.dashboard_tab = None

            self._build_menu()
            self._build()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.after(80, self._poll)
            if serial is None:
                self.log("⚠ 未检测到 pyserial，请先 `pip install pyserial`")

        def _setup_style(self):
            """Use a clean, modern ttk theme while keeping native platform widgets."""
            style = ttk.Style(self)
            try:
                if "clam" in style.theme_names():
                    style.theme_use("clam")
            except Exception:
                pass
            bg = "#F3F6FA"
            panel = "#FFFFFF"
            ink = "#243247"
            accent = "#2864DC"
            self.configure(background=bg)
            style.configure(".", font=("Segoe UI", 10), foreground=ink)
            style.configure("TFrame", background=bg)
            style.configure("Card.TFrame", background=panel)
            style.configure("TLabel", background=bg, foreground=ink, padding=(1, 2))
            style.configure("Title.TLabel", font=("Segoe UI Semibold", 15), foreground="#152238")
            style.configure("Subtle.TLabel", foreground="#637188")
            style.configure("TButton", padding=(10, 6), relief="flat")
            style.map("TButton", background=[("active", "#E3EBF8")])
            style.configure("Accent.TButton", background=accent, foreground="#FFFFFF", padding=(12, 7))
            style.map("Accent.TButton", background=[("active", "#1E50B5"), ("disabled", "#B8C3D4")],
                      foreground=[("disabled", "#F5F7FA")])
            style.configure("TEntry", padding=5, fieldbackground="#FFFFFF")
            style.configure("TCombobox", padding=5, fieldbackground="#FFFFFF")
            style.configure("TNotebook", background=bg, borderwidth=0, tabmargins=(3, 5, 3, 0))
            style.configure("TNotebook.Tab", padding=(14, 8), font=("Segoe UI", 10))
            # 禁用页签（当前机型不支持）使用灰色前景/背景，明确区别于可用页签。
            style.map("TNotebook.Tab",
                      background=[("disabled", "#E7EAF0"), ("selected", panel), ("active", "#E6ECF5")],
                      foreground=[("disabled", "#A9B2C0"), ("selected", accent)])
            style.configure("TLabelframe", background=bg, bordercolor="#D9E1EC", relief="solid")
            style.configure("TLabelframe.Label", background=bg, foreground="#42536B", font=("Segoe UI Semibold", 10))
            style.configure("Treeview", rowheight=34, background="#FFFFFF", fieldbackground="#FFFFFF",
                            bordercolor="#D9E1EC", font=("Segoe UI", 9))
            style.configure("Treeview.Heading", font=("Segoe UI Semibold", 9), padding=6)
            style.map("Treeview", background=[("selected", "#DCE8FC")], foreground=[("selected", ink)])

        # ---------------- 通用 ----------------
        def _profile_cfg(self):
            # Keep an ordinary Python dict so worker threads never query Tk widgets.
            profile = getattr(self, "active_profile", None)
            if isinstance(profile, dict):
                return profile
            return self._selected_profile() or {}

        def _cfg(self, section, key, default=None):
            return get_rig_value(self._profile_cfg(), section, key, default)

        def _cap(self, name):
            return bool(get_rig_value(self._profile_cfg(), "capabilities", name, False))

        def _power_label(self, bits):
            levels = self._cfg("power", "levels", {})
            mask = int(self._cfg("power", "power_mask", 0))
            return next((str(label) for label, value in levels.items()
                         if int(value) == (int(bits) & mask)), "未知功率等级")

        def _ts_index_from_ui(self):
            return int(self.cmb_ts.get().strip().upper().replace("TS", ""))

        def _ts_note(self, ts):
            """Return the configured caveat for a TS index, or an empty string."""
            invalid = self._cfg("power", "ts_invalid", []) or []
            if any(int(x) == int(ts) for x in invalid):
                return "资料标为无效"
            return str((self._cfg("power", "ts_conditional", {}) or {}).get(str(ts)) or "")

        def _ts_label(self, ts):
            note = self._ts_note(ts)
            return f"TS{ts}（{note}）" if note else f"TS{ts}"

        def _ts_ui_value(self, ts):
            return f"TS{ts}"

        def _exp_bits(self):
            """Return (mask, value) for the EXP field.

            Profiles with a multi-bit mode field (e.g. FT-891 bit6:bit5) set
            ``exp_mask``/``exp_value``; single-bit models fall back to
            ``exp_bit`` so existing profiles keep their behaviour.
            """
            exp_bit = int(self._cfg("power", "exp_bit", 0) or 0)
            exp_mask = int(self._cfg("power", "exp_mask", exp_bit) or 0)
            exp_value = int(self._cfg("power", "exp_value", exp_bit) or 0)
            return exp_mask, exp_value

        def _exp_enabled(self, mode_bits: int) -> bool:
            """Return True when a read mode field should show EXP as enabled.

            ``exp_on_values`` lets a profile accept several read values while
            still writing ``exp_value`` (FT-891 reads 0x40 as EXP-equivalent
            but writes 0x60 for the EXP switch).
            """
            exp_mask, exp_value = self._exp_bits()
            if not exp_mask or mode_bits is None:
                return False
            values = self._cfg("power", "exp_on_values")
            if values is None:
                values = [exp_value]
            try:
                return int(mode_bits) in {int(v) for v in values}
            except (TypeError, ValueError):
                return int(mode_bits) == exp_value

        def _wheel_scroll(self, widget, canvas):
            """让滚轮在控件区的任意子控件上都能滚动画布。"""
            def scroll(event):
                box = canvas.bbox("all")
                if not box or box[3] <= canvas.winfo_height():
                    return "break"
                if event.num == 4:
                    canvas.yview_scroll(-1, "units")
                elif event.num == 5:
                    canvas.yview_scroll(1, "units")
                else:
                    canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
                return "break"

            def walk(w):
                if isinstance(w, (tk.Text, ttk.Treeview)):
                    return
                for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
                    w.bind(seq, scroll, add="+")
                for child in w.winfo_children():
                    walk(child)

            walk(widget)

        def _scroll_setup(self, canvas, win, content):
            """内容未超出时顶对齐且禁用滚动，超出时按内容高度滚动。"""
            def sync(_event=None):
                box = canvas.bbox("all")
                if box:
                    canvas.configure(scrollregion=(0, 0, box[2],
                                                   max(box[3], canvas.winfo_height())))

            content.bind("<Configure>", sync)
            canvas.bind("<Configure>",
                        lambda e: (canvas.itemconfigure(win, width=e.width), sync()))
            self._wheel_scroll(canvas, canvas)

        def ui(self, fn):
            """把 UI 更新排到主线程执行；tkinter 不允许后台线程直接操作控件。"""
            self.uiq.put(fn)

        def _q_append_text(self, widget, text: str, see: bool = True):
            """后台线程安全的文本追加。"""
            def do():
                widget.insert("end", text)
                if see:
                    widget.see("end")
            self.ui(do)

        def log(self, msg: str):
            self.logq.put(("log", msg))

        def status(self, msg: str):
            self.logq.put(("status", msg))

        def _poll(self):
            try:
                while True:
                    kind, msg = self.logq.get_nowait()
                    if kind == "log":
                        if self.verbose:
                            ts = datetime.datetime.now().strftime("%H:%M:%S")
                            print(f"[{ts}] {msg}", flush=True)
                    elif kind == "status":
                        self.var_status.set(msg)
                    elif kind == "busy":
                        self.busy = msg
                        self.btn_cancel.configure(state=("normal" if msg else "disabled"))
            except queue.Empty:
                pass
            try:
                while True:
                    fn = self.uiq.get_nowait()
                    try:
                        fn()
                    except Exception as e:
                        self.log(f"UI 回调错误: {e}")
            except queue.Empty:
                pass
            self.after(80, self._poll)

        def _set_busy(self, b, text=""):
            self.logq.put(("busy", b))
            if text:
                self.status(text)

        def bg(self, fn, done_msgs=None):
            """后台线程执行 fn(cat)；fn 内可用 self.log/self.status。"""
            if self.busy:
                messagebox.showinfo(APP_TITLE, "有任务正在执行，请稍候或点击取消。")
                return
            self.cancel.clear()
            self._set_busy(True, "运行中…")

            def runner():
                try:
                    fn(self.cat)
                except Exception as e:  # noqa
                    self.log(f"✗ 错误: {e}")
                finally:
                    self._set_busy(False, "就绪")
            threading.Thread(target=runner, daemon=True).start()

        def require_open(self) -> bool:
            if not self.link.is_open:
                messagebox.showwarning(APP_TITLE, "请先在“连接”页打开串口。")
                return False
            return True

        def on_cancel(self):
            self.cancel.set()
            self.log("… 已请求取消")

        # ---------------- 菜单 ----------------
        def _build_menu(self):
            m = tk.Menu(self)
            hm = tk.Menu(m, tearoff=0)
            hm.add_command(label=f"Yaesu Hedden CAT {APP_VERSION}", state="disabled")
            hm.add_separator()
            hm.add_command(label="退出", command=self._on_close)
            m.add_cascade(label="|||", menu=hm)
            self.config(menu=m)

        def _on_close(self):
            """Restore AI state and close the serial port before exiting."""
            try:
                self.link.close()
            finally:
                self.destroy()

        # ---------------- 布局 ----------------
        def _build(self):
            top = ttk.Frame(self, padding=(6, 4))
            top.pack(fill="x")
            self.var_status = tk.StringVar(value="就绪")
            ttk.Label(top, textvariable=self.var_status, foreground="#054").pack(side="left")
            self.btn_cancel = ttk.Button(top, text="取消任务", command=self.on_cancel,
                                         state="disabled")
            self.btn_cancel.pack(side="right")

            self.var_model_info = tk.StringVar(value="机型：未选择  |  设备：未连接")
            model_bar = ttk.Frame(self, padding=(8, 0, 8, 5))
            model_bar.pack(fill="x")
            ttk.Label(model_bar, textvariable=self.var_model_info, anchor="w").pack(side="left", fill="x", expand=True)

            self.nb = ttk.Notebook(self)
            self.nb.pack(fill="both", expand=True, padx=6, pady=(0, 4))
            self.nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)
            self._tab_connect()
            self._tab_dashboard()
            self._tab_quick()
            self._tab_power()
            self._tab_fram()
            self._tab_service()
            self._tab_pe()
            self._tab_backup()
            self._tab_term()
            self._refresh_profile_dependent_widgets()
            self._refresh_model_banner()
            self._apply_model_tab_gating()
            self._attach_tooltips()

        def _attach_tooltips(self):
            """给所有按钮/复选框绑定中文悬浮说明（重复文字单独绑定）。"""
            def walk(w):
                for c in w.winfo_children():
                    yield c
                    yield from walk(c)

            for w in walk(self):
                try:
                    txt = w.cget("text")
                except Exception:
                    continue
                tip = BUTTON_TIPS.get(txt)
                if tip is None:
                    for prefix, key in (
                            ("E0 读取", "E0 读取"),
                            ("E8 读取", "E8 读取"),
                            ("SPARD 读取", "SPARD 读取"),
                            ("JP 写入", "JP 写入")):
                        if str(txt).startswith(prefix):
                            tip = BUTTON_TIPS.get(key)
                            break
                if tip:
                    ToolTip(w, tip)
            for attr, tip in (
                ("btn_term_ascii", "发送 CAT 文本命令（自动补结束符）并显示回包。"),
                ("btn_term_hex", "高级功能：按原始字节发送协议帧。"),
            ):
                w = getattr(self, attr, None)
                if w is not None:
                    ToolTip(w, tip)

        def _mktext(self, parent, height=12):
            t = scrolledtext.ScrolledText(parent, height=height, font=("monospace", 10))
            return t

        def _tree(self, parent, cols, headings, height):
            """创建带纵向/横向滚动条的 Treeview，返回 (容器, tree)。

            headings 为 (列名, 表头, 宽度) 列表；滚动条保证长表/宽表完整可见。
            """
            box = ttk.Frame(parent)
            tree = ttk.Treeview(box, columns=cols, show="headings", height=height)
            for c, txt, width in headings:
                tree.heading(c, text=txt)
                tree.column(c, width=width, anchor="w")
            ybar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
            xbar = ttk.Scrollbar(box, orient="horizontal", command=tree.xview)
            tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
            ybar.pack(side="right", fill="y")
            xbar.pack(side="bottom", fill="x")
            tree.pack(side="left", fill="both", expand=True)
            return box, tree

        # ---------------- Tab: 仪表盘 ----------------
        def _tab_dashboard(self):
            f = ttk.Frame(self.nb, padding=12)
            self.nb.add(f, text="仪表盘")
            self.dashboard_tab = f

            top = ttk.Frame(f); top.pack(fill="x", pady=(0, 4))
            ttk.Button(top, text="刷新仪表盘", command=self.do_dashboard_refresh).pack(side="left")
            ttk.Label(top, text="只显示机型/版本/地区/功率配置；不读取频率、模式等正常操作数据。",
                      style="Subtle.TLabel").pack(side="left", padx=10)

            hero = tk.Frame(f, bg="#F3F6FA")
            hero.pack(fill="x", pady=(4, 10))
            self.dash_cards = {}
            for i, (key, title) in enumerate((("model", "机型"), ("device", "设备 / 版本"),
                                              ("link", "串口"), ("config", "地区 / 功率"))):
                hero.columnconfigure(i, weight=1, uniform="dash")
                card = tk.Frame(hero, bg="#FFFFFF", highlightbackground="#D9E1EC",
                                highlightthickness=1, bd=0)
                card.grid(row=0, column=i, sticky="nsew", padx=(0, 10) if i < 3 else 0)
                tk.Label(card, text=title, bg="#FFFFFF", fg="#637188",
                         font=("Segoe UI", 9), anchor="w").pack(fill="x", padx=12, pady=(9, 0))
                value = tk.Label(card, text="—", bg="#FFFFFF", fg="#152238",
                                 font=("Segoe UI Semibold", 12), anchor="w",
                                 justify="left", wraplength=280)
                value.pack(fill="x", padx=12, pady=(1, 0))
                sub = tk.Label(card, text="", bg="#FFFFFF", fg="#637188",
                               font=("Segoe UI", 9), anchor="w",
                               justify="left", wraplength=280)
                sub.pack(fill="x", padx=12, pady=(0, 9))
                self.dash_cards[key] = (value, sub)

            box = ttk.Frame(f); box.pack(fill="both", expand=True)
            self.dashboard_tree = ttk.Treeview(
                box, columns=("value",), show="tree headings", height=18)
            self.dashboard_tree.heading("#0", text="项目")
            self.dashboard_tree.heading("value", text="配置")
            self.dashboard_tree.column("#0", width=240, stretch=False)
            self.dashboard_tree.column("value", width=880)
            ybar = ttk.Scrollbar(box, orient="vertical", command=self.dashboard_tree.yview)
            self.dashboard_tree.configure(yscrollcommand=ybar.set)
            ybar.pack(side="right", fill="y")
            self.dashboard_tree.pack(side="left", fill="both", expand=True)
            self.dashboard_tree.tag_configure(
                "section", background="#E8EEF7", foreground="#243247",
                font=("Segoe UI Semibold", 10))
            self.dashboard_tree.tag_configure("warn", foreground="#A13D38")
            self.dashboard_tree.tag_configure("ok", foreground="#0B6B3A")
            self._render_dashboard()

        def _dash_card(self, key, value, sub=""):
            widgets = getattr(self, "dash_cards", {}).get(key)
            if not widgets:
                return
            value_label, sub_label = widgets
            value_label.configure(text=value or "—")
            sub_label.configure(text=sub or "")

        def _render_dashboard(self):
            if not hasattr(self, "dashboard_tree"):
                return
            p = self._selected_profile() or {}
            s = self.dashboard_state or {}
            name = p.get("name", p.get("id", "未选择"))
            verified = "真机已验证" if p.get("verified") else "未做真机验证"
            device_id = getattr(self, "detected_device_id", "未查询")
            version = getattr(self, "detected_version", "未查询")
            port = getattr(self.link, "port", None)
            link_fmt = ("TCP · 串口参数由桥接端决定" if self.link.is_tcp else
                        f"{self.link.baud or '—'} bps · "
                        f"{self.link.bytesize or '—'}{self.link.parity or '—'}{self.link.stopbits or '—'} · "
                        f"{self.link.flow_control_mode or '—'}")

            # 顶部摘要卡片
            self._dash_card("model", name, f"{p.get('id', '—')} · {verified}")
            self._dash_card("device", device_id, f"版本 {version}")
            self._dash_card("link", port or "未连接", link_fmt if port else "打开串口后显示")

            sections = []
            identity = [
                ("配置 ID", p.get("id", "—"), None),
                ("权威 CAT ID", p.get("cat_id", "—"), None),
                ("设备 ID", device_id, None),
                ("版本", version, None),
                ("验证状态", verified, "ok" if p.get("verified") else "warn"),
            ]
            sections.append(("身份与版本", identity))

            conn = [("串口", port or "未连接", None)]
            if port:
                conn.append(("串口参数", link_fmt, None))
            sections.append(("连接", conn))

            power_model = str(get_rig_value(p, "power", "model", "") or "")
            is_region = (power_model in ("region_continuous", "region_slots")
                         or bool((p.get("power") or {}).get("region")))
            is_fram7 = (not is_region
                        and get_rig_value(p, "fram", "config_pair_addr") is not None)
            cfg_value, cfg_sub = "未查询", ""
            power = []
            if is_region:
                title = "地区"
                cfg_sub = "点击“刷新仪表盘”读取地区配置"
                if s.get("region_error"):
                    cfg_value, cfg_sub = "读取失败", str(s["region_error"])
                    power.append(("地区", f"读取失败（{s['region_error']}）", "warn"))
                elif s.get("region_code") is not None:
                    code = s["region_code"]
                    region_name = s.get("region_name", "未确认")
                    bands = s.get("region_bands") or []
                    caps = s.get("region_caps")
                    cfg_value = f"0x{code:04X} {region_name}"
                    band_text = fmt_ranges(bands) + " MHz" if bands else "该区域无发射表"
                    max_pwr = f"{max(caps)} W" if caps else "未配置"
                    cfg_sub = f"最大 {max_pwr} · {band_text}"
                    power.append(("地区码", f"0x{code:04X}", None))
                    power.append(("地区名称", region_name, None))
                    power.append(("当前最大功率", max_pwr, None))
                    power.append(("发射频段", band_text, None))
                    if caps:
                        power.append(("分频段上限",
                                      " / ".join(str(x) for x in caps) + " W", None))
                else:
                    power.append(("地区", "未查询", None))
            elif is_fram7:
                title = "FRAM[7] 功率 / 频段"
                cfg_sub = "点击“刷新仪表盘”读取功率/频段配置"
                if s.get("cfg_pair"):
                    b0, b1 = s["cfg_pair"]
                    ts_mask = int(self._cfg("power", "ts_mask", 0) or 0)
                    pwr_mask = int(self._cfg("power", "power_mask", 0) or 0)
                    ts = b1 & ts_mask
                    ts_text = self._ts_label(ts) if ts_mask else "未配置"
                    pwr_text = self._power_label(b1 & pwr_mask) if pwr_mask else "未配置"
                    exp_mask, _ = self._exp_bits()
                    mode_bits = b1 & exp_mask if exp_mask else None
                    ranges, _ = effective_ranges(
                        ts, self._exp_enabled(mode_bits) if mode_bits is not None else False,
                        self._profile_cfg(), mode_bits)
                    band_text = fmt_ranges(ranges) + " MHz" if ranges else "未配置"
                    cfg_value = f"最大功率 {pwr_text}"
                    cfg_sub = band_text
                    if ts_mask:
                        cfg_sub += f" · {ts_text}"
                    power.append(("配置对", f"0x{b0:02X} 0x{b1:02X}", None))
                    power.append(("当前最大功率", pwr_text, None))
                    power.append(("发射频段", band_text, None))
                    if ts_mask:
                        power.append(("频段组合", ts_text, None))
                else:
                    power.append(("FRAM[7]", "未查询", None))
            else:
                title = "地区 / 功率"
                cfg_value = "未配置"
                power.append(("配置", "该机型无地区/功率配置读取", None))
            sections.append((title, power))
            self._dash_card("config", cfg_value, cfg_sub)

            caps = [(k, v) for k, v in (p.get("capabilities", {}) or {}).items() if v]
            features = [("已启用功能", ", ".join(k for k, _ in caps) if caps else "无", None)]
            sections.append(("功能能力", features))

            for iid in self.dashboard_tree.get_children():
                self.dashboard_tree.delete(iid)
            for i, (title, rows) in enumerate(sections):
                parent = f"dsec{i}"
                self.dashboard_tree.insert(
                    "", "end", iid=parent, text=title, values=("",), open=True,
                    tags=("section",))
                for j, (key, value, tag) in enumerate(rows):
                    self.dashboard_tree.insert(
                        parent, "end", iid=f"{parent}_{j}", text=key, values=(value,),
                        tags=((tag,) if tag else ()))

        def _set_dashboard_state(self, state):
            self.dashboard_state = dict(state or {})
            self.dashboard_state["power_model"] = (self.dashboard_state.get("power_model")
                                                   or get_rig_value(self._profile_cfg(), "power", "model"))
            self._render_dashboard()
            if self.dashboard_tab is not None:
                self.nb.select(self.dashboard_tab)

        def _read_dashboard_state(self, cat, profile=None):
            """Read only configuration-level facts for the dashboard."""
            state = {}
            profile = profile or self._profile_cfg()
            power = profile.get("power", {}) or {}
            model = power.get("model")
            region = power.get("region") or {}
            if region:
                try:
                    code, _info = cat.region_read()
                    meta = (region.get("codes", {}) or {}).get(f"0x{code:04X}", {})
                    row = meta.get("row")
                    rows = region.get("cap_rows") or []
                    state.update(region_code=code,
                                 region_name=meta.get("name", "未确认"),
                                 region_bands=meta.get("bands", []),
                                 region_row=row,
                                 region_caps=(rows[row] if isinstance(row, int) and 0 <= row < len(rows) else None))
                except Exception as exc:
                    state["region_error"] = str(exc)

            elif (get_rig_value(profile, "fram", "config_pair_addr") is not None
                  and get_rig_value(profile, "capabilities", "power_config_read", False)):
                try:
                    b0, b1, _r = cat.read_config_pair()
                    state["cfg_pair"] = (b0, b1)
                except Exception:
                    pass
            state["power_model"] = model
            return state

        def do_dashboard_refresh(self):
            if not self.require_open():
                return
            def job(cat):
                state = self._read_dashboard_state(cat)
                self.ui(lambda: self._set_dashboard_state(state))
            self.bg(job)

        # ---------------- Tab: 连接 ----------------
        def _tab_connect(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="连接")
            model_row = ttk.Frame(f)
            model_row.pack(fill="x", pady=4)
            ttk.Label(model_row, text="机型:").pack(side="left")
            self.cmb_profile = ttk.Combobox(
                model_row, width=40, state="readonly",
                values=self._profile_names())
            self.cmb_profile.pack(side="left", padx=4)
            if self.cmb_profile["values"]:
                self.cmb_profile.set(self.cmb_profile["values"][0])
            self.cmb_profile.bind("<<ComboboxSelected>>", self.on_profile_change)
            row = ttk.Frame(f)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text="连接方式:").pack(side="left")
            self.cmb_link = ttk.Combobox(row, width=6, state="readonly", values=("串口", "TCP"))
            self.cmb_link.set("串口")
            self.cmb_link.pack(side="left", padx=4)
            self.cmb_link.bind("<<ComboboxSelected>>", self._on_link_mode)

            # 端口与 TCP 端点共用一个位置，由“连接方式”决定显示哪一个。
            link_io = ttk.Frame(row)
            link_io.pack(side="left", fill="x", expand=True)
            self.port_box = ttk.Frame(link_io)
            ttk.Label(self.port_box, text="端口:").pack(side="left", padx=(8, 2))
            self.cmb_port = ttk.Combobox(self.port_box, width=22)
            self.cmb_port.pack(side="left", padx=4)
            ttk.Button(self.port_box, text="刷新", command=self.refresh_ports).pack(side="left")
            self.tcp_box = ttk.Frame(link_io)
            ttk.Label(self.tcp_box, text="TCP 端点:").pack(side="left", padx=(8, 2))
            self.ent_tcp = ttk.Entry(self.tcp_box, width=22)
            self.ent_tcp.insert(0, "127.0.0.1:2000")
            self.ent_tcp.pack(side="left", padx=4)

            row2 = ttk.Frame(f)
            row2.pack(fill="x", pady=4)
            ttk.Label(row2, text="波特率:").pack(side="left")
            self.cmb_baud = ttk.Combobox(row2, width=10, values=("4800", "9600", "19200", "38400", "57600", "115200"),
                                         state="readonly")
            initial_baud = self._cfg("serial", "baud_default")
            self.cmb_baud.set(str(initial_baud) if initial_baud in (4800, 9600, 19200, 38400, 57600, 115200) else "")
            self.cmb_baud.pack(side="left", padx=4)
            ttk.Label(row2, text="停止位:").pack(side="left", padx=(10, 2))
            self.cmb_stopbits = ttk.Combobox(row2, width=4, values=("1", "2"), state="readonly")
            initial_stopbits = self._cfg("serial", "stop_bits")
            self.cmb_stopbits.set(str(initial_stopbits) if initial_stopbits in (1, 2) else "")
            self.cmb_stopbits.pack(side="left", padx=4)
            ttk.Label(row2, text="流控:").pack(side="left", padx=(10, 2))
            self.cmb_flow = ttk.Combobox(row2, width=8, state="readonly",
                                         values=("none", "rtscts", "xonxoff", "dsrdtr"))
            flow_default = self._cfg("serial", "flow_control_mode", "none")
            self.cmb_flow.set(str(flow_default))
            self.cmb_flow.pack(side="left", padx=4)
            self.btn_open = ttk.Button(row2, text="打开", command=self.toggle_open)
            self.btn_open.pack(side="left", padx=10)

            info = ttk.Label(f, foreground="#555", justify="left", text=(
                "选择机型后连接电台；本地串口按机器内设置填写参数。\n"
                "TCP 串口填 host:port（如 ser2net 桥接），串口参数由桥接端决定。\n"
                "帧以 ';' 结束；命令能力由机型配置决定。"))
            info.pack(anchor="w", pady=8)
            self._on_link_mode()
            self.refresh_ports()

        def _on_link_mode(self, _event=None):
            """只显示当前连接方式对应的输入控件。"""
            if self.cmb_link.get() == "TCP":
                self.port_box.pack_forget()
                self.tcp_box.pack(side="left")
            else:
                self.tcp_box.pack_forget()
                self.port_box.pack(side="left")

        def refresh_ports(self):
            if list_ports is None:
                self.cmb_port["values"] = ()
                return
            ports = [p.device for p in list_ports.comports()]
            self.cmb_port["values"] = ports
            if ports and not self.cmb_port.get():
                self.cmb_port.set(ports[0])

        def toggle_open(self):
            if self.link.is_open:
                restored_ai = self.link.close()
                self.btn_open.configure(text="打开")
                self.status("已关闭")
                self._refresh_model_banner()
                self.log("连接已关闭" + ("；已发送 AI1; 恢复 AI 自动信息" if restored_ai else ""))
            else:
                tcp = self.cmb_link.get() == "TCP"
                target = self.ent_tcp.get().strip() if tcp else self.cmb_port.get().strip()
                if not target:
                    messagebox.showwarning(APP_TITLE, "请填写 TCP 端点" if tcp else "请选择端口")
                    return
                try:
                    if not self.cmb_baud.get().strip():
                        raise ValueError("当前机型未设置默认波特率，请先选择与电台 CAT RATE 一致的值")
                    if not self.cmb_stopbits.get().strip():
                        raise ValueError("当前机型未设置停止位，请按电台资料选择 1 或 2")
                    stopbits = int(self.cmb_stopbits.get())
                    serial_cfg = self._profile_cfg().get("serial", {})
                    data_bits = serial_cfg.get("data_bits")
                    parity = serial_cfg.get("parity")
                    flow_mode = self.cmb_flow.get().strip().lower()
                    self.link.open(
                        target, int(self.cmb_baud.get()), stopbits=stopbits,
                        bytesize=int(data_bits), parity=str(parity),
                        flow_control_mode=str(flow_mode), tcp=tcp)
                    self.btn_open.configure(text="关闭")
                    desc = self.link.describe()
                    self.status(f"已打开 {desc}")
                    self.log(f"连接已打开: {desc}")
                    self._refresh_model_banner()
                    self.bg(self._probe_connected_rig)
                except Exception as e:
                    messagebox.showerror(APP_TITLE, f"打开失败: {e}")

        def _probe_connected_rig(self, cat):
            """Check AI auto-information, then read CAT ID and VE version."""
            profile_for_dashboard = self._profile_cfg()
            try:
                cat.prepare_serial_session()
            except Exception as exc:
                self.log(f"AI 状态检查未成功（不影响连接）: {exc}")
            try:
                rid = cat.id_read()
                id_text = rid.decode('latin-1', 'replace').strip() or hexs_ascii(rid)
                self.log(f"设备 ID: {id_text}")
                matched = self._match_profile(id_text)
                if matched and matched.get("id") != self.current_profile_id:
                    # 权威 ID 与所选配置不符时，自动切换到配置文件中的正确机型。
                    cat.set_profile(matched)
                    self.ui(lambda p=matched: self._apply_detected_profile(p))
                elif not matched:
                    self.log("设备 ID 未匹配任何机型配置，请手动选择与实机一致的机型")
                self.ui(lambda value=id_text: self._set_detected_identity(device_id=value))
                profile_for_dashboard = matched or self._profile_cfg()
            except Exception as exc:
                self.log(f"ID 查询未成功（不代表连接失败）: {exc}")
            try:
                r = cat.ve()
                version_text = r.decode('latin-1', 'replace').strip() or hexs_ascii(r)
                self.log(f"固件/VE 信息: {version_text}")
                self.ui(lambda value=version_text: self._set_detected_identity(version=value))
            except Exception as exc:
                self.log(f"VE 查询未成功；请核对机型配置和 CAT RATE: {exc}")
            try:
                state = self._read_dashboard_state(cat, profile_for_dashboard)
                self.ui(lambda value=state: self._set_dashboard_state(value))
            except Exception as exc:
                self.log(f"仪表盘读取未完成: {exc}")

        def _match_profile(self, id_text):
            """按权威 ID 回包匹配可用机型配置。"""
            text = str(id_text).upper()
            for p in self.profile_data.get("profiles", []):
                cid = str(p.get("cat_id", "")).strip().upper()
                if cid and cid in text:
                    return p
            return None

        def _apply_detected_profile(self, p):
            """把 ID 自动识别出的配置同步到界面。"""
            self._activate_profile(p)
            self.log(f"已自动切换机型: {p.get('name', p.get('id'))}")

        def _set_detected_identity(self, device_id=None, version=None):
            if device_id is not None:
                self.detected_device_id = device_id
            if version is not None:
                self.detected_version = version
            self._refresh_model_banner()

        # ---------------- Tab: 快捷命令 ----------------
        def _tab_quick(self):
            """高级维护页：命令区可滚动，输出区固定并可拖动分隔条调整高度。"""
            outer = ttk.Frame(self.nb, padding=6)
            self.nb.add(outer, text="高级维护")
            paned = ttk.PanedWindow(outer, orient="vertical")
            paned.pack(fill="both", expand=True)

            controls = ttk.Frame(paned)
            canvas = tk.Canvas(controls, highlightthickness=0, bg="#F3F6FA",
                               width=900, height=360)
            vbar = ttk.Scrollbar(controls, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=vbar.set)
            vbar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            f = ttk.Frame(canvas, padding=(4, 2, 8, 2))
            win = canvas.create_window((0, 0), window=f, anchor="nw")
            self._scroll_setup(canvas, win, f)
            paned.add(controls, weight=3)

            def group(title):
                box = ttk.LabelFrame(f, text=title)
                box.pack(fill="x", pady=3)
                row = ttk.Frame(box)
                row.pack(fill="x", padx=6, pady=4)
                return row

            def btn(parent, text, cmd, width=22):
                b = ttk.Button(parent, text=text, command=cmd, width=width)
                b.pack(side="left", padx=4)
                return b

            def lbl(parent, text, **kw):
                ttk.Label(parent, text=text, **kw).pack(side="left", padx=(8, 2))

            def entry(parent, width, initial=None):
                e = ttk.Entry(parent, width=width)
                if initial is not None:
                    e.insert(0, initial)
                e.pack(side="left", padx=4)
                return e

            # --- 设备标识 / 维护数据 ---
            row = group("设备标识 / 维护数据 (VE / ID / FD)")
            btn(row, "读取设备版本", self.do_ve)
            btn(row, "读取设备识别信息", self.do_id_read, 18)
            lbl(row, "维护数据通道:")
            self.cmb_fd = ttk.Combobox(row, width=4, values=("0", "1", "2"), state="readonly")
            self.cmb_fd.set("0")
            self.cmb_fd.pack(side="left", padx=4)
            self.btn_fd_read = btn(row, "读取维护数据", self.do_fd_read, 16)

            row = group("维护数据写入 (FD)")
            lbl(row, "FD 写值(8 hex):")
            self.ent_fd = entry(row, 12)
            self.btn_fd_write = btn(row, "写入维护数据（高级）", self.do_fd_write, 20)

            # --- CW 消息存储（KM：5 个独立槽，每槽 ≤50 字符） ---
            cw_box = ttk.LabelFrame(f, text="CW 消息存储 (KM · 多槽)")
            cw_box.pack(fill="x", pady=3)
            cw_grid = ttk.Frame(cw_box)
            cw_grid.pack(fill="x", padx=6, pady=4)
            self.km_entries = []
            for slot in range(1, 6):
                ttk.Label(cw_grid, text=f"槽 {slot}", width=6).grid(
                    row=slot - 1, column=0, sticky="w", pady=1)
                e = ttk.Entry(cw_grid, width=64)
                e.grid(row=slot - 1, column=1, sticky="we", padx=(2, 6), pady=1)
                self.km_entries.append(e)
            cw_grid.columnconfigure(1, weight=1)
            cw_btns = ttk.Frame(cw_box)
            cw_btns.pack(fill="x", padx=6, pady=(0, 4))
            self.btn_km_read = ttk.Button(cw_btns, text="读取全部槽", command=self.do_km_read_all, width=14)
            self.btn_km_read.pack(side="left", padx=4)
            ttk.Label(cw_btns, text="槽位:").pack(side="left", padx=(8, 2))
            self.cmb_km_slot = ttk.Combobox(cw_btns, width=4, state="readonly",
                                            values=tuple(str(i) for i in range(1, 6)))
            self.cmb_km_slot.set("1")
            self.cmb_km_slot.pack(side="left")
            self.btn_km_write_selected = ttk.Button(cw_btns, text="写入选中槽", command=self.do_km_write_selected, width=14)
            self.btn_km_write_selected.pack(side="left", padx=4)
            self.btn_km_clear = ttk.Button(cw_btns, text="清空选中槽", command=self.do_km_clear, width=14)
            self.btn_km_clear.pack(side="left", padx=4)
            self.btn_km_write_changed = ttk.Button(cw_btns, text="写入修改的槽", command=self.do_km_write_changed, width=16)
            self.btn_km_write_changed.pack(side="left", padx=4)
            self.var_km_status = tk.StringVar(value="未读取（空文本写入会清空该槽）")
            ttk.Label(cw_btns, textvariable=self.var_km_status, style="Subtle.TLabel").pack(side="left", padx=8)

            # --- CW 单条文本缓冲（KT，部分机型支持） ---
            row = group("CW 单条文本缓冲 (KT)")
            self.btn_kt_read = btn(row, "读取缓冲余量", self.do_kt_read, 16)
            lbl(row, "文本:")
            self.ent_kt = entry(row, 34)
            self.btn_kt_write = btn(row, "写入单条文本", self.do_kt_write, 16)
            self.btn_kt_clear = btn(row, "清空单条文本", self.do_kt_clear, 16)

            # --- 频率偏移微调 / 维护触发 ---
            row = group("频率偏移微调 / 维护触发 (EO / EK)")
            lbl(row, "EO 参数:")
            self.ent_eo = entry(row, 10, "0+0000")
            self.btn_eo = btn(row, "高级频率偏移微调", self.do_eo, 22)
            lbl(row, "仅在明确了解偏移参数时使用", foreground="#555")
            self.btn_ek = btn(row, "EK 触发", self.do_ek, 12)

            # --- JP / 诊断转储 ---
            row = group("JP / 诊断转储 (E0 / E8)")
            self.btn_jp_read_quick = btn(row, "JP 读 (当前前缀)", self.do_jp_read, 22)
            lbl(row, "JP 数值 (16 位 hex):")
            self.ent_jp_value = entry(row, 8)
            lbl(row, "补码:")
            self.var_jp_complement = tk.StringVar(value="----")
            ttk.Label(row, textvariable=self.var_jp_complement,
                      foreground="#555").pack(side="left", padx=(0, 6))
            self.ent_jp_value.bind("<KeyRelease>", self._update_jp_complement)
            self.btn_jp_write = btn(row, "JP 写入", self.do_jp_write, 12)
            e0_len = self._cfg("dumps", "e0_length")
            e8_len = self._cfg("dumps", "e8_length")
            self.btn_e0 = btn(row, f"E0 读取 ({e0_len or '未配置'})", self.do_e0, 18)
            self.btn_e8 = btn(row, f"E8 读取 ({e8_len or '未配置'})", self.do_e8, 18)

            # --- SP 维护帧（只读类） ---
            row = group("SP 维护帧·只读 (SPARD / SPM / SPN)")
            table_len = self._cfg("settings_table", "length")
            self.btn_spard = btn(row, f"SPARD 读取 ({table_len or '未配置'}B)", self.do_spard, 22)
            self.btn_spm_tr = btn(row, "SPM TR", lambda: self.do_spm("TR"), 10)
            self.btn_spm_t2 = btn(row, "SPM T2", lambda: self.do_spm("T2"), 10)
            self.btn_spn_read_quick = btn(row, "SPN 读取当前项", self.do_spn_read, 18)

            # --- SP 维护帧（写入类） ---
            row = group("SP 维护帧·写入 (SPAWE / SPACL / SPAET / SPN)")
            self.btn_spawe = btn(row, "SPAWE 写使能", self.do_spa_we, 14)
            self.btn_spacl = btn(row, "SPACL 清除", self.do_spa_cl, 12)
            self.btn_spaet = btn(row, "SPAET", self.do_spa_et, 10)
            lbl(row, "SPN 写 N:")
            self.ent_spn_write = entry(row, 8, "000")
            self.btn_spn_write_quick = btn(row, "SPN 写", self.do_spn_write, 10)

            # --- SPSDR ---
            row = group("SPSDR 读取")
            lbl(row, "SPSDR b0/b1:")
            self.ent_spsdr0 = entry(row, 5, "00")
            self.ent_spsdr1 = entry(row, 5, "00")
            self.btn_spsdr = btn(row, "SPSDR 读", self.do_spsdr, 12)

            # --- 模型隐藏命令（原始帧） ---
            row = group("模型隐藏命令（原始帧）")
            lbl(row, "命令:")
            self.cmb_hidden = ttk.Combobox(
                row, width=10, state="readonly",
                values=tuple(get_rig_value(self._profile_cfg(), "hidden_commands", []) or []))
            if self.cmb_hidden["values"]:
                self.cmb_hidden.set(self.cmb_hidden["values"][0])
            self.cmb_hidden.pack(side="left", padx=4)
            lbl(row, "参数:")
            self.ent_hidden_args = entry(row, 24)
            self.btn_hidden_send = btn(row, "发送隐藏命令", self.do_hidden_send, 16)

            # --- 服务模式入口（由“功率 / 频段”页移入） ---
            box3 = ttk.LabelFrame(f, text="服务模式入口")
            box3.pack(fill="x", pady=3)
            ttk.Label(box3, foreground="#a00", justify="left", text=(
                "服务模式命令会按机型配置生成，会复位设备。\n"
                "不要将未知 ZZ 操作码作为退出命令；写入或复位前应先备份并确认配置。"),
                wraplength=1050).pack(anchor="w", padx=8, pady=4)
            self.btn_zz = ttk.Button(box3, text="进入服务模式（会复位）",
                                     command=self.do_service_mode)
            self.btn_zz.pack(anchor="w", padx=8, pady=(0, 6))

            log_box = ttk.LabelFrame(paned, text="维护命令输出（拖动分隔条可调整高度）")
            self.txt_quick = self._mktext(log_box, 4)
            self.txt_quick.pack(fill="both", expand=True, padx=4, pady=4)
            paned.add(log_box, weight=2)
            self.quick_paned = paned
            self._quick_sash_ready = False

            def _init_sash(_event=None):
                if self._quick_sash_ready or paned.winfo_height() < 140:
                    return
                self._quick_sash_ready = True
                try:
                    paned.sashpos(0, max(140, paned.winfo_height()
                                        - self.txt_quick.winfo_reqheight() - 38))
                except tk.TclError:
                    pass
            canvas.bind("<Map>", _init_sash, add="+")
            self._wheel_scroll(f, canvas)

        # --- 快捷命令实现 ---
        def _q_show_quick(self, title, text):
            self._q_append_text(self.txt_quick, f"── {title} ──\n{text}\n")

        def do_ve(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.ve()
                self.log(f"VE: {hexs_ascii(r)}")
                self.log(f"VE 文本: {r.decode('latin-1')}")
                self._q_show_quick("VE", f"{hexs_ascii(r)}\n{r.decode('latin-1')}")
            self.bg(job)

        def do_fd_read(self):
            if not self.require_open(): return
            x = int(self.cmb_fd.get())
            def job(cat):
                r = cat.fd_read(x)
                self._q_show_quick(f"FD 读 通道{x}", hexs_ascii(r))
            self.bg(job)

        def do_fd_write(self):
            if not self.require_open(): return
            h = self.ent_fd.get().strip().upper()
            if not self._require_backup_ack():
                return
            if not messagebox.askyesno(APP_TITLE, f"确认写入 FD 维护数据 {h}？会修改表头/校准字段。"):
                return
            def job(cat):
                r = cat.fd_write(h)
                self._q_show_quick("FD 写", f"({h}) 回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def _km_slots(self):
            n = int(self._cfg("cw_messages", "slots", 5) or 5)
            return max(1, min(n, len(self.km_entries)))

        def _km_selected(self):
            try:
                slot = int(self.cmb_km_slot.get())
            except (TypeError, ValueError):
                slot = 1
            return max(1, min(slot, self._km_slots()))

        def _km_set_row(self, slot, text):
            e = self.km_entries[slot - 1]
            e.delete(0, "end")
            if text:
                e.insert(0, text)

        def do_km_read_all(self):
            """读取全部 CW 消息槽（KM 1..N）。"""
            if not self.require_open(): return
            slots = self._km_slots()
            def job(cat):
                result = {}
                for slot in range(1, slots + 1):
                    result[slot] = cat.km_read(slot)
                    self.log(f"KM{slot}: {result[slot]!r}")
                def show():
                    for slot, text in result.items():
                        self._km_set_row(slot, text)
                    self.km_loaded = dict(result)
                    self.var_km_status.set(f"已读取 {len(result)} 个槽")
                self.ui(show)
                self._q_show_quick("KM 读取", "\n".join(
                    (f"{s}: {t!r}" if t else f"{s}: (空)")
                    for s, t in result.items()))
            self.bg(job)

        def do_km_write_selected(self):
            """把当前输入框内容写入选中槽；空文本等价于清空。"""
            if not self.require_open(): return
            slot = self._km_selected()
            text = self.km_entries[slot - 1].get()
            if not text:
                self.do_km_clear()
                return
            def job(cat):
                r = cat.km_write(slot, text)
                self.log(f"KM{slot} 写入 {text!r}: {hexs_ascii(r) if r else '无回包'}")
                def show():
                    self.km_loaded[slot] = text.upper().rstrip(" ")
                    self.var_km_status.set(f"槽 {slot} 已写入 {len(text)} 字符")
                self.ui(show)
            self.bg(job)

        def do_km_write_changed(self):
            """只写输入内容与最近读取值不同的槽。"""
            if not self.require_open(): return
            changed = []
            for slot in range(1, self._km_slots() + 1):
                text = self.km_entries[slot - 1].get()
                if text.upper().rstrip(" ") != self.km_loaded.get(slot, ""):
                    changed.append((slot, text))
            if not changed:
                self.var_km_status.set("没有修改的槽")
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    "将写入以下 CW 槽：\n" +
                    "\n".join(f"槽 {s}: {t!r}" for s, t in changed) +
                    "\n\n空文本会清空该槽。继续？"):
                return
            def job(cat):
                for slot, text in changed:
                    r = cat.km_write(slot, text or "}")
                    self.log(f"KM{slot} 写入 {text!r}: {hexs_ascii(r) if r else '无回包'}")
                def show():
                    for slot, text in changed:
                        self.km_loaded[slot] = text.upper().rstrip(" ")
                    self.var_km_status.set(f"已写入 {len(changed)} 个槽")
                self.ui(show)
            self.bg(job)

        def do_km_clear(self):
            """用固件终止符 0x7D 清空选中槽（计数写 0）。"""
            if not self.require_open(): return
            slot = self._km_selected()
            if not messagebox.askyesno(APP_TITLE, f"清空 CW 槽 {slot}？"):
                return
            def job(cat):
                r = cat.km_write(slot, "}")
                self.log(f"KM{slot} 清空: {hexs_ascii(r) if r else '无回包'}")
                def show():
                    self._km_set_row(slot, "")
                    self.km_loaded[slot] = ""
                    self.var_km_status.set(f"槽 {slot} 已清空")
                self.ui(show)
            self.bg(job)

        def do_kt_read(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.kt_read()
                self._q_show_quick("KT 读余量", hexs_ascii(r))
            self.bg(job)

        def do_kt_write(self):
            if not self.require_open(): return
            t = self.ent_kt.get()
            def job(cat):
                r = cat.kt_write(t)
                self._q_show_quick("KT 写", f"({t!r}) 回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_kt_clear(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.kt_clear()
                self._q_show_quick("KT 清空", f"回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_ek(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.ek()
                self._q_show_quick("EK", f"回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_eo(self):
            if not self.require_open(): return
            s = self.ent_eo.get().strip()
            if len(s) != 6 or s[0] not in "012" or s[1] not in "+-" \
               or s[2] not in "012" or not s[3:].isdigit():
                messagebox.showwarning(APP_TITLE, "EO 参数形如 0+0123")
                return
            def job(cat):
                r = cat.eo(int(s[0]), s[1], int(s[2]), int(s[3:]))
                self._q_show_quick("EO", f"({s}) 回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def _update_jp_complement(self, _event=None):
            try:
                v = int(self.ent_jp_value.get().strip(), 16)
                if not 0 <= v <= 0xFFFF:
                    raise ValueError
                self.var_jp_complement.set(f"补码 {v ^ 0xFFFF:04X}")
            except ValueError:
                self.var_jp_complement.set("----")

        def do_jp_read(self):
            """读取 JP 参数，并把可写数值填入图形化编辑框。"""
            if not self.require_open(): return
            def job(cat):
                r = cat.jp_read()
                info = cat.parse_jp(r)
                self._q_show_quick("JP 读", hexs_ascii(r))
                self.log(f"JP 读: {hexs_ascii(r)}")
                v_hex = str(info.get("v_hex", "")).upper()
                if v_hex:
                    def fill():
                        self.ent_jp_value.delete(0, "end")
                        self.ent_jp_value.insert(0, v_hex)
                        self._update_jp_complement()
                    self.ui(fill)
            self.bg(job)

        def do_jp_write(self):
            """JP 写入：由 16 位数值自动生成互补字，写后回读核对。"""
            if not self.require_open(): return
            if not self._cap("jp_write"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 JP 写入")
                return
            try:
                raw = self.ent_jp_value.get().strip()
                if not raw or len(raw) > 4:
                    raise ValueError
                v = int(raw, 16)
                if not 0 <= v <= 0xFFFF:
                    raise ValueError
                h = f"{v:04X}{v ^ 0xFFFF:04X}"
            except ValueError:
                messagebox.showwarning(APP_TITLE, "JP 数值必须是 1–4 位十六进制（0–FFFF）")
                return
            if not self._require_backup_ack():
                return
            model = self._cfg("power", "model")
            if model in ("region_continuous", "region_slots"):
                warning = ("这是地区码写入，会重建区域相关设置并可能重启；"
                           "宽码可能被固件归一化。")
            else:
                warning = ("JP 写入启动/参数区（0xFF2006/07 及 0x2F0 参数区），"
                           "会改动开机配置；写后自动回读。")
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认写入 JP 数值 0x{v:04X}（补码 0x{v ^ 0xFFFF:04X}）？\n{warning}"):
                return
            def job(cat):
                r = cat.jp_write(h)
                self.log(f"JP 写入 {h}: 回包 {hexs_ascii(r) if r else '无'}")
                back = cat.jp_read()
                info = cat.parse_jp(back)
                self._q_show_quick("JP 写入",
                                   f"写 {h}  回包: {hexs_ascii(r) if r else '无'}\n"
                                   f"回读 {hexs_ascii(back)}\n"
                                   f"  v={info.get('v_hex', '?')} w={info.get('w_hex', '?')} "
                                   f"互补={info.get('complement', '?')}")
            self.bg(job)

        def do_e0(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.e0()
                self._q_show_quick("E0", f"{len(r)} 字节:\n{hexs_ascii(r)}")
            self.bg(job)

        def do_e8(self):
            if not self.require_open(): return
            def job(cat):
                self.status("正在读取 E8 转储…")
                r = cat.e8()
                self._q_show_quick("E8", f"{len(r)} 字节(前 256):\n{hexs_ascii(r[:256])}")
            self.bg(job)

        def do_spard(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.spa_rd()
                self._q_show_quick("SPARD", f"{len(r)} 字节(前 256):\n{hexs_ascii(r[:256])}")
            self.bg(job)

        def do_spm(self, which):
            if not self.require_open(): return
            def job(cat):
                r = cat.spm(which)
                self._q_show_quick(f"SPM {which}", hexs_ascii(r))
            self.bg(job)

        def do_spn_read(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.spn_read()
                self._q_show_quick("SPN 读", hexs_ascii(r))
            self.bg(job)

        def do_spn_write(self):
            """快捷页 SPN 写项目号；会切换波段/模式，需服务模式。"""
            if not (self._cap("service_menu") and self._cap("service_mode")):
                messagebox.showwarning(APP_TITLE, "当前机型未同时启用服务菜单与服务模式，SPN 不可用。")
                return
            if not self.require_open(): return
            try:
                n = int(self.ent_spn_write.get())
                item_count = self._cfg("service_menu", "item_count")
                if item_count is None or not 0 <= n < int(item_count):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, "当前机型未配置 SPN 项目范围，或 N 超出范围"); return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"发送 SPN N={n:03d}？会切换当前波段/模式，需要服务模式门控。"):
                return
            def job(cat):
                r = cat.spn_write(n)
                self._q_show_quick("SPN 写", f"N={n:03d} 回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_spsdr(self):
            """SPSDR：读取 b0/b1 对应的 9 字节数据帧。"""
            if not self.require_open(): return
            try:
                b0 = int(self.ent_spsdr0.get(), 16)
                b1 = int(self.ent_spsdr1.get(), 16)
                if not (0 <= b0 <= 0xFF and 0 <= b1 <= 0xFF):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, "SPSDR 的 b0/b1 必须是 0x00–0xFF"); return
            def job(cat):
                r = cat.spsdr(b0, b1)
                self._q_show_quick("SPSDR", f"b0={b0:02X} b1={b1:02X}\n{hexs_ascii(r)}")
            self.bg(job)

        def do_hidden_send(self):
            """发送当前机型声明的隐藏命令（原始 ASCII 帧，自动补 ';'）。"""
            if not self.require_open(): return
            cmd = self.cmb_hidden.get().strip().upper()
            args = self.ent_hidden_args.get().strip()
            if not cmd:
                messagebox.showwarning(APP_TITLE, "请选择隐藏命令"); return
            frame = cmd + args
            if not frame.endswith(";"):
                frame += ";"
            if not frame.isascii():
                messagebox.showwarning(APP_TITLE, "隐藏命令只接受 ASCII"); return
            if not messagebox.askyesno(APP_TITLE, f"发送隐藏命令：{frame}\n继续？"):
                return
            def job(cat):
                cat.link.write(frame.encode("ascii"))
                r = cat.link.drain(0.6)
                self._q_show_quick("隐藏命令", f"> {frame}\n< {hexs_ascii(r) if r else '无回包'}")
                self.log(f"隐藏命令 {frame}: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def do_spa_we(self):
            if not self.require_open(): return
            def job(cat):
                self._q_show_quick("SPAWE", hexs_ascii(cat.spa_we()))
            self.bg(job)

        def do_spa_cl(self):
            if not self.require_open(): return
            if not self._require_backup_ack(): return
            if not messagebox.askyesno(
                    APP_TITLE,
                    "SPACL 会清除设置表（破坏性）。\n"
                    "请确认已备份当前机型相关 FRAM 区域。继续？"):
                return
            def job(cat):
                self._q_show_quick("SPACL", hexs_ascii(cat.spa_cl()))
            self.bg(job)

        def do_spa_et(self):
            if not self.require_open(): return
            if not self._require_backup_ack(): return
            if not messagebox.askyesno(
                    APP_TITLE,
                    "发送 SPAET 会触发设置表应用逻辑，可能改变校准行为。继续？"):
                return
            def job(cat):
                self._q_show_quick("SPAET", hexs_ascii(cat.spa_et()))
            self.bg(job)

        # ---------------- Tab: 功率 / 频段 ----------------
        def _tab_power(self):
            """功率/频段页：配置区可滚动，命令返回区默认 4 行并可拖动调高。"""
            outer = ttk.Frame(self.nb, padding=6)
            self.nb.add(outer, text="功率 / 频段")
            paned = ttk.PanedWindow(outer, orient="vertical")
            paned.pack(fill="both", expand=True)

            controls = ttk.Frame(paned)
            canvas = tk.Canvas(controls, highlightthickness=0, bg="#F3F6FA",
                               width=900, height=360)
            vbar = ttk.Scrollbar(controls, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=vbar.set)
            vbar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            f = ttk.Frame(canvas, padding=(4, 2, 8, 2))
            win = canvas.create_window((0, 0), window=f, anchor="nw")
            self._scroll_setup(canvas, win, f)
            paned.add(controls, weight=3)

            # --- 地区 / 频段（区域码机型） ---
            self.region_box = ttk.LabelFrame(f, text="地区 / 频段")
            self.region_box.pack(fill="x", pady=4)
            rr = ttk.Frame(self.region_box); rr.pack(fill="x", padx=6, pady=4)
            self.btn_region_read = ttk.Button(rr, text="读取地区/频段", command=self.do_region_read)
            self.btn_region_read.pack(side="left", padx=4)
            ttk.Label(rr, text="地区：").pack(side="left", padx=(8, 2))
            self.cmb_region = ttk.Combobox(rr, width=34, state="readonly")
            self.cmb_region.pack(side="left", padx=4)
            self.btn_region_write = ttk.Button(rr, text="写入地区（会重启）", command=self.do_region_write)
            self.btn_region_write.pack(side="left", padx=4)
            self.var_region_info = tk.StringVar(value="地区：未读取")
            ttk.Label(self.region_box, textvariable=self.var_region_info, foreground="#555",
                      justify="left", wraplength=980).pack(anchor="w", padx=8, pady=(0, 4))
            self.region_tree_box, self.region_tree = self._tree(
                self.region_box, ("code", "name", "power", "bands"),
                (("code", "区域码", 90), ("name", "名称", 120),
                 ("power", "功率上限 W", 330), ("bands", "发射频段 MHz", 620)), 8)
            self.region_tree_box.pack(fill="x", padx=6, pady=(0, 4))
            self._fill_region_table()
            self.region_tree.bind("<<TreeviewSelect>>", self._region_table_pick)
            self.region_tree.bind("<Double-1>", lambda _e: self.do_region_write())
            ttk.Label(self.region_box,
                      text="选择表格行会填入地区码；按“写入地区”后，功率上限和发射频段随地区码改变。",
                      foreground="#777", wraplength=980, justify="left").pack(
                          anchor="w", padx=8, pady=(0, 4))
            self.var_region_fifty = tk.StringVar(value="50 W 区域：未读取")
            ttk.Label(self.region_box, textvariable=self.var_region_fifty,
                      foreground="#555", wraplength=980, justify="left").pack(
                          anchor="w", padx=8, pady=(0, 4))

            # --- 配置字节（位域机型） ---
            box = ttk.LabelFrame(f, text="功率与频率设置")
            self.power_cfg_box = box
            box.pack(fill="x", pady=4)
            row = ttk.Frame(box); row.pack(fill="x", padx=6, pady=4)
            self.btn_cfg_read = ttk.Button(row, text="读取配置", command=self.do_cfg_read)
            self.btn_cfg_read.pack(side="left", padx=4)
            self.var_cfg_raw = tk.StringVar(value="尚未读取设备设置")
            ttk.Label(row, textvariable=self.var_cfg_raw).pack(side="left", padx=10)
            self.var_cfg_ts = tk.StringVar(value="TS：--")
            self.var_cfg_pwr = tk.StringVar(value="功率等级：--")
            self.var_cfg_exp = tk.StringVar(value="扩展频段：--")
            for v in (self.var_cfg_ts, self.var_cfg_pwr, self.var_cfg_exp):
                ttk.Label(row, textvariable=v, foreground="#054").pack(side="left", padx=8)

            row2 = ttk.Frame(box); row2.pack(fill="x", padx=6, pady=4)
            ttk.Label(row2, text="功率等级：").pack(side="left")
            levels = self._cfg("power", "levels", {})
            level_values = tuple(str(label) for label in levels.keys())
            self.cmb_pwr = ttk.Combobox(row2, width=10, state="readonly", values=level_values)
            if level_values:
                self.cmb_pwr.set(level_values[0])
            self.cmb_pwr.pack(side="left", padx=4)
            self.btn_pwr_write = ttk.Button(row2, text="写入功率等级", command=self.do_pwr_write)
            self.btn_pwr_write.pack(side="left", padx=4)
            self.cmb_pwr.bind("<<ComboboxSelected>>", self._update_pwr_byte_preview)

            row3 = ttk.Frame(box); row3.pack(fill="x", padx=6, pady=4)
            ttk.Label(row3, text="频段组合：").pack(side="left")
            ts_tables = self._cfg("power", "ts_tables", {})
            ts_values = tuple(self._ts_ui_value(i) for i in sorted(int(k) for k in ts_tables))
            self.cmb_ts = ttk.Combobox(row3, width=23, state="readonly", values=ts_values)
            if ts_values:
                self.cmb_ts.set(ts_values[0])
            else:
                self.cmb_ts.set("该机型未配置频段组合")
                self.cmb_ts.configure(state="disabled")
            self.cmb_ts.pack(side="left", padx=4)
            self.cmb_ts.bind("<<ComboboxSelected>>", self._on_ts_changed)
            self.var_exp = tk.BooleanVar(value=False)
            ts_enabled = self._cap("ts_exp_write")
            self.chk_exp = ttk.Checkbutton(row3, text="EXP 扩展频段",
                                           variable=self.var_exp, command=self._on_ts_changed,
                                           state=("normal" if ts_enabled else "disabled"))
            self.chk_exp.pack(side="left", padx=8)
            self.btn_ts_write = ttk.Button(row3, text="写入 TS/EXP", command=self.do_ts_write,
                                            state=("normal" if ts_enabled else "disabled"))
            self.btn_ts_write.pack(side="left", padx=4)

            self.var_range = tk.StringVar(value="频段范围预览：--")
            ttk.Label(box, textvariable=self.var_range, foreground="#555",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 3))
            self._update_ts_preview()

            row4 = ttk.Frame(box); row4.pack(fill="x", padx=6, pady=(0, 4))
            self.var_cfg_byte = tk.StringVar(value="FRAM[7] 写入字节：--")
            ttk.Label(row4, textvariable=self.var_cfg_byte, font=("Consolas", 11, "bold"),
                      foreground="#2864DC").pack(side="left")
            ttk.Label(row4, text="（十六进制 / 二进制预览，不写设备）",
                      foreground="#777").pack(side="left", padx=8)
            self._update_pwr_byte_preview()

            self.power_anchor = ttk.Frame(f)
            self.power_anchor.pack(fill="x")

            log_box = ttk.LabelFrame(paned, text="命令返回（拖动分隔条可调整高度）")
            self.txt_power = self._mktext(log_box, 4)
            self.txt_power.pack(fill="both", expand=True, padx=4, pady=4)
            paned.add(log_box, weight=2)
            self.power_paned = paned
            self._power_sash_ready = False

            def _init_power_sash(_event=None):
                if self._power_sash_ready or paned.winfo_height() < 140:
                    return
                self._power_sash_ready = True
                try:
                    paned.sashpos(0, max(140, paned.winfo_height()
                                        - self.txt_power.winfo_reqheight() - 38))
                except tk.TclError:
                    pass
            canvas.bind("<Map>", _init_power_sash, add="+")
            self._wheel_scroll(f, canvas)

        def _region_cfg(self):
            value = self._cfg("power", "region", {}) or {}
            return value if isinstance(value, dict) else {}

        def _region_label(self, code, meta=None):
            meta = meta or (self._region_cfg().get("codes", {}) or {}).get(f"0x{int(code):04X}", {})
            return f"0x{int(code):04X}  {meta.get('name', '未确认')}"

        @staticmethod
        def _region_cap_text(caps):
            names = {5: ["HF", "50M", "70M", "AM", "AM-alt"],
                     9: ["HF", "50M", "70M", "144M", "430M", "AM-HF", "AM-70", "AM-VU", "?"]}
            labels = names.get(len(caps))
            if not labels:
                return " / ".join(str(v) for v in caps) if caps else "--"
            return " ".join(f"{n}:{v}" for n, v in zip(labels, caps))

        def _fill_region_table(self):
            if not hasattr(self, "region_tree"):
                return
            for iid in self.region_tree.get_children():
                self.region_tree.delete(iid)
            cfg = self._region_cfg()
            rows = cfg.get("cap_rows") or []
            for key, meta in sorted((cfg.get("codes") or {}).items(),
                                    key=lambda kv: int(kv[0], 16)):
                row = meta.get("row")
                caps = rows[row] if isinstance(row, int) and 0 <= row < len(rows) else []
                bands = meta.get("bands") or []
                self.region_tree.insert("", "end", values=(
                    key, meta.get("name", "未确认"), self._region_cap_text(caps),
                    (fmt_ranges(bands) if bands else "无") + (" MHz" if bands else "")))
            if hasattr(self, "var_region_fifty"):
                fifty = []
                for key, meta in sorted((cfg.get("codes") or {}).items(),
                                        key=lambda kv: int(kv[0], 16)):
                    row = meta.get("row")
                    caps = rows[row] if isinstance(row, int) and 0 <= row < len(rows) else []
                    if caps and caps[0] == 50:
                        fifty.append(f"{key} {meta.get('name', '')}")
                self.var_region_fifty.set(
                    "50 W 区域：" + ("、".join(fifty) if fifty
                                      else "无（row 1 无法由区域码到达）"))

        def _region_table_pick(self, _event=None):
            sel = self.region_tree.selection()
            if not sel:
                return
            values = self.region_tree.item(sel[0], "values")
            try:
                code = int(str(values[0]), 16)
            except (ValueError, IndexError):
                return
            label = self._region_label(code)
            if label in self.cmb_region["values"]:
                self.cmb_region.set(label)

        def do_region_read(self):
            if not self.require_open(): return
            if not self._region_cfg():
                messagebox.showwarning(APP_TITLE, "当前机型配置没有地区码"); return
            def job(cat):
                code, _info = cat.region_read()
                meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
                bands = meta.get("bands", [])
                def show():
                    label = self._region_label(code, meta)
                    if label in self.cmb_region["values"]:
                        self.cmb_region.set(label)
                    for iid in self.region_tree.get_children():
                        if str(self.region_tree.item(iid, "values")[0]).upper() == f"0x{code:04X}":
                            self.region_tree.selection_set(iid)
                            self.region_tree.see(iid)
                            break
                    self.var_region_info.set(
                        f"地区码：0x{code:04X}  {meta.get('name', '未确认')}\n"
                        f"发射频段：{fmt_ranges(bands) if bands else '该区域无发射表'} MHz")
                    row = meta.get("row")
                    rows = self._region_cfg().get("cap_rows") or []
                    self.dashboard_state.update(
                        region_code=code,
                        region_name=meta.get("name", "未确认"),
                        region_bands=bands,
                        region_row=row,
                        region_caps=(rows[row] if isinstance(row, int) and 0 <= row < len(rows) else None))
                    self._render_dashboard()
                self.ui(show)
                self.log(f"地区码: 0x{code:04X} {meta.get('name', '未确认')}")
            self.bg(job)

        def do_region_write(self):
            if not self.require_open(): return
            if not self._cap("jp_write"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用地区写入"); return
            text = self.cmb_region.get().strip()
            try:
                code = int(text.split()[0], 16)
            except (ValueError, IndexError):
                messagebox.showwarning(APP_TITLE, "请选择地区码"); return
            meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
            extra = "\n这是 DEV（开发/宽频）地区码，可能改变可发射频段。" if code == 0x1CB9 else ""
            if not self._require_backup_ack():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认写入地区码 {self._region_label(code, meta)}？\n"
                    "地区变更会重建区域相关设置并可能重启；宽码可能被固件归一化。"
                    f"{extra}\n继续？"):
                return
            def job(cat):
                cat.region_write(code)
                self.log(f"已写入地区码 0x{code:04X} {meta.get('name', '未确认')}")
                self._q_append_text(self.txt_power, f"地区码已写入: 0x{code:04X}\n")
            self.bg(job)

        def _on_ts_changed(self, _event=None):
            """Refresh the band-range preview and the FRAM[7] byte preview."""
            self._update_ts_preview()
            self._update_pwr_byte_preview()

        def _update_ts_preview(self, _event=None, mode_bits=None):
            """Show the ranges of the selected TS / EXP combination.

            ``mode_bits`` is supplied when rendering bytes read from the rig so
            multi-bit EXP modes report their real table instead of TS0.
            """
            if not hasattr(self, "var_range"):
                return
            try:
                ts = self._ts_index_from_ui()
                exp = bool(self.var_exp.get())
                exp_mask, exp_value = self._exp_bits()
                if mode_bits is None:
                    mode_bits = exp_value if (exp and exp_mask) else (0 if exp_mask else None)
                ranges, _ = effective_ranges(ts, exp, self._profile_cfg(), mode_bits)
            except Exception:
                self.var_range.set("频段范围预览：--")
                return
            note = self._ts_note(ts)
            if not ranges:
                self.var_range.set("频段范围预览：该机型未配置频段组合")
                return
            self.var_range.set(f"频段范围预览：{fmt_ranges(ranges)} MHz"
                               + (f"（{note}）" if note else ""))

        def _update_pwr_byte_preview(self, _event=None):
            """实时预览要写入的 FRAM[7] 字节（未读取时按 0x00 估算）。"""
            if not hasattr(self, "var_cfg_byte"):
                return
            old = self.cfg_pair[1] if self.cfg_pair else 0
            try:
                bits = pwr_bits_from_text(self.cmb_pwr.get(), self._profile_cfg())
                ts = self._ts_index_from_ui()
                exp = bool(self.var_exp.get())
                ts_mask = int(self._cfg("power", "ts_mask", 0))
                pwr_mask = int(self._cfg("power", "power_mask", 0))
                exp_mask, exp_value = self._exp_bits()
                new = (old & ~(ts_mask | pwr_mask | exp_mask)) | (bits & pwr_mask)
                new |= (ts & ts_mask) | (exp_value if exp else 0)
            except Exception:
                self.var_cfg_byte.set("FRAM[7] 写入字节：--")
                return
            b = f"{new:08b}"
            cur = f"当前 0x{old:02X}" if self.cfg_pair else "未读取"
            self.var_cfg_byte.set(
                f"FRAM[7] 写入字节：0x{new:02X}  {b[:4]} {b[4:]}  （{cur}）")

        def _render_cfg(self, b0: int, b1: int, raw: bytes | None = None):
            """Render config bytes using the selected profile's bit layout."""
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._render_cfg(b0, b1, raw))
                return
            levels = self._cfg("power", "levels", {})
            ts_mask = int(self._cfg("power", "ts_mask", 0))
            pwr_mask = int(self._cfg('power', 'power_mask', 0))
            exp_mask, _ = self._exp_bits()
            ts = b1 & ts_mask
            bits = b1 & pwr_mask
            mode_bits = b1 & exp_mask if exp_mask else 0
            exp = self._exp_enabled(mode_bits)
            addr = int(self._cfg("power", "config_pair_addr",
                                 self._cfg("fram", "config_pair_addr", 0)) or 0)
            self.cfg_pair = (b0, b1)
            self.var_cfg_raw.set(f"设备设置已读取（配置对 0x{addr:04X}）")
            if ts_mask == 0:
                self.var_cfg_ts.set("频段组合：未配置")
            else:
                self.var_cfg_ts.set(f"频段组合：{self._ts_label(ts)}")
            level_name = next((str(label) for label, value in levels.items() if int(value) == bits), "未识别功率等级")
            self.var_cfg_pwr.set(f"功率等级：{level_name}")
            if exp_mask:
                mode_labels = self._cfg("power", "mode_labels", {}) or {}
                mode_text = mode_labels.get(str(mode_bits), "开启" if exp else "关闭")
                if mode_labels:
                    self.var_cfg_exp.set(f"频段表模式：{mode_text}")
                else:
                    self.var_cfg_exp.set(f"扩展频段：{mode_text}")
            else:
                self.var_cfg_exp.set("扩展频段：未配置")
            if self.cmb_ts.cget("state") != "disabled":
                self.cmb_ts.set(self._ts_ui_value(ts))
            self.var_exp.set(exp)
            if level_name in levels:
                self.cmb_pwr.set(level_name)
            self._update_ts_preview(mode_bits=mode_bits if exp_mask else None)
            self._update_pwr_byte_preview()

        def do_cfg_read(self):
            """读取配置字节对，解析 FRAM[7] 的 PWR/TS/EXP。"""
            if not self.require_open(): return
            def job(cat):
                b0, b1, r = cat.read_config_pair()
                self.log("已读取功率与频率设置")
                self._render_cfg(b0, b1, r)
                self._q_append_text(self.txt_power, "已读取设备功率与频率设置。\n")
            self.bg(job)

        def _need_cfg(self) -> bool:
            """预览/写入前要求先读取配置对，避免覆盖未知的 TS/EXP/AUX。"""
            if self.cfg_pair is None:
                messagebox.showwarning(APP_TITLE, "请先点“读取配置”，再做预览/写入。")
                return False
            return True

        def do_pwr_write(self):
            """Write only the FRAM[7] power-class bits."""
            if not self.require_open() or not self._need_cfg(): return
            if not self._cap("power_class_write"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用功率等级写入")
                return
            try:
                bits = pwr_bits_from_text(self.cmb_pwr.get(), self._profile_cfg())
                label = self._power_label(bits)
                b0, old = self.cfg_pair
                new = (old & ~int(self._cfg('power', 'power_mask', 0))) | bits
            except Exception as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认将 FRAM[7] 功率等级设置为“{label}”？\n"
                    "只修改功率等级位，其他设置保持不变。写入后自动回读。"):
                return
            def job(cat):
                cat.write_config_pair(b0, new)
                b0b, b1b, r = cat.read_config_pair()
                self.log(f"功率等级已写入并回读：{self._power_label(b1b)}")
                self._render_cfg(b0b, b1b, r)
                self._q_append_text(self.txt_power, f"功率等级已写入并验证：{self._power_label(b1b)}。\n")
            self.bg(job)

        def do_ts_write(self):
            """Write TS/EXP only when the selected profile explicitly supports it."""
            if not self.require_open() or not self._need_cfg(): return
            if not self._cap("ts_exp_write"):
                messagebox.showwarning(APP_TITLE, "当前机型未配置可写的 TS/EXP 表")
                return
            try:
                ts = self._ts_index_from_ui()
                exp = bool(self.var_exp.get())
                b0, old = self.cfg_pair
                ts_mask = int(self._cfg("power", "ts_mask", 0))
                exp_mask, exp_value = self._exp_bits()
                new = (old & ~(ts_mask | exp_mask)) | (ts & ts_mask) | (exp_value if exp else 0)
                ranges, why = effective_ranges(ts, exp, self._profile_cfg(),
                                               exp_value if (exp and exp_mask) else (0 if exp_mask else None))
            except Exception as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认切换到“{self._ts_label(ts)}”？\n"
                    f"目标频率范围：{fmt_ranges(ranges) if ranges else '配置文件未提供'} MHz。扩展频段{'开启' if exp else '关闭'}。\n"
                    "EXP 在设备复位后可能被按硬件跳线重新覆盖。\n"
                    "写入后需要按机型要求重启设备；不会进入服务模式。"):
                return
            def job(cat):
                cat.write_config_pair(b0, new)
                b0b, b1b, r = cat.read_config_pair()
                self.log("频段组合设置已写入并回读验证")
                self._render_cfg(b0b, b1b, r)
                self._q_append_text(self.txt_power, "频段组合设置已写入并验证。\n")
            self.bg(job)

        def do_service_mode(self):
            """Profile-driven service-mode entry; no unconfigured opcode is sent."""
            if not self.require_open(): return
            if not self._cap("service_mode"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用服务模式命令")
                return
            value = self._cfg("service_mode", "enter_value")
            if value is None:
                messagebox.showwarning(APP_TITLE, "当前机型配置未提供服务模式入口值")
                return
            if not self.cat.zz_prefix:
                messagebox.showwarning(APP_TITLE, "当前机型配置缺少 ZZ 前缀")
                return
            command = f"ZZ{self.cat.zz_prefix}{int(value):02X};"
            if not messagebox.askyesno(APP_TITLE, f"将发送 {command}\n服务模式操作可能会复位设备。\n继续？"):
                return
            def job(cat):
                cat.zz(int(value))
                self.log(f"已发送 {command}")
                self._q_show_quick("服务模式", f"> {command}\n< 无回包（设备复位）")
            self.bg(job)

        # ---------------- 机型配置辅助 ----------------
        def _profile_names(self):
            return [p.get("name", p.get("id", "?"))
                    for p in self.profile_data.get("profiles", [])]

        def _selected_profile(self):
            """Return the selected external profile, or the first profile during startup."""
            if not hasattr(self, "cmb_profile"):
                profiles = self.profile_data.get("profiles", [])
                return profiles[0] if profiles else None
            name = self.cmb_profile.get()
            for p in self.profile_data.get("profiles", []):
                if p.get("name", p.get("id")) == name:
                    return p
            profiles = self.profile_data.get("profiles", [])
            return profiles[0] if profiles else None

        def _refresh_model_banner(self):
            p = self._selected_profile() if hasattr(self, "cmb_profile") else None
            model = p.get("name", p.get("id", "未选择")) if p else "未选择"
            if p:
                model += "（真机已验证）" if p.get("verified") else "（未验证）"
            link = f"连接：{self.link.describe()}"
            identity = (f"设备 ID：{getattr(self, 'detected_device_id', '未查询')}"
                        f"  |  VE：{getattr(self, 'detected_version', '未查询')[:32]}")
            if hasattr(self, "var_model_info"):
                self.var_model_info.set(f"机型：{model}  |  {link}  |  {identity}")

        def _apply_model_tab_gating(self):
            """Enable only operations declared by the selected external profile."""
            if not hasattr(self, "nb"):
                return
            profile = self._profile_cfg()
            caps = profile.get("capabilities", {})
            tab_capability = {
                "高级维护": "quick_commands",
                "功率 / 频段": None,
                "FRAM": "fram_raw_access",
                "服务菜单": "service_menu",
                "PE 校准": "pe_calibration",
                "备份与恢复": None,
            }
            for tab_id in self.nb.tabs():
                label = self.nb.tab(tab_id, "text")
                cap = tab_capability.get(label)
                if label == "功率 / 频段":
                    model = get_rig_value(profile, "power", "model")
                    enabled = (model in ("region_continuous", "region_slots")
                               or any(bool(caps.get(k, False)) for k in (
                                   "power_config_read", "power_class_write")))
                elif label == "备份与恢复":
                    enabled = bool(caps.get("full_backup", False) or caps.get("fram_full_read", False))
                else:
                    enabled = True if cap is None else bool(caps.get(cap, False))
                try:
                    self.nb.tab(tab_id, state=("normal" if enabled else "disabled"))
                except tk.TclError:
                    pass

            button_caps = [
                ("btn_fd_read", "fd_read"), ("btn_fd_write", "fd_write"),
                ("btn_kt_read", "kt_read"), ("btn_kt_write", "kt_write"),
                ("btn_kt_clear", "kt_write"), ("btn_eo", "eo"),
                ("btn_ek", "ek"), ("btn_spsdr", "spsdr"),
                ("btn_zz", "service_mode"), ("btn_spn_write", "service_menu"),
                ("btn_jp_write", "jp_write"),
                ("btn_spard", "spa_rd"),
                ("btn_spawe", "spa_we"), ("btn_spacl", "spa_cl"),
                ("btn_spaet", "spa_et"), ("btn_spn_read", "service_mode"),
                ("btn_fram_dump_write", "fram_raw_write"),
                # 服务菜单页按钮
                ("btn_sm_read_all", "settings_table"), ("btn_sm_read_sel", "settings_table"),
                ("btn_sm_write_sel", "settings_table"),
                ("btn_sm_spard", "spa_rd"),
                ("btn_sm_spaet", "spa_et"), ("btn_sm_spawe", "spa_we"),
                ("btn_sm_service", "service_mode"),
                ("chk_sm_apply", "spa_et"),
                # FRAM 页按钮
                ("btn_reg_read", "fram_raw_access"), ("btn_reg_write", "fram_raw_write"),
                ("btn_tab_read", "settings_table"), ("btn_tab_write", "settings_table"),
                ("btn_2001", "settings_table"),
            ]
            for attr, cap_name in button_caps:
                if hasattr(self, attr):
                    getattr(self, attr).configure(state=("normal" if caps.get(cap_name, False) else "disabled"))
            if hasattr(self, "btn_2001") and get_rig_value(profile, "fram", "sp_mode", "pair") == "single_byte":
                self.btn_2001.configure(state="disabled")
            # 输入框随对应命令能力禁用，避免出现无法使用的“空壳”输入框。
            entry_caps = [
                ("ent_fd", "fd_write"), ("ent_kt", "kt_write"),
                ("ent_eo", "eo"),
                ("ent_spsdr0", "spsdr"), ("ent_spsdr1", "spsdr"),
                ("ent_jp_value", "jp_write"),
                ("ent_addr", "fram_raw_access"), ("ent_data", "fram_raw_write"),
                ("ent_taddr", "settings_table"), ("ent_tdata", "settings_table"),
            ]
            for attr, cap_name in entry_caps:
                if hasattr(self, attr):
                    getattr(self, attr).configure(state=("normal" if caps.get(cap_name, False) else "disabled"))
            if hasattr(self, "cmb_fd"):
                self.cmb_fd.configure(state=("readonly" if caps.get("fd_read", False) else "disabled"))
            quick_on = bool(caps.get("quick_commands", False))
            for attr in ("btn_hidden_send", "ent_hidden_args"):
                if hasattr(self, attr):
                    getattr(self, attr).configure(state=("normal" if quick_on else "disabled"))
            if hasattr(self, "cmb_hidden"):
                self.cmb_hidden.configure(state=("readonly" if quick_on else "disabled"))
            response_buttons = [
                ("btn_e0", "dumps", "e0_length"),
                ("btn_e8", "dumps", "e8_length"),
                ("btn_spm_tr", "responses", "spm_tr_length"),
                ("btn_spm_t2", "responses", "spm_t2_length"),
                ("btn_spsdr", "responses", "spsdr_length"),
            ]
            for attr, section, key in response_buttons:
                if hasattr(self, attr):
                    value = get_rig_value(profile, section, key)
                    enabled = isinstance(value, int) and value > 0
                    getattr(self, attr).configure(state=("normal" if enabled else "disabled"))

            # SPN 同时需要 service_menu、service_mode 与明确的回包长度；JP 读取需要机型代码。
            spn_enabled = bool(caps.get("service_menu", False)
                               and caps.get("service_mode", False)
                               and get_rig_value(profile, "responses", "spn_length"))
            for attr in ("btn_spn_write", "btn_spn_write_quick", "btn_spn_read_quick", "btn_spn_read"):
                if hasattr(self, attr):
                    getattr(self, attr).configure(state=("normal" if spn_enabled else "disabled"))
            if hasattr(self, "ent_spn_write"):
                self.ent_spn_write.configure(state=("normal" if spn_enabled else "disabled"))
            jp_read_enabled = bool(profile.get("service_code"))
            if hasattr(self, "btn_jp_read_quick"):
                self.btn_jp_read_quick.configure(state=("normal" if jp_read_enabled else "disabled"))

            for attr, cap_name in (
                ("btn_cfg_read", "power_config_read"),
                ("btn_pwr_write", "power_class_write"),
                ("chk_exp", "ts_exp_write"),
                ("btn_ts_write", "ts_exp_write"),
            ):
                if hasattr(self, attr):
                    getattr(self, attr).configure(state=("normal" if caps.get(cap_name, False) else "disabled"))
            model = get_rig_value(profile, "power", "model")
            region = get_rig_value(profile, "power", "region", {}) or {}
            if hasattr(self, "btn_region_read"):
                self.btn_region_read.configure(state=("normal" if region else "disabled"))
                self.cmb_region.configure(state=("readonly" if region else "disabled"))
            if hasattr(self, "btn_region_write"):
                self.btn_region_write.configure(
                    state=("normal" if region and caps.get("jp_write", False) else "disabled"))
            if hasattr(self, "bk_widgets"):
                support = {
                    "ve": bool(profile.get("ve_magic")),
                    "fd": bool(caps.get("fd_read", False)),
                    "kt": bool(caps.get("kt_read", False)),
                    "pe": bool(caps.get("pe_calibration", False)),
                    "table": bool(caps.get("settings_table", False)),
                    "spard": bool(caps.get("spa_rd", False)),
                    "e0": bool(get_rig_value(profile, "dumps", "e0_length")),
                    "e8": bool(get_rig_value(profile, "dumps", "e8_length")),
                    "jp": bool(profile.get("service_code")),
                    "mem": bool(caps.get("fram_full_read", False)),
                }
                for key, supported in support.items():
                    if key in self.bk_widgets:
                        self.bk_widgets[key].configure(state=("normal" if supported else "disabled"))
                        if not supported:
                            self.bk[key].set(False)
            if hasattr(self, "btn_restore_table"):
                self.btn_restore_table.configure(state=("normal" if caps.get("settings_table", False) else "disabled"))
            if hasattr(self, "btn_restore_fram"):
                self.btn_restore_fram.configure(state=("normal" if caps.get("fram_raw_write", False) else "disabled"))
            if hasattr(self, "var_model_info"):
                self._refresh_model_banner()
            # 记录当前可用页签，并避免停在被禁用的页签上。
            self._tab_guard = True
            try:
                enabled = [t for t in self.nb.tabs() if self.nb.tab(t, "state") != "disabled"]
                current = self.nb.select()
                if enabled and (not current or self.nb.tab(current, "state") == "disabled"):
                    self.nb.select(enabled[0])
                    self._last_enabled_tab = enabled[0]
                elif current:
                    self._last_enabled_tab = current
            except tk.TclError:
                pass
            finally:
                self._tab_guard = False

        def _on_tab_changed(self, _event=None):
            """禁止切换到被禁用的页签（当前机型不支持的功能）。"""
            if getattr(self, "_tab_guard", False):
                return
            try:
                current = self.nb.select()
            except tk.TclError:
                return
            if current and self.nb.tab(current, "state") == "disabled":
                target = self._last_enabled_tab
                if target and self.nb.tab(target, "state") != "disabled":
                    self._tab_guard = True
                    try:
                        self.nb.select(target)
                    finally:
                        self._tab_guard = False
            elif current:
                self._last_enabled_tab = current

        def _refresh_profile_dependent_widgets(self):
            """Refresh model-dependent labels, tables and ranges after profile changes."""
            profile = self._profile_cfg()
            levels = get_rig_value(profile, "power", "levels", {}) or {}
            if hasattr(self, "cmb_pwr"):
                values = tuple(str(label) for label in levels.keys())
                self.cmb_pwr.configure(values=values)
                self.cmb_pwr.set(values[0] if values else "")
                pwr_ui = (get_rig_value(profile, "capabilities", "power_config_read", False)
                          or get_rig_value(profile, "capabilities", "power_class_write", False))
                self.cmb_pwr.configure(state=("readonly" if (values and pwr_ui) else "disabled"))
            if hasattr(self, "cmb_ts"):
                ts_tables = get_rig_value(profile, "power", "ts_tables", {}) or {}
                values = tuple(self._ts_ui_value(i) for i in sorted(int(k) for k in ts_tables))
                ts_ui = bool(get_rig_value(profile, "capabilities", "ts_exp_write", False))
                self.cmb_ts.configure(values=values)
                if values and ts_ui:
                    self.cmb_ts.configure(state="readonly")
                    self.cmb_ts.set(values[0])
                else:
                    self.cmb_ts.configure(state="disabled")
                    self.cmb_ts.set(values[0] if values else "该机型未配置频段组合")
            if hasattr(self, "btn_e0"):
                self.btn_e0.configure(text=f"E0 读取 ({get_rig_value(profile, 'dumps', 'e0_length') or '未配置'})")
            if hasattr(self, "btn_e8"):
                self.btn_e8.configure(text=f"E8 读取 ({get_rig_value(profile, 'dumps', 'e8_length') or '未配置'})")
            if hasattr(self, "btn_spard"):
                self.btn_spard.configure(text=f"SPARD 读取 ({get_rig_value(profile, 'settings_table', 'length') or '未配置'}B)")
            if hasattr(self, "bk_widgets"):
                self.bk_widgets["table"].configure(
                    text=f"设置/校准表({get_rig_value(profile, 'settings_table', 'length') or '未配置'}B)")
                self.bk_widgets["e0"].configure(
                    text=f"E0 ({get_rig_value(profile, 'dumps', 'e0_length') or '未配置'}B)")
                self.bk_widgets["e8"].configure(
                    text=f"E8 ({get_rig_value(profile, 'dumps', 'e8_length') or '未配置'}B)")

            if hasattr(self, "ent_fram_s"):
                self.ent_fram_s.delete(0, "end"); self.ent_fram_s.insert(0, f"{FRAM_ADDRESS_MIN:04X}")
                self.ent_fram_e.delete(0, "end")
                self.ent_fram_e.insert(0, f"{FRAM_ADDRESS_MAX:04X}")
            if hasattr(self, "lbl_fram_data"):
                single = get_rig_value(profile, "fram", "sp_mode", "pair") == "single_byte"
                self.lbl_fram_data.configure(text=("数据(1字节 hex):" if single else "数据(2字节 hex):"))
                self.btn_reg_read.configure(text=("读 1 字节" if single else "读 2 字节"))
                self.btn_reg_write.configure(text=("写 1 字节" if single else "写 2 字节"))
                self.ent_data.delete(0, "end")
                self.ent_data.insert(0, ("00" if single else "0000"))
            if hasattr(self, "var_fram_range_label"):
                self.var_fram_range_label.set(
                    f"地址为十六进制 · 完整范围 0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X}"
                    f"（{FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1:,} 字节）")
            if hasattr(self, "ent_mem_s"):
                self.ent_mem_s.delete(0, "end"); self.ent_mem_s.insert(0, f"{FRAM_ADDRESS_MIN:04X}")
                self.ent_mem_e.delete(0, "end")
                self.ent_mem_e.insert(0, f"{FRAM_ADDRESS_MAX:04X}")

            if hasattr(self, "fram_tree"):
                for iid in self.fram_tree.get_children():
                    self.fram_tree.delete(iid)
                labels = get_rig_value(profile, "fram", "region_labels", {}) or {}
                for row in self.fram_regions:
                    inclusive_end = max(row["start_i"], row["end_i"] - 1)
                    self.fram_tree.insert(
                        "", "end", iid=f"r{row['start_i']:04X}",
                        values=(row["start"], f"0x{inclusive_end:04X}", row["size"],
                                row.get("purpose") or labels.get(row["name"], row["name"]),
                                _CONFIDENCE_CN.get(row.get("confidence", ""), row.get("confidence", "")), "--"))
            if hasattr(self, "sm_tree"):
                self._refresh_service_tree()
            if hasattr(self, "cmb_sm_variant"):
                variants = self._sm_variants()
                if variants:
                    labels = [item.get("label", item.get("id", "?")) for item in variants]
                    self.cmb_sm_variant.configure(values=labels, state="readonly")
                    current = next((item.get("label") for item in variants
                                    if str(item.get("id")) == str(self.service_variant)), labels[0])
                    self.cmb_sm_variant.set(current)
                else:
                    self.cmb_sm_variant.configure(values=(), state="disabled")
                    self.cmb_sm_variant.set("该机型单一表")
            self._update_sm_info()
            if hasattr(self, "btn_sm_ns"):
                has_ns = (get_rig_value(profile, "service_menu", "index_addr") is not None
                          and get_rig_value(profile, "service_menu", "subcode_addr") is not None)
                self.btn_sm_ns.configure(state=("normal" if has_ns else "disabled"))
            if hasattr(self, "pe_tree"):
                for iid in self.pe_tree.get_children():
                    self.pe_tree.delete(iid)
                positions = get_rig_value(profile, "pe_calibration", "selector_positions", None)
                if positions:
                    pos = [[str(v) for v in p] for p in positions]
                else:
                    sel = [str(v) for v in (get_rig_value(profile, "pe_calibration", "selectors", []) or [])]
                    pos = [sel, sel, sel]
                for s0 in pos[0]:
                    for s1 in pos[1]:
                        for mode in pos[2]:
                            sel = f"{s0}{s1}{mode}"
                            self.pe_tree.insert("", "end", iid=f"pe{sel}",
                                                values=(sel, self._pe_desc(sel), "", ""))
            if hasattr(self, "ent_taddr"):
                table_start = get_rig_value(profile, "settings_table", "start_addr")
                self.ent_taddr.delete(0, "end")
                if table_start is not None:
                    self.ent_taddr.insert(0, f"{int(table_start):04X}")
            if hasattr(self, "var_pe_note"):
                self.var_pe_note.set(
                    f"PE 参数地址：{self._pe_addr_text()}\n"
                    "PE 写会直接改校准，风险高；请先备份当前机型相关 FRAM 区域。")

            if hasattr(self, "cmb_hidden"):
                cmds = tuple(get_rig_value(profile, "hidden_commands", []) or [])
                self.cmb_hidden.configure(values=cmds)
                if cmds and self.cmb_hidden.get() not in cmds:
                    self.cmb_hidden.set(cmds[0])
            model = get_rig_value(profile, "power", "model")
            region = get_rig_value(profile, "power", "region", {}) or {}
            if hasattr(self, "region_box"):
                if region:
                    values = tuple(self._region_label(int(code, 16), meta)
                                   for code, meta in (region.get("codes", {}) or {}).items())
                    self.cmb_region.configure(values=values)
                    if values:
                        self.cmb_region.set(values[0])
                    anchor = (self.power_cfg_box if self.power_cfg_box.winfo_manager()
                              else self.power_anchor)
                    self.region_box.pack(fill="x", pady=4, before=anchor)
                    self.var_region_info.set("地区：未读取")
                    self._fill_region_table()
                else:
                    self.region_box.pack_forget()
            if hasattr(self, "power_cfg_box"):
                if model in ("region_continuous", "region_slots"):
                    self.power_cfg_box.pack_forget()
                else:
                    self.power_cfg_box.pack(fill="x", pady=4, before=self.power_anchor)

            self.cfg_pair = None
            self.cal_table = b""
            self.last_backup = None
            self.km_loaded = {}
            if hasattr(self, "km_entries"):
                for e in self.km_entries:
                    e.delete(0, "end")
            if hasattr(self, "var_km_status"):
                self.var_km_status.set("未读取（空文本写入会清空该槽）")
            if hasattr(self, "var_exp"):
                self.var_exp.set(False)
            if hasattr(self, "var_cfg_raw"):
                self.var_cfg_raw.set("尚未读取设备设置")
            if hasattr(self, "var_cfg_ts"):
                self.var_cfg_ts.set("频段组合：--")
            if hasattr(self, "var_cfg_pwr"):
                self.var_cfg_pwr.set("功率等级：--")
            if hasattr(self, "var_cfg_exp"):
                self.var_cfg_exp.set("扩展频段：--")
            if hasattr(self, "var_cfg_byte"):
                self.var_cfg_byte.set("FRAM[7] 写入字节：--")
            if hasattr(self, "var_range"):
                self.var_range.set("频段范围预览：--")
            if hasattr(self, "var_region_info"):
                self.var_region_info.set("地区：未读取")
            if hasattr(self, "cmb_ts"):
                self._update_ts_preview()
            if hasattr(self, "var_cfg_byte"):
                self._update_pwr_byte_preview()

            if hasattr(self, "var_backup_ack"):
                self.var_backup_ack.set(False)
            self._reset_fram_data()
            self.dashboard_state = {}
            self._render_dashboard()
            if hasattr(self, "txt_bk"):
                self.txt_bk.delete("1.0", "end")
                self.txt_bk.insert("1.0", "已切换机型配置；请重新载入该机型的备份。\n")

        def on_profile_change(self, _event=None):
            """连接页选择机型后立即加载对应配置。"""
            p = self._selected_profile()
            if p:
                self._activate_profile(p)

        def _activate_profile(self, p):
            """切换当前机型配置并刷新所有依赖它的控件。"""
            if not isinstance(p, dict):
                return
            self.current_profile_id = p.get("id", "")
            self.active_profile = dict(p)
            menu = dict(self.active_profile.get("service_menu", {}) or {})
            variants = menu.get("variants") or []
            self.service_variant = (str(menu.get("default_variant") or
                                       (variants[0].get("id") if variants else "")) or None)
            self.service_items = load_service_items(p, self.service_variant)
            if variants:
                menu["item_count"] = len(self.service_items)
                self.active_profile["service_menu"] = menu
            name = p.get("name", p.get("id", ""))
            if hasattr(self, "cmb_profile") and name in self.cmb_profile["values"]:
                self.cmb_profile.set(name)
            self.cat.set_profile(self.active_profile)
            self.fram_regions = load_fram_regions(p)
            if hasattr(self, "cmb_baud"):
                baud = get_rig_value(p, "serial", "baud_default")
                self.cmb_baud.set(str(baud) if baud in (4800, 9600, 19200, 38400, 57600, 115200) else "")
                stop = get_rig_value(p, "serial", "stop_bits")
                self.cmb_stopbits.set(str(stop) if stop in (1, 2) else "")
                flow = str(get_rig_value(p, "serial", "flow_control_mode", "none")).lower()
                self.cmb_flow.set(flow)
            self._refresh_profile_dependent_widgets()
            self._refresh_model_banner()
            self._apply_model_tab_gating()

        def do_id_read(self):
            """读取并显示 CAT ID；机型匹配只在连接时执行。"""
            if not self.require_open(): return
            def job(cat):
                r = cat.id_read()
                txt = r.decode("latin-1", "replace").strip() or hexs_ascii(r)
                self.log(f"ID: {hexs_ascii(r)}")
                self.ui(lambda value=txt: self._set_detected_identity(device_id=value))
            self.bg(job)

        # ---------------- Tab: FRAM ----------------
        def _tab_fram(self):
            """FRAM 页：区域说明、现有值、可编辑全表与地址读写。"""
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="FRAM")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            ttk.Button(top, text="读取区间", command=self.do_fram_read_range).pack(side="left", padx=3)
            self.btn_fram_dump_write = ttk.Button(top, text="写入表格", command=self.do_fram_write_table)
            self.btn_fram_dump_write.pack(side="left", padx=3)
            ttk.Button(top, text="读取全部（跳过保留区）", command=self.do_fram_read_all).pack(side="left", padx=3)
            ttk.Button(top, text="完整转储（含保留区）", command=self.do_quick_backup).pack(side="left", padx=3)
            ttk.Button(top, text="导入 TI-TXT", command=self.do_fram_import).pack(side="left", padx=3)
            ttk.Button(top, text="导出 TI-TXT", command=self.do_fram_export).pack(side="left", padx=3)
            ttk.Checkbutton(top, text="我已备份相关 FRAM 区域",
                            variable=self.var_backup_ack).pack(side="left", padx=8)

            r = ttk.Frame(f); r.pack(fill="x", pady=3)
            ttk.Label(r, text="起(hex):").pack(side="left")
            self.ent_fram_s = ttk.Entry(r, width=8); self.ent_fram_s.insert(0, f"{FRAM_ADDRESS_MIN:04X}")
            self.ent_fram_s.pack(side="left", padx=4)
            ttk.Label(r, text="止(hex,含):").pack(side="left")
            self.ent_fram_e = ttk.Entry(r, width=8); self.ent_fram_e.insert(0, f"{FRAM_ADDRESS_MAX:04X}")
            self.ent_fram_e.pack(side="left", padx=4)
            self.var_fram_range_label = tk.StringVar(
                value=f"地址为十六进制 · 完整范围 0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X}"
                      f"（{FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1:,} 字节）")
            ttk.Label(r, textvariable=self.var_fram_range_label,
                      style="Subtle.TLabel").pack(side="left", padx=10)

            ops = ttk.LabelFrame(f, text="单地址读写")
            ops.pack(fill="x", pady=3)
            g = ttk.Frame(ops); g.pack(fill="x", padx=6, pady=3)
            ttk.Label(g, text="FRAM 地址(hex):").pack(side="left")
            self.ent_addr = ttk.Entry(g, width=8); self.ent_addr.insert(0, "0100")
            self.ent_addr.pack(side="left", padx=4)
            self.lbl_fram_data = ttk.Label(g, text="数据(2字节 hex):")
            self.lbl_fram_data.pack(side="left")
            self.ent_data = ttk.Entry(g, width=10); self.ent_data.insert(0, "0000")
            self.ent_data.pack(side="left", padx=4)
            self.btn_reg_read = ttk.Button(g, text="读 2 字节", command=self.do_reg_read)
            self.btn_reg_read.pack(side="left", padx=6)
            self.btn_reg_write = ttk.Button(g, text="写 2 字节", command=self.do_reg_write)
            self.btn_reg_write.pack(side="left", padx=6)
            ttk.Label(g, text="设置表地址(hex):").pack(side="left", padx=(14, 2))
            self.ent_taddr = ttk.Entry(g, width=8)
            table_start = self._cfg("settings_table", "start_addr")
            if table_start is not None:
                self.ent_taddr.insert(0, f"{int(table_start):04X}")
            self.ent_taddr.pack(side="left", padx=4)
            ttk.Label(g, text="数据(1字节 hex):").pack(side="left")
            self.ent_tdata = ttk.Entry(g, width=6); self.ent_tdata.insert(0, "00")
            self.ent_tdata.pack(side="left", padx=4)
            self.btn_tab_read = ttk.Button(g, text="读 1 字节", command=self.do_tab_read)
            self.btn_tab_read.pack(side="left", padx=4)
            self.btn_tab_write = ttk.Button(g, text="写 1 字节", command=self.do_tab_write)
            self.btn_tab_write.pack(side="left", padx=4)
            self.btn_2001 = ttk.Button(g, text="读内部状态", command=self.do_2001)
            self.btn_2001.pack(side="left", padx=4)

            left = ttk.Frame(f)
            left.pack(fill="both", expand=True, pady=4)
            head = ttk.Frame(left)
            head.pack(fill="x")
            ttk.Label(head, text="FRAM 区域 / 数值（* = 待写入；仅写实际变化的字节）").pack(side="left")
            ttk.Button(head, text="编辑选中区域…",
                       command=self._edit_selected_fram_region).pack(side="right")
            cols = ("start", "end", "size", "name", "conf", "cur")
            tree_box, self.fram_tree = self._tree(left, cols, (
                    ("start", "起", 58), ("end", "止(含)", 58), ("size", "大小", 48),
                    ("name", "区域 / 中文说明", 330), ("conf", "置信", 58),
                    ("cur", "数值预览（双击编辑整段，* 待写）", 560)), 20)
            tree_box.pack(fill="both", expand=True)
            # 数值列不参与自动收缩，窗口变窄时由横向滚动条保证完整显示。
            self.fram_tree.column("cur", stretch=False)
            self.fram_tree.bind("<<TreeviewSelect>>", self.on_fram_region_select)
            self.fram_tree.bind("<Double-1>", self._fram_table_edit)

            self.fram_tree_tip = HoverToolTip(self.fram_tree, self._fram_tree_tip)

        def _pv(self, s, name):
            try:
                return int(s.strip(), 16)
            except ValueError:
                raise ValueError(f"{name} 不是合法十六进制: {s!r}")

        def do_reg_read(self):
            if not self.require_open(): return
            try: addr = self._pv(self.ent_addr.get(), "地址")
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            single = self._cfg("fram", "sp_mode", "pair") == "single_byte"
            def job(cat):
                r = cat.spr(addr)
                if single:
                    self.log(f"SPR {addr:04X} -> {r[5]:02X}   ({hexs_ascii(r)})")
                else:
                    self.log(f"SPR {addr:04X} -> {r[5]:02X} {r[6]:02X}   ({hexs_ascii(r)})")
            self.bg(job)

        def do_reg_write(self):
            if not self.require_open(): return
            single = self._cfg("fram", "sp_mode", "pair") == "single_byte"
            try:
                addr = self._pv(self.ent_addr.get(), "地址")
                d = bytes.fromhex(self.ent_data.get().replace(" ", ""))
                if len(d) != (1 if single else 2):
                    raise ValueError(f"数据必须是 {1 if single else 2} 字节")
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_backup_ack():
                return
            if not messagebox.askyesno(APP_TITLE, f"确认写外部 FRAM 地址 0x{addr:04X} = {d.hex()}？"):
                return
            def job(cat):
                r = cat.spw(addr, d[0], d[1] if len(d) > 1 else None)
                self.log(f"SPW {addr:04X} <- {d.hex()}  回包 {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_tab_read(self):
            if not self.require_open(): return
            try: addr = self._pv(self.ent_taddr.get(), "表地址")
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            def job(cat):
                r = cat.spr_table(addr)
                value = self._sp_table_byte(r)
                self.log(f"SPr {addr:04X} -> {value:02X}   ({hexs_ascii(r)})")
            self.bg(job)

        def do_tab_write(self):
            if not self.require_open(): return
            try:
                addr = self._pv(self.ent_taddr.get(), "表地址")
                d = int(self.ent_tdata.get().strip(), 16)
                if not 0 <= d <= 0xFF:
                    raise ValueError("数值必须是 0x00–0xFF")
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_backup_ack():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       f"确认写设置表 0x{addr:04X} = 0x{d:02X}？可能影响校准。"):
                return
            def job(cat):
                r = cat.spw_table(addr, d)
                self.log(f"SPw {addr:04X} <- {d:02X}  回包 {hexs_ascii(r)}")
            self.bg(job)

        def do_2001(self):
            if not self.require_open(): return
            def job(cat):
                r = cat.spr_table(0xFFFF)
                self.log(f"SPr FFFF -> {self._sp_table_byte(r):02X}   ({hexs_ascii(r)})")
            self.bg(job)

        def _fram_tip_text(self, row, addr: int | None = None) -> str:
            """生成 FRAM 区域的悬停说明：作用 + 已知可用数值 + 证据。"""
            start = int(row.get("start_i", 0))
            end = max(start, int(row.get("end_i", start + 1)) - 1)
            name = row.get("purpose") or row.get("name") or "—"
            values = row.get("values") or "—（未确认）"
            evidence = row.get("evidence") or "—"
            confidence = _CONFIDENCE_CN.get(row.get("confidence"), row.get("confidence") or "未确认")
            head = (f"0x{start:04X}–0x{end:04X}"
                    f"（{row.get('size', end - start + 1)}B）· {name}")
            if addr is not None:
                head = f"0x{addr:04X} · {head}"
            return (f"{head}\n"
                    f"已知可用数值/作用：{values}\n"
                    f"证据：{evidence}\n"
                    f"置信：{confidence}")

        def _fram_tree_tip(self, event):
            iid = self.fram_tree.identify_row(event.y)
            if not iid:
                return None
            for row in self.fram_regions:
                if f"r{row['start_i']:04X}" == iid:
                    return self._fram_tip_text(row)
            return None

        def on_fram_region_select(self, _event=None):
            """把区域树选中行填入起止地址（止为包含式）。"""
            sel = self.fram_tree.selection()
            if not sel:
                return
            iid = sel[0]
            for row in self.fram_regions:
                if f"r{row['start_i']:04X}" == iid:
                    inclusive_end = max(row["start_i"], row["end_i"] - 1)
                    self.ent_fram_s.delete(0, "end"); self.ent_fram_s.insert(0, f"{row['start_i']:04X}")
                    self.ent_fram_e.delete(0, "end"); self.ent_fram_e.insert(0, f"{inclusive_end:04X}")
                    return

        def _require_device_identity(self) -> bool:
            """Require a verified device identity (CAT ID) before writing.

            Power / band writes only need the identity check; their callers do not
            ask for a backup acknowledgement.
            """
            profile = self._profile_cfg()
            expected = str(profile.get("cat_id", "")).strip().upper()
            detected = str(getattr(self, "detected_device_id", "")).strip().upper()
            if not detected or detected == "未查询":
                messagebox.showwarning(APP_TITLE, "请先连接设备并读取 CAT ID，再执行写入。")
                return False
            if expected:
                if expected not in detected:
                    messagebox.showerror(APP_TITLE,
                        f"设备 ID ({detected}) 与当前配置要求 ({expected}) 不匹配，已阻止写入。")
                    return False
            elif not messagebox.askyesno(
                    APP_TITLE,
                    f"当前机型配置没有已确认的 CAT ID。实测 ID 为 {detected}。\n"
                    "请自行核对电台型号/固件后，是否继续该写入？"):
                return False
            return True

        def _require_backup_ack(self) -> bool:
            """Require a verified device identity and an explicit backup acknowledgement."""
            if not self._require_device_identity():
                return False
            if not self.var_backup_ack.get():
                messagebox.showwarning(
                    APP_TITLE,
                    "请先备份当前机型的相关 FRAM 区域，确认备份文件可读取后，勾选备份确认再写入。")
                return False
            return True

        def _fram_range(self) -> tuple[int, int]:
            s = int(self.ent_fram_s.get().strip(), 16)
            e = int(self.ent_fram_e.get().strip(), 16)
            max_addr = FRAM_ADDRESS_MAX
            min_addr = FRAM_ADDRESS_MIN
            if not min_addr <= s <= e <= max_addr:
                raise ValueError(f"要求 0x{min_addr:04X} <= 起 <= 止 <= 0x{max_addr:04X}")
            return s, e

        def _reset_fram_data(self):
            """切换机型或重新读取前清空全表缓存。"""
            self.fram_current = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_new = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_known = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_dirty = set()
            self._refresh_region_values()

        def _apply_fram_data(self, data: bytes, start: int, *, dirty: bool = False):
            """把读取或导入的数据写入全表缓存并刷新表格。"""
            if not data:
                return
            end = start + len(data)
            if end > FRAM_ADDRESS_MAX + 1:
                raise ValueError("数据超出 FRAM 地址范围")
            self.fram_current[start:end] = data
            self.fram_new[start:end] = data
            self.fram_known[start:end] = b"\x01" * len(data)
            if dirty:
                self.fram_dirty.update(range(start, end))
            else:
                self.fram_dirty.difference_update(range(start, end))
            self._refresh_region_values()

        def _region_current_text(self, row):
            """表格数值列只放预览；完整内容用双击打开的整段编辑器。"""
            start = int(row.get("start_i", 0))
            end = max(start + 1, int(row.get("end_i", start + 1)))
            total = end - start
            stop = min(end, start + 16, FRAM_ADDRESS_MAX + 1)
            if not any(self.fram_known[start:stop]):
                return "--"
            text = " ".join(
                (f"{self.fram_new[a]:02X}" + ("*" if a in self.fram_dirty else ""))
                if self.fram_known[a] else "--"
                for a in range(start, stop))
            if stop < end:
                text += f"  … 共 {total} 字节"
            return text

        def _refresh_region_values(self):
            if not hasattr(self, "fram_tree"):
                return
            for row in self.fram_regions:
                iid = f"r{row['start_i']:04X}"
                if not self.fram_tree.exists(iid):
                    continue
                vals = list(self.fram_tree.item(iid, "values"))
                if len(vals) >= 6:
                    vals[5] = self._region_current_text(row)
                self.fram_tree.item(iid, values=vals)

        @staticmethod
        def _fram_hex_text(start, end, values, known, dirty):
            """把区域内容格式化为“地址: 字节”文本；-- 表示未读取。"""
            lines = []
            for line_start in range(start, end + 1, 16):
                parts = []
                for addr in range(line_start, min(line_start + 16, end + 1)):
                    if known[addr]:
                        parts.append(f"{values[addr]:02X}" + ("*" if addr in dirty else ""))
                    else:
                        parts.append("--")
                lines.append(f"{line_start:04X}: " + " ".join(parts))
            return "\n".join(lines)

        def _edit_selected_fram_region(self):
            sel = self.fram_tree.selection()
            if not sel:
                messagebox.showinfo(APP_TITLE, "请先在表格中选中一个 FRAM 区域。")
                return
            self._open_fram_region_editor(sel[0])

        def _fram_table_edit(self, event):
            """双击数值列打开整段编辑器，完整显示并修改区域内所有字节。"""
            if self.fram_tree.identify_region(event.x, event.y) != "cell":
                return
            if self.fram_tree.identify_column(event.x) != "#6":
                return
            iid = self.fram_tree.identify_row(event.y)
            if iid:
                self._open_fram_region_editor(iid)
            return "break"

        def _open_fram_region_editor(self, iid):
            vals = self.fram_tree.item(iid, "values")
            if len(vals) < 6:
                return
            start = int(vals[0], 16)
            end = min(int(vals[1], 16), FRAM_ADDRESS_MAX)
            if end < start:
                return
            count = end - start + 1

            win = tk.Toplevel(self)
            win.title(f"编辑 FRAM 区域 0x{start:04X}–0x{end:04X}")
            win.geometry("860x620")
            win.minsize(620, 400)
            win.transient(self)
            # 文本区随窗口伸缩，底部按钮行固定保留，不会被编辑框挤出可视区。
            win.columnconfigure(0, weight=1)
            win.rowconfigure(1, weight=1)

            top = ttk.Frame(win, padding=(8, 8, 8, 4))
            top.grid(row=0, column=0, sticky="ew")
            ttk.Label(
                top,
                text=(f"区域 0x{start:04X}–0x{end:04X}，共 {count} 字节。"
                      "每行格式为“地址: 十六进制字节”，可增删行或字节；"
                      "“--”表示未读取并保持原值，“*”表示待写入。"),
                wraplength=820, justify="left").pack(anchor="w")

            body = ttk.Frame(win, padding=(8, 0))
            body.grid(row=1, column=0, sticky="nsew")
            body.columnconfigure(0, weight=1)
            body.rowconfigure(0, weight=1)
            txt = tk.Text(body, wrap="none", undo=True, font=("Consolas", 10))
            ybar = ttk.Scrollbar(body, orient="vertical", command=txt.yview)
            xbar = ttk.Scrollbar(body, orient="horizontal", command=txt.xview)
            txt.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
            txt.grid(row=0, column=0, sticky="nsew")
            ybar.grid(row=0, column=1, sticky="ns")
            xbar.grid(row=1, column=0, sticky="ew")

            def load(values, known, dirty):
                txt.delete("1.0", "end")
                txt.insert("1.0", self._fram_hex_text(start, end, values, known, dirty))
                txt.mark_set("insert", "1.0")
                txt.see("1.0")

            load(self.fram_new, self.fram_known, self.fram_dirty)

            def collect():
                """保存前一次性校验并解析全部文本；任一处不合法都不写入。"""
                data = {}
                for lineno, line in enumerate(txt.get("1.0", "end-1c").splitlines(), 1):
                    line = line.strip()
                    if not line:
                        continue
                    if ":" not in line:
                        raise ValueError(f"第 {lineno} 行缺少“地址:”前缀")
                    addr_text, bytes_text = line.split(":", 1)
                    match = _FRAM_ADDR_RE.match(addr_text.strip())
                    if not match:
                        raise ValueError(
                            f"第 {lineno} 行地址不是合法十六进制（1–4 位）: {addr_text.strip()!r}")
                    addr = int(match.group(1), 16)
                    for token in bytes_text.replace(",", " ").split():
                        if token in ("--", "??"):
                            addr += 1
                            continue
                        token = token.rstrip("*")
                        if not _FRAM_BYTE_RE.match(token):
                            raise ValueError(
                                f"第 {lineno} 行数值不是合法十六进制字节（1–2 位）: {token!r}")
                        value = int(token, 16)
                        if not start <= addr <= end:
                            raise ValueError(
                                f"第 {lineno} 行地址 0x{addr:04X} 超出区域 "
                                f"0x{start:04X}–0x{end:04X}")
                        data[addr] = value
                        addr += 1
                return data

            def apply(_event=None):
                try:
                    data = collect()
                except ValueError as e:
                    messagebox.showwarning(APP_TITLE, str(e), parent=win)
                    return
                if not data:
                    return
                changed = 0
                for addr, value in data.items():
                    known = self.fram_known[addr]
                    if not known or value != self.fram_new[addr]:
                        changed += 1
                    self.fram_new[addr] = value
                    self.fram_known[addr] = 1
                    if not known or value != self.fram_current[addr]:
                        self.fram_dirty.add(addr)
                    else:
                        self.fram_dirty.discard(addr)
                self._refresh_region_values()
                self.status(f"FRAM 区域 0x{start:04X}–0x{end:04X}："
                            f"{changed} 字节已更新，待写入设备")
                win.destroy()

            btns = ttk.Frame(win, padding=8)
            btns.grid(row=2, column=0, sticky="ew")
            ttk.Button(btns, text="应用到待写缓存", command=apply).pack(side="left")
            ttk.Button(btns, text="重新载入待写值",
                       command=lambda: load(self.fram_new, self.fram_known,
                                            self.fram_dirty)).pack(side="left", padx=8)
            ttk.Button(btns, text="载入设备当前值",
                       command=lambda: load(self.fram_current, self.fram_known,
                                            set())).pack(side="left")
            ttk.Button(btns, text="取消", command=win.destroy).pack(side="right")
            txt.focus_set()

            win.bind("<Escape>", lambda _e: win.destroy())

        def _fram_read_ranges(self):
            """已确认布局时跳过保留区，返回需要读取的 [start,end] 区间。"""
            if not self.fram_regions:
                return [(FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX)]
            if not any(r.get("confidence") == "confirmed" for r in self.fram_regions):
                return [(FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX)]
            reserved = []
            for r in self.fram_regions:
                text = f"{r.get('name', '')} {r.get('purpose', '')}".lower()
                if any(k in text for k in ("reserved", "unused", "unallocated",
                                           "undocumented", "gap", "保留", "未分配", "未使用")):
                    reserved.append((int(r["start_i"]), int(r["end_i"])))
            ranges, cursor = [], FRAM_ADDRESS_MIN
            for start, end in sorted(reserved):
                if start > cursor:
                    ranges.append((cursor, min(start - 1, FRAM_ADDRESS_MAX)))
                cursor = max(cursor, end)
            if cursor <= FRAM_ADDRESS_MAX:
                ranges.append((cursor, FRAM_ADDRESS_MAX))
            return ranges or [(FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX)]

        def do_fram_read_range(self):
            """按起止地址用 SPR 读取；整段读取时跳过已确认的保留区。"""
            if not self.require_open(): return
            try:
                s, e = self._fram_range()
            except Exception as ex:
                messagebox.showwarning(APP_TITLE, str(ex)); return
            ranges = ([(s, e)] if (s, e) != (FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX)
                      else self._fram_read_ranges())
            def job(cat):
                for a, b in ranges:
                    def prog(x, y, a=a, b=b):
                        self.status(f"读取 FRAM 0x{a:04X}-0x{b:04X}：{x}/{y} …")
                    data = cat.read_fram(a, b, progress=prog, cancel=self.cancel, strict=True)
                    self.ui(lambda data=data, a=a: self._apply_fram_data(data, a))
                    self.log(f"FRAM 读取完成: 0x{a:04X}-0x{b:04X} ({len(data)}B)")
            self.bg(job)

        def do_fram_read_all(self):
            """读取外部 FRAM；已确认布局时跳过保留区。"""
            if not self.require_open(): return
            ranges = self._fram_read_ranges()
            skipped = (FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1) - sum(b - a + 1 for a, b in ranges)
            note = (f"\n已确认布局：跳过 {skipped:,} B 保留区。" if skipped else "")
            if not messagebox.askyesno(APP_TITLE,
                                       f"将读取 FRAM：0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X}"
                                       f"（{FRAM_ADDRESS_MAX-FRAM_ADDRESS_MIN+1:,} 字节）{note}\n\n"
                                       "读取可能耗时较长，且需要电台持续响应。继续？"):
                return
            def job(cat):
                for s, e in ranges:
                    def prog(a, b, s=s, e=e):
                        self.status(f"读取 FRAM 0x{s:04X}-0x{e:04X}：{a}/{b} …")
                    data = cat.read_fram(s, e, progress=prog, cancel=self.cancel, strict=True)
                    self.ui(lambda data=data, s=s: self._apply_fram_data(data, s))
                    self.log(f"FRAM 读取完成: 0x{s:04X}-0x{e:04X} ({len(data)}B)")
            self.bg(job)

        def do_fram_write_table(self):
            """把表格中修改过的新值按连续区间写回 FRAM。"""
            if not self.require_open(): return
            dirty = sorted(self.fram_dirty)
            if not dirty:
                messagebox.showwarning(APP_TITLE, "表格中没有修改过的数值"); return
            if not self._require_backup_ack():
                return
            runs = []
            start = prev = dirty[0]
            for addr in dirty[1:]:
                if addr == prev + 1:
                    prev = addr
                else:
                    runs.append((start, prev))
                    start = prev = addr
            runs.append((start, prev))
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认写回 {len(dirty)} 字节（{len(runs)} 个区间）？\n"
                    "这是外部 FRAM 写操作；写后自动回读校验。"):
                return
            def job(cat):
                for a, b in runs:
                    cat.write_fram(a, bytes(self.fram_new[a:b + 1]), verify=True)
                def done():
                    for addr in dirty:
                        self.fram_current[addr] = self.fram_new[addr]
                        self.fram_known[addr] = 1
                    self.fram_dirty.difference_update(dirty)
                    self._refresh_region_values()
                self.ui(done)
                self.log(f"FRAM 表格写回完成: {len(dirty)} 字节 / {len(runs)} 区间")
            self.bg(job)

        def do_quick_backup(self):
            """读取全部外部 FRAM（含保留区）并导出为 TI-TXT。"""
            if not self.require_open(): return
            path = _system_file(
                True,
                defaultextension=".txt",
                initialfile="fram_full.txt",
                filetypes=[("TI-TXT", "*.txt"), ("全部", "*.*")])
            if not path:
                return
            def job(cat):
                def prog(a, b): self.status(f"备份 FRAM {a}/{b} …")
                start, end = FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX
                data = cat.read_fram(start, end, progress=prog, cancel=self.cancel, strict=True)
                known = bytearray(b"\x01" * len(data))
                save_bytes(path, pack_fram_ti_txt(known, bytearray(data)).encode("ascii"))
                self.ui(lambda: self._apply_fram_data(data, start))
                self.log(f"已完整转储 FRAM [{start:04X}–{end:04X}] ({len(data)}B, TI-TXT) -> {path}")
            self.bg(job)

        def do_fram_export(self):
            """只导出已读取的连续区间，TI-TXT 自带地址。"""
            if not any(self.fram_known):
                messagebox.showwarning(APP_TITLE, "没有可导出的数据"); return
            text = pack_fram_ti_txt(self.fram_known, self.fram_new)
            runs = sum(1 for i, flag in enumerate(self.fram_known)
                       if flag and (i == 0 or not self.fram_known[i - 1]))
            path = _system_file(True, defaultextension=".txt",
                                initialfile="fram_ranges.txt",
                                filetypes=[("TI-TXT", "*.txt"), ("全部", "*.*")])
            if not path:
                return
            save_bytes(path, text.encode("ascii"))
            self.log(f"已导出 FRAM: {path}（{runs} 段 / {sum(self.fram_known)}B，TI-TXT）")

        def do_fram_import(self):
            """导入 TI-TXT；无地址头的旧式裸 .bin 按全表从 0x0000 回填。"""
            path = _system_file(False, filetypes=[("TI-TXT", "*.txt"),
                                                  ("旧式二进制", "*.bin"), ("全部", "*.*")])
            if not path:
                return
            try:
                blob = load_bytes(path)
                if not blob:
                    raise ValueError("文件为空")
                head = blob[len(b"\xef\xbb\xbf"):] if blob.startswith(b"\xef\xbb\xbf") else blob
                if head.lstrip()[:1] == b"@":
                    runs = parse_fram_ti_txt(blob.decode("utf-8-sig"))
                else:
                    if len(blob) > FRAM_ADDRESS_MAX + 1:
                        raise ValueError("文件超出 FRAM 地址范围")
                    runs = [(FRAM_ADDRESS_MIN, blob)]
                for addr, data in runs:
                    self._apply_fram_data(data, addr, dirty=True)
                first = min(addr for addr, _ in runs)
                last = max(addr + len(data) - 1 for addr, data in runs)
                self.ent_fram_s.delete(0, "end")
                self.ent_fram_s.insert(0, f"{first:04X}")
                self.ent_fram_e.delete(0, "end")
                self.ent_fram_e.insert(0, f"{last:04X}")
                self.log(f"已导入 {path}（{len(runs)} 段 / {sum(len(d) for _, d in runs)}B）")
            except Exception as ex:
                messagebox.showerror(APP_TITLE, f"导入失败: {ex}")

        def _tab_service(self):
            """服务菜单：读取 配置长度 表、按项改校准值、SPN 选择/应用。"""
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="服务菜单")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            self.btn_sm_read_all = ttk.Button(top, text="读取整表 (SPr 配置长度)", command=self.do_sm_read_all)
            self.btn_sm_read_all.pack(side="left", padx=3)
            self.btn_sm_spard = ttk.Button(top, text="SPARD 整表", command=self.do_sm_spard)
            self.btn_sm_spard.pack(side="left", padx=3)
            self.btn_sm_read_sel = ttk.Button(top, text="读取选中项", command=self.do_sm_read_selected)
            self.btn_sm_read_sel.pack(side="left", padx=3)
            self.btn_sm_write_sel = ttk.Button(top, text="写入选中项校准值", command=self.do_sm_write_selected)
            self.btn_sm_write_sel.pack(side="left", padx=3)
            self.btn_spn_write = ttk.Button(top, text="SPN 选择/应用 N", command=self.do_sm_spn)
            self.btn_spn_write.pack(side="left", padx=3)
            self.btn_sm_spaet = ttk.Button(top, text="SPAET 应用特殊项", command=self.do_sm_spaet)
            self.btn_sm_spaet.pack(side="left", padx=3)
            self.btn_sm_spawe = ttk.Button(top, text="SPAWE 写使能", command=self.do_sm_spawe)
            self.btn_sm_spawe.pack(side="left", padx=3)
            self.btn_sm_service = ttk.Button(top, text="服务模式入口", command=self.do_service_mode)
            self.btn_sm_service.pack(side="left", padx=3)
            self.btn_sm_ns = ttk.Button(top, text="读取服务菜单索引/子码", command=self.do_sm_read_ns)
            self.btn_sm_ns.pack(side="left", padx=3)
            self.btn_spn_read = ttk.Button(top, text="SPN 读当前 N", command=self.do_sm_spn_read)
            self.btn_spn_read.pack(side="left", padx=3)
            self.var_sm_ns = tk.StringVar(value="N/S: 未读取")
            ttk.Label(top, textvariable=self.var_sm_ns, foreground="#054").pack(side="left", padx=8)
            ttk.Checkbutton(top, text="我已备份相关 FRAM 区域",
                            variable=self.var_backup_ack).pack(side="left", padx=8)

            info = ttk.Frame(f); info.pack(fill="x", pady=(2, 3))
            ttk.Label(info, text="服务菜单表:").pack(side="left", padx=(3, 4))
            self.cmb_sm_variant = ttk.Combobox(info, width=26, state="readonly")
            self.cmb_sm_variant.pack(side="left")
            self.cmb_sm_variant.bind("<<ComboboxSelected>>", self.on_sm_variant_change)
            self.var_sm_model = tk.StringVar(value="")
            ttk.Label(info, textvariable=self.var_sm_model, style="Subtle.TLabel",
                      wraplength=820, justify="left").pack(side="left", padx=10)

            # Service menu list schema: index / label / band / address / apply target / values
            cols = ("n", "label", "band", "item", "apply", "cur", "new")
            tree_box, self.sm_tree = self._tree(f, cols, (
                    ("n", "N", 55), ("label", "标签（固件 ASCII）", 330),
                    ("band", "频段 MHz", 82), ("item", "存储 FRAM", 90),
                    ("apply", "应用目标", 90), ("cur", "当前", 55), ("new", "新值", 55)), 14)
            tree_box.pack(fill="both", expand=True, pady=3)
            self.sm_tree.bind("<<TreeviewSelect>>", self.on_sm_select)
            self._refresh_service_tree()

            sel = ttk.LabelFrame(f, text="选中项 / 编辑（校准值就是 配置长度 表中该 N 的字节）")
            sel.pack(fill="x", pady=3)
            r1 = ttk.Frame(sel); r1.pack(fill="x", padx=6, pady=3)
            ttk.Label(r1, text="N:").pack(side="left")
            self.ent_sm_n = ttk.Entry(r1, width=6); self.ent_sm_n.pack(side="left", padx=4)
            ttk.Label(r1, text="标签:").pack(side="left")
            self.ent_sm_label = ttk.Entry(r1, width=32); self.ent_sm_label.pack(side="left", padx=4)
            ttk.Label(r1, text="频段:").pack(side="left")
            self.ent_sm_band = ttk.Entry(r1, width=8); self.ent_sm_band.pack(side="left", padx=4)
            ttk.Label(r1, text="存储:").pack(side="left")
            self.ent_sm_addr = ttk.Entry(r1, width=8); self.ent_sm_addr.pack(side="left", padx=4)
            ttk.Label(r1, text="应用:").pack(side="left")
            self.ent_sm_apply = ttk.Entry(r1, width=8); self.ent_sm_apply.pack(side="left", padx=4)
            ttk.Label(r1, text="类型:").pack(side="left")
            self.ent_sm_kind = ttk.Entry(r1, width=14); self.ent_sm_kind.pack(side="left", padx=4)

            r2 = ttk.Frame(sel); r2.pack(fill="x", padx=6, pady=3)
            ttk.Label(r2, text="当前值(hex/dec):").pack(side="left")
            self.ent_sm_cur = ttk.Entry(r2, width=10); self.ent_sm_cur.pack(side="left", padx=4)
            ttk.Label(r2, text="新值(0-255):").pack(side="left")
            self.ent_sm_new = ttk.Entry(r2, width=10); self.ent_sm_new.pack(side="left", padx=4)
            self.var_sm_apply = tk.BooleanVar(value=False)
            self.chk_sm_apply = ttk.Checkbutton(r2, text="写后 SPAET 应用（仅特殊项）",
                                                variable=self.var_sm_apply)
            self.chk_sm_apply.pack(side="left", padx=8)

            ttk.Label(f, foreground="#a00", justify="left", wraplength=1050,
                      text="SPN/SPA* 需要服务模式；写入前先备份相关 FRAM 区域。"
                      ).pack(anchor="w", pady=4)

        def _sm_variants(self):
            return self._cfg("service_menu", "variants", []) or []

        def _sm_variant_label(self):
            for item in self._sm_variants():
                if str(item.get("id")) == str(self.service_variant):
                    return item.get("label", str(item.get("id")))
            return "默认"

        def _refresh_service_tree(self):
            if not hasattr(self, "sm_tree"):
                return
            for iid in self.sm_tree.get_children():
                self.sm_tree.delete(iid)
            for item in self.service_items:
                self.sm_tree.insert(
                    "", "end", iid=f"sm{item['n']}",
                    values=(f"{item['n']:03d} {item.get('code_hex', '')}",
                            item.get("label", ""),
                            ("—" if item.get("band_mhz_f") is None else f"{item['band_mhz_f']:g}"),
                            item.get("item_fram", ""), item.get("apply_fram", ""), "", ""))

        def _update_sm_info(self):
            if not hasattr(self, "var_sm_model"):
                return
            profile = self._profile_cfg()
            menu = profile.get("service_menu", {}) or {}
            table = profile.get("settings_table", {}) or {}
            start = int(table.get("start_addr", 0) or 0)
            end = int(table.get("end_addr", 0) or 0)
            length = int(table.get("length", 0) or 0)
            caps = profile.get("capabilities", {}) or {}
            sp = "/".join(name[4:].upper() for name in
                          ("spa_rd", "spa_we", "spa_et", "spa_cl") if caps.get(name))
            index, sub = menu.get("index_addr"), menu.get("subcode_addr")
            parts = [f"服务菜单 {len(self.service_items)} 项"]
            if self.service_items:
                first = self.service_items[0].get("item_fram", "—")
                last = self.service_items[-1].get("item_fram", "—")
                parts.append(f"地址 FRAM {first}–{last}")
            parts.extend([
                f"设置表 0x{start:04X}–0x{max(start, end):04X}（{length} B）",
                ("索引/子码 未配置" if index is None or sub is None
                 else f"索引/子码 0x{int(index):04X} / 0x{int(sub):04X}"),
                f"SP {sp or '未启用'}",
            ])
            if menu.get("variants"):
                parts.append(f"表 {self._sm_variant_label()}")
            mode = profile.get("service_mode") or {}
            if caps.get("service_mode") and profile.get("service_code") and mode.get("enter_value") is not None:
                parts.append(f"入口 ZZPE{profile['service_code']}{int(mode['enter_value']):02X};")
            else:
                parts.append("入口 未启用")
            self.var_sm_model.set(" · ".join(parts))

        def on_sm_variant_change(self, _event=None):
            """切换机型可选的服务菜单表（如 FTX-1 100 W / 10 W）。"""
            profile = self._selected_profile()
            if not profile:
                return
            label = self.cmb_sm_variant.get()
            variant = next((item for item in self._sm_variants()
                            if item.get("label") == label), None)
            if not variant:
                return
            self.service_variant = variant.get("id")
            self.service_items = load_service_items(profile, self.service_variant)
            self._refresh_service_tree()
            menu = dict(self.active_profile.get("service_menu", {}) or {})
            menu["item_count"] = len(self.service_items)
            self.active_profile["service_menu"] = menu
            self.cat.set_profile(self.active_profile)
            self._update_sm_info()
            self.log(f"服务菜单表切换: {variant.get('label')} · {len(self.service_items)} 项")

        def on_sm_select(self, _event=None):
            """把服务菜单树选中行填入编辑框。"""
            sel = self.sm_tree.selection()
            if not sel:
                return
            for it in self.service_items:
                if f"sm{it['n']}" != sel[0]:
                    continue
                self.ent_sm_n.delete(0, "end"); self.ent_sm_n.insert(0, str(it["n"]))
                self.ent_sm_label.delete(0, "end"); self.ent_sm_label.insert(0, it.get("label", ""))
                self.ent_sm_band.delete(0, "end"); self.ent_sm_band.insert(0, ("—" if it.get("band_mhz_f") is None else f"{it['band_mhz_f']:g}"))
                self.ent_sm_addr.delete(0, "end"); self.ent_sm_addr.insert(0, it.get("item_fram", ""))
                self.ent_sm_apply.delete(0, "end"); self.ent_sm_apply.insert(0, it.get("apply_fram", ""))
                kind = it.get("apply_kind", "")
                self.ent_sm_kind.delete(0, "end")
                self.ent_sm_kind.insert(0, f"{kind}（{self._cfg('service_menu', 'apply_kind_labels', {}).get(kind, '未配置')}）")
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                self.ent_sm_cur.delete(0, "end")
                self.ent_sm_new.delete(0, "end")
                if 0 <= idx < len(self.cal_table):
                    v = self.cal_table[idx]
                    self.ent_sm_cur.insert(0, f"{v:02X} ({v})")
                    self.ent_sm_new.insert(0, f"{v:02X}")
                return

        def _sm_parse_index(self, text: str) -> int:
            """Accept service index as decimal or explicit 0x-prefixed hex."""
            t = text.strip()
            if not t:
                raise ValueError("请输入服务菜单项目 N（十进制或 0x 十六进制）")
            return int(t, 0) if t.lower().startswith("0x") else int(t, 10)

        def _sp_table_byte(self, r: bytes) -> int:
            """SPR/SPr 回包中的单字节数据位置随 SP 模式变化。"""
            return sp_data_byte(r, self._cfg("fram", "sp_mode", "pair"))

        def _sm_parse_value(self, text: str) -> int:
            """接受十进制、0xNN、NNh 或含 A–F 的纯 hex 的 0–255 值。"""
            t = text.strip().lower()
            if not t:
                raise ValueError("值不能为空；请输入 0–255、0xNN 或 NNh")
            if t.startswith("0x"):
                v = int(t, 16)
            elif t.endswith("h"):
                v = int(t[:-1], 16)
            else:
                try:
                    v = int(t, 10)
                except ValueError:
                    # 树里显示的是 "0A"/"7F" 这类裸 hex；无字母时仍按十进制。
                    v = int(t, 16)
            if not 0 <= v <= 0xFF:
                raise ValueError("值必须 0–255")
            return v

        def _sm_refresh_row(self, n: int, value: int | None = None):
            """刷新树中某个 N 的当前值/新值。"""
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._sm_refresh_row(n, value))
                return
            iid = f"sm{n}"
            if not self.sm_tree.exists(iid):
                return
            vals = list(self.sm_tree.item(iid, "values"))
            if value is not None:
                vals[5] = f"{value:02X}"
                vals[6] = f"{value:02X}"
            self.sm_tree.item(iid, values=vals)

        def _sm_render_table(self, tb: bytes):
            """把 配置长度 表填入服务菜单各行的“当前值”列。"""
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._sm_render_table(tb))
                return
            self.cal_table = tb
            for it in self.service_items:
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                if 0 <= idx < len(tb):
                    self._sm_refresh_row(it["n"], tb[idx])
            self.log(f"服务菜单表已更新: {len(tb)}B / {len(self.service_items)} 项")

        def do_sm_read_all(self):
            """用 SPr 逐字节读取 配置长度 设置表并填入服务菜单。"""
            if not self.require_open(): return
            def job(cat):
                def prog(a, b): self.status(f"读取服务菜单表 {a}/{b} …")
                tb = cat.read_settings_table(progress=prog, cancel=self.cancel)
                self._sm_render_table(tb)
            self.bg(job)

        def do_sm_spard(self):
            """用 SPARD 一次读取 配置长度（需服务模式门控）。"""
            if not self.require_open(): return
            def job(cat):
                tb = cat.spa_table()
                self._sm_render_table(tb)
                self.log("SPARD 整表读取成功（配置长度）")
            self.bg(job)

        def do_sm_read_selected(self):
            """读取当前选中 N 的校准字节。"""
            if not self.require_open(): return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                it = next(x for x in self.service_items if x["n"] == n)
            except Exception:
                messagebox.showwarning(APP_TITLE, "请先选择一个有效的服务菜单项"); return
            def job(cat):
                r = cat.spr_table(it["item_addr"])
                value = self._sp_table_byte(r)
                def show():
                    self.ent_sm_cur.delete(0, "end")
                    self.ent_sm_cur.insert(0, f"{value:02X} ({value})")
                self.ui(show)
                self._sm_refresh_row(n, value)
                self.log(f"服务菜单 N={n:03d} 读取: {value:02X}")
            self.bg(job)

        def do_sm_write_selected(self):
            """写当前 N 的 配置长度 表字节；可选写后 SPAET。"""
            if not self.require_open(): return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                it = next(x for x in self.service_items if x["n"] == n)
                v = self._sm_parse_value(self.ent_sm_new.get())
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_backup_ack():
                return
            apply_after = bool(self.var_sm_apply.get())
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认写服务菜单 N={n:03d}（{it.get('label', '')}）？\n"
                    f"配置长度 表地址 0x{it['item_addr']:04X} = 0x{v:02X}\n"
                    "这会改变校准源值；特殊项还需 SPAET/SPN 才会应用。继续？"):
                return
            def job(cat):
                cat.spw_table(it["item_addr"], v)
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                if 0 <= idx < len(self.cal_table):
                    self.cal_table = self.cal_table[:idx] + bytes([v]) + self.cal_table[idx + 1:]
                self._sm_refresh_row(n, v)
                self.log(f"服务菜单 N={n:03d} 已写 0x{v:02X}")
                if apply_after:
                    r = cat.spa_et()
                    self.log(f"SPAET: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def do_sm_read_ns(self):
            """Read the service-menu index and subcode at addresses configured for this model."""
            if not self.require_open(): return
            def job(cat):
                base = self._cfg("service_menu", "index_addr")
                subcode = self._cfg("service_menu", "subcode_addr")
                if base is None or subcode is None:
                    raise CatError("当前机型未配置服务菜单索引/子码地址")
                base, subcode = int(base), int(subcode)
                r = cat.spr(base)          # 0x0344–0x0345，u16 大端
                rs = cat.spr(subcode)
                n = (r[5] << 8) | r[6]
                sub = rs[5]
                self.ui(lambda: self.var_sm_ns.set(f"N=0x{n:03X} ({n}) / S=0x{sub:02X} ({sub})"))
                self.log(f"服务菜单 N/S: N=0x{n:03X} S=0x{sub:02X}")
            self.bg(job)

        def do_sm_spn_read(self):
            """SPN FF FF：读取当前服务菜单项目编号（可能需要服务模式）。"""
            if not self.require_open(): return
            def job(cat):
                r = cat.spn_read()
                self.log(f"SPN 读: {hexs_ascii(r)}")
                if (len(r) == 7 and r[:3] == b"SPN" and r[-1:] == b";"
                        and r[5] == (sum(r[:5]) & 0xFF)):
                    n = (r[3] << 8) | r[4]
                    self.ui(lambda: (self.ent_sm_n.delete(0, "end"), self.ent_sm_n.insert(0, str(n))))
                    self.log(f"当前服务菜单项目 N=0x{n:03X} ({n})")
                self._q_append_text(self.txt_power, f"SPN 读: {hexs_ascii(r)}\n")
            self.bg(job)

        def do_sm_spn(self):
            """发送 SPN 选择/应用项目 N（会切换波段/模式）。"""
            if not (self._cap("service_menu") and self._cap("service_mode")):
                messagebox.showwarning(APP_TITLE, "当前机型未同时启用服务菜单与服务模式，SPN 不可用。")
                return
            if not self.require_open(): return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                item_count = self._cfg("service_menu", "item_count")
                if item_count is None or not 0 <= n < int(item_count):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, "当前机型未配置 SPN 项目范围，或 N 超出范围"); return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"发送 SPN N={n:03d}？\n"
                    "它会选择/应用服务项目，并切换当前波段/模式；需要服务模式门控。\n"
                    "这不是只读命令。"):
                return
            def job(cat):
                r = cat.spn_write(n)
                self.log(f"SPN {n:03d}: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def do_sm_spaet(self):
            """对当前特殊服务项发送 SPAET；普通项会回 ?;。"""
            if not self.require_open(): return
            if not messagebox.askyesno(APP_TITLE, "确认发送 SPAET？会触发设置表应用逻辑。"):
                return
            def job(cat):
                r = cat.spa_et()
                self.log(f"SPAET: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def do_sm_spawe(self):
            """发送 SPAWE 写使能。"""
            if not self.require_open(): return
            def job(cat):
                r = cat.spa_we()
                self.log(f"SPAWE: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def _pe_addr_text(self):
            """Return the configured PE address range, or an explicit unconfigured marker.

            When fram_map is present, its min/max addresses are shown as the parallel
            external-FRAM window so the address can be cross-checked against a backup.
            """
            pe_start = self._cfg("pe_calibration", "address_start")
            pe_end = self._cfg("pe_calibration", "address_end")
            if pe_start is None or pe_end is None:
                return "地址未配置"
            text = f"RAM 0x{int(pe_start):04X}–0x{int(pe_end):04X}"
            fram_map = self._cfg("pe_calibration", "fram_map", {}) or {}
            addrs = [int(v) for v in fram_map.values()]
            if addrs:
                text += f" / FRAM 0x{min(addrs):04X}–0x{max(addrs):04X}"
            return text

        def _pe_positions(self):
            """Return A/B/C selector choices; prefer per-position lists."""
            pos = self._cfg("pe_calibration", "selector_positions", None)
            if pos:
                return [[str(v) for v in p] for p in pos]
            sel = [str(v) for v in self._cfg("pe_calibration", "selectors", [])]
            return [sel, sel, sel]

        # ---------------- Tab: PE 校准 ----------------
        def _tab_pe(self):
            """PE 校准页：按当前机型配置的选择子生成表格，读取原始回包并按 3 字符值写入。"""
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="PE 校准")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            ttk.Button(top, text="读取全部 PE", command=self.do_pe_read_all2).pack(side="left", padx=3)
            ttk.Button(top, text="读取选中", command=self.do_pe_read_one).pack(side="left", padx=3)
            ttk.Button(top, text="写入选中", command=self.do_pe_write_one).pack(side="left", padx=3)
            ttk.Checkbutton(top, text="我已备份相关 FRAM 区域",
                            variable=self.var_backup_ack).pack(side="left", padx=8)

            cols = ("sel", "desc", "resp", "cur")
            tree_box, self.pe_tree = self._tree(f, cols, (
                    ("sel", "选择子", 70), ("desc", "中文说明", 300),
                    ("resp", "原始回包", 330), ("cur", "当前值", 100)), 13)
            tree_box.pack(fill="both", expand=True, pady=3)
            self.pe_tree.bind("<<TreeviewSelect>>", self.on_pe_select)
            pe_pos = self._pe_positions()
            for s0 in pe_pos[0]:
                for s1 in pe_pos[1]:
                    for m in pe_pos[2]:
                        sel = f"{s0}{s1}{m}"
                        self.pe_tree.insert("", "end", iid=f"pe{sel}", values=(
                            sel, self._pe_desc(sel), "", ""))

            box = ttk.LabelFrame(f, text="PE 写入（格式：PE<选择子><3 字符值>；+05 / -03 / 010）")
            box.pack(fill="x", pady=3)
            r = ttk.Frame(box); r.pack(fill="x", padx=6, pady=4)
            ttk.Label(r, text="选择子:").pack(side="left")
            self.ent_pe_sel = ttk.Entry(r, width=6); self.ent_pe_sel.pack(side="left", padx=4)
            ttk.Label(r, text="值(3 字符):").pack(side="left")
            self.ent_pe_val = ttk.Entry(r, width=8); self.ent_pe_val.pack(side="left", padx=4)
            ttk.Label(r, text="当前回包:").pack(side="left")
            self.ent_pe_cur2 = ttk.Entry(r, width=34); self.ent_pe_cur2.pack(side="left", padx=4)

            self.var_pe_note = tk.StringVar(value=(
                f"PE 参数地址：{self._pe_addr_text()}\n"
                "PE 写会直接改校准，风险高；请先备份当前机型相关 FRAM 区域。"))
            ttk.Label(f, textvariable=self.var_pe_note, foreground="#a00",
                      justify="left", wraplength=1050).pack(anchor="w", pady=4)

        def _pe_desc(self, sel: str) -> str:
            """Translate A/B/C into the confirmed EQ/P-EQ parameter name and, when the
            profile declares a per-parameter FRAM map, the backing FRAM address."""
            s0, s1, m = sel[0], sel[1], sel[2]
            groups = self._cfg("pe_calibration", "group_labels", None) or {
                "0": "EQ", "2": "P-EQ"}
            group = groups.get(s0, f"组{s0}")
            band = {"0": "1", "1": "2", "2": "3"}.get(s1, s1)
            kind = {"0": "FREQ", "1": "LEVEL", "2": "BWTH"}.get(m, f"模式{m}")
            text = f"{group}{band} {kind}"
            fram_map = self._cfg("pe_calibration", "fram_map", {}) or {}
            addr = fram_map.get(sel)
            if addr is not None:
                text += f" @0x{int(addr):04X}"
            return text

        def on_pe_select(self, _event=None):
            """选中 PE 行时填入选择子和当前回包。"""
            sel = self.pe_tree.selection()
            if not sel:
                return
            selstr = sel[0][2:]
            self.ent_pe_sel.delete(0, "end"); self.ent_pe_sel.insert(0, selstr)
            vals = self.pe_tree.item(sel[0], "values")
            self.ent_pe_cur2.delete(0, "end")
            self.ent_pe_cur2.insert(0, vals[2] if len(vals) > 2 else "")
            self.ent_pe_val.delete(0, "end")
            self.ent_pe_val.insert(0, vals[3] if len(vals) > 3 else "")

        def _pe_fill_row(self, sel: str, text: str):
            """刷新某组 PE 的回包/当前值列。"""
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._pe_fill_row(sel, text))
                return
            iid = f"pe{sel}"
            if not self.pe_tree.exists(iid):
                return
            vals = list(self.pe_tree.item(iid, "values"))
            vals[2] = text
            # PE 读回包格式：PE<3选><3字符值>; 例如 PE000+0A; / PE002010;
            cur = ""
            m = re.search(r"PE\d{3}([+-][0-9A-Fa-f]{2}|[0-9A-Fa-f]{3});", text)
            if m:
                cur = m.group(1).upper()
            vals[3] = cur
            self.pe_tree.item(iid, values=vals)

        def do_pe_read_all2(self):
            """逐个读取配置中定义的 PE 选择子，填表。"""
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 PE 校准操作。")
                return
            if not self.require_open(): return
            def job(cat):
                ok = 0
                positions = self._pe_positions()
                total = len(positions[0]) * len(positions[1]) * len(positions[2])
                for s0 in positions[0]:
                    for s1 in positions[1]:
                        for m in positions[2]:
                            sel = f"{s0}{s1}{m}"
                            try:
                                r = cat.pe_read(int(s0), int(s1), int(m))
                            except CatError as e:
                                self._pe_fill_row(sel, f"错误: {e}")
                                continue
                            if r is None:
                                self._pe_fill_row(sel, "?;")
                            else:
                                ok += 1
                                self._pe_fill_row(sel, r.decode("latin-1", "replace")
                                                  + "  " + hexs_ascii(r))
                self.log(f"PE 读取完成: 有效 {ok}/{total}")
            self.bg(job)

        def do_pe_read_one(self):
            """读取当前选择子的 PE。"""
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 PE 校准操作。")
                return
            if not self.require_open(): return
            sel = self.ent_pe_sel.get().strip()
            positions = self._pe_positions()
            if len(sel) != 3 or any(c not in positions[i] for i, c in enumerate(sel)):
                messagebox.showwarning(APP_TITLE, "选择子不符合当前机型配置"); return
            def job(cat):
                r = cat.pe_read(int(sel[0]), int(sel[1]), int(sel[2]))
                text = "?;" if r is None else r.decode("latin-1", "replace") + "  " + hexs_ascii(r)
                self._pe_fill_row(sel, text)
                def show():
                    self.ent_pe_cur2.delete(0, "end"); self.ent_pe_cur2.insert(0, text)
                self.ui(show)
                self.log(f"PE{sel}: {text}")
            self.bg(job)

        def do_pe_write_one(self):
            """按选择子 + 3 字符值写 PE（+05/-03/010）。"""
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 PE 校准写入。")
                return
            if not self.require_open(): return
            sel = self.ent_pe_sel.get().strip()
            val = self.ent_pe_val.get().strip().upper()
            positions = self._pe_positions()
            if len(sel) != 3 or any(c not in positions[i] for i, c in enumerate(sel)):
                messagebox.showwarning(APP_TITLE, "选择子不符合当前机型配置"); return
            signed = len(val) == 3 and val[0] in "+-" and all(c in "0123456789ABCDEF" for c in val[1:])
            unsigned = len(val) == 3 and all(c in "0123456789ABCDEF" for c in val)
            if not (signed or unsigned):
                messagebox.showwarning(APP_TITLE, "值必须为 +XX、-XX 或 XXX（3 字符）"); return
            payload = sel + val
            if not self._require_backup_ack(): return
            if not messagebox.askyesno(APP_TITLE, f"确认发送 PE{payload}; ？会写校准。"):
                return
            def job(cat):
                r = cat.pe_write_raw(payload)
                self.log(f"PE{payload}: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        # ---------------- Tab: 备份 ----------------
        def _tab_backup(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="备份与恢复")

            g = ttk.Frame(f); g.pack(fill="x", pady=6)
            self.bk = {}
            self.bk_widgets = {}
            def ck(key, text, row, col, default=False):
                v = tk.BooleanVar(value=default)
                cb = ttk.Checkbutton(g, text=text, variable=v)
                cb.grid(row=row, column=col, sticky="w", padx=6)
                if key in BACKUP_ITEM_TIPS:
                    ToolTip(cb, BACKUP_ITEM_TIPS[key])
                self.bk[key] = v
                self.bk_widgets[key] = cb
            ck("ve", "VE 版本", 0, 0, bool(self._profile_cfg().get("ve_magic")))
            ck("fd", "FD 通道", 0, 1, bool(self._cap("fd_read")))
            ck("kt", "KT 状态", 0, 2, bool(self._cap("kt_read")))
            ck("pe", "PE 校准", 0, 3, bool(self._cap("pe_calibration")))
            ck("table", f"设置/校准表({self._cfg('settings_table', 'length') or '未配置'}B)", 1, 0, bool(self._cap("settings_table")))
            ck("spard", "SPARD 原始(需服务模式)", 1, 1, False)
            ck("e0", f"E0 ({self._cfg('dumps', 'e0_length') or '未配置'}B)", 1, 2, bool(self._cfg("dumps", "e0_length")))
            ck("e8", f"E8 ({self._cfg('dumps', 'e8_length') or '未配置'}B)", 1, 3, bool(self._cfg("dumps", "e8_length")))
            ck("jp", "JP 寄存器", 2, 0, bool(self._profile_cfg().get("service_code")))
            ck("mem", "外部 FRAM（JSON mem）", 2, 1, bool(self._cap("fram_full_read")))

            rng = ttk.Frame(f); rng.pack(fill="x", pady=(0, 4))
            ttk.Label(rng, text="外部 FRAM 读取范围:").pack(side="left")
            self.ent_mem_s = ttk.Entry(rng, width=8)
            self.ent_mem_s.insert(0, f"{FRAM_ADDRESS_MIN:04X}")
            self.ent_mem_s.pack(side="left", padx=4)
            ttk.Label(rng, text="–").pack(side="left")
            self.ent_mem_e = ttk.Entry(rng, width=8)
            self.ent_mem_e.insert(0, f"{FRAM_ADDRESS_MAX:04X}")
            self.ent_mem_e.pack(side="left", padx=4)
            ttk.Label(rng, text="（读取耗时取决于地址范围与波特率）",
                      foreground="#a60").pack(side="left", padx=8)

            btns = ttk.Frame(f); btns.pack(fill="x", pady=6)
            ttk.Button(btns, text="① 备份所选项目 → JSON", command=self.do_backup).pack(side="left", padx=4)
            ttk.Button(btns, text="② 载入备份并预览", command=self.do_backup_load).pack(side="left", padx=4)
            self.btn_restore_table = ttk.Button(btns, text="③ 恢复设置表(危险)", command=self.do_restore_table)
            self.btn_restore_table.pack(side="left", padx=4)
            self.btn_restore_fram = ttk.Button(btns, text="④ 恢复外部 FRAM(极危险)", command=self.do_restore_fram)
            self.btn_restore_fram.pack(side="left", padx=4)

            self.txt_bk = self._mktext(f, 18)
            self.txt_bk.pack(fill="both", expand=True)

        def do_backup(self):
            if not self.require_open(): return
            path = filedialog.asksaveasfilename(defaultextension=".json",
                                                initialfile="yaesu_hedden_cat_backup.json",
                                                filetypes=[("JSON", "*.json")])
            if not path:
                return
            opts = {k: v.get() for k, v in self.bk.items()}
            opts["scope"] = "profile_supported_sections"
            try:
                opts["mem_start"] = int(self.ent_mem_s.get().strip(), 16)
                opts["mem_end"] = int(self.ent_mem_e.get().strip(), 16)
            except ValueError:
                messagebox.showwarning(APP_TITLE, "外部 FRAM 范围需为十六进制"); return

            def job(cat):
                def prog(i, n, msg, *a):
                    tail = f" {a[0]}/{a[1]}" if a else ""
                    self.status(f"{msg}{tail}  [{i + 1}/{n}]")
                obj = make_backup(cat, opts, progress=prog, cancel=self.cancel)
                save_json(path, obj, indent=1)
                self.last_backup = obj
                self._show_backup(obj)
                if obj.get("complete", False):
                    self.log(f"备份完成且无错误: {path}")
                else:
                    self.log(f"备份不完整：{len(obj.get('errors', []))} 项错误；请查看结果后不要当作完整备份: {path}")
            self.bg(job)

        def _show_backup(self, obj):
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._show_backup(obj))
                return
            self.txt_bk.delete("1.0", "end")
            d = obj.get("data", {})
            self.txt_bk.insert("end", json.dumps(obj.get("model", {}), ensure_ascii=False) + "\n")
            self.txt_bk.insert("end", json.dumps(obj.get("transport", {}), ensure_ascii=False) + "\n")
            self.txt_bk.insert("end", f"created: {obj.get('created')}  complete: {obj.get('complete', 'legacy')}\n")
            self.txt_bk.insert("end", f"scope: {obj.get('scope', 'legacy')}  sections: {', '.join(obj.get('sections', []))}\n\n")
            for error in obj.get("errors", []):
                self.txt_bk.insert("end", f"ERROR: {error}\n")
            for k, v in d.items():
                if isinstance(v, dict) and "hex" in v:
                    self.txt_bk.insert("end", f"{k}: {v.get('bytes', v.get('len', len(v['hex']) // 2))} 字节\n")
                elif isinstance(v, dict) and "raw_hex" in v:
                    self.txt_bk.insert("end", f"{k}: {v['raw_hex']}\n")
                elif isinstance(v, dict) and "error" in v:
                    self.txt_bk.insert("end", f"{k}: 错误 {v['error']}\n")
                else:
                    self.txt_bk.insert("end", f"{k}: {type(v).__name__}\n")
            self.txt_bk.see("end")

        def _backup_model_matches(self):
            if not self.last_backup:
                return False
            saved = self.last_backup.get("model", {}).get("id")
            current = (self._profile_cfg() or {}).get("id")
            if not saved or not current or saved != current:
                messagebox.showerror(APP_TITLE,
                                     f"备份机型 ({saved or '未知'}) 与当前配置 ({current or '未选择'}) 不匹配，禁止恢复。")
                return False
            return True

        def do_backup_load(self):
            path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
            if not path:
                return
            try:
                obj = load_json(path)
                if obj.get("format") != BACKUP_FORMAT:
                    if not messagebox.askyesno(APP_TITLE, "格式标记不匹配，仍要载入？"):
                        return
                saved_model = obj.get("model", {}).get("id")
                current_model = (self._profile_cfg() or {}).get("id")
                if saved_model and current_model and saved_model != current_model:
                    messagebox.showwarning(APP_TITLE,
                                           f"该备份属于 {saved_model}，当前配置为 {current_model}。仅允许查看，不允许恢复。")
                self.last_backup = obj
                self._show_backup(obj)
                st = obj.get("data", {}).get("settings_table", {})
                if "hex" in st:
                    self.cal_table = bytes.fromhex(st["hex"])
                self.log(f"已载入备份: {path}")
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"载入失败: {e}")

        def do_restore_table(self):
            if not self.require_open(): return
            if not self.last_backup:
                messagebox.showwarning(APP_TITLE, "请先载入备份文件"); return
            if not self._backup_model_matches():
                return
            st = self.last_backup.get("data", {}).get("settings_table", {})
            if "hex" not in st:
                messagebox.showwarning(APP_TITLE, "备份中没有设置表"); return
            try:
                tb = bytes.fromhex(st["hex"])
            except ValueError as e:
                messagebox.showerror(APP_TITLE, f"备份设置表 hex 无效: {e}"); return
            if len(tb) != int(self._cfg('settings_table', 'length', 0) or 0):
                messagebox.showerror(APP_TITLE, f"备份设置表长度 {len(tb)} != {int(self._cfg('settings_table', 'length', 0) or 0)}，拒绝恢复")
                return
            if not self._require_backup_ack():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       f"将把备份中的 {self._cfg('settings_table', 'length')} 字节设置表写回设备。\n这会改校准数据，可能导致异常。继续？"):
                return
            def job(cat):
                def prog(a, b): self.status(f"恢复设置表 {a}/{b} …")
                n = restore_table(cat, tb, progress=prog, cancel=self.cancel, verify=True)
                self.log(f"设置表恢复完成: {n} 字节，已校验")
            self.bg(job)

        def do_restore_fram(self):
            if not self.require_open(): return
            if not self.last_backup:
                messagebox.showwarning(APP_TITLE, "请先载入备份文件"); return
            if not self._backup_model_matches():
                return
            mm = self.last_backup.get("data", {}).get("mem", {})
            if "hex" not in mm:
                messagebox.showwarning(APP_TITLE, "备份中没有外部 FRAM 数据"); return
            try:
                start = int(mm["start"], 16)
                mem = bytes.fromhex(mm["hex"])
            except (KeyError, ValueError) as e:
                messagebox.showerror(APP_TITLE, f"备份 FRAM 数据无效: {e}"); return
            max_addr = FRAM_ADDRESS_MAX
            min_addr = FRAM_ADDRESS_MIN
            if not (min_addr <= start <= max_addr and start + len(mem) - 1 <= max_addr):
                messagebox.showerror(APP_TITLE, "备份 FRAM 地址/长度超出当前机型范围，拒绝恢复")
                return
            if not self._require_backup_ack():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       "将把外部 FRAM 数据写回设备！\n写入前务必确认备份内容正确，可能导致无法开机。\n仍要继续？"):
                return
            if not messagebox.askyesno(APP_TITLE, "再次确认：写入外部 FRAM？"):
                return
            def job(cat):
                def prog(a, b): self.status(f"恢复外部 FRAM {a}/{b} …")
                n = restore_fram(cat, start, mem, progress=prog, cancel=self.cancel)
                self.log(f"外部 FRAM 恢复完成: {n} 字节")
            self.bg(job)

        # ---------------- Tab: 终端 ----------------
        def _tab_term(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="终端")
            r1 = ttk.Frame(f); r1.pack(fill="x", pady=3)
            ttk.Label(r1, text="ASCII 命令:").pack(side="left")
            self.ent_ascii = ttk.Entry(r1, width=44)
            self.ent_ascii.pack(side="left", padx=4)
            self.btn_term_ascii = ttk.Button(r1, text="发送", command=self.do_ascii)
            self.btn_term_ascii.pack(side="left")
            ttk.Label(r1, text="(不含结尾 ; )").pack(side="left", padx=4)

            r2 = ttk.Frame(f); r2.pack(fill="x", pady=3)
            ttk.Label(r2, text="原始字节(hex):").pack(side="left")
            self.ent_hex = ttk.Entry(r2, width=44)
            self.ent_hex.pack(side="left", padx=4)
            self.btn_term_hex = ttk.Button(r2, text="发送", command=self.do_hex)
            self.btn_term_hex.pack(side="left")
            self.var_auto_semi = tk.BooleanVar(value=True)
            ttk.Checkbutton(r2, text="自动补 ';'", variable=self.var_auto_semi).pack(side="left", padx=6)

            r3 = ttk.Frame(f); r3.pack(fill="x", pady=3)
            ttk.Label(r3, text="读取:").pack(side="left")
            self.ent_readn = ttk.Entry(r3, width=8); self.ent_readn.insert(0, "256"); self.ent_readn.pack(side="left", padx=4)
            ttk.Label(r3, text="字节 / 或读到分号").pack(side="left")
            ttk.Button(r3, text="纯读", command=self.do_pureread).pack(side="left", padx=6)
            ttk.Button(r3, text="清空记录", command=lambda: self.txt_term.delete("1.0", "end")).pack(side="left")

            ttk.Label(f, text="帧构造助手(SP 子协议):").pack(anchor="w", pady=(6, 0))
            r4 = ttk.Frame(f); r4.pack(fill="x", pady=3)
            ttk.Label(r4, text="SP body(hex):").pack(side="left")
            self.ent_spbody = ttk.Entry(r4, width=30)
            self.ent_spbody.pack(side="left", padx=4)
            ttk.Button(r4, text="构造→原始框", command=self.do_build_sp).pack(side="left")
            ttk.Label(r4, text="例: 57 0123 4567 ⟶ SPW 0x0123=0x45,0x67",
                      foreground="#666").pack(side="left", padx=6)

            self.txt_term = self._mktext(f, 20)
            self.txt_term.pack(fill="both", expand=True, pady=(6, 0))

        def do_ascii(self):
            if not self.require_open(): return
            cmd = self.ent_ascii.get()
            def job(cat):
                r = cat._ascii(cmd, expect=None, timeout=1.0)
                self._q_append_text(self.txt_term, f"> {cmd};\n< {hexs_ascii(r)}\n")
            self.bg(job)

        def do_hex(self):
            if not self.require_open(): return
            try:
                data = bytes.fromhex(self.ent_hex.get().replace(" ", ""))
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, f"hex 解析失败: {e}"); return
            if self.var_auto_semi.get() and not data.endswith(b";"):
                data += b";"
            def job(cat):
                cat.link.write(data)
                r = cat.link.drain(1.0)
                self._q_append_text(self.txt_term, f"> {data.hex()}\n< {hexs_ascii(r)}\n")
            self.bg(job)

        def do_pureread(self):
            if not self.require_open(): return
            try:
                n = int(self.ent_readn.get())
            except ValueError:
                n = 256
            def job(cat):
                r = cat.link.read_exact(n, timeout=cat._t_for(n, 1.0)) if n > 0 else cat.link.drain(1.0)
                self._q_append_text(self.txt_term, f"< ({len(r)}B) {hexs_ascii(r)}\n")
            self.bg(job)

        def do_build_sp(self):
            try:
                body = bytes.fromhex(self.ent_spbody.get().replace(" ", ""))
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, f"hex 解析失败: {e}"); return
            try:
                frame = sp_frame(body)
            except CatError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            self.ent_hex.delete(0, "end")
            self.ent_hex.insert(0, frame.hex())
            self.txt_term.insert("end", f"SP frame = {frame.hex()}   (校验 {frame[-2]:02X})\n")
            self.txt_term.see("end")

    app = App()
    app.mainloop()


# ============================================================ CLI
