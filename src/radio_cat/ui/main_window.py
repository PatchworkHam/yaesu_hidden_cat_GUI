# -*- coding: utf-8 -*-
"""Tkinter 界面层。"""
import datetime
import json
import queue
import re
import shutil
import subprocess
import sys
import threading

from ..core import (APP_TITLE, APP_VERSION, BACKUP_FORMAT, BUTTON_TIPS,
                    BACKUP_ITEM_TIPS, ToolTip)
from ..profiles import (FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX, get_rig_value,
                        get_submodules, effective_ranges, pwr_bits_from_text,
                        fmt_ranges, load_rig_profiles, load_fram_regions,
                        load_service_items)
from ..transport import (CatError, SerialLink, HiddenCat, hexs_ascii, sp_frame,
                         serial, list_ports)
from ..file_ops import (make_backup, restore_table, restore_fram, load_json, save_json,
                        load_bytes, save_bytes, pack_fram_ti_txt, parse_fram_ti_txt)

_CONFIDENCE_CN = {"confirmed": "已确认", "inferred": "推断", "unknown": "未确认"}
_FRAM_ADDR_RE = re.compile(r"^(?:0[xX])?([0-9A-Fa-f]{1,4})$")
_FRAM_BYTE_RE = re.compile(r"^[0-9A-Fa-f]{1,2}$")
THEME = {"bg": "#F2F4F5", "panel": "#FFFFFF", "ink": "#1B2430",
         "muted": "#6B7280", "accent": "#4340FF"}

def _system_file(save: bool, **kw):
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
            self.title(f"{APP_TITLE} {APP_VERSION}")
            self.geometry("1280x850")
            self.minsize(1040, 760)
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

            # 机型相关值与可选映射全部来自外部配置。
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

            self._build()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.after(80, self._poll)
            if serial is None:
                self.log("未检测到 pyserial，请先 `pip install pyserial`")

        def _setup_style(self):
            style = ttk.Style(self)
            try:
                style.theme_use("clam")
            except tk.TclError:
                pass
            bg, panel, ink, muted, accent = (
                THEME["bg"], THEME["panel"], THEME["ink"], THEME["muted"], THEME["accent"])
            self.configure(background=bg)
            style.configure(".", font=("Segoe UI", 10), foreground=ink)
            style.configure("TFrame", background=bg)
            style.configure("TLabel", background=bg, foreground=ink, padding=(1, 2))
            style.configure("Title.TLabel", font=("Segoe UI Semibold", 14), foreground=ink)
            style.configure("Subtle.TLabel", foreground=muted)
            style.configure("TButton", padding=(10, 5), relief="flat")
            style.map("TButton", background=[("active", "#E3EBE8")])
            style.configure("Accent.TButton", background=accent, foreground="#FFFFFF", padding=(12, 6))
            style.map("Accent.TButton", background=[("active", "#255A4C"), ("disabled", "#B9C6C2")],
                      foreground=[("disabled", "#F4F6F5")])
            style.configure("TEntry", padding=5, fieldbackground=panel)
            style.configure("TCombobox", padding=5, fieldbackground=panel)
            style.configure("TNotebook", background=bg, borderwidth=0, tabmargins=(2, 4, 2, 0))
            style.configure("TNotebook.Tab", padding=(14, 7), font=("Segoe UI", 10))
            # 禁用页签（当前机型不支持）用灰色前景/背景区分。
            style.map("TNotebook.Tab",
                      background=[("disabled", "#E7EAEA"), ("selected", panel), ("active", "#E4ECEA")],
                      foreground=[("disabled", "#A7B0AC"), ("selected", accent)])
            style.configure("TLabelframe", background=bg, bordercolor="#D4DCD9", relief="solid")
            style.configure("TLabelframe.Label", background=bg, foreground="#41504A",
                            font=("Segoe UI Semibold", 10))
            style.configure("Treeview", rowheight=28, background=panel, fieldbackground=panel,
                            bordercolor="#D4DCD9", font=("Segoe UI", 9))
            style.configure("Treeview.Heading", font=("Segoe UI Semibold", 9), padding=6)
            style.map("Treeview", background=[("selected", "#DBE9E5")], foreground=[("selected", ink)])

        # ---------------- 通用 ----------------
        def _profile_cfg(self):
            # 使用普通 dict，避免工作线程查询 Tk 控件。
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
            exp_bit = int(self._cfg("power", "exp_bit", 0) or 0)
            exp_mask = int(self._cfg("power", "exp_mask", exp_bit) or 0)
            exp_value = int(self._cfg("power", "exp_value", exp_bit) or 0)
            return exp_mask, exp_value

        def _exp_enabled(self, mode_bits: int) -> bool:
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
            def sync(_event=None):
                box = canvas.bbox("all")
                if box:
                    canvas.configure(scrollregion=(0, 0, box[2],
                                                   max(box[3], canvas.winfo_height())))

            content.bind("<Configure>", sync)
            canvas.bind("<Configure>",
                        lambda e: (canvas.itemconfigure(win, width=e.width), sync()))
            self._wheel_scroll(canvas, canvas)

        def _scroll_tab(self, title):
            outer = ttk.Frame(self.nb, padding=6)
            self.nb.add(outer, text=title)
            canvas = tk.Canvas(outer, highlightthickness=0, bg=THEME["bg"])
            bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            frame = ttk.Frame(canvas, padding=(4, 2, 8, 2))
            win = canvas.create_window((0, 0), window=frame, anchor="nw")
            self._scroll_setup(canvas, win, frame)
            self.after_idle(lambda: self._wheel_scroll(frame, canvas))
            return frame

        # 小型构建助手：减少各页重复的“创建 + pack”样板。
        @staticmethod
        def _btn(parent, text, cmd, width=None, side="left", **kw):
            b = ttk.Button(parent, text=text, command=cmd, width=width, **kw)
            b.pack(side=side, padx=4)
            return b

        @staticmethod
        def _lbl(parent, text, **kw):
            ttk.Label(parent, text=text, **kw).pack(side="left", padx=(8, 2))

        @staticmethod
        def _entry(parent, width, value=None):
            e = ttk.Entry(parent, width=width)
            if value is not None:
                e.insert(0, value)
            e.pack(side="left", padx=4)
            return e

        def ui(self, fn):
            self.uiq.put(fn)

        def _out(self, text: str):
            def do():
                if hasattr(self, "txt_global"):
                    self.txt_global.configure(state="normal")
                    self.txt_global.insert("end", str(text).rstrip() + "\n")
                    self.txt_global.see("end")
                    self.txt_global.configure(state="disabled")
            self.ui(do)

        def _clear_log(self):
            self.txt_global.configure(state="normal")
            self.txt_global.delete("1.0", "end")
            self.txt_global.configure(state="disabled")

        def _set_log_sash(self):
            height = self.paned.winfo_height()
            if height < 350:
                self.after(200, self._set_log_sash)
                return
            try:
                self.paned.sash_place(0, 0, max(240, height - 250))
            except tk.TclError:
                pass

        def _clamp_log(self, _event=None):
            height = self.paned.winfo_height()
            if height < 300:
                return
            try:
                if self.paned.sash_coord(0)[1] > height - 110:
                    self.paned.sash_place(0, 0, height - 110)
            except tk.TclError:
                pass

        def _q_append_text(self, widget, text: str, see: bool = True):
            if widget is getattr(self, "txt_term", None):
                def do():
                    widget.insert("end", text)
                    if see:
                        widget.see("end")
                self.ui(do)
            else:
                self._out(text)

        def log(self, msg: str):
            self.logq.put(("log", msg))
            self._out(msg)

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
            if not self.link.is_open:
                messagebox.showwarning(APP_TITLE, "请先在“连接”页打开串口。")
                return
            if self.busy:
                messagebox.showinfo(APP_TITLE, "有任务正在执行，请稍候或点击取消。")
                return
            self.cancel.clear()
            self._set_busy(True, "运行中…")

            def runner():
                try:
                    fn(self.cat)
                except Exception as e:  # noqa
                    self.log(f"错误: {e}")
                finally:
                    self._set_busy(False, "就绪")
            threading.Thread(target=runner, daemon=True).start()

        def on_cancel(self):
            self.cancel.set()
            self.log("… 已请求取消")

        # ---------------- 菜单 ----------------
        def _on_close(self):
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

            self.paned = tk.PanedWindow(self, orient="vertical", sashwidth=6,
                                        sashrelief="raised", bd=1)
            self.paned.pack(fill="both", expand=True, padx=6, pady=(0, 4))
            self.nb = ttk.Notebook(self.paned)
            self.paned.add(self.nb, stretch="always", minsize=240)
            self.nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)
            self._tab_connect()
            self._tab_quick()
            self._tab_power()
            self._tab_modules()
            self._tab_fram()
            self._tab_service()
            self._tab_pe()
            self._tab_backup()
            self._tab_term()

            log_box = ttk.Frame(self.paned)
            self.paned.add(log_box, stretch="always", minsize=110, height=170)
            bar = ttk.Frame(log_box)
            bar.pack(fill="x", padx=4, pady=(2, 0))
            ttk.Label(bar, text="命令返回").pack(side="left")
            ttk.Button(bar, text="清空", command=self._clear_log).pack(side="right")
            log_body = ttk.Frame(log_box)
            log_body.pack(fill="both", expand=True, padx=4, pady=(2, 4))
            log_body.rowconfigure(0, weight=1)
            log_body.columnconfigure(0, weight=1)
            self.txt_global = tk.Text(log_body, height=6, wrap="none",
                                      font=("monospace", 10), state="disabled")
            log_y = ttk.Scrollbar(log_body, orient="vertical", command=self.txt_global.yview)
            log_x = ttk.Scrollbar(log_body, orient="horizontal", command=self.txt_global.xview)
            self.txt_global.configure(yscrollcommand=log_y.set, xscrollcommand=log_x.set)
            self.txt_global.grid(row=0, column=0, sticky="nsew")
            log_y.grid(row=0, column=1, sticky="ns")
            log_x.grid(row=1, column=0, sticky="ew")
            self.after(300, self._set_log_sash)
            self.paned.bind("<Configure>", self._clamp_log, add="+")

            self._refresh_profile_dependent_widgets()
            self._refresh_model_banner()
            self._apply_model_tab_gating()
            self._attach_tooltips()

        def _attach_tooltips(self):
            def walk(w):
                for c in w.winfo_children():
                    yield c
                    yield from walk(c)

            for w in walk(self):
                try:
                    txt = str(w.cget("text"))
                except Exception:
                    continue
                tip = next((tip for key, tip in BUTTON_TIPS.items()
                            if txt == key or txt.startswith(key + " ")), None)
                if tip:
                    ToolTip(w, tip)
            for attr, tip in (
                ("btn_term_ascii", "发送 CAT 文本命令（自动补结束符）并显示回包。"),
                ("btn_term_hex", "高级功能：按原始字节发送协议帧。"),
            ):
                w = getattr(self, attr, None)
                if w is not None:
                    ToolTip(w, tip)

        def _tree(self, parent, cols, headings, height):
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

        # ---------------- 连接状态读取 ----------------
        def _read_status(self, cat, profile=None):
            profile = profile or self._profile_cfg()
            power = profile.get("power", {}) or {}
            state = {"power_model": power.get("model"), "class": None}
            if power.get("region"):
                try:
                    code, info = cat.region_read()
                    if code is None:
                        raise CatError(f"地区码解析失败: {info.get('raw_hex', '')}")
                    state["region_code"] = code
                except Exception as exc:
                    state["region_error"] = str(exc)
            elif get_rig_value(profile, "fram", "config_pair_addr") is not None:
                try:
                    b0, b1, _ = cat.read_config_pair()
                    state["cfg_pair"] = (b0, b1)
                except Exception:
                    pass
            items = ((power.get("class_flags") or {}).get("items") or [])
            if items:
                try:
                    state["class"] = {str(i.get("id") or i.get("name")):
                                      cat.read_fram_byte(int(str(i.get("addr")), 16))
                                      for i in items}
                except Exception:
                    pass
            return state

        def _show_connect_status(self, state, version, profile):
            lines = [f"设备版本: {version or '未知'}"]
            power = profile.get("power", {}) or {}
            if state.get("region_error"):
                lines.append(f"地区: 读取失败 ({state['region_error']})")
            elif state.get("region_code") is not None:
                code = state["region_code"]
                meta = (power.get("region", {}).get("codes", {}) or {}).get(f"0x{code:04X}", {})
                self._show_region_state(code, meta)
                lines.append(f"地区: {self._region_label(code, meta)}")
            elif state.get("cfg_pair"):
                b0, b1 = state["cfg_pair"]
                self._render_cfg(b0, b1)
                lines.append(f"配置对: 0x{b0:02X} 0x{b1:02X}")
            if state.get("class"):
                self._render_class_values(state["class"])
                items = (power.get("class_flags") or {}).get("items") or []
                names = [str(i.get("name")) for i in items
                         if state["class"].get(str(i.get("id") or i.get("name")))]
                lines.append("功率等级: " + ("、".join(names) if names else "未设置"))
            self._out("\n".join(lines))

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

            ttk.Label(f, foreground="#555", justify="left", text=(
                "选择机型后连接电台；TCP 填 host:port。命令能力由机型配置决定。"
            )).pack(anchor="w", pady=8)
            self._on_link_mode()
            self.refresh_ports()

        def _on_link_mode(self, _event=None):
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
                self._reset_read_state()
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
            profile = self._profile_cfg()
            try:
                cat.prepare_serial_session()
            except Exception as exc:
                self.log(f"AI 检查未成功（不影响连接）: {exc}")
            try:
                rid = cat.id_read()
                id_text = rid.decode("latin-1", "replace").strip() or hexs_ascii(rid)
            except Exception as exc:
                return self._abort_connect(f"ID 查询失败: {exc}")
            matched = self._match_profile(id_text)
            if not matched:
                return self._abort_connect(f"设备 ID {id_text or '无回复'} 不在任何配置中")
            self.ui(lambda value=id_text: self._set_detected_identity(device_id=value))
            if matched.get("id") != self.current_profile_id:
                cat.set_profile(matched)
                self.ui(lambda p=matched: self._apply_detected_profile(p))
                profile = matched
            try:
                version_text = cat.ve().decode("latin-1", "replace").strip()
            except Exception:
                version_text = "未知"
            self.ui(lambda value=version_text: self._set_detected_identity(version=value))
            try:
                state = self._read_status(cat, profile)
            except Exception as exc:
                state = {"error": str(exc)}
            self.ui(lambda s=state, v=version_text, p=profile: self._show_connect_status(s, v, p))

        def _abort_connect(self, message):
            def do():
                self.log(message)
                try:
                    self.link.close()
                except Exception:
                    pass
                self.btn_open.configure(text="打开")
                self._reset_read_state()
                messagebox.showerror(APP_TITLE, message + "，已断开。")
            self.ui(do)

        def _match_profile(self, id_text):
            text = str(id_text).upper()
            for p in self.profile_data.get("profiles", []):
                cid = str(p.get("cat_id", "")).strip().upper()
                if cid and cid in text:
                    return p
            return None

        def _apply_detected_profile(self, p):
            self._activate_profile(p)
            self.log(f"已自动切换机型: {p.get('name', p.get('id'))}")

        def _set_detected_identity(self, device_id=None, version=None):
            if device_id is not None:
                self.detected_device_id = device_id
            if version is not None:
                self.detected_version = version
            self._refresh_model_banner()

        def _reset_read_state(self):
            self.cfg_pair = None
            self.detected_device_id = "未查询"
            self.detected_version = "未查询"
            for name, text in (("var_cfg_raw", "尚未读取设备设置"),
                               ("var_cfg_ts", "频段组合：--"),
                               ("var_cfg_pwr", "功率等级：--"),
                               ("var_cfg_exp", "扩展频段：--"),
                               ("var_cfg_byte", "FRAM[7] 写入字节：--"),
                               ("var_range", "频段范围预览：--"),
                               ("var_region_info", "地区：未读取"),
                               ("var_class_info", "功率等级：未读取")):
                if hasattr(self, name):
                    getattr(self, name).set(text)
            if hasattr(self, "cmb_pwr"):
                self.cmb_pwr.set("-")
            if hasattr(self, "cmb_ts") and self.cmb_ts.cget("state") != "disabled":
                self.cmb_ts.set("-")
            if hasattr(self, "cmb_region") and self._region_cfg():
                self.cmb_region.set("-")
            if hasattr(self, "cmb_class") and self._class_items():
                self.cmb_class.set("-")
            self._update_ts_preview()
            self._update_pwr_byte_preview()
            self._refresh_model_banner()

        # ---------------- Tab: 杂项 ----------------
        def _tab_quick(self):
            f = self._scroll_tab("杂项")

            def group(title):
                box = ttk.LabelFrame(f, text=title)
                box.pack(fill="x", pady=3)
                row = ttk.Frame(box)
                row.pack(fill="x", padx=6, pady=4)
                return row

            btn, lbl, entry = self._btn, self._lbl, self._entry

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
            self.btn_km_read = self._btn(cw_btns, "读取全部槽", self.do_km_read_all, width=14)
            ttk.Label(cw_btns, text="槽位:").pack(side="left", padx=(8, 2))
            self.cmb_km_slot = ttk.Combobox(cw_btns, width=4, state="readonly",
                                            values=tuple(str(i) for i in range(1, 6)))
            self.cmb_km_slot.set("1")
            self.cmb_km_slot.pack(side="left")
            self.btn_km_write_selected = self._btn(cw_btns, "写入选中槽", self.do_km_write_selected, width=14)
            self.btn_km_clear = self._btn(cw_btns, "清空选中槽", self.do_km_clear, width=14)
            self.btn_km_write_changed = self._btn(cw_btns, "写入修改的槽", self.do_km_write_changed, width=16)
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
            row = group("SP 维护帧·只读 (SPARD / SPM)")
            table_len = self._cfg("settings_table", "length")
            self.btn_spard = btn(row, f"SPARD 读取 ({table_len or '未配置'}B)", self.do_spard, 22)
            self.btn_spm_tr = btn(row, "SPM TR", lambda: self.do_spm("TR"), 10)
            self.btn_spm_t2 = btn(row, "SPM T2", lambda: self.do_spm("T2"), 10)

            # --- SPSDR ---
            row = group("SPSDR 读取")
            lbl(row, "SPSDR b0/b1:")
            self.ent_spsdr0 = entry(row, 5, "00")
            self.ent_spsdr1 = entry(row, 5, "00")
            self.btn_spsdr = btn(row, "SPSDR 读", self.do_spsdr, 12)

        # --- 杂项实现 ---
        def _q_show_quick(self, title, text):
            self._out(f"── {title} ──\n{text}")

        def do_ve(self):
            def job(cat):
                r = cat.ve()
                self.log(f"VE: {hexs_ascii(r)}")
                self.log(f"VE 文本: {r.decode('latin-1')}")
                self._q_show_quick("VE", f"{hexs_ascii(r)}\n{r.decode('latin-1')}")
            self.bg(job)

        def do_fd_read(self):
            x = int(self.cmb_fd.get())
            def job(cat):
                r = cat.fd_read(x)
                self._q_show_quick(f"FD 读 通道{x}", hexs_ascii(r))
            self.bg(job)

        def do_fd_write(self):
            h = self.ent_fd.get().strip().upper()
            if not self._require_device_identity():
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
            def job(cat):
                r = cat.kt_read()
                try:
                    remaining = int(r[3:5].decode("ascii"), 16)
                except (ValueError, IndexError):
                    remaining = None
                text = hexs_ascii(r)
                if remaining is not None:
                    text += f"\n剩余 {remaining} 字符"
                self._q_show_quick("KT 读余量", text)
            self.bg(job)

        def do_kt_write(self):
            t = self.ent_kt.get()
            def job(cat):
                r = cat.kt_write(t)
                self._q_show_quick("KT 写", f"({t!r}) 回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_kt_clear(self):
            def job(cat):
                r = cat.kt_clear()
                self._q_show_quick("KT 清空", f"回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_ek(self):
            def job(cat):
                r = cat.ek()
                self._q_show_quick("EK", f"回包: {hexs_ascii(r) if r else '无'}")
            self.bg(job)

        def do_eo(self):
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

        def _show_jp_state(self, info, raw=None):
            v_hex = str(info.get("v_hex", "")).upper()
            w_hex = str(info.get("w_hex", "")).upper()
            if v_hex:
                self.ent_jp_value.delete(0, "end")
                self.ent_jp_value.insert(0, v_hex)
                self._update_jp_complement()
            if self._region_cfg() and v_hex:
                try:
                    code = int(v_hex, 16)
                except ValueError:
                    code = None
                if code is not None:
                    meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
                    self._show_region_state(code, meta)
            self.log(f"JP 回读: 0x{v_hex or '?'}  互补 {w_hex or '?'}")

        def do_jp_read(self):
            def job(cat):
                r = cat.jp_read()
                info = cat.parse_jp(r)
                self._q_show_quick("JP 读", hexs_ascii(r))
                self.ui(lambda: self._show_jp_state(info))
            self.bg(job)

        def do_jp_write(self):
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
            if not self._require_device_identity():
                return
            model = self._cfg("power", "model")
            warning = ("地区码写入会重建区域设置并可能重启。" if model == "region"
                       else "JP 写入开机参数区，写后需重启。")
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"写入 JP 0x{v:04X}（补码 0x{v ^ 0xFFFF:04X}）？{warning}"):
                return
            def job(cat):
                r = cat.jp_write(h)
                self.log(f"JP 写入 {h}: 回包 {hexs_ascii(r) if r else '无'}")
                try:
                    back = cat.jp_read()
                except Exception as exc:
                    self._out(f"已写入 0x{v:04X}，回读失败（设备可能正在重启）: {exc}")
                    return
                info = cat.parse_jp(back)
                actual = str(info.get("v_hex", "")).upper()
                def show():
                    self._q_show_quick("JP 写入", f"写入 0x{v:04X}  回读 0x{actual or '?'}")
                    self._show_jp_state(info)
                    if not actual:
                        self._out("JP 回读无有效数据")
                        return
                    try:
                        if int(actual, 16) != v:
                            self._out(f"回读值 0x{actual} 与写入 0x{v:04X} 不同（可能被固件归一化）")
                    except ValueError:
                        pass
                self.ui(show)
            self.bg(job)

        def do_e0(self):
            def job(cat):
                r = cat.e0()
                self._q_show_quick("E0", f"{len(r)} 字节:\n{hexs_ascii(r)}")
            self.bg(job)

        def do_e8(self):
            def job(cat):
                self.status("正在读取 E8 转储…")
                r = cat.e8()
                self._q_show_quick("E8", f"{len(r)} 字节(前 256):\n{hexs_ascii(r[:256])}")
            self.bg(job)

        def do_spard(self):
            def job(cat):
                r = cat.spa_rd()
                self._q_show_quick("SPARD", f"{len(r)} 字节(前 256):\n{hexs_ascii(r[:256])}")
            self.bg(job)

        def do_spm(self, which):
            def job(cat):
                r = cat.spm(which)
                self._q_show_quick(f"SPM {which}", hexs_ascii(r))
            self.bg(job)

        def do_spsdr(self):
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

        # ---------------- Tab: 功率 / 频段 ----------------
        def _tab_power(self):
            f = self._scroll_tab("功率 / 频段")

            # --- 地区 / 频段（区域码机型） ---
            self.region_box = ttk.LabelFrame(f, text="地区 / 频段")
            self.region_box.pack(fill="x", pady=4)
            rr = ttk.Frame(self.region_box); rr.pack(fill="x", padx=6, pady=4)
            self.btn_region_read = self._btn(rr, "读取地区/频段", self.do_region_read)
            ttk.Label(rr, text="地区：").pack(side="left", padx=(8, 2))
            self.cmb_region = ttk.Combobox(rr, width=34, state="readonly")
            self.cmb_region.pack(side="left", padx=4)
            self.btn_region_write = self._btn(rr, "写入地区（会重启）", self.do_region_write)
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
            self.var_region_note = tk.StringVar(value="")
            ttk.Label(self.region_box, textvariable=self.var_region_note, foreground="#777",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 4))

            # --- 功率等级（profile.power.class_flags；未配置则不显示） ---
            self.class_holder = ttk.Frame(f)
            self.class_holder.pack(fill="x")
            self.class_box = ttk.LabelFrame(self.class_holder, text="功率等级")
            crow = ttk.Frame(self.class_box); crow.pack(fill="x", padx=6, pady=4)
            self.btn_class_read = self._btn(crow, "读取标志", self.do_class_read)
            ttk.Label(crow, text="等级：").pack(side="left", padx=(8, 2))
            self.cmb_class = ttk.Combobox(crow, width=18, state="readonly")
            self.cmb_class.pack(side="left", padx=4)
            self.btn_class_write = self._btn(crow, "写入等级", self.do_class_write)
            self.var_class_info = tk.StringVar(value="功率等级：未读取")
            ttk.Label(self.class_box, textvariable=self.var_class_info, foreground="#555",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 2))
            self.var_class_note = tk.StringVar(value="")
            ttk.Label(self.class_box, textvariable=self.var_class_note, foreground="#777",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 4))

            # --- 配置字节（位域机型） ---
            box = ttk.LabelFrame(f, text="功率与频率设置")
            self.power_cfg_box = box
            box.pack(fill="x", pady=4)
            row = ttk.Frame(box); row.pack(fill="x", padx=6, pady=4)
            self.btn_cfg_read = self._btn(row, "读取配置", self.do_cfg_read)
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
            level_values = ("-",) + tuple(str(label) for label in levels.keys())
            self.cmb_pwr = ttk.Combobox(row2, width=10, state="readonly", values=level_values)
            self.cmb_pwr.set("-")
            self.cmb_pwr.pack(side="left", padx=4)
            self.cmb_pwr.bind("<<ComboboxSelected>>", self._update_pwr_byte_preview)

            ttk.Label(row2, text="频段组合：").pack(side="left", padx=(12, 2))
            ts_tables = self._cfg("power", "ts_tables", {})
            ts_values = tuple(self._ts_ui_value(i) for i in sorted(int(k) for k in ts_tables))
            self.cmb_ts = ttk.Combobox(row2, width=23, state="readonly", values=("-",) + ts_values)
            if ts_values:
                self.cmb_ts.set("-")
            else:
                self.cmb_ts.set("该机型未配置频段组合")
                self.cmb_ts.configure(state="disabled")
            self.cmb_ts.pack(side="left", padx=4)
            self.cmb_ts.bind("<<ComboboxSelected>>", self._on_ts_changed)
            self.var_exp = tk.BooleanVar(value=False)
            ts_enabled = self._cap("ts_exp_write")
            self.chk_exp = ttk.Checkbutton(row2, text="EXP 扩展频段",
                                           variable=self.var_exp, command=self._on_ts_changed,
                                           state=("normal" if ts_enabled else "disabled"))
            self.chk_exp.pack(side="left", padx=8)
            self.btn_cfg_write = ttk.Button(row2, text="写入功率/频段", command=self.do_cfg_write,
                                            state=("normal" if ts_enabled else "disabled"))
            self.btn_cfg_write.pack(side="left", padx=4)

            self.var_range = tk.StringVar(value="频段范围预览：--")
            ttk.Label(box, textvariable=self.var_range, foreground="#555",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 3))
            self._update_ts_preview()

            row4 = ttk.Frame(box); row4.pack(fill="x", padx=6, pady=(0, 4))
            self.var_cfg_byte = tk.StringVar(value="FRAM[7] 写入字节：--")
            ttk.Label(row4, textvariable=self.var_cfg_byte, font=("Consolas", 11, "bold"),
                      foreground=THEME["accent"]).pack(side="left")
            ttk.Label(row4, text="（十六进制 / 二进制预览，不写设备）",
                      foreground="#777").pack(side="left", padx=8)
            self._update_pwr_byte_preview()

            self.power_anchor = ttk.Frame(f)
            self.power_anchor.pack(fill="x")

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
                    self._bands_text(bands, meta.get("bands_note"))))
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
                                      else "无（row 1 无法由区域码到达）使用功率等级写入可达 50 W 的区域。"))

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

        @staticmethod
        def _bands_text(bands, note=None):
            if bands:
                return fmt_ranges(bands) + " MHz"
            text = str(note or "").strip()
            return text or "该区域无发射表"

        def _show_region_state(self, code, meta):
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
                f"发射频段：{self._bands_text(meta.get('bands'), meta.get('bands_note'))}")
            row = meta.get("row")
            rows = self._region_cfg().get("cap_rows") or []
            caps = rows[row] if isinstance(row, int) and 0 <= row < len(rows) else []
            self.log(f"地区码: 0x{code:04X} {meta.get('name', '未确认')}  "
                     f"上限: {' / '.join(str(x) for x in caps) if caps else '未配置'}")

        def do_region_read(self):
            if not self._region_cfg():
                messagebox.showwarning(APP_TITLE, "当前机型配置没有地区码"); return
            def job(cat):
                code, info = cat.region_read()
                if code is None:
                    raise CatError(f"地区码解析失败: {info.get('raw_hex', '')}")
                meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
                self.ui(lambda: self._show_region_state(code, meta))
            self.bg(job)

        def do_region_write(self):
            if not self._cap("jp_write"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用地区写入"); return
            text = self.cmb_region.get().strip()
            if text in ("", "-"):
                messagebox.showwarning(APP_TITLE, "请先点“读取地区/频段”，再选择地区码"); return
            try:
                code = int(text.split()[0], 16)
            except (ValueError, IndexError):
                messagebox.showwarning(APP_TITLE, "请选择地区码"); return
            meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
            dev = " DEV 为开发码，会改变可发射频段。" if code == 0x1CB9 else ""
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"写入地区码 {self._region_label(code, meta)}？会重建区域设置并重启。{dev}"):
                return
            def job(cat):
                cat.region_write(code)
                try:
                    back, _info = cat.region_read()
                except Exception as exc:
                    self._out(f"地区码已写入 0x{code:04X}，回读失败（设备可能正在重启）: {exc}")
                    return
                actual = code if back is None else back
                meta2 = (self._region_cfg().get("codes", {}) or {}).get(f"0x{actual:04X}", {})
                def show():
                    self._show_region_state(actual, meta2)
                    if back is None:
                        self._out(f"地区码已写入 0x{code:04X}，回读无有效数据")
                    elif actual == code:
                        self._out(f"地区码已写入并回读确认: 0x{actual:04X} {meta2.get('name', '未确认')}")
                    else:
                        self._out(f"地区码已写入 0x{code:04X}，回读为 0x{actual:04X}"
                                  f"（与写入不同，可能被固件归一化）")
                self.ui(show)
            self.bg(job)

        # ---- 功率等级 ----
        def _class_cfg(self):
            return self._cfg("power", "class_flags", {}) or {}

        def _class_items(self):
            return [it for it in (self._class_cfg().get("items") or [])
                    if isinstance(it, dict)]

        @staticmethod
        def _class_addr(item):
            value = item.get("addr")
            try:
                return value if isinstance(value, int) else int(str(value), 16)
            except (TypeError, ValueError):
                return None

        def _class_label(self, item):
            addr = self._class_addr(item)
            return f"{item.get('name', '?')}  (0x{addr:04X})" if addr is not None else str(item.get("name", "?"))

        def _class_choice_map(self):
            return {self._class_label(it): str(it.get("id") or it.get("name"))
                    for it in self._class_items()}

        def _render_class_values(self, values):
            items = self._class_items()
            parts, current = [], []
            for it in items:
                key = str(it.get("id") or it.get("name"))
                v = values.get(key)
                addr = self._class_addr(it)
                if addr is not None:
                    parts.append(f"{it.get('name')}={'开' if v else '关'}(0x{addr:04X}={v})")
                else:
                    parts.append(f"{it.get('name')}={v}")
                if v:
                    current.append(self._class_label(it))
            self.var_class_info.set("功率等级：" + "   ".join(parts))
            note = str(self._class_cfg().get("note", "") or "")
            self.var_class_note.set(
                ("当前生效：" + ("、".join(current) if current else "无（全部为 0）")
                 + ("\n" + note if note else "")))
            if hasattr(self, "cmb_class") and current:
                self.cmb_class.set(current[0])

        def do_class_read(self):
            items = self._class_items()
            if not items:
                messagebox.showwarning(APP_TITLE, "当前机型配置没有功率等级"); return
            def job(cat):
                values = cat.class_flags_read()
                self.ui(lambda: self._render_class_values(values))
                self.log(f"功率等级: {values}")
            self.bg(job)

        def do_class_write(self):
            items = self._class_items()
            if not items:
                messagebox.showwarning(APP_TITLE, "当前机型配置没有功率等级"); return
            choice = self.cmb_class.get().strip()
            if choice in ("", "-"):
                messagebox.showwarning(APP_TITLE, "请先点“读取标志”，再选择要写入的等级"); return
            item_id = self._class_choice_map().get(choice)
            if not item_id:
                messagebox.showwarning(APP_TITLE, "请选择要写入的功率等级"); return
            cfg = self._class_cfg()
            note = str(cfg.get("note", "") or "")
            item = next((it for it in items
                         if str(it.get("id") or it.get("name")) == item_id), {})
            sync = item.get("sync") or {}
            sync_text = ""
            if sync:
                sync_text = (f"\n并同步写子模块 {sync.get('module')} / {sync.get('field')}"
                             f" = {sync.get('value')}。")
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"把功率等级设为“{choice}”？{note}{sync_text}"):
                return
            def job(cat):
                result = cat.class_flags_write(item_id)
                try:
                    sync_result = cat.class_flag_sync(item_id)
                except Exception as exc:  # 标志已写，同步失败要明确报告
                    sync_result = {"done": False, "error": str(exc)}
                single = self._cfg("fram", "sp_mode", "pair") == "single_byte"
                values = result
                self.log(f"功率等级写入: {result}; 子模块同步: {sync_result}")
                self.ui(lambda: self._render_class_values(values))
                msg = f"功率等级已写入: {choice}  {result}"
                if single:
                    msg += f"\n回读: {values}"
                if sync_result.get("done"):
                    msg += (f"\n已同步 {sync_result['module_name']} "
                            f"{sync_result['field']} = 0x{sync_result['value']:04X}"
                            f"\n帧: {'  '.join(sync_result['payloads'])}")
                elif sync_result.get("error"):
                    msg += f"\n子模块同步失败: {sync_result['error']}"
                self._out(msg)
            self.bg(job)

        def _refresh_class_choice(self):
            if not hasattr(self, "cmb_class"):
                return
            items = self._class_items()
            values = tuple(self._class_label(it) for it in items)
            self.cmb_class.configure(values=("-",) + values)
            if self.cmb_class.get() not in ("-",) + values:
                self.cmb_class.set("-" if values else "")

        def _on_ts_changed(self, _event=None):
            self._update_ts_preview()
            self._update_pwr_byte_preview()

        def _update_ts_preview(self, _event=None, mode_bits=None):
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
            def job(cat):
                b0, b1, r = cat.read_config_pair()
                self.log("已读取功率与频率设置")
                self._render_cfg(b0, b1, r)
                self._out("已读取设备功率与频率设置")
            self.bg(job)

        def _need_cfg(self) -> bool:
            if self.cfg_pair is None:
                messagebox.showwarning(APP_TITLE, "请先点“读取配置”，再做预览/写入。")
                return False
            return True

        def do_cfg_write(self):
            if not self._need_cfg():
                return
            can_pwr = self._cap("power_class_write")
            can_ts = self._cap("ts_exp_write")
            if not (can_pwr or can_ts):
                messagebox.showwarning(APP_TITLE, "当前机型未配置可写的功率/频段位")
                return
            try:
                b0, old = self.cfg_pair
                pwr_mask = int(self._cfg("power", "power_mask", 0)) if can_pwr else 0
                ts_mask = int(self._cfg("power", "ts_mask", 0)) if can_ts else 0
                exp_mask, exp_value = self._exp_bits() if can_ts else (0, 0)
                bits = pwr_bits_from_text(self.cmb_pwr.get(), self._profile_cfg()) if pwr_mask else 0
                ts = self._ts_index_from_ui() if ts_mask else 0
                exp = bool(self.var_exp.get()) if can_ts else False
                new = (old & ~(pwr_mask | ts_mask | exp_mask))
                new |= (bits & pwr_mask) | (ts & ts_mask) | (exp_value if exp else 0)
                ranges, _ = effective_ranges(
                    ts, exp, self._profile_cfg(),
                    exp_value if (exp and exp_mask) else (0 if exp_mask else None))
                parts = []
                if pwr_mask:
                    parts.append(f"功率 {self._power_label(bits)}")
                if ts_mask:
                    parts.append(f"频段 {self._ts_label(ts)}")
                if can_ts:
                    parts.append(f"EXP {'开' if exp else '关'}")
            except Exception as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"写入 FRAM[7]：{'，'.join(parts)}？\n"
                    f"范围：{fmt_ranges(ranges) if ranges else '未配置'} MHz；写后需重启。"):
                return
            def job(cat):
                cat.write_config_pair(b0, new)
                self._render_cfg(b0, new)
                self.log(f"FRAM[7] 已写入：{'，'.join(parts)}")
            self.bg(job)

        def do_service_mode(self):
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
            if not messagebox.askyesno(APP_TITLE, f"发送 {command} 进入服务模式？"):
                return
            def job(cat):
                cat.zz(int(value))
                self.log(f"已发送 {command}")
                self._q_show_quick("服务模式", f"> {command}\n< 无回包")
            self.bg(job)

        # ---------------- 机型配置辅助 ----------------
        def _profile_names(self):
            return [p.get("name", p.get("id", "?"))
                    for p in self.profile_data.get("profiles", [])]

        def _selected_profile(self):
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
            p = self._profile_cfg()
            caps = p.get("capabilities", {}) or {}
            power = p.get("power", {}) or {}
            on = lambda name: bool(caps.get(name, False))

            def state(attr, enabled, kind="normal"):
                w = getattr(self, attr, None)
                if w is not None:
                    w.configure(state=(kind if enabled else "disabled"))

            region = bool(power.get("region"))
            tabs = {
                "杂项": on("quick_commands"),
                "FRAM": on("fram_raw_access"),
                "服务菜单": on("service_menu"),
                "PE 参数均衡": on("pe_calibration"),
                "子模块": bool(self._module_cfgs()),
                "备份与恢复": on("full_backup") or on("fram_full_read"),
                "功率 / 频段": region or bool(power.get("levels") or power.get("ts_tables")),
            }
            for tab in self.nb.tabs():
                label = self.nb.tab(tab, "text")
                try:
                    self.nb.tab(tab, state=("normal" if tabs.get(label, True) else "disabled"))
                except tk.TclError:
                    pass

            for attr, cap in (
                ("btn_fd_read", "fd_read"), ("btn_fd_write", "fd_write"),
                ("btn_kt_read", "kt_read"), ("btn_kt_write", "kt_write"),
                ("btn_kt_clear", "kt_write"), ("btn_eo", "eo"), ("btn_ek", "ek"),
                ("btn_spsdr", "spsdr"),
                ("btn_jp_write", "jp_write"), ("btn_spard", "spa_rd"),
                ("btn_fram_dump_write", "fram_raw_write"),
                ("btn_sm_read_all", "fram_raw_access"), ("btn_sm_read_sel", "fram_raw_access"),
                ("btn_sm_write_sel", "fram_raw_write"), ("btn_sm_spard", "spa_rd"),
                ("btn_sm_spaet", "spa_et"), ("btn_sm_spawe", "spa_we"),
                ("btn_sm_spacl", "spa_cl"),
                ("btn_sm_service", "service_mode"),
                ("btn_reg_read", "fram_raw_access"), ("btn_reg_write", "fram_raw_write"),
                ("btn_tab_read", "fram_raw_access"), ("btn_tab_write", "fram_raw_write"),
            ):
                state(attr, on(cap))
            for attr, cap in (
                ("ent_fd", "fd_write"), ("ent_kt", "kt_write"), ("ent_eo", "eo"),
                ("ent_spsdr0", "spsdr"), ("ent_spsdr1", "spsdr"),
                ("ent_jp_value", "jp_write"),
                ("ent_addr", "fram_raw_access"), ("ent_data", "fram_raw_write"),
                ("ent_taddr", "fram_raw_access"), ("ent_tdata", "fram_raw_write"),
            ):
                state(attr, on(cap))
            state("cmb_fd", on("fd_read"), "readonly")
            for attr, section, key in (
                ("btn_e0", "dumps", "e0_length"), ("btn_e8", "dumps", "e8_length"),
                ("btn_spm_tr", "responses", "spm_tr_length"),
                ("btn_spm_t2", "responses", "spm_t2_length"),
                ("btn_spsdr", "responses", "spsdr_length"),
            ):
                state(attr, bool(get_rig_value(p, section, key)))
            state("btn_jp_read_quick", bool(p.get("service_code")))
            state("btn_cfg_read", on("power_config_read"))
            state("btn_cfg_write", on("power_class_write") or on("ts_exp_write"))
            state("chk_exp", on("ts_exp_write"))
            state("btn_region_read", region)
            state("cmb_region", region, "readonly")
            state("btn_region_write", region and on("jp_write"))
            if hasattr(self, "bk_widgets"):
                support = {
                    "ve": bool(p.get("ve_magic")), "fd": on("fd_read"), "kt": on("kt_read"),
                    "pe": on("pe_calibration"), "table": on("fram_raw_access"),
                    "spard": on("spa_rd"), "e0": bool(get_rig_value(p, "dumps", "e0_length")),
                    "e8": bool(get_rig_value(p, "dumps", "e8_length")),
                    "jp": bool(p.get("service_code")), "mem": on("fram_full_read"),
                }
                for key, ok in support.items():
                    if key in self.bk_widgets:
                        self.bk_widgets[key].configure(state=("normal" if ok else "disabled"))
                        if not ok:
                            self.bk[key].set(False)
            state("btn_restore_table", on("fram_raw_write"))
            state("btn_restore_fram", on("fram_raw_write"))
            if hasattr(self, "var_model_info"):
                self._refresh_model_banner()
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
            p = self._profile_cfg()
            get = lambda sec, key, d=None: get_rig_value(p, sec, key, d)

            def put(attr, text=None, values=None, state=None):
                w = getattr(self, attr, None)
                if w is None:
                    return
                if text is not None:
                    w.configure(text=text)
                if values is not None:
                    w.configure(values=values)
                if state is not None:
                    w.configure(state=state)

            def fill(attr, text):
                w = getattr(self, attr, None)
                if w is not None:
                    w.delete(0, "end")
                    w.insert(0, text)

            def setv(attr, value):
                var = getattr(self, attr, None)
                if var is not None:
                    var.set(value)

            levels = get("power", "levels") or {}
            labels = tuple(str(k) for k in levels)
            pwr_ui = get("capabilities", "power_config_read") or get("capabilities", "power_class_write")
            put("cmb_pwr", values=("-",) + labels, state=("readonly" if labels and pwr_ui else "disabled"))
            self.cmb_pwr.set("-")
            ts_tables = get("power", "ts_tables") or {}
            ts_labels = tuple(self._ts_ui_value(i) for i in sorted(int(k) for k in ts_tables))
            put("cmb_ts", values=("-",) + ts_labels,
                state=("readonly" if ts_labels and get("capabilities", "ts_exp_write") else "disabled"))
            self.cmb_ts.set("-" if ts_labels else "该机型未配置频段组合")
            put("btn_e0", text=f"E0 读取 ({get('dumps', 'e0_length') or '未配置'})")
            put("btn_e8", text=f"E8 读取 ({get('dumps', 'e8_length') or '未配置'})")
            put("btn_spard", text=f"SPARD 读取 ({get('settings_table', 'length') or '未配置'}B)")
            if hasattr(self, "bk_widgets"):
                self.bk_widgets["table"].configure(text=f"设置/校准表({get('settings_table', 'length') or '未配置'}B)")
                self.bk_widgets["e0"].configure(text=f"E0 ({get('dumps', 'e0_length') or '未配置'}B)")
                self.bk_widgets["e8"].configure(text=f"E8 ({get('dumps', 'e8_length') or '未配置'}B)")
            fill("ent_fram_s", f"{FRAM_ADDRESS_MIN:04X}")
            fill("ent_fram_e", f"{FRAM_ADDRESS_MAX:04X}")
            single = get("fram", "sp_mode") == "single_byte"
            put("lbl_fram_data", text=("数据(1字节 hex):" if single else "数据(2字节 hex):"))
            put("btn_reg_read", text=("读 1 字节" if single else "读 2 字节"))
            put("btn_reg_write", text=("写 1 字节" if single else "写 2 字节"))
            fill("ent_data", "00" if single else "0000")
            setv("var_region_note", str(self._region_cfg().get("note", "") or ""))
            if self._class_items():
                if not self.class_box.winfo_manager():
                    self.class_box.pack(fill="x", pady=4)
                self._refresh_class_choice()
                setv("var_class_info", "功率等级：未读取")
                setv("var_class_note", str(self._class_cfg().get("note", "") or ""))
                put("cmb_class", state="readonly")
                put("btn_class_read", state="normal")
                put("btn_class_write", state="normal")
            else:
                self.class_box.pack_forget()
                setv("var_class_info", "当前机型未配置功率等级")
                setv("var_class_note", "")
                put("cmb_class", state="disabled")
                put("btn_class_read", state="disabled")
                put("btn_class_write", state="disabled")
            if hasattr(self, "cmb_module"):
                self._refresh_modules()
            setv("var_fram_range_label",
                 f"地址为十六进制 · 完整范围 0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X}"
                 f"（{FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1:,} 字节）")
            fill("ent_mem_s", f"{FRAM_ADDRESS_MIN:04X}")
            fill("ent_mem_e", f"{FRAM_ADDRESS_MAX:04X}")
            if hasattr(self, "fram_tree"):
                for iid in self.fram_tree.get_children():
                    self.fram_tree.delete(iid)
                for row in self.fram_regions:
                    inclusive = max(row["start_i"], row["end_i"] - 1)
                    self.fram_tree.insert("", "end", iid=f"r{row['start_i']:04X}",
                        values=(row["start"], f"0x{inclusive:04X}", row["size"],
                                row.get("purpose") or row["name"],
                                _CONFIDENCE_CN.get(row.get("confidence", ""), row.get("confidence", "")), "--"))
            if hasattr(self, "sm_tree"):
                self._refresh_service_tree()
            variants = self._sm_variants()
            if variants:
                labels = [item.get("label", item.get("id", "?")) for item in variants]
                put("cmb_sm_variant", values=labels, state="readonly")
                self.cmb_sm_variant.set(next((i.get("label") for i in variants
                    if str(i.get("id")) == str(self.service_variant)), labels[0]))
            else:
                put("cmb_sm_variant", values=(), state="disabled")
                self.cmb_sm_variant.set("该机型单一表")
            self._update_sm_info()
            spn = get("service_menu", "spn") or {}
            fmt = str(spn.get("format", ""))
            if fmt in ("h8", "h8_sentinel"):
                put("btn_sm_spn_write", text="SPN 写项目号")
                put("btn_sm_spn_read", text="SPN 读项目号")
            elif fmt == "index_rw":
                put("btn_sm_spn_write", text="SPN 按索引写值")
                put("btn_sm_spn_read", text="SPN 按索引读值")
            else:
                put("btn_sm_spn_write", text="SPN 写")
                put("btn_sm_spn_read", text="SPN 读")
            put("btn_sm_spn_write", state=("normal" if fmt else "disabled"))
            put("btn_sm_spn_read", state=("normal" if fmt and spn.get("read") else "disabled"))
            self.var_sm_spn_save.set(False)
            if fmt == "index_rw" and spn.get("save_rw"):
                if not self.chk_sm_spn_save.winfo_manager():
                    self.chk_sm_spn_save.pack(side="left", padx=6, before=self.btn_sm_spaet)
            else:
                self.chk_sm_spn_save.pack_forget()
            if hasattr(self, "pe_tree"):
                self._fill_pe_tree()
            table_start = get("settings_table", "start_addr")
            if table_start is not None:
                fill("ent_taddr", f"{int(table_start):04X}")
            setv("var_pe_note", f"PE 参数地址：{self._pe_addr_text()}\n"
                "PE 写会直接改参数均衡并立即写 FRAM；请先备份当前机型相关 FRAM 区域。")
            region = get("power", "region") or {}
            if region:
                values = tuple(self._region_label(int(code, 16), meta)
                               for code, meta in (region.get("codes", {}) or {}).items())
                put("cmb_region", values=("-",) + values)
                self.cmb_region.set("-")
                anchor = self.power_cfg_box if self.power_cfg_box.winfo_manager() else self.power_anchor
                self.region_box.pack(fill="x", pady=4, before=anchor)
                setv("var_region_info", "地区：未读取")
                self._fill_region_table()
            else:
                self.region_box.pack_forget()
            if region:
                self.power_cfg_box.pack_forget()
            else:
                self.power_cfg_box.pack(fill="x", pady=4, before=self.power_anchor)

            self.cfg_pair, self.cal_table, self.last_backup, self.km_loaded = None, b"", None, {}
            if hasattr(self, "km_entries"):
                for e in self.km_entries:
                    e.delete(0, "end")
            setv("var_km_status", "未读取（空文本写入会清空该槽）")
            setv("var_exp", False)
            for name, text in (("var_cfg_raw", "尚未读取设备设置"), ("var_cfg_ts", "频段组合：--"),
                               ("var_cfg_pwr", "功率等级：--"), ("var_cfg_exp", "扩展频段：--"),
                               ("var_cfg_byte", "FRAM[7] 写入字节：--"), ("var_range", "频段范围预览：--"),
                               ("var_region_info", "地区：未读取")):
                setv(name, text)
            if hasattr(self, "cmb_ts"):
                self._update_ts_preview()
                self._update_pwr_byte_preview()
            self._reset_fram_data()

        def on_profile_change(self, _event=None):
            p = self._selected_profile()
            if p:
                self._activate_profile(p)

        def _activate_profile(self, p):
            if not isinstance(p, dict):
                return
            self.current_profile_id = p.get("id", "")
            self.active_profile = dict(p)
            menu = dict(self.active_profile.get("service_menu", {}) or {})
            variants = menu.get("variants") or []
            self.service_variant = (str(menu.get("default_variant") or
                                       (variants[0].get("id") if variants else "")) or None)
            self.service_items = load_service_items(p, self.service_variant)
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
            def job(cat):
                r = cat.id_read()
                txt = r.decode("latin-1", "replace").strip() or hexs_ascii(r)
                self.log(f"ID: {hexs_ascii(r)}")
                self.ui(lambda value=txt: self._set_detected_identity(device_id=value))
            self.bg(job)

        # ---------------- Tab: 子模块 ----------------
        def _module_cfgs(self):
            return get_submodules(self._profile_cfg())

        @staticmethod
        def _module_label(mod):
            return f"{mod.get('name', mod.get('id', '?'))}  [{mod.get('id', '?')}]"

        def _module_selected(self):
            name = self.cmb_module.get().strip() if hasattr(self, "cmb_module") else ""
            for mod in self._module_cfgs():
                if self._module_label(mod) == name:
                    return mod
            mods = self._module_cfgs()
            return mods[0] if mods else None

        @staticmethod
        def _module_fields(mod):
            return [f for f in (mod.get("fields") or []) if isinstance(f, dict)]

        def _refresh_modules(self):
            if not hasattr(self, "cmb_module"):
                return
            mods = self._module_cfgs()
            values = tuple(self._module_label(m) for m in mods)
            self.cmb_module.configure(values=values)
            if values and self.cmb_module.get() not in values:
                self.cmb_module.set(values[0])
            if not values:
                self.cmb_module.set("")
            self._module_pick()

        def _module_pick(self, _event=None):
            mod = self._module_selected()
            if not mod:
                self.var_module_info.set("当前机型未配置子模块")
                self.var_mod_gate.set("")
                for combo in (self.cmb_mod_action, self.cmb_mod_value):
                    combo.configure(values=(), state="disabled")
                    combo.set("")
                for btn in (self.btn_mod_read, self.btn_mod_send, self.btn_mod_custom):
                    btn.configure(state="disabled")
                return
            fwd = mod.get("forward") or {}
            info = [f"帧前缀 {mod.get('frame_prefix', '?')}"]
            if fwd.get("command"):
                info.append(f"发送 {fwd.get('command')}{fwd.get('direction', '')}"
                            f"{fwd.get('key', '')}")
            self.var_module_info.set("  |  ".join(info))
            self.var_mod_gate.set("\n".join(
                n for n in (str(mod.get("note") or ""), str(fwd.get("note") or "")) if n))
            self._refresh_mod_actions()
            has_fields = bool(self._module_fields(mod))
            self.btn_mod_send.configure(
                state=("normal" if (fwd.get("command") and has_fields) else "disabled"))
            self.btn_mod_read.configure(state=(
                "normal" if ((mod.get("ops") or {}).get("read_word") and fwd.get("command")
                             and has_fields) else "disabled"))
            self.btn_mod_custom.configure(state=("normal" if fwd.get("command") else "disabled"))

        def _refresh_mod_actions(self):
            mod = self._module_selected()
            fields = self._module_fields(mod) if mod else []
            labels = tuple(f.get("name", f.get("id", "?")) for f in fields)
            self.cmb_mod_action.configure(values=labels,
                                          state=("readonly" if labels else "disabled"))
            self.cmb_mod_action.set(labels[0] if labels else "")
            self._on_mod_action()

        def _mod_action_field(self):
            mod = self._module_selected()
            if not mod:
                return None
            name = self.cmb_mod_action.get().strip()
            for field in self._module_fields(mod):
                if str(field.get("name", field.get("id", "?"))) == name:
                    return field
            return None

        def _on_mod_action(self, _event=None):
            field = self._mod_action_field()
            values = (field.get("values") or {}) if field else {}
            self._mod_value_map = {f"{k} = {v}": k for k, v in values.items()}
            labels = tuple(self._mod_value_map)
            self.cmb_mod_value.configure(values=labels,
                                         state=("readonly" if labels else "disabled"))
            self.cmb_mod_value.set(labels[0] if labels else "")
            has_fwd = bool((self._module_selected() or {}).get("forward"))
            self.btn_mod_send.configure(
                state=("normal" if (labels and has_fwd) else "disabled"))

        def _mod_selected_value(self):
            return int(self._mod_value_map[self.cmb_mod_value.get().strip()], 16)

        def do_module_send(self):
            mod = self._module_selected()
            field = self._mod_action_field()
            if not mod or not field or not self.cmb_mod_value.get():
                messagebox.showwarning(APP_TITLE, "请先选择子模块、发送项与值"); return
            value = self._mod_selected_value()
            frames = self.cat.module_field_payloads(mod, field, value)
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认向子模块 {mod.get('name')} 写入"
                    f"“{field.get('name')}”= {self.cmb_mod_value.get()}？\n"
                    f"将经 USB CAT 转发：\n" + "\n".join(frames) +
                    f"\n{mod.get('note', '')}\n继续？"):
                return
            def job(cat):
                cat.module_write_field(mod, field, value)
                self.log(f"子模块 {mod.get('id')} 写入 {field.get('name')} = "
                         f"0x{value:04X}：{'  '.join(frames)}")
                self._out(
                                    f"已发送 {field.get('name')} = 0x{value:04X}\n"
                                    f"{'  '.join(frames)}\n")
            self.bg(job)

        def do_module_read(self):
            mod = self._module_selected()
            field = self._mod_action_field()
            if not mod or not field:
                messagebox.showwarning(APP_TITLE, "请先选择子模块与发送项"); return
            def job(cat):
                info = cat.module_word_read(mod, int(field.get("offset", 0) or 0))
                value = info.get("value")
                self.log(f"子模块读取 {field.get('name')}: {hexs_ascii(info['raw'])}")
                text = f"0x{value:04X}" if value is not None else "无回包"
                self._out(
                                    f"读取 {field.get('name')}: {text}\n")
            self.bg(job)

        def do_module_custom(self):
            mod = self._module_selected()
            if not mod:
                messagebox.showwarning(APP_TITLE, "当前机型未配置子模块"); return
            payload = self.ent_mod_custom.get().strip()
            if not payload:
                messagebox.showwarning(APP_TITLE, "请输入要转发的命令"); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认向子模块 {mod.get('name')} 转发：\n{payload}\n"
                    f"{mod.get('note', '')}"):
                return
            def job(cat):
                try:
                    reply = cat.module_forward(mod, payload, expect=-1, timeout=0.8)
                except (ValueError, CatError) as exc:
                    self.log(f"转发失败: {exc}")
                    self._out( f"转发失败：{exc}\n")
                    return
                self.log(f"子模块转发 {payload}: {hexs_ascii(reply) if reply else '无回包'}")
                self._out(
                                    f"转发 {payload}\n回包: {hexs_ascii(reply) if reply else '无'}\n")
            self.bg(job)

        def _tab_modules(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="子模块")
            self.mod_tab = f
            self._mod_value_map = {}

            r0 = ttk.Frame(f); r0.pack(fill="x", pady=4)
            ttk.Label(r0, text="子模块：").pack(side="left")
            self.cmb_module = ttk.Combobox(r0, width=34, state="readonly")
            self.cmb_module.pack(side="left", padx=4)
            self.cmb_module.bind("<<ComboboxSelected>>", self._module_pick)
            self.var_module_info = tk.StringVar(value="未选择子模块")
            ttk.Label(r0, textvariable=self.var_module_info, foreground="#555").pack(
                side="left", padx=10)
            self.var_mod_gate = tk.StringVar(value="")
            ttk.Label(f, textvariable=self.var_mod_gate, foreground="#777",
                      wraplength=980, justify="left").pack(anchor="w", padx=6)

            r1 = ttk.Frame(f); r1.pack(fill="x", pady=4)
            ttk.Label(r1, text="发送项：").pack(side="left")
            self.cmb_mod_action = ttk.Combobox(r1, width=24, state="readonly")
            self.cmb_mod_action.pack(side="left", padx=4)
            self.cmb_mod_action.bind("<<ComboboxSelected>>", self._on_mod_action)
            ttk.Label(r1, text="值：").pack(side="left", padx=(8, 2))
            self.cmb_mod_value = ttk.Combobox(r1, width=26, state="readonly")
            self.cmb_mod_value.pack(side="left", padx=4)
            self.btn_mod_send = ttk.Button(r1, text="发送到子模块",
                                           command=self.do_module_send)
            self.btn_mod_send.pack(side="left", padx=4)
            self.btn_mod_read = self._btn(r1, "读取字段", self.do_module_read)

            self.mod_custom_box = ttk.LabelFrame(f, text="自定义命令（直接转发给子模块）")
            self.mod_custom_box.pack(fill="x", pady=4)
            c1 = ttk.Frame(self.mod_custom_box); c1.pack(fill="x", padx=6, pady=6)
            ttk.Label(c1, text="命令：").pack(side="left")
            self.ent_mod_custom = ttk.Entry(c1, width=62)
            self.ent_mod_custom.pack(side="left", padx=4)
            self.btn_mod_custom = self._btn(c1, "发送自定义", self.do_module_custom)
            ttk.Label(self.mod_custom_box,
                      text="输入完整帧，例如 EXT3MW000100D8;；前 2 个字符同时充当命令键。",
                      foreground="#777", wraplength=980, justify="left").pack(
                          anchor="w", padx=8, pady=(0, 4))


        # ---------------- Tab: FRAM ----------------
        def _tab_fram(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="FRAM")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            ttk.Button(top, text="读取区间", command=self.do_fram_read_range).pack(side="left", padx=3)
            self.btn_fram_dump_write = self._btn(top, "写入表格", self.do_fram_write_table)
            ttk.Button(top, text="读取全部（跳过保留区）", command=self.do_fram_read_all).pack(side="left", padx=3)
            ttk.Button(top, text="完整转储（含保留区）", command=self.do_quick_backup).pack(side="left", padx=3)
            ttk.Button(top, text="导入 TI-TXT", command=self.do_fram_import).pack(side="left", padx=3)
            ttk.Button(top, text="导出 TI-TXT", command=self.do_fram_export).pack(side="left", padx=3)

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
            self.btn_tab_read = self._btn(g, "读 1 字节", self.do_tab_read)
            self.btn_tab_write = self._btn(g, "写 1 字节", self.do_tab_write)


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
                    ("name", "区域", 330), ("conf", "置信", 58),
                    ("cur", "数值预览（双击编辑整段，* 待写）", 560)), 20)
            tree_box.pack(fill="both", expand=True)
            # 数值列不参与自动收缩，窗口变窄时由横向滚动条保证完整显示。
            self.fram_tree.column("cur", stretch=False)
            self.fram_tree.bind("<<TreeviewSelect>>", self.on_fram_region_select)
            self.fram_tree.bind("<Double-1>", self._fram_table_edit)

            self.fram_tree_tip = ToolTip(self.fram_tree, self._fram_tree_tip)

        def _pv(self, s, name):
            try:
                return int(s.strip(), 16)
            except ValueError:
                raise ValueError(f"{name} 不是合法十六进制: {s!r}")

        def do_reg_read(self):
            try: addr = self._pv(self.ent_addr.get(), "地址")
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            single = self._cfg("fram", "sp_mode", "pair") == "single_byte"
            def job(cat):
                r = cat.spr(addr)
                data = f"{r[5]:02X}" + ("" if single else f" {r[6]:02X}")
                self.log(f"SPR {addr:04X} -> {data}   ({hexs_ascii(r)})")
            self.bg(job)

        def do_reg_write(self):
            single = self._cfg("fram", "sp_mode", "pair") == "single_byte"
            try:
                addr = self._pv(self.ent_addr.get(), "地址")
                d = bytes.fromhex(self.ent_data.get().replace(" ", ""))
                if len(d) != (1 if single else 2):
                    raise ValueError(f"数据必须是 {1 if single else 2} 字节")
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE, f"确认写外部 FRAM 地址 0x{addr:04X} = {d.hex()}？"):
                return
            def job(cat):
                if single:
                    cat.write_fram_byte(addr, d[0])
                else:
                    cat.spw(addr, d[0], d[1])
                self.log(f"SPW {addr:04X} <- {d.hex()}")
            self.bg(job)

        def do_tab_read(self):
            try: addr = self._pv(self.ent_taddr.get(), "表地址")
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            def job(cat):
                value = cat.read_fram_byte(addr)
                self.log(f"SPR {addr:04X} -> {value:02X}")
            self.bg(job)

        def do_tab_write(self):
            try:
                addr = self._pv(self.ent_taddr.get(), "表地址")
                d = int(self.ent_tdata.get().strip(), 16)
                if not 0 <= d <= 0xFF:
                    raise ValueError("数值必须是 0x00–0xFF")
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       f"确认写设置表 0x{addr:04X} = 0x{d:02X}？可能影响校准。"):
                return
            def job(cat):
                cat.write_fram_byte(addr, d)
                self.log(f"SPW {addr:04X} <- {d:02X}")
            self.bg(job)

        def _fram_tip_text(self, row, addr: int | None = None) -> str:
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
            sel = self.fram_tree.selection()
            for row in self.fram_regions:
                if sel and f"r{row['start_i']:04X}" == sel[0]:
                    end = max(row["start_i"], row["end_i"] - 1)
                    self.ent_fram_s.delete(0, "end"); self.ent_fram_s.insert(0, f"{row['start_i']:04X}")
                    self.ent_fram_e.delete(0, "end"); self.ent_fram_e.insert(0, f"{end:04X}")
                    return

        def _require_device_identity(self) -> bool:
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

        def _fram_range(self) -> tuple[int, int]:
            s = int(self.ent_fram_s.get().strip(), 16)
            e = int(self.ent_fram_e.get().strip(), 16)
            max_addr = FRAM_ADDRESS_MAX
            min_addr = FRAM_ADDRESS_MIN
            if not min_addr <= s <= e <= max_addr:
                raise ValueError(f"要求 0x{min_addr:04X} <= 起 <= 止 <= 0x{max_addr:04X}")
            return s, e

        def _reset_fram_data(self):
            self.fram_current = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_new = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_known = bytearray(FRAM_ADDRESS_MAX + 1)
            self.fram_dirty = set()
            self._refresh_region_values()

        def _apply_fram_data(self, data: bytes, start: int, *, dirty: bool = False):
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
            win.transient(self)
            win.columnconfigure(0, weight=1)
            win.rowconfigure(1, weight=1)
            ttk.Label(win, padding=(8, 8, 8, 4), wraplength=820, justify="left", text=(
                f"区域 0x{start:04X}–0x{end:04X}，共 {count} 字节。"
                "每行格式为“地址: 十六进制字节”；“--”表示未读取并保持原值，“*”表示待写入。"
            )).grid(row=0, column=0, sticky="ew")
            body = ttk.Frame(win, padding=(8, 0)); body.grid(row=1, column=0, sticky="nsew")
            body.columnconfigure(0, weight=1); body.rowconfigure(0, weight=1)
            txt = tk.Text(body, wrap="none", undo=True, font=("Consolas", 10))
            ybar = ttk.Scrollbar(body, orient="vertical", command=txt.yview)
            xbar = ttk.Scrollbar(body, orient="horizontal", command=txt.xview)
            txt.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
            txt.grid(row=0, column=0, sticky="nsew"); ybar.grid(row=0, column=1, sticky="ns")
            xbar.grid(row=1, column=0, sticky="ew")

            def load(values, known, dirty):
                txt.delete("1.0", "end")
                txt.insert("1.0", self._fram_hex_text(start, end, values, known, dirty))
                txt.mark_set("insert", "1.0"); txt.see("1.0")

            def collect():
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
                        raise ValueError(f"第 {lineno} 行地址不合法: {addr_text.strip()!r}")
                    addr = int(match.group(1), 16)
                    for token in bytes_text.replace(",", " ").split():
                        if token in ("--", "??"):
                            addr += 1; continue
                        token = token.rstrip("*")
                        if not _FRAM_BYTE_RE.match(token):
                            raise ValueError(f"第 {lineno} 行字节不合法: {token!r}")
                        if not start <= addr <= end:
                            raise ValueError(f"第 {lineno} 行地址 0x{addr:04X} 超出区域")
                        data[addr] = int(token, 16); addr += 1
                return data

            def apply(_event=None):
                try:
                    data = collect()
                except ValueError as e:
                    messagebox.showwarning(APP_TITLE, str(e), parent=win); return
                changed = 0
                for addr, value in data.items():
                    known = self.fram_known[addr]
                    changed += (not known) or value != self.fram_new[addr]
                    self.fram_new[addr] = value; self.fram_known[addr] = 1
                    if not known or value != self.fram_current[addr]:
                        self.fram_dirty.add(addr)
                    else:
                        self.fram_dirty.discard(addr)
                self._refresh_region_values()
                self.status(f"FRAM 区域 0x{start:04X}–0x{end:04X}：{changed} 字节待写入")
                win.destroy()

            load(self.fram_new, self.fram_known, self.fram_dirty)
            btns = ttk.Frame(win, padding=8); btns.grid(row=2, column=0, sticky="ew")
            ttk.Button(btns, text="应用到待写缓存", command=apply).pack(side="left")
            ttk.Button(btns, text="重新载入待写值",
                       command=lambda: load(self.fram_new, self.fram_known, self.fram_dirty)
                       ).pack(side="left", padx=8)
            ttk.Button(btns, text="载入设备当前值",
                       command=lambda: load(self.fram_current, self.fram_known, set())
                       ).pack(side="left")
            ttk.Button(btns, text="取消", command=win.destroy).pack(side="right")
            txt.focus_set()
            win.bind("<Escape>", lambda _e: win.destroy())

        def _fram_read_ranges(self):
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

        def _read_fram_ranges(self, ranges):
            def job(cat):
                for a, b in ranges:
                    def prog(x, y, a=a, b=b):
                        self.status(f"读取 FRAM 0x{a:04X}-0x{b:04X}：{x}/{y} …")
                    data = cat.read_fram(a, b, progress=prog, cancel=self.cancel, strict=True)
                    self.ui(lambda data=data, a=a: self._apply_fram_data(data, a))
                    self.log(f"FRAM 读取完成: 0x{a:04X}-0x{b:04X} ({len(data)}B)")
            self.bg(job)

        def do_fram_read_range(self):
            try:
                s, e = self._fram_range()
            except Exception as ex:
                messagebox.showwarning(APP_TITLE, str(ex)); return
            ranges = ([(s, e)] if (s, e) != (FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX)
                      else self._fram_read_ranges())
            self._read_fram_ranges(ranges)

        def do_fram_read_all(self):
            ranges = self._fram_read_ranges()
            skipped = (FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1) - sum(b - a + 1 for a, b in ranges)
            note = (f"\n已确认布局：跳过 {skipped:,} B 保留区。" if skipped else "")
            if not messagebox.askyesno(APP_TITLE,
                                       f"将读取 FRAM：0x{FRAM_ADDRESS_MIN:04X}–0x{FRAM_ADDRESS_MAX:04X}"
                                       f"（{FRAM_ADDRESS_MAX-FRAM_ADDRESS_MIN+1:,} 字节）{note}\n\n"
                                       "读取可能耗时较长，且需要电台持续响应。继续？"):
                return
            self._read_fram_ranges(ranges)

        def do_fram_write_table(self):
            dirty = sorted(self.fram_dirty)
            if not dirty:
                messagebox.showwarning(APP_TITLE, "表格中没有修改过的数值"); return
            if not self._require_device_identity():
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
                    "单字节机型写后回读；成对写入以设备 ACK 为准。"):
                return
            def job(cat):
                verify = self._cfg("fram", "sp_mode", "pair") == "single_byte"
                for a, b in runs:
                    cat.write_fram(a, bytes(self.fram_new[a:b + 1]), verify=verify)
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
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="服务菜单")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            self.btn_sm_read_all = self._btn(top, "读取整表 (SPR)", self.do_sm_read_all)
            self.btn_sm_spard = self._btn(top, "SPARD 整表", self.do_sm_spard)
            self.btn_sm_read_sel = self._btn(top, "读取选中项", self.do_sm_read_selected)
            self.btn_sm_write_sel = self._btn(top, "写入选中项 FRAM 值", self.do_sm_write_selected)
            self.btn_sm_spn_write = self._btn(top, "SPN 写", self.do_sm_spn_write)
            self.btn_sm_spn_read = self._btn(top, "SPN 读", self.do_sm_spn_read)
            self.var_sm_spn_save = tk.BooleanVar(value=False)
            self.chk_sm_spn_save = ttk.Checkbutton(top, text="SPN 写后保存",
                                                   variable=self.var_sm_spn_save)
            self.chk_sm_spn_save.pack(side="left", padx=6)
            self.btn_sm_spaet = self._btn(top, "SPAET 应用特殊项", self.do_sm_spaet)
            self.btn_sm_spawe = self._btn(top, "SPAWE 写使能", self.do_sm_spawe)
            self.btn_sm_spacl = self._btn(top, "SPACL 清除", self.do_sm_spacl)
            self.btn_sm_service = self._btn(top, "服务模式入口", self.do_service_mode)

            info = ttk.Frame(f); info.pack(fill="x", pady=(2, 3))
            ttk.Label(info, text="服务菜单表:").pack(side="left", padx=(3, 4))
            self.cmb_sm_variant = ttk.Combobox(info, width=26, state="readonly")
            self.cmb_sm_variant.pack(side="left")
            self.cmb_sm_variant.bind("<<ComboboxSelected>>", self.on_sm_variant_change)
            self.var_sm_model = tk.StringVar(value="")
            ttk.Label(info, textvariable=self.var_sm_model, style="Subtle.TLabel",
                      wraplength=820, justify="left").pack(side="left", padx=10)

            # 服务菜单列：序号 / 标签 / 频段 / FRAM 地址 / 当前值 / 新值
            cols = ("n", "label", "band", "item", "cur", "new")
            tree_box, self.sm_tree = self._tree(f, cols, (
                    ("n", "N", 55), ("label", "标签（固件 ASCII）", 380),
                    ("band", "频段 MHz", 82), ("item", "FRAM", 90),
                    ("cur", "当前", 55), ("new", "新值", 55)), 14)
            tree_box.pack(fill="both", expand=True, pady=3)
            self.sm_tree.bind("<<TreeviewSelect>>", self.on_sm_select)
            self._refresh_service_tree()

            sel = ttk.LabelFrame(f, text="选中项 / 编辑（直接读写 FRAM 0x000A+N）")
            sel.pack(fill="x", pady=3)
            r1 = ttk.Frame(sel); r1.pack(fill="x", padx=6, pady=3)
            ttk.Label(r1, text="N:").pack(side="left")
            self.ent_sm_n = ttk.Entry(r1, width=6); self.ent_sm_n.pack(side="left", padx=4)
            ttk.Label(r1, text="标签:").pack(side="left")
            self.ent_sm_label = ttk.Entry(r1, width=32); self.ent_sm_label.pack(side="left", padx=4)
            ttk.Label(r1, text="频段:").pack(side="left")
            self.ent_sm_band = ttk.Entry(r1, width=8); self.ent_sm_band.pack(side="left", padx=4)
            ttk.Label(r1, text="FRAM:").pack(side="left")
            self.ent_sm_addr = ttk.Entry(r1, width=8); self.ent_sm_addr.pack(side="left", padx=4)

            r2 = ttk.Frame(sel); r2.pack(fill="x", padx=6, pady=3)
            ttk.Label(r2, text="当前值(hex/dec):").pack(side="left")
            self.ent_sm_cur = ttk.Entry(r2, width=10); self.ent_sm_cur.pack(side="left", padx=4)
            ttk.Label(r2, text="新值(0-255):").pack(side="left")
            self.ent_sm_new = ttk.Entry(r2, width=10); self.ent_sm_new.pack(side="left", padx=4)

            ttk.Label(f, foreground="#a00", justify="left", wraplength=1050,
                      text="读写走 SPR/SPW，不经过服务模式；SPAWE/SPARD/SPACL/SPAET 仍按服务模式操作。写入前请备份相关 FRAM。"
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
                            item.get("item_fram", ""), "", ""))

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
            parts = [f"服务菜单 {len(self.service_items)} 项"]
            if self.service_items:
                first = self.service_items[0].get("item_fram", "—")
                last = self.service_items[-1].get("item_fram", "—")
                parts.append(f"地址 FRAM {first}–{last}")
            parts.extend([
                f"设置表 0x{start:04X}–0x{max(start, end):04X}（{length} B）",
                "读写 SPR/SPW（不经服务模式）",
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
            self.cal_table = b""
            self._refresh_service_tree()
            self._update_sm_info()
            self.log(f"服务菜单表切换: {variant.get('label')} · {len(self.service_items)} 项")

        def on_sm_select(self, _event=None):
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
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                self.ent_sm_cur.delete(0, "end")
                self.ent_sm_new.delete(0, "end")
                if 0 <= idx < len(self.cal_table):
                    v = self.cal_table[idx]
                    self.ent_sm_cur.insert(0, f"{v:02X} ({v})")
                    self.ent_sm_new.insert(0, f"{v:02X}")
                return

        def _sm_parse_index(self, text: str) -> int:
            t = text.strip()
            if not t:
                raise ValueError("请输入服务菜单项目 N（十进制或 0x 十六进制）")
            return int(t, 0) if t.lower().startswith("0x") else int(t, 10)

        def _sm_parse_value(self, text: str) -> int:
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
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._sm_refresh_row(n, value))
                return
            iid = f"sm{n}"
            if not self.sm_tree.exists(iid):
                return
            vals = list(self.sm_tree.item(iid, "values"))
            if value is not None:
                vals[4] = f"{value:02X}"
                vals[5] = f"{value:02X}"
            self.sm_tree.item(iid, values=vals)

        def _sm_render_table(self, tb: bytes):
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
            start = self._cfg("settings_table", "start_addr")
            end = self._cfg("settings_table", "end_addr")
            if start is None or end is None:
                messagebox.showwarning(APP_TITLE, "当前机型未配置服务表 FRAM 范围"); return
            def job(cat):
                def prog(a, b): self.status(f"读取服务菜单表 {a}/{b} …")
                tb = cat.read_fram(int(start), int(end), progress=prog,
                                   cancel=self.cancel, strict=True)
                self._sm_render_table(tb)
            self.bg(job)

        def do_sm_spard(self):
            def job(cat):
                tb = cat.spa_table()
                self._sm_render_table(tb)
                self.log("SPARD 整表读取成功（配置长度）")
            self.bg(job)

        def do_sm_read_selected(self):
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                it = next(x for x in self.service_items if x["n"] == n)
            except Exception:
                messagebox.showwarning(APP_TITLE, "请先选择一个有效的服务菜单项"); return
            def job(cat):
                value = cat.read_fram_byte(it["item_addr"])
                def show():
                    self.ent_sm_cur.delete(0, "end")
                    self.ent_sm_cur.insert(0, f"{value:02X} ({value})")
                    self.ent_sm_new.delete(0, "end")
                    self.ent_sm_new.insert(0, f"{value:02X}")
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                if 0 <= idx < len(self.cal_table):
                    self.cal_table = self.cal_table[:idx] + bytes([value]) + self.cal_table[idx + 1:]
                self.ui(show)
                self._sm_refresh_row(n, value)
                self.log(f"服务菜单 N={n:03d} FRAM 0x{it['item_addr']:04X} 读取: {value:02X}")
            self.bg(job)

        def do_sm_write_selected(self):
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                it = next(x for x in self.service_items if x["n"] == n)
                v = self._sm_parse_value(self.ent_sm_new.get())
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认写服务菜单 N={n:03d}（{it.get('label', '')}）？\n"
                    f"FRAM 0x{it['item_addr']:04X} = 0x{v:02X}\n"
                    "这会直接修改 FRAM 中的服务项。继续？"):
                return
            def job(cat):
                cat.write_fram_byte(it["item_addr"], v)
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                if 0 <= idx < len(self.cal_table):
                    self.cal_table = self.cal_table[:idx] + bytes([v]) + self.cal_table[idx + 1:]
                self._sm_refresh_row(n, v)
                self.log(f"服务菜单 N={n:03d} FRAM 0x{it['item_addr']:04X} 已写 0x{v:02X}")
            self.bg(job)

        def _spn_cfg(self):
            return self._cfg("service_menu", "spn", {}) or {}

        def do_sm_spn_write(self):
            cfg = self._spn_cfg()
            fmt = str(cfg.get("format", ""))
            if not fmt:
                messagebox.showwarning(APP_TITLE, "当前机型未配置 SPN"); return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                if not 0 <= n < len(self.service_items):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, "SPN 项目号超出当前服务菜单范围"); return
            if fmt in ("h8", "h8_sentinel"):
                def job(cat):
                    r = cat.spn_write(n)
                    self.log(f"SPN 项目号 N={n:03d}: {hexs_ascii(r) if r else '无回包'}")
                self.bg(job)
                return
            try:
                v = self._sm_parse_value(self.ent_sm_new.get())
            except Exception as e:
                messagebox.showwarning(APP_TITLE, f"参数错误: {e}"); return
            if not self._require_device_identity():
                return
            base = int(cfg.get("index_base", 0) or 0)
            save = bool(self.var_sm_spn_save.get()) and bool(cfg.get("save_rw"))
            if not messagebox.askyesno(
                    APP_TITLE,
                    f"确认 SPN 写索引 {n + base}（N={n:03d}）= 0x{v:02X}"
                    f"{'，并保存' if save else ''}？"):
                return
            def job(cat):
                cat.spn_write(n, v, save=save)
                it = next((x for x in self.service_items if x["n"] == n), None)
                if it is not None:
                    idx = it["item_addr"] - int(
                        self._cfg("settings_table", "start_addr", 0) or 0)
                    if 0 <= idx < len(self.cal_table):
                        self.cal_table = (
                            self.cal_table[:idx] + bytes([v]) + self.cal_table[idx + 1:])
                self._sm_refresh_row(n, v)
                self.log(f"SPN 索引 {n + base} 已写 0x{v:02X}"
                         f"{'（已请求保存）' if save else ''}")
            self.bg(job)

        def do_sm_spn_read(self):
            cfg = self._spn_cfg()
            fmt = str(cfg.get("format", ""))
            if not fmt or not cfg.get("read"):
                messagebox.showwarning(APP_TITLE, "当前机型未启用 SPN 读"); return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                if not 0 <= n < len(self.service_items):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, "SPN 项目号超出当前服务菜单范围"); return
            base = int(cfg.get("index_base", 0) or 0)
            def job(cat):
                if fmt in ("h8", "h8_sentinel"):
                    r = cat.spn_read()
                    cur = (r[3] << 8) | r[4] if len(r) >= 5 else 0
                    self.ui(lambda: (self.ent_sm_n.delete(0, "end"),
                                     self.ent_sm_n.insert(0, str(cur))))
                    self.log(f"SPN 当前项目号 N={cur:03d}")
                else:
                    r = cat.spn_read(n)
                    value = r[3] if len(r) >= 4 else 0
                    def show():
                        self.ent_sm_cur.delete(0, "end")
                        self.ent_sm_cur.insert(0, f"{value:02X} ({value})")
                        self.ent_sm_new.delete(0, "end")
                        self.ent_sm_new.insert(0, f"{value:02X}")
                    self.ui(show)
                    it = next((x for x in self.service_items if x["n"] == n), None)
                    if it is not None:
                        idx = it["item_addr"] - int(
                            self._cfg("settings_table", "start_addr", 0) or 0)
                        if 0 <= idx < len(self.cal_table):
                            self.cal_table = (
                                self.cal_table[:idx] + bytes([value])
                                + self.cal_table[idx + 1:])
                    self._sm_refresh_row(n, value)
                    self.log(f"SPN 索引 {n + base} 读值 0x{value:02X}")
            self.bg(job)

        def do_sm_spaet(self):
            if not messagebox.askyesno(APP_TITLE, "确认发送 SPAET？会触发设置表应用逻辑。"):
                return
            def job(cat):
                r = cat.spa_et()
                self.log(f"SPAET: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def do_sm_spawe(self):
            def job(cat):
                r = cat.spa_we()
                self.log(f"SPAWE: {hexs_ascii(r) if r else '无回包'}")
            self.bg(job)

        def do_sm_spacl(self):
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE, "SPACL 会清除设置表（破坏性）。继续？"):
                return
            def job(cat):
                r = cat.spa_cl()
                self._q_show_quick("SPACL", hexs_ascii(r) if r else "无回包")
            self.bg(job)

        def _pe_addr_text(self):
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
            pos = self._cfg("pe_calibration", "selector_positions", None)
            if pos:
                return [[str(v) for v in p] for p in pos]
            sel = [str(v) for v in self._cfg("pe_calibration", "selectors", [])]
            return [sel, sel, sel]

        def _fill_pe_tree(self):
            for iid in self.pe_tree.get_children():
                self.pe_tree.delete(iid)
            pos = self._pe_positions()
            for s0 in pos[0]:
                for s1 in pos[1]:
                    for mode in pos[2]:
                        sel = f"{s0}{s1}{mode}"
                        self.pe_tree.insert("", "end", iid=f"pe{sel}",
                                            values=(sel, self._pe_desc(sel), "", ""))

        # ---------------- Tab: PE 参数均衡 ----------------
        def _tab_pe(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="PE 参数均衡")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            ttk.Button(top, text="读取全部 PE", command=self.do_pe_read_all2).pack(side="left", padx=3)
            ttk.Button(top, text="读取选中", command=self.do_pe_read_one).pack(side="left", padx=3)
            ttk.Button(top, text="写入选中", command=self.do_pe_write_one).pack(side="left", padx=3)

            cols = ("sel", "desc", "resp", "cur")
            tree_box, self.pe_tree = self._tree(f, cols, (
                    ("sel", "选择子", 70), ("desc", "说明", 300),
                    ("resp", "原始回包", 330), ("cur", "当前值", 100)), 13)
            tree_box.pack(fill="both", expand=True, pady=3)
            self.pe_tree.bind("<<TreeviewSelect>>", self.on_pe_select)
            self._fill_pe_tree()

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
                "PE 写会直接改参数均衡并立即写 FRAM；请先备份当前机型相关 FRAM 区域。"))
            ttk.Label(f, textvariable=self.var_pe_note, foreground="#a00",
                      justify="left", wraplength=1050).pack(anchor="w", pady=4)

        def _pe_desc(self, sel: str) -> str:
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
            if threading.current_thread() is not threading.main_thread():
                self.ui(lambda: self._pe_fill_row(sel, text))
                return
            iid = f"pe{sel}"
            if not self.pe_tree.exists(iid):
                return
            vals = list(self.pe_tree.item(iid, "values"))
            vals[2] = text
            # PE 读回包格式：PE<3选><3字符值>; 例如 PE000+10; / PE002010;（十进制）
            cur = ""
            m = re.search(r"PE\d{3}([+-][0-9]{2}|[0-9]{3});", text)
            if m:
                cur = m.group(1).upper()
            vals[3] = cur
            self.pe_tree.item(iid, values=vals)

        def do_pe_read_all2(self):
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 PE 参数均衡操作。")
                return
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
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 PE 参数均衡操作。")
                return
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
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, "当前机型配置未启用 PE 参数均衡写入。")
                return
            sel = self.ent_pe_sel.get().strip()
            val = self.ent_pe_val.get().strip().upper()
            positions = self._pe_positions()
            if len(sel) != 3 or any(c not in positions[i] for i, c in enumerate(sel)):
                messagebox.showwarning(APP_TITLE, "选择子不符合当前机型配置"); return
            signed = len(val) == 3 and val[0] in "+-" and all("0" <= c <= "9" for c in val[1:])
            unsigned = len(val) == 3 and all("0" <= c <= "9" for c in val)
            if not (signed or unsigned):
                messagebox.showwarning(APP_TITLE, "值必须为 +XX、-XX 或 XXX（3 位十进制）"); return
            payload = sel + val
            if not self._require_device_identity(): return
            if not messagebox.askyesno(APP_TITLE, f"确认发送 PE{payload}; ？会写参数均衡并立即写 FRAM。"):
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
            ck("pe", "PE 参数均衡", 0, 3, bool(self._cap("pe_calibration")))
            ck("table", f"设置/校准表({self._cfg('settings_table', 'length') or '未配置'}B)", 1, 0, bool(self._cap("fram_raw_access")))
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
            self.btn_restore_table = self._btn(btns, "③ 恢复设置表(危险)", self.do_restore_table)
            self.btn_restore_fram = self._btn(btns, "④ 恢复外部 FRAM(极危险)", self.do_restore_fram)


        def do_backup(self):
            path = filedialog.asksaveasfilename(defaultextension=".json",
                                                initialfile="yaesu_hidden_cat_backup.json",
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
            d = obj.get("data", {})
            lines = [
                f"备份机型: {json.dumps(obj.get('model', {}), ensure_ascii=False)}",
                f"传输: {json.dumps(obj.get('transport', {}), ensure_ascii=False)}",
                f"created: {obj.get('created')}  complete: {obj.get('complete', 'legacy')}",
                f"scope: {obj.get('scope', 'legacy')}  sections: {', '.join(obj.get('sections', []))}",
            ]
            lines += [f"ERROR: {e}" for e in obj.get("errors", [])]
            for k, v in d.items():
                if isinstance(v, dict) and "hex" in v:
                    lines.append(f"{k}: {v.get('bytes', v.get('len', len(v['hex']) // 2))} 字节")
                elif isinstance(v, dict) and "raw_hex" in v:
                    lines.append(f"{k}: {v['raw_hex']}")
                elif isinstance(v, dict) and "error" in v:
                    lines.append(f"{k}: 错误 {v['error']}")
                else:
                    lines.append(f"{k}: {type(v).__name__}")
            self._out("\n".join(lines))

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
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       f"将把备份中的 {self._cfg('settings_table', 'length')} 字节设置表写回设备。\n这会改校准数据，可能导致异常。继续？"):
                return
            def job(cat):
                def prog(a, b): self.status(f"恢复设置表 {a}/{b} …")
                n = restore_table(cat, tb, progress=prog, cancel=self.cancel)
                self.log(f"设置表恢复完成: {n} 字节，已校验")
            self.bg(job)

        def do_restore_fram(self):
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
            if not self._require_device_identity():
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

            self.txt_term = scrolledtext.ScrolledText(f, height=20, font=("monospace", 10))
            self.txt_term.pack(fill="both", expand=True, pady=(6, 0))

        def do_ascii(self):
            cmd = self.ent_ascii.get()
            def job(cat):
                r = cat._ascii(cmd, expect=None, timeout=1.0)
                self._q_append_text(self.txt_term, f"> {cmd};\n< {hexs_ascii(r)}\n")
            self.bg(job)

        def do_hex(self):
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
