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
import weakref

from .. import i18n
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

_CONFIDENCE_KEYS = {"confirmed": "common.confirmed",
                    "inferred": "common.inferred",
                    "unknown": "common.unconfirmed"}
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
    from tkinter import ttk as _ttk, filedialog, messagebox, scrolledtext

    _tr_vars = weakref.WeakValueDictionary()

    class _TrStringVar(tk.StringVar):
        def __init__(self, master=None, value=None, name=None):
            self._i18n_key = getattr(value, "i18n_key", None)
            super().__init__(master=master, value=value, name=name)
            _tr_vars[str(self)] = self

        def set(self, value):
            self._i18n_key = getattr(value, "i18n_key", None)
            super().set(value)

    def _track_widget(cls):
        class _W(cls):
            def __init__(self, *args, **kw):
                self._i18n_key = getattr(kw.get("text"), "i18n_key", None)
                super().__init__(*args, **kw)

            def configure(self, cnf=None, **kw):
                if "text" in kw:
                    self._i18n_key = getattr(kw["text"], "i18n_key", None)
                return super().configure(cnf, **kw)
            config = configure
        return _W

    class _TtkProxy:
        Label = _track_widget(_ttk.Label)
        Button = _track_widget(_ttk.Button)
        LabelFrame = Labelframe = _track_widget(_ttk.LabelFrame)
        Checkbutton = _track_widget(_ttk.Checkbutton)

        def __getattr__(self, name):
            return getattr(_ttk, name)

    ttk = _TtkProxy()
    tk_StringVar = _TrStringVar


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
            self.detected_device_id = ""
            self.detected_version = ""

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
            self._build_menu()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.after(80, self._poll)
            if serial is None:
                self.log(i18n.tr('common.pyserial_not_detected_run_pip_install_pyserial'))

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
                         if int(value) == (int(bits) & mask)), i18n.tr('common.unknown_power_level'))

        def _ts_index_from_ui(self):
            return int(self.cmb_ts.get().strip().upper().replace("TS", ""))

        def _ts_note(self, ts):
            invalid = self._cfg("power", "ts_invalid", []) or []
            if any(int(x) == int(ts) for x in invalid):
                return i18n.tr('common.marked_invalid_in_documentation')
            return str((self._cfg("power", "ts_conditional", {}) or {}).get(str(ts)) or "")

        def _ts_label(self, ts):
            note = self._ts_note(ts)
            if not note:
                return f"TS{ts}"
            return f"TS{ts}（{note}）" if i18n.LANGUAGE == "zh_CN" else f"TS{ts} ({note})"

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

        def _scroll_tab(self, title, key=None):
            outer = ttk.Frame(self.nb, padding=6)
            outer._i18n_tab = key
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

        def _retranslate_widgets(self, root):
            for w in root.winfo_children():
                if not isinstance(w, (_ttk.Entry, tk.Entry, _ttk.Combobox)):
                    try:
                        name = str(w.cget("textvariable"))
                    except tk.TclError:
                        name = ""
                    if name:
                        var = _tr_vars.get(name)
                        if var is not None and var._i18n_key:
                            var.set(i18n.tr(var._i18n_key))
                    else:
                        key = getattr(w, "_i18n_key", None)
                        if key:
                            w.configure(text=i18n.tr(key))
                if isinstance(w, _ttk.Treeview):
                    for col, key in getattr(w, "_i18n_headings", {}).items():
                        w.heading(col, text=i18n.tr(key))
                self._retranslate_widgets(w)

        def _reload_config_texts(self):
            pid = getattr(self, "current_profile_id", "")
            self.profile_data = load_rig_profiles()
            profile = next((item for item in self.profile_data.get("profiles", [])
                            if item.get("id") == pid), None)
            if profile is None:
                return
            self.active_profile = dict(profile)
            self.cat.set_profile(self.active_profile)
            self.fram_regions = load_fram_regions(profile)
            self.service_items = load_service_items(profile, self.service_variant)
            if hasattr(self, "cmb_profile"):
                values = self._profile_names()
                self.cmb_profile.configure(values=values)
                self.cmb_profile.set(profile.get("name", profile.get("id", "")))
            self._refresh_profile_dependent_widgets(reset_inputs=False)

        def _on_language_change(self, name=None, _event=None):
            i18n.set_language(name or i18n.LANGUAGE)
            self.var_lang.set(i18n.LANGUAGE)
            self._retranslate_widgets(self)
            for slot, label in enumerate(getattr(self, "km_slot_labels", []), 1):
                label.configure(text=i18n.tr('misc.slot_0').format(slot))
            self._reload_config_texts()
            for tab in self.nb.tabs():
                key = getattr(self.nametowidget(tab), "_i18n_tab", None)
                if key:
                    self.nb.tab(tab, text=i18n.tr(key))
            values = (i18n.tr("connect.serial"), "TCP")
            self.cmb_link.configure(values=values)
            if self.cmb_link.get() != "TCP":
                self.cmb_link.set(values[0])
            self._refresh_model_banner()
            self._refresh_menu_texts()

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
                        self.log(i18n.tr('common.ui_callback_error_0').format(e))
            except queue.Empty:
                pass
            self.after(80, self._poll)

        def bg(self, fn):
            if not self.link.is_open:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.open_the_serial_port_on_the_connect_tab_first'))
                return
            if self.busy:
                messagebox.showinfo(APP_TITLE, i18n.tr('common.a_task_is_running_wait_or_click_cancel'))
                return
            self.cancel.clear()
            self.busy = True
            self.btn_cancel.configure(state="normal")
            self.var_status.set(i18n.tr("app.status.running"))

            def runner():
                try:
                    fn(self.cat)
                except Exception as e:  # noqa
                    self.log(i18n.tr('common.error_0').format(e))
                finally:
                    self.logq.put(("busy", False))
                    self.status(i18n.tr("app.status.ready"))
            threading.Thread(target=runner, daemon=True).start()

        def on_cancel(self):
            self.cancel.set()
            self.log(i18n.tr('common.cancellation_requested'))

        # ---------------- 菜单 ----------------
        def _build_menu(self):
            m = tk.Menu(self)
            hm = tk.Menu(m, tearoff=0)
            hm.add_command(label=f"Yaesu Hidden CAT {APP_VERSION}", state="disabled")
            hm.add_separator()
            lm = tk.Menu(hm, tearoff=0)
            self.var_lang = tk_StringVar(value=i18n.LANGUAGE)
            for name in i18n.LANGUAGES:
                lm.add_radiobutton(label=name, value=name, variable=self.var_lang,
                                   command=lambda n=name: self._on_language_change(n))
            hm.add_cascade(label=i18n.tr("menu.language"), menu=lm)
            self._lang_entry = hm.index("end")
            hm.add_separator()
            hm.add_command(label=i18n.tr("menu.exit"), command=self._on_close)
            self._exit_entry = hm.index("end")
            m.add_cascade(label="|||", menu=hm)
            self._menu = hm
            self.config(menu=m)

        def _refresh_menu_texts(self):
            if getattr(self, "_menu", None) is None:
                return
            self._menu.entryconfigure(self._lang_entry, label=i18n.tr("menu.language"))
            self._menu.entryconfigure(self._exit_entry, label=i18n.tr("menu.exit"))

        def _on_close(self):
            self.cancel.set()
            try:
                self.link.close()
            finally:
                self.destroy()

        # ---------------- 布局 ----------------
        def _build(self):
            top = ttk.Frame(self, padding=(6, 4))
            top.pack(fill="x")
            self.var_status = tk_StringVar(value=i18n.tr("app.status.ready"))
            ttk.Label(top, textvariable=self.var_status, foreground="#054").pack(side="left")
            self.btn_cancel = ttk.Button(top, text=i18n.tr("common.cancel"),
                                         command=self.on_cancel, state="disabled")
            self.btn_cancel.pack(side="right")

            self.var_model_info = tk_StringVar(value=i18n.tr("app.model.offline"))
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
            ttk.Label(bar, text=i18n.tr("app.command_return")).pack(side="left")
            ttk.Button(bar, text=i18n.tr("common.clear"),
                       command=self._clear_log).pack(side="right")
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
                if not isinstance(w, (_ttk.Button, _ttk.Checkbutton)):
                    continue
                key = getattr(w, "_i18n_key", None)
                tip_key = BUTTON_TIPS.get(key)
                if tip_key is None:
                    try:
                        tip_key = BUTTON_TIPS.get(str(w.cget("text")))
                    except Exception:
                        pass
                if tip_key is not None:
                    ToolTip(w, lambda widget=w, default=tip_key: i18n.tr(
                        BUTTON_TIPS.get(getattr(widget, "_i18n_key", None), default)))
            for attr, tip_key in (
                ("btn_e0", BUTTON_TIPS["misc.e0_read_0"]),
                ("btn_e8", BUTTON_TIPS["misc.e8_read_0"]),
                ("btn_spard", BUTTON_TIPS["misc.spard_read_0_b"]),
                ("btn_term_ascii", 'common.send_a_cat_text_command_terminator_appended_auto'),
                ("btn_term_hex", 'common.advanced_send_a_protocol_frame_as_raw_bytes'),
            ):
                w = getattr(self, attr, None)
                if w is not None:
                    ToolTip(w, lambda key=tip_key: i18n.tr(key))

        def _tree(self, parent, cols, headings, height):
            box = ttk.Frame(parent)
            tree = ttk.Treeview(box, columns=cols, show="headings", height=height)
            tree._i18n_headings = {}
            for c, txt, width in headings:
                if getattr(txt, "i18n_key", None):
                    tree._i18n_headings[c] = txt.i18n_key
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
                        raise CatError(i18n.tr('common.region_code_parse_failed_0').format(info.get('raw_hex', '')))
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
            lines = [i18n.tr('connect.device_version_0').format(version or i18n.tr('connect.unknown'))]
            power = profile.get("power", {}) or {}
            if state.get("region_error"):
                lines.append(i18n.tr('connect.region_read_failed_0').format(state['region_error']))
            elif state.get("region_code") is not None:
                code = state["region_code"]
                meta = (power.get("region", {}).get("codes", {}) or {}).get(f"0x{code:04X}", {})
                self._show_region_state(code, meta)
                lines.append(i18n.tr('connect.region_0').format(self._region_label(code, meta)))
            elif state.get("cfg_pair"):
                b0, b1 = state["cfg_pair"]
                self._render_cfg(b0, b1)
                lines.append(i18n.tr('connect.config_pair_0x_0_0x_1').format(format(b0, '02X'), format(b1, '02X')))
            if state.get("class"):
                self._render_class_values(state["class"])
                items = (power.get("class_flags") or {}).get("items") or []
                names = [str(i.get("name")) for i in items
                         if state["class"].get(str(i.get("id") or i.get("name")))]
                lines.append(i18n.tr('connect.power_level') + ("、".join(names) if names else i18n.tr('connect.not_set')))
            self._out("\n".join(lines))

        # ---------------- Tab: 连接 ----------------
        def _tab_connect(self):
            f = ttk.Frame(self.nb, padding=10)
            f._i18n_tab = "tab.connect"
            self.nb.add(f, text=i18n.tr("tab.connect"))
            model_row = ttk.Frame(f)
            model_row.pack(fill="x", pady=4)
            ttk.Label(model_row, text=i18n.tr("connect.model")).pack(side="left")
            self.cmb_profile = ttk.Combobox(
                model_row, width=40, state="readonly",
                values=self._profile_names())
            self.cmb_profile.pack(side="left", padx=4)
            if self.cmb_profile["values"]:
                self.cmb_profile.set(self.cmb_profile["values"][0])
            self.cmb_profile.bind("<<ComboboxSelected>>", self.on_profile_change)
            row = ttk.Frame(f)
            row.pack(fill="x", pady=4)
            ttk.Label(row, text=i18n.tr("connect.mode")).pack(side="left")
            self.cmb_link = ttk.Combobox(row, width=8, state="readonly", values=(i18n.tr("connect.serial"), "TCP"))
            self.cmb_link.set(i18n.tr("connect.serial"))
            self.cmb_link.pack(side="left", padx=4)
            self.cmb_link.bind("<<ComboboxSelected>>", self._on_link_mode)

            # 端口与 TCP 端点共用一个位置，由“连接方式”决定显示哪一个。
            link_io = ttk.Frame(row)
            link_io.pack(side="left", fill="x", expand=True)
            self.port_box = ttk.Frame(link_io)
            ttk.Label(self.port_box, text=i18n.tr("connect.port")).pack(side="left", padx=(8, 2))
            self.cmb_port = ttk.Combobox(self.port_box, width=22)
            self.cmb_port.pack(side="left", padx=4)
            ttk.Button(self.port_box, text=i18n.tr("connect.refresh"), command=self.refresh_ports).pack(side="left")
            self.tcp_box = ttk.Frame(link_io)
            ttk.Label(self.tcp_box, text=i18n.tr("connect.tcp_endpoint")).pack(side="left", padx=(8, 2))
            self.ent_tcp = ttk.Entry(self.tcp_box, width=22)
            self.ent_tcp.insert(0, "127.0.0.1:2000")
            self.ent_tcp.pack(side="left", padx=4)

            row2 = ttk.Frame(f)
            row2.pack(fill="x", pady=4)
            ttk.Label(row2, text=i18n.tr("connect.baud")).pack(side="left")
            self.cmb_baud = ttk.Combobox(row2, width=10, values=("4800", "9600", "19200", "38400", "57600", "115200"),
                                         state="readonly")
            initial_baud = self._cfg("serial", "baud_default")
            self.cmb_baud.set(str(initial_baud) if initial_baud in (4800, 9600, 19200, 38400, 57600, 115200) else "")
            self.cmb_baud.pack(side="left", padx=4)
            ttk.Label(row2, text=i18n.tr("connect.stopbits")).pack(side="left", padx=(10, 2))
            self.cmb_stopbits = ttk.Combobox(row2, width=4, values=("1", "2"), state="readonly")
            initial_stopbits = self._cfg("serial", "stop_bits")
            self.cmb_stopbits.set(str(initial_stopbits) if initial_stopbits in (1, 2) else "")
            self.cmb_stopbits.pack(side="left", padx=4)
            ttk.Label(row2, text=i18n.tr("connect.flow")).pack(side="left", padx=(10, 2))
            self.cmb_flow = ttk.Combobox(row2, width=8, state="readonly",
                                         values=("none", "rtscts", "xonxoff", "dsrdtr"))
            flow_default = self._cfg("serial", "flow_control_mode", "none")
            self.cmb_flow.set(str(flow_default))
            self.cmb_flow.pack(side="left", padx=4)
            self.btn_open = ttk.Button(row2, text=i18n.tr("connect.open"), command=self.toggle_open)
            self.btn_open.pack(side="left", padx=10)

            ttk.Label(f, foreground="#555", justify="left", text=(
                i18n.tr("connect.hint")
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
                self.btn_open.configure(text=i18n.tr("connect.open"))
                self.status(i18n.tr("app.status.closed"))
                self._reset_read_state()
                self.log(i18n.tr("connect.closed_log") + (i18n.tr("connect.closed_ai") if restored_ai else ""))
            else:
                tcp = self.cmb_link.get() == "TCP"
                target = self.ent_tcp.get().strip() if tcp else self.cmb_port.get().strip()
                if not target:
                    messagebox.showwarning(APP_TITLE, i18n.tr("connect.need_tcp" if tcp else "connect.need_port"))
                    return
                try:
                    if not self.cmb_baud.get().strip():
                        raise ValueError(i18n.tr("connect.no_baud"))
                    if not self.cmb_stopbits.get().strip():
                        raise ValueError(i18n.tr("connect.no_stopbits"))
                    stopbits = int(self.cmb_stopbits.get())
                    serial_cfg = self._profile_cfg().get("serial", {})
                    data_bits = serial_cfg.get("data_bits")
                    parity = serial_cfg.get("parity")
                    flow_mode = self.cmb_flow.get().strip().lower()
                    self.link.open(
                        target, int(self.cmb_baud.get()), stopbits=stopbits,
                        bytesize=int(data_bits), parity=str(parity),
                        flow_control_mode=str(flow_mode), tcp=tcp)
                    self.btn_open.configure(text=i18n.tr("connect.close"))
                    desc = self.link.describe()
                    self.status(i18n.tr("app.status.opened").format(target=desc))
                    self.log(i18n.tr("connect.opened_log").format(target=desc))
                    self._refresh_model_banner()
                    self.bg(self._probe_connected_rig)
                except Exception as e:
                    messagebox.showerror(APP_TITLE, i18n.tr("connect.open_failed").format(error=e))

        def _probe_connected_rig(self, cat):
            profile = self._profile_cfg()
            try:
                cat.prepare_serial_session()
            except Exception as exc:
                self.log(i18n.tr("connect.ai_check").format(error=exc))
            try:
                rid = cat.id_read()
                id_text = rid.decode("latin-1", "replace").strip() or hexs_ascii(rid)
            except Exception as exc:
                return self._abort_connect(i18n.tr("connect.id_failed").format(error=exc))
            matched = self._match_profile(id_text)
            if not matched:
                return self._abort_connect(i18n.tr("connect.id_not_found").format(device=id_text or i18n.tr("connect.id_no_reply")))
            self.ui(lambda value=id_text: self._set_detected_identity(device_id=value))
            if matched.get("id") != self.current_profile_id:
                cat.set_profile(matched)
                self.ui(lambda p=matched: self._apply_detected_profile(p))
                profile = matched
            try:
                version_text = cat.ve().decode("latin-1", "replace").strip()
            except Exception:
                version_text = i18n.tr("app.unknown")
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
                self.btn_open.configure(text=i18n.tr("connect.open"))
                self._reset_read_state()
                messagebox.showerror(APP_TITLE, message + i18n.tr("connect.disconnected_suffix"))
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
            self.log(i18n.tr("connect.auto_profile").format(model=p.get("name", p.get("id"))))

        def _set_detected_identity(self, device_id=None, version=None):
            if device_id is not None:
                self.detected_device_id = device_id
            if version is not None:
                self.detected_version = version
            self._refresh_model_banner()

        def _reset_read_state(self):
            self.cfg_pair = None
            self.detected_device_id = ""
            self.detected_version = ""
            for name, text in (("var_cfg_raw", i18n.tr('common.device_settings_not_read_yet')),
                               ("var_cfg_ts", i18n.tr('common.band_combination')),
                               ("var_cfg_pwr", i18n.tr('common.power_level')),
                               ("var_cfg_exp", i18n.tr('common.extended_bands')),
                               ("var_cfg_byte", i18n.tr('common.fram_7_write_bytes')),
                               ("var_range", i18n.tr('common.band_range_preview')),
                               ("var_region_info", i18n.tr('common.region_not_read')),
                               ("var_class_info", i18n.tr('common.power_level_not_read'))):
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
            f = self._scroll_tab(i18n.tr("tab.misc"), "tab.misc")

            def group(title):
                box = ttk.LabelFrame(f, text=title)
                box.pack(fill="x", pady=3)
                row = ttk.Frame(box)
                row.pack(fill="x", padx=6, pady=4)
                return row

            btn, lbl, entry = self._btn, self._lbl, self._entry

            # --- 设备标识 / 维护数据 ---
            row = group(i18n.tr('misc.device_identity_maintenance_data_ve_id_fd'))
            btn(row, i18n.tr('misc.read_device_version'), self.do_ve)
            btn(row, i18n.tr('misc.read_device_identity'), self.do_id_read, 18)
            lbl(row, i18n.tr('misc.maintenance_data_channel'))
            self.cmb_fd = ttk.Combobox(row, width=4, values=("0", "1", "2"), state="readonly")
            self.cmb_fd.set("0")
            self.cmb_fd.pack(side="left", padx=4)
            self.btn_fd_read = btn(row, i18n.tr('misc.read_maintenance_data'), self.do_fd_read, 16)

            row = group(i18n.tr('misc.maintenance_data_write_fd'))
            lbl(row, i18n.tr('misc.fd_write_value_8_hex'))
            self.ent_fd = entry(row, 12)
            self.btn_fd_write = btn(row, i18n.tr('misc.write_maintenance_data_advanced'), self.do_fd_write, 20)

            # --- CW 消息存储（KM：5 个独立槽，每槽 ≤50 字符） ---
            cw_box = ttk.LabelFrame(f, text=i18n.tr('misc.cw_message_storage_km_multi_slot'))
            cw_box.pack(fill="x", pady=3)
            cw_grid = ttk.Frame(cw_box)
            cw_grid.pack(fill="x", padx=6, pady=4)
            self.km_entries = []
            self.km_slot_labels = []
            for slot in range(1, 6):
                slot_label = ttk.Label(cw_grid, text=i18n.tr('misc.slot_0').format(slot), width=6)
                slot_label.grid(row=slot - 1, column=0, sticky="w", pady=1)
                self.km_slot_labels.append(slot_label)
                e = ttk.Entry(cw_grid, width=64)
                e.grid(row=slot - 1, column=1, sticky="we", padx=(2, 6), pady=1)
                self.km_entries.append(e)
            cw_grid.columnconfigure(1, weight=1)
            cw_btns = ttk.Frame(cw_box)
            cw_btns.pack(fill="x", padx=6, pady=(0, 4))
            self.btn_km_read = self._btn(cw_btns, i18n.tr('misc.read_all_slots'), self.do_km_read_all, width=14)
            ttk.Label(cw_btns, text=i18n.tr('misc.slot')).pack(side="left", padx=(8, 2))
            self.cmb_km_slot = ttk.Combobox(cw_btns, width=4, state="readonly",
                                            values=tuple(str(i) for i in range(1, 6)))
            self.cmb_km_slot.set("1")
            self.cmb_km_slot.pack(side="left")
            self.btn_km_write_selected = self._btn(cw_btns, i18n.tr('misc.write_selected_slot'), self.do_km_write_selected, width=14)
            self.btn_km_clear = self._btn(cw_btns, i18n.tr('misc.clear_selected_slot'), self.do_km_clear, width=14)
            self.btn_km_write_changed = self._btn(cw_btns, i18n.tr('misc.write_modified_slots'), self.do_km_write_changed, width=16)
            self.var_km_status = tk_StringVar(value=i18n.tr('misc.not_read_writing_empty_text_clears_the_slot'))
            ttk.Label(cw_btns, textvariable=self.var_km_status, style="Subtle.TLabel").pack(side="left", padx=8)

            # --- CW 单条文本缓冲（KT，部分机型支持） ---
            row = group(i18n.tr('misc.cw_single_text_buffer_kt'))
            self.btn_kt_read = btn(row, i18n.tr('misc.read_remaining_buffer'), self.do_kt_read, 16)
            lbl(row, i18n.tr('misc.text'))
            self.ent_kt = entry(row, 34)
            self.btn_kt_write = btn(row, i18n.tr('misc.write_single_text'), self.do_kt_write, 16)
            self.btn_kt_clear = btn(row, i18n.tr('misc.clear_single_text'), self.do_kt_clear, 16)

            # --- 频率偏移微调 / 维护触发 ---
            row = group(i18n.tr('misc.frequency_offset_trim_maintenance_trigger_eo_ek'))
            lbl(row, i18n.tr('misc.eo_parameter'))
            self.ent_eo = entry(row, 10, "0+0000")
            self.btn_eo = btn(row, i18n.tr('misc.advanced_frequency_offset_trim'), self.do_eo, 22)
            lbl(row, i18n.tr('misc.use_only_when_you_clearly_understand_the_offset_'), foreground="#555")
            self.btn_ek = btn(row, i18n.tr('misc.ek_trigger'), self.do_ek, 12)

            # --- JP / 诊断转储 ---
            row = group(i18n.tr('misc.jp_diagnostic_dump_e0_e8'))
            self.btn_jp_read_quick = btn(row, i18n.tr('misc.jp_read_current_prefix'), self.do_jp_read, 22)
            lbl(row, i18n.tr('misc.jp_value_16_bit_hex'))
            self.ent_jp_value = entry(row, 8)
            lbl(row, i18n.tr('misc.complement'))
            self.var_jp_complement = tk_StringVar(value="----")
            ttk.Label(row, textvariable=self.var_jp_complement,
                      foreground="#555").pack(side="left", padx=(0, 6))
            self.ent_jp_value.bind("<KeyRelease>", self._update_jp_complement)
            self.btn_jp_write = btn(row, i18n.tr('misc.jp_write'), self.do_jp_write, 12)
            e0_len = self._cfg("dumps", "e0_length")
            e8_len = self._cfg("dumps", "e8_length")
            self.btn_e0 = btn(row, i18n.tr('misc.e0_read_0').format(e0_len or i18n.tr('misc.not_configured')), self.do_e0, 18)
            self.btn_e8 = btn(row, i18n.tr('misc.e8_read_0').format(e8_len or i18n.tr('misc.not_configured')), self.do_e8, 18)

            # --- SP 维护帧（只读类） ---
            row = group(i18n.tr('misc.sp_maintenance_frames_read_only_spard_spm'))
            table_len = self._cfg("settings_table", "length")
            self.btn_spard = btn(row, i18n.tr('misc.spard_read_0_b').format(table_len or i18n.tr('misc.not_configured')), self.do_spard, 22)
            self.btn_spm_tr = btn(row, "SPM TR", lambda: self.do_spm("TR"), 10)
            self.btn_spm_t2 = btn(row, "SPM T2", lambda: self.do_spm("T2"), 10)

            # --- SPSDR ---
            row = group(i18n.tr('misc.spsdr_read'))
            lbl(row, "SPSDR b0/b1:")
            self.ent_spsdr0 = entry(row, 5, "00")
            self.ent_spsdr1 = entry(row, 5, "00")
            self.btn_spsdr = btn(row, i18n.tr('misc.spsdr_read_2'), self.do_spsdr, 12)

        # --- 杂项实现 ---
        def _q_show_quick(self, title, text):
            self._out(f"── {title} ──\n{text}")

        def do_ve(self):
            def job(cat):
                r = cat.ve()
                self.log(f"VE: {hexs_ascii(r)}")
                self.log(i18n.tr('common.ve_text_0').format(r.decode('latin-1')))
                self._q_show_quick("VE", f"{hexs_ascii(r)}\n{r.decode('latin-1')}")
            self.bg(job)

        def do_fd_read(self):
            x = int(self.cmb_fd.get())
            def job(cat):
                r = cat.fd_read(x)
                self._q_show_quick(i18n.tr('common.fd_read_channel_0').format(x), hexs_ascii(r))
            self.bg(job)

        def do_fd_write(self):
            h = self.ent_fd.get().strip().upper()
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.write_fd_maintenance_data_0_this_modifies_header').format(h)):
                return
            def job(cat):
                r = cat.fd_write(h)
                self._q_show_quick(i18n.tr('common.fd_write'), i18n.tr('common.0_response_1').format(h, hexs_ascii(r) if r else i18n.tr('common.none')))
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
                    self.var_km_status.set(i18n.tr('common.read_0_slots').format(len(result)))
                self.ui(show)
                self._q_show_quick(i18n.tr('common.km_read'), "\n".join(
                    (f"{s}: {t!r}" if t else i18n.tr('common.0_empty').format(s))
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
                self.log(i18n.tr('common.km_0_write_1_2').format(slot, repr(text), hexs_ascii(r) if r else i18n.tr('common.no_response')))
                def show():
                    self.km_loaded[slot] = text.upper().rstrip(" ")
                    self.var_km_status.set(i18n.tr('common.slot_0_wrote_1_characters').format(slot, len(text)))
                self.ui(show)
            self.bg(job)

        def do_km_write_changed(self):
            changed = []
            for slot in range(1, self._km_slots() + 1):
                text = self.km_entries[slot - 1].get()
                if text.upper().rstrip(" ") != self.km_loaded.get(slot, ""):
                    changed.append((slot, text))
            if not changed:
                self.var_km_status.set(i18n.tr('common.no_modified_slots'))
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.the_following_cw_slots_will_be_written') +
                    "\n".join(i18n.tr('common.slot_0_1').format(s, repr(t)) for s, t in changed) +
                    i18n.tr('common.empty_text_clears_the_slot_continue')):
                return
            def job(cat):
                for slot, text in changed:
                    r = cat.km_write(slot, text or "}")
                    self.log(i18n.tr('common.km_0_write_1_2').format(slot, repr(text), hexs_ascii(r) if r else i18n.tr('common.no_response')))
                def show():
                    for slot, text in changed:
                        self.km_loaded[slot] = text.upper().rstrip(" ")
                    self.var_km_status.set(i18n.tr('common.wrote_0_slots').format(len(changed)))
                self.ui(show)
            self.bg(job)

        def do_km_clear(self):
            slot = self._km_selected()
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.clear_cw_slot_0').format(slot)):
                return
            def job(cat):
                r = cat.km_write(slot, "}")
                self.log(i18n.tr('common.km_0_clear_1').format(slot, hexs_ascii(r) if r else i18n.tr('common.no_response')))
                def show():
                    self._km_set_row(slot, "")
                    self.km_loaded[slot] = ""
                    self.var_km_status.set(i18n.tr('common.slot_0_cleared').format(slot))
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
                    text += i18n.tr('common.remaining_0_characters').format(remaining)
                self._q_show_quick(i18n.tr('common.kt_read_remaining'), text)
            self.bg(job)

        def do_kt_write(self):
            t = self.ent_kt.get()
            def job(cat):
                r = cat.kt_write(t)
                self._q_show_quick(i18n.tr('common.kt_write'), i18n.tr('common.0_response_1').format(repr(t), hexs_ascii(r) if r else i18n.tr('common.none')))
            self.bg(job)

        def do_kt_clear(self):
            def job(cat):
                r = cat.kt_clear()
                self._q_show_quick(i18n.tr('common.kt_clear'), i18n.tr('common.response_0').format(hexs_ascii(r) if r else i18n.tr('common.none')))
            self.bg(job)

        def do_ek(self):
            def job(cat):
                r = cat.ek()
                self._q_show_quick("EK", i18n.tr('common.response_0').format(hexs_ascii(r) if r else i18n.tr('common.none')))
            self.bg(job)

        def do_eo(self):
            s = self.ent_eo.get().strip()
            if len(s) != 6 or s[0] not in "012" or s[1] not in "+-" \
               or s[2] not in "012" or not s[3:].isdigit():
                messagebox.showwarning(APP_TITLE, i18n.tr('common.eo_parameters_look_like_0_0123'))
                return
            def job(cat):
                r = cat.eo(int(s[0]), s[1], int(s[2]), int(s[3:]))
                self._q_show_quick("EO", i18n.tr('common.0_response_1').format(s, hexs_ascii(r) if r else i18n.tr('common.none')))
            self.bg(job)

        def _update_jp_complement(self, _event=None):
            try:
                v = int(self.ent_jp_value.get().strip(), 16)
                if not 0 <= v <= 0xFFFF:
                    raise ValueError
                self.var_jp_complement.set(i18n.tr('common.complement_0').format(format(v ^ 0xFFFF, '04X')))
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
            self.log(i18n.tr('common.jp_read_back_0x_0_complement_1').format(v_hex or '?', w_hex or '?'))

        def do_jp_read(self):
            def job(cat):
                r = cat.jp_read()
                info = cat.parse_jp(r)
                self._q_show_quick(i18n.tr('common.jp_read'), hexs_ascii(r))
                self.ui(lambda: self._show_jp_state(info))
            self.bg(job)

        def do_jp_write(self):
            if not self._cap("jp_write"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.jp_write_is_not_enabled_in_this_model_profile'))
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.jp_value_must_be_1_4_hexadecimal_digits_0_ffff'))
                return
            if not self._require_device_identity():
                return
            model = self._cfg("power", "model")
            warning = (i18n.tr('common.writing_the_region_code_rebuilds_region_settings') if model == "region"
                       else i18n.tr('common.jp_writes_the_startup_parameter_area_reboot_afte'))
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.write_jp_0x_0_complement_0x_1_2').format(format(v, '04X'), format(v ^ 0xFFFF, '04X'), warning)):
                return
            def job(cat):
                r = cat.jp_write(h)
                self.log(i18n.tr('common.jp_write_0_response_1').format(h, hexs_ascii(r) if r else i18n.tr('common.none')))
                try:
                    back = cat.jp_read()
                except Exception as exc:
                    self._out(i18n.tr('common.wrote_0x_0_read_back_failed_the_device_may_be_re').format(format(v, '04X'), exc))
                    return
                info = cat.parse_jp(back)
                actual = str(info.get("v_hex", "")).upper()
                def show():
                    self._q_show_quick(i18n.tr('misc.jp_write'), i18n.tr('common.wrote_0x_0_read_back_0x_1').format(format(v, '04X'), actual or '?'))
                    self._show_jp_state(info)
                    if not actual:
                        self._out(i18n.tr('common.jp_read_back_returned_no_valid_data'))
                        return
                    try:
                        if int(actual, 16) != v:
                            self._out(i18n.tr('common.read_back_value_0x_0_differs_from_written_0x_1_m').format(actual, format(v, '04X')))
                    except ValueError:
                        pass
                self.ui(show)
            self.bg(job)

        def do_e0(self):
            def job(cat):
                r = cat.e0()
                self._q_show_quick("E0", i18n.tr('common.0_bytes_1').format(len(r), hexs_ascii(r)))
            self.bg(job)

        def do_e8(self):
            def job(cat):
                self.status(i18n.tr('common.reading_e8_dump'))
                r = cat.e8()
                self._q_show_quick("E8", i18n.tr('common.0_bytes_first_256_1').format(len(r), hexs_ascii(r[:256])))
            self.bg(job)

        def do_spard(self):
            def job(cat):
                r = cat.spa_rd()
                self._q_show_quick("SPARD", i18n.tr('common.0_bytes_first_256_1').format(len(r), hexs_ascii(r[:256])))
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.spsdr_b0_b1_must_be_0x00_0xff')); return
            def job(cat):
                r = cat.spsdr(b0, b1)
                self._q_show_quick("SPSDR", f"b0={b0:02X} b1={b1:02X}\n{hexs_ascii(r)}")
            self.bg(job)

        # ---------------- Tab: 功率 / 频段 ----------------
        def _tab_power(self):
            f = self._scroll_tab(i18n.tr("tab.power"), "tab.power")

            # --- 地区 / 频段（区域码机型） ---
            self.region_box = ttk.LabelFrame(f, text=i18n.tr('power.region_bands'))
            self.region_box.pack(fill="x", pady=4)
            rr = ttk.Frame(self.region_box); rr.pack(fill="x", padx=6, pady=4)
            self.btn_region_read = self._btn(rr, i18n.tr('power.read_region_bands'), self.do_region_read)
            ttk.Label(rr, text=i18n.tr('power.region')).pack(side="left", padx=(8, 2))
            self.cmb_region = ttk.Combobox(rr, width=34, state="readonly")
            self.cmb_region.pack(side="left", padx=4)
            self.btn_region_write = self._btn(rr, i18n.tr('power.write_region_reboots'), self.do_region_write)
            self.var_region_info = tk_StringVar(value=i18n.tr('common.region_not_read'))
            ttk.Label(self.region_box, textvariable=self.var_region_info, foreground="#555",
                      justify="left", wraplength=980).pack(anchor="w", padx=8, pady=(0, 4))
            self.region_tree_box, self.region_tree = self._tree(
                self.region_box, ("code", "name", "power", "bands"),
                (("code", i18n.tr('power.region_code'), 90), ("name", i18n.tr('power.name'), 120),
                 ("power", i18n.tr('power.power_limit_w'), 330), ("bands", i18n.tr('power.tx_bands_mhz'), 620)), 8)
            self.region_tree_box.pack(fill="x", padx=6, pady=(0, 4))
            self._fill_region_table()
            self.region_tree.bind("<<TreeviewSelect>>", self._region_table_pick)
            self.region_tree.bind("<Double-1>", lambda _e: self.do_region_write())
            ttk.Label(self.region_box,
                      text=i18n.tr('power.selecting_a_table_row_fills_in_the_region_code_a'),
                      foreground="#777", wraplength=980, justify="left").pack(
                          anchor="w", padx=8, pady=(0, 4))
            self.var_region_fifty = tk_StringVar(value=i18n.tr('power.50_w_regions_not_read'))
            ttk.Label(self.region_box, textvariable=self.var_region_fifty,
                      foreground="#555", wraplength=980, justify="left").pack(
                          anchor="w", padx=8, pady=(0, 4))
            self.var_region_note = tk_StringVar(value="")
            ttk.Label(self.region_box, textvariable=self.var_region_note, foreground="#777",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 4))

            # --- 功率等级（profile.power.class_flags；未配置则不显示） ---
            self.class_holder = ttk.Frame(f)
            self.class_holder.pack(fill="x")
            self.class_box = ttk.LabelFrame(self.class_holder, text=i18n.tr('power.power_level'))
            crow = ttk.Frame(self.class_box); crow.pack(fill="x", padx=6, pady=4)
            self.btn_class_read = self._btn(crow, i18n.tr('power.read_flags'), self.do_class_read)
            ttk.Label(crow, text=i18n.tr('power.level')).pack(side="left", padx=(8, 2))
            self.cmb_class = ttk.Combobox(crow, width=18, state="readonly")
            self.cmb_class.pack(side="left", padx=4)
            self.btn_class_write = self._btn(crow, i18n.tr('power.write_level'), self.do_class_write)
            self.var_class_info = tk_StringVar(value=i18n.tr('common.power_level_not_read'))
            ttk.Label(self.class_box, textvariable=self.var_class_info, foreground="#555",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 2))
            self.var_class_note = tk_StringVar(value="")
            ttk.Label(self.class_box, textvariable=self.var_class_note, foreground="#777",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 4))

            # --- 配置字节（位域机型） ---
            box = ttk.LabelFrame(f, text=i18n.tr('power.power_and_frequency_settings'))
            self.power_cfg_box = box
            box.pack(fill="x", pady=4)
            row = ttk.Frame(box); row.pack(fill="x", padx=6, pady=4)
            self.btn_cfg_read = self._btn(row, i18n.tr('power.read_config'), self.do_cfg_read)
            self.var_cfg_raw = tk_StringVar(value=i18n.tr('common.device_settings_not_read_yet'))
            ttk.Label(row, textvariable=self.var_cfg_raw).pack(side="left", padx=10)
            self.var_cfg_ts = tk_StringVar(value="TS：--")
            self.var_cfg_pwr = tk_StringVar(value=i18n.tr('common.power_level'))
            self.var_cfg_exp = tk_StringVar(value=i18n.tr('common.extended_bands'))
            for v in (self.var_cfg_ts, self.var_cfg_pwr, self.var_cfg_exp):
                ttk.Label(row, textvariable=v, foreground="#054").pack(side="left", padx=8)

            row2 = ttk.Frame(box); row2.pack(fill="x", padx=6, pady=4)
            ttk.Label(row2, text=i18n.tr('power.power_level_2')).pack(side="left")
            levels = self._cfg("power", "levels", {})
            level_values = ("-",) + tuple(str(label) for label in levels.keys())
            self.cmb_pwr = ttk.Combobox(row2, width=10, state="readonly", values=level_values)
            self.cmb_pwr.set("-")
            self.cmb_pwr.pack(side="left", padx=4)
            self.cmb_pwr.bind("<<ComboboxSelected>>", self._update_pwr_byte_preview)

            ttk.Label(row2, text=i18n.tr('power.band_combination')).pack(side="left", padx=(12, 2))
            ts_tables = self._cfg("power", "ts_tables", {})
            ts_values = tuple(self._ts_ui_value(i) for i in sorted(int(k) for k in ts_tables))
            self.cmb_ts = ttk.Combobox(row2, width=23, state="readonly", values=("-",) + ts_values)
            if ts_values:
                self.cmb_ts.set("-")
            else:
                self.cmb_ts.set(i18n.tr('power.no_band_combination_configured_for_this_model'))
                self.cmb_ts.configure(state="disabled")
            self.cmb_ts.pack(side="left", padx=4)
            self.cmb_ts.bind("<<ComboboxSelected>>", self._on_ts_changed)
            self.var_exp = tk.BooleanVar(value=False)
            ts_enabled = self._cap("ts_exp_write")
            self.chk_exp = ttk.Checkbutton(row2, text=i18n.tr('power.exp_extended_bands'),
                                           variable=self.var_exp, command=self._on_ts_changed,
                                           state=("normal" if ts_enabled else "disabled"))
            self.chk_exp.pack(side="left", padx=8)
            self.btn_cfg_write = ttk.Button(row2, text=i18n.tr('power.write_power_bands'), command=self.do_cfg_write,
                                            state=("normal" if ts_enabled else "disabled"))
            self.btn_cfg_write.pack(side="left", padx=4)

            self.var_range = tk_StringVar(value=i18n.tr('common.band_range_preview'))
            ttk.Label(box, textvariable=self.var_range, foreground="#555",
                      wraplength=980, justify="left").pack(anchor="w", padx=8, pady=(0, 3))
            self._update_ts_preview()

            row4 = ttk.Frame(box); row4.pack(fill="x", padx=6, pady=(0, 4))
            self.var_cfg_byte = tk_StringVar(value=i18n.tr('common.fram_7_write_bytes'))
            ttk.Label(row4, textvariable=self.var_cfg_byte, font=("Consolas", 11, "bold"),
                      foreground=THEME["accent"]).pack(side="left")
            ttk.Label(row4, text=i18n.tr('power.hex_binary_preview_does_not_write_the_device'),
                      foreground="#777").pack(side="left", padx=8)
            self._update_pwr_byte_preview()

            self.power_anchor = ttk.Frame(f)
            self.power_anchor.pack(fill="x")

        def _region_cfg(self):
            value = self._cfg("power", "region", {}) or {}
            return value if isinstance(value, dict) else {}

        def _region_label(self, code, meta=None):
            meta = meta or (self._region_cfg().get("codes", {}) or {}).get(f"0x{int(code):04X}", {})
            return f"0x{int(code):04X}  {meta.get('name', i18n.tr('power.unconfirmed'))}"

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
            fifty = []
            for key, meta in sorted((cfg.get("codes") or {}).items(),
                                    key=lambda kv: int(kv[0], 16)):
                row = meta.get("row")
                caps = rows[row] if isinstance(row, int) and 0 <= row < len(rows) else []
                bands = meta.get("bands") or []
                self.region_tree.insert("", "end", values=(
                    key, meta.get("name", i18n.tr('power.unconfirmed')), self._region_cap_text(caps),
                    self._bands_text(bands, meta.get("bands_note"))))
                if caps and caps[0] == 50:
                    fifty.append(f"{key} {meta.get('name', '')}")
            if hasattr(self, "var_region_fifty"):
                sep = "、" if i18n.LANGUAGE == "zh_CN" else ", "
                self.var_region_fifty.set(
                    i18n.tr('fram.50_w_regions') + (sep.join(fifty) if fifty
                                      else i18n.tr('fram.none_row_1_cannot_be_reached_by_region_code_use_')))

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
            return text or i18n.tr('power.no_tx_table_for_this_region')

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
                i18n.tr('common.region_code_0x_0_1_tx_bands_2').format(format(code, '04X'), meta.get('name', i18n.tr('power.unconfirmed')), self._bands_text(meta.get('bands'), meta.get('bands_note'))))
            row = meta.get("row")
            rows = self._region_cfg().get("cap_rows") or []
            caps = rows[row] if isinstance(row, int) and 0 <= row < len(rows) else []
            self.log(i18n.tr('common.region_code_0x_0_1_limit_2').format(format(code, '04X'), meta.get('name', i18n.tr('power.unconfirmed')), ' / '.join(str(x) for x in caps) if caps else i18n.tr('misc.not_configured')))

        def do_region_read(self):
            if not self._region_cfg():
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_current_model_profile_has_no_region_code')); return
            def job(cat):
                code, info = cat.region_read()
                if code is None:
                    raise CatError(i18n.tr('common.region_code_parse_failed_0').format(info.get('raw_hex', '')))
                meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
                self.ui(lambda: self._show_region_state(code, meta))
            self.bg(job)

        def do_region_write(self):
            if not self._cap("jp_write"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.region_writing_is_not_enabled_in_this_model_prof')); return
            text = self.cmb_region.get().strip()
            if text in ("", "-"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.click_read_region_bands_before_selecting_a_regio')); return
            try:
                code = int(text.split()[0], 16)
            except (ValueError, IndexError):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.select_a_region_code')); return
            meta = (self._region_cfg().get("codes", {}) or {}).get(f"0x{code:04X}", {})
            dev = i18n.tr('common.dev_is_a_development_code_and_changes_the_tx_ban') if code == 0x1CB9 else ""
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.write_region_code_0_this_rebuilds_region_setting').format(self._region_label(code, meta), dev)):
                return
            def job(cat):
                cat.region_write(code)
                try:
                    back, _info = cat.region_read()
                except Exception as exc:
                    self._out(i18n.tr('common.region_code_written_to_0x_0_read_back_failed_the').format(format(code, '04X'), exc))
                    return
                actual = code if back is None else back
                meta2 = (self._region_cfg().get("codes", {}) or {}).get(f"0x{actual:04X}", {})
                def show():
                    self._show_region_state(actual, meta2)
                    if back is None:
                        self._out(i18n.tr('common.region_code_written_to_0x_0_read_back_returned_n').format(format(code, '04X')))
                    elif actual == code:
                        self._out(i18n.tr('common.region_code_written_and_read_back_confirmed_0x_0').format(format(actual, '04X'), meta2.get('name', i18n.tr('power.unconfirmed'))))
                    else:
                        self._out(i18n.tr('common.region_code_written_to_0x_0_read_back_0x_1_diffe').format(format(code, '04X'), format(actual, '04X')))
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
                    parts.append(f"{it.get('name')}={i18n.tr('power.on') if v else i18n.tr('power.off')}(0x{addr:04X}={v})")
                else:
                    parts.append(f"{it.get('name')}={v}")
                if v:
                    current.append(self._class_label(it))
            self.var_class_info.set(i18n.tr('power.power_level_2') + "   ".join(parts))
            note = str(self._class_cfg().get("note", "") or "")
            self.var_class_note.set(
                (i18n.tr('power.currently_active') + ("、".join(current) if current else i18n.tr('power.none_all_zero'))
                 + ("\n" + note if note else "")))
            if hasattr(self, "cmb_class") and current:
                self.cmb_class.set(current[0])

        def do_class_read(self):
            items = self._class_items()
            if not items:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_current_model_profile_has_no_power_levels')); return
            def job(cat):
                values = cat.class_flags_read()
                self.ui(lambda: self._render_class_values(values))
                self.log(i18n.tr('common.power_level_0').format(values))
            self.bg(job)

        def do_class_write(self):
            items = self._class_items()
            if not items:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_current_model_profile_has_no_power_levels')); return
            choice = self.cmb_class.get().strip()
            if choice in ("", "-"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.click_read_flags_before_selecting_a_level_to_wri')); return
            item_id = self._class_choice_map().get(choice)
            if not item_id:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.select_a_power_level_to_write')); return
            cfg = self._class_cfg()
            note = str(cfg.get("note", "") or "")
            item = next((it for it in items
                         if str(it.get("id") or it.get("name")) == item_id), {})
            sync = item.get("sync") or {}
            sync_text = ""
            if sync:
                sync_text = (i18n.tr('common.and_synchronously_write_submodule_0_1_2').format(sync.get('module'), sync.get('field'), sync.get('value')))
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.set_power_level_to_0_1_2').format(choice, note, sync_text)):
                return
            def job(cat):
                result = cat.class_flags_write(item_id)
                try:
                    sync_result = cat.class_flag_sync(item_id)
                except Exception as exc:  # 标志已写，同步失败要明确报告
                    sync_result = {"done": False, "error": str(exc)}
                single = self._cfg("fram", "sp_mode", "pair") == "single_byte"
                values = result
                self.log(i18n.tr('common.power_level_write_0_submodule_sync_1').format(result, sync_result))
                self.ui(lambda: self._render_class_values(values))
                msg = i18n.tr('common.power_level_written_0_1').format(choice, result)
                if single:
                    msg += i18n.tr('common.read_back_0').format(values)
                if sync_result.get("done"):
                    msg += (i18n.tr('common.synchronized_0_1_0x_2_frame_3').format(sync_result['module_name'], sync_result['field'], format(sync_result['value'], '04X'), '  '.join(sync_result['payloads'])))
                elif sync_result.get("error"):
                    msg += i18n.tr('common.submodule_sync_failed_0').format(sync_result['error'])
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
                self.var_range.set(i18n.tr('common.band_range_preview'))
                return
            note = self._ts_note(ts)
            if not ranges:
                self.var_range.set(i18n.tr('common.band_range_preview_no_band_combination_configure'))
                return
            self.var_range.set(i18n.tr('common.band_range_preview_0_mhz').format(fmt_ranges(ranges))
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
                self.var_cfg_byte.set(i18n.tr('common.fram_7_write_bytes'))
                return
            b = f"{new:08b}"
            cur = i18n.tr('common.current_0x_0').format(format(old, '02X')) if self.cfg_pair else i18n.tr('common.not_read')
            self.var_cfg_byte.set(
                i18n.tr('common.fram_7_write_bytes_0x_0_1_2_3').format(format(new, '02X'), b[:4], b[4:], cur))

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
            self.var_cfg_raw.set(i18n.tr('power.device_settings_read_config_pair_0x_0').format(format(addr, '04X')))
            if ts_mask == 0:
                self.var_cfg_ts.set(i18n.tr('power.band_combination_not_configured'))
            else:
                self.var_cfg_ts.set(i18n.tr('power.band_combination_0').format(self._ts_label(ts)))
            level_name = next((str(label) for label, value in levels.items() if int(value) == bits), i18n.tr('power.unrecognized_power_level'))
            self.var_cfg_pwr.set(i18n.tr('power.power_level_0').format(level_name))
            if exp_mask:
                mode_labels = self._cfg("power", "mode_labels", {}) or {}
                mode_text = mode_labels.get(str(mode_bits), i18n.tr('power.on_2') if exp else i18n.tr('power.off_2'))
                if mode_labels:
                    self.var_cfg_exp.set(i18n.tr('power.band_table_mode_0').format(mode_text))
                else:
                    self.var_cfg_exp.set(i18n.tr('power.extended_bands_0').format(mode_text))
            else:
                self.var_cfg_exp.set(i18n.tr('power.extended_bands_not_configured'))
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
                self.log(i18n.tr('common.power_and_frequency_settings_read'))
                self._render_cfg(b0, b1, r)
                self._out(i18n.tr('common.device_power_and_frequency_settings_read'))
            self.bg(job)

        def _need_cfg(self) -> bool:
            if self.cfg_pair is None:
                messagebox.showwarning(APP_TITLE, i18n.tr('service.click_read_config_before_previewing_or_writing'))
                return False
            return True

        def do_cfg_write(self):
            if not self._need_cfg():
                return
            can_pwr = self._cap("power_class_write")
            can_ts = self._cap("ts_exp_write")
            if not (can_pwr or can_ts):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_current_model_profile_has_no_writable_power_'))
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
                    parts.append(i18n.tr('common.power_0').format(self._power_label(bits)))
                if ts_mask:
                    parts.append(i18n.tr('common.band_0').format(self._ts_label(ts)))
                if can_ts:
                    parts.append(f"EXP {i18n.tr('power.on') if exp else i18n.tr('power.off')}")
            except Exception as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.write_fram_7_0_range_1_mhz_reboot_after_writing').format('，'.join(parts), fmt_ranges(ranges) if ranges else i18n.tr('misc.not_configured'))):
                return
            def job(cat):
                cat.write_config_pair(b0, new)
                self._render_cfg(b0, new)
                self.log(i18n.tr('common.fram_7_written_0').format('，'.join(parts)))
            self.bg(job)

        def do_service_mode(self):
            if not self._cap("service_mode"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.service_mode_command_is_not_enabled_in_this_mode'))
                return
            value = self._cfg("service_mode", "enter_value")
            if value is None:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_current_model_profile_provides_no_service_mo'))
                return
            if not self.cat.zz_prefix:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_current_model_profile_is_missing_the_zz_pref'))
                return
            command = f"ZZ{self.cat.zz_prefix}{int(value):02X};"
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.send_0_to_enter_service_mode').format(command)):
                return
            def job(cat):
                cat.zz(int(value))
                self.log(i18n.tr('common.sent_0').format(command))
                self._q_show_quick(i18n.tr('common.service_mode'), i18n.tr('common.0_no_response').format(command))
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
            model = p.get("name", p.get("id", i18n.tr("app.model.none"))) if p else i18n.tr("app.model.none")
            if p:
                model += i18n.tr("app.model.verified") if p.get("verified") else i18n.tr("app.model.unverified")
            if hasattr(self, "var_model_info"):
                device = getattr(self, 'detected_device_id', '') or i18n.tr("common.not_queried")
                version = getattr(self, 'detected_version', '') or i18n.tr("common.not_queried")
                self.var_model_info.set(i18n.tr("app.model.banner").format(
                    model=model, link=self.link.describe(), device=device, ve=version[:32]))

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
                i18n.tr("tab.misc"): on("quick_commands"),
                "FRAM": on("fram_raw_access"),
                i18n.tr("tab.service"): on("service_menu"),
                i18n.tr("tab.pe"): on("pe_calibration"),
                i18n.tr("tab.modules"): bool(self._module_cfgs()),
                i18n.tr("tab.backup"): on("full_backup") or on("fram_full_read"),
                i18n.tr("tab.power"): region or bool(power.get("levels") or power.get("ts_tables")),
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

        def _refresh_profile_dependent_widgets(self, reset_inputs: bool = True):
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
            pwr_vals = ("-",) + labels
            put("cmb_pwr", values=pwr_vals, state=("readonly" if labels and pwr_ui else "disabled"))
            if reset_inputs or self.cmb_pwr.get() not in pwr_vals:
                self.cmb_pwr.set("-")
            ts_tables = get("power", "ts_tables") or {}
            ts_labels = tuple(self._ts_ui_value(i) for i in sorted(int(k) for k in ts_tables))
            ts_vals = ("-",) + ts_labels
            put("cmb_ts", values=ts_vals,
                state=("readonly" if ts_labels and get("capabilities", "ts_exp_write") else "disabled"))
            if not ts_labels:
                self.cmb_ts.set(i18n.tr('power.no_band_combination_configured_for_this_model'))
            elif reset_inputs or self.cmb_ts.get() not in ts_vals:
                self.cmb_ts.set("-")
            put("btn_e0", text=i18n.tr('misc.e0_read_0').format(get('dumps', 'e0_length') or i18n.tr('misc.not_configured')))
            put("btn_e8", text=i18n.tr('misc.e8_read_0').format(get('dumps', 'e8_length') or i18n.tr('misc.not_configured')))
            put("btn_spard", text=i18n.tr('misc.spard_read_0_b').format(get('settings_table', 'length') or i18n.tr('misc.not_configured')))
            if hasattr(self, "bk_widgets"):
                self.bk_widgets["table"].configure(text=i18n.tr('common.settings_calibration_table_0_b').format(get('settings_table', 'length') or i18n.tr('misc.not_configured')))
                self.bk_widgets["e0"].configure(text=f"E0 ({get('dumps', 'e0_length') or i18n.tr('misc.not_configured')}B)")
                self.bk_widgets["e8"].configure(text=f"E8 ({get('dumps', 'e8_length') or i18n.tr('misc.not_configured')}B)")
            if reset_inputs:
                fill("ent_fram_s", f"{FRAM_ADDRESS_MIN:04X}")
                fill("ent_fram_e", f"{FRAM_ADDRESS_MAX:04X}")
            single = get("fram", "sp_mode") == "single_byte"
            put("lbl_fram_data", text=(i18n.tr('common.data_1_byte_hex') if single else i18n.tr('common.data_2_byte_hex')))
            put("btn_reg_read", text=(i18n.tr('common.read_1_byte') if single else i18n.tr('common.read_2_bytes')))
            put("btn_reg_write", text=(i18n.tr('common.write_1_byte') if single else i18n.tr('common.write_2_bytes')))
            if reset_inputs:
                fill("ent_data", "00" if single else "0000")
            setv("var_region_note", str(self._region_cfg().get("note", "") or ""))
            if self._class_items():
                if not self.class_box.winfo_manager():
                    self.class_box.pack(fill="x", pady=4)
                self._refresh_class_choice()
                setv("var_class_info", i18n.tr('common.power_level_not_read'))
                setv("var_class_note", str(self._class_cfg().get("note", "") or ""))
                put("cmb_class", state="readonly")
                put("btn_class_read", state="normal")
                put("btn_class_write", state="normal")
            else:
                self.class_box.pack_forget()
                setv("var_class_info", i18n.tr('common.no_power_levels_configured_for_this_model'))
                setv("var_class_note", "")
                put("cmb_class", state="disabled")
                put("btn_class_read", state="disabled")
                put("btn_class_write", state="disabled")
            if hasattr(self, "cmb_module"):
                self._refresh_modules()
            setv("var_fram_range_label",
                 i18n.tr('common.addresses_are_hexadecimal_full_range_0x_0_0x_1_2').format(format(FRAM_ADDRESS_MIN, '04X'), format(FRAM_ADDRESS_MAX, '04X'), format(FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1, ',')))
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
                                i18n.tr(_CONFIDENCE_KEYS.get(row.get("confidence", ""), row.get("confidence", ""))), "--"))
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
                self.cmb_sm_variant.set(i18n.tr('common.single_table_for_this_model'))
            self._update_sm_info()
            spn = get("service_menu", "spn") or {}
            fmt = str(spn.get("format", ""))
            if fmt in ("h8", "h8_sentinel"):
                put("btn_sm_spn_write", text=i18n.tr('common.spn_write_item_number'))
                put("btn_sm_spn_read", text=i18n.tr('common.spn_read_item_number'))
            elif fmt == "index_rw":
                put("btn_sm_spn_write", text=i18n.tr('common.spn_write_value_by_index'))
                put("btn_sm_spn_read", text=i18n.tr('common.spn_read_value_by_index'))
            else:
                put("btn_sm_spn_write", text=i18n.tr('common.spn_write'))
                put("btn_sm_spn_read", text=i18n.tr('common.spn_read'))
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
            setv("var_pe_note", i18n.tr('common.pe_parameter_address_0_a_pe_write_directly_chang').format(self._pe_addr_text()))
            region = get("power", "region") or {}
            if region:
                values = tuple(self._region_label(int(code, 16), meta)
                               for code, meta in (region.get("codes", {}) or {}).items())
                put("cmb_region", values=("-",) + values)
                self.cmb_region.set("-")
                anchor = self.power_cfg_box if self.power_cfg_box.winfo_manager() else self.power_anchor
                self.region_box.pack(fill="x", pady=4, before=anchor)
                setv("var_region_info", i18n.tr('common.region_not_read'))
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
            setv("var_km_status", i18n.tr('misc.not_read_writing_empty_text_clears_the_slot'))
            setv("var_exp", False)
            for name, text in (("var_cfg_raw", i18n.tr('common.device_settings_not_read_yet')), ("var_cfg_ts", i18n.tr('common.band_combination')),
                               ("var_cfg_pwr", i18n.tr('common.power_level')), ("var_cfg_exp", i18n.tr('common.extended_bands')),
                               ("var_cfg_byte", i18n.tr('common.fram_7_write_bytes')), ("var_range", i18n.tr('common.band_range_preview')),
                               ("var_region_info", i18n.tr('common.region_not_read'))):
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
                self.var_module_info.set(i18n.tr('modules.no_submodules_configured_for_this_model'))
                self.var_mod_gate.set("")
                for combo in (self.cmb_mod_action, self.cmb_mod_value):
                    combo.configure(values=(), state="disabled")
                    combo.set("")
                for btn in (self.btn_mod_read, self.btn_mod_send, self.btn_mod_custom):
                    btn.configure(state="disabled")
                return
            fwd = mod.get("forward") or {}
            info = [i18n.tr('modules.frame_prefix_0').format(mod.get('frame_prefix', '?'))]
            if fwd.get("command"):
                info.append(i18n.tr('modules.send_0_1_2').format(fwd.get('command'), fwd.get('direction', ''), fwd.get('key', '')))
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.select_a_submodule_item_and_value_first')); return
            value = self._mod_selected_value()
            frames = self.cat.module_field_payloads(mod, field, value)
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.write_1_2_to_submodule_0_it_will_be_forwarded_vi').format(mod.get('name'), field.get('name'), self.cmb_mod_value.get()) + "\n".join(frames) +
                    i18n.tr('common.0_continue').format(mod.get('note', ''))):
                return
            def job(cat):
                cat.module_write_field(mod, field, value)
                self.log(i18n.tr('common.submodule_0_write_1_0x_2_3').format(mod.get('id'), field.get('name'), format(value, '04X'), '  '.join(frames)))
                self._out(
                                    i18n.tr('common.sent_0_0x_1_2').format(field.get('name'), format(value, '04X'), '  '.join(frames)))
            self.bg(job)

        def do_module_read(self):
            mod = self._module_selected()
            field = self._mod_action_field()
            if not mod or not field:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.select_a_submodule_and_item_first')); return
            def job(cat):
                info = cat.module_word_read(mod, int(field.get("offset", 0) or 0))
                value = info.get("value")
                self.log(i18n.tr('common.submodule_read_0_1').format(field.get('name'), hexs_ascii(info['raw'])))
                text = f"0x{value:04X}" if value is not None else i18n.tr('common.no_response')
                self._out(
                                    i18n.tr('common.read_0_1').format(field.get('name'), text))
            self.bg(job)

        def do_module_custom(self):
            mod = self._module_selected()
            if not mod:
                messagebox.showwarning(APP_TITLE, i18n.tr('modules.no_submodules_configured_for_this_model')); return
            payload = self.ent_mod_custom.get().strip()
            if not payload:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.enter_the_command_to_forward')); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.forward_to_submodule_0_1_2').format(mod.get('name'), payload, mod.get('note', ''))):
                return
            def job(cat):
                try:
                    reply = cat.module_forward(mod, payload, expect=-1, timeout=0.8)
                except (ValueError, CatError) as exc:
                    self.log(i18n.tr('common.forward_failed_0').format(exc))
                    self._out( i18n.tr('common.forward_failed_0_2').format(exc))
                    return
                self.log(i18n.tr('common.submodule_forward_0_1').format(payload, hexs_ascii(reply) if reply else i18n.tr('common.no_response')))
                self._out(
                                    i18n.tr('common.forward_0_response_1').format(payload, hexs_ascii(reply) if reply else i18n.tr('common.none')))
            self.bg(job)

        def _tab_modules(self):
            f = ttk.Frame(self.nb, padding=10)
            f._i18n_tab = "tab.modules"
            self.nb.add(f, text=i18n.tr("tab.modules"))
            self.mod_tab = f
            self._mod_value_map = {}

            r0 = ttk.Frame(f); r0.pack(fill="x", pady=4)
            ttk.Label(r0, text=i18n.tr('modules.submodule')).pack(side="left")
            self.cmb_module = ttk.Combobox(r0, width=34, state="readonly")
            self.cmb_module.pack(side="left", padx=4)
            self.cmb_module.bind("<<ComboboxSelected>>", self._module_pick)
            self.var_module_info = tk_StringVar(value=i18n.tr('modules.no_submodule_selected'))
            ttk.Label(r0, textvariable=self.var_module_info, foreground="#555").pack(
                side="left", padx=10)
            self.var_mod_gate = tk_StringVar(value="")
            ttk.Label(f, textvariable=self.var_mod_gate, foreground="#777",
                      wraplength=980, justify="left").pack(anchor="w", padx=6)

            r1 = ttk.Frame(f); r1.pack(fill="x", pady=4)
            ttk.Label(r1, text=i18n.tr('modules.item')).pack(side="left")
            self.cmb_mod_action = ttk.Combobox(r1, width=24, state="readonly")
            self.cmb_mod_action.pack(side="left", padx=4)
            self.cmb_mod_action.bind("<<ComboboxSelected>>", self._on_mod_action)
            ttk.Label(r1, text=i18n.tr('modules.value')).pack(side="left", padx=(8, 2))
            self.cmb_mod_value = ttk.Combobox(r1, width=26, state="readonly")
            self.cmb_mod_value.pack(side="left", padx=4)
            self.btn_mod_send = ttk.Button(r1, text=i18n.tr('modules.send_to_submodule'),
                                           command=self.do_module_send)
            self.btn_mod_send.pack(side="left", padx=4)
            self.btn_mod_read = self._btn(r1, i18n.tr('modules.read_field'), self.do_module_read)

            self.mod_custom_box = ttk.LabelFrame(f, text=i18n.tr('modules.custom_command_forward_directly_to_submodule'))
            self.mod_custom_box.pack(fill="x", pady=4)
            c1 = ttk.Frame(self.mod_custom_box); c1.pack(fill="x", padx=6, pady=6)
            ttk.Label(c1, text=i18n.tr('modules.command')).pack(side="left")
            self.ent_mod_custom = ttk.Entry(c1, width=62)
            self.ent_mod_custom.pack(side="left", padx=4)
            self.btn_mod_custom = self._btn(c1, i18n.tr('modules.send_custom'), self.do_module_custom)
            ttk.Label(self.mod_custom_box,
                      text=i18n.tr('modules.enter_the_full_frame_e_g_ext3mw000100d8_the_firs'),
                      foreground="#777", wraplength=980, justify="left").pack(
                          anchor="w", padx=8, pady=(0, 4))


        # ---------------- Tab: FRAM ----------------
        def _tab_fram(self):
            f = ttk.Frame(self.nb, padding=10)
            self.nb.add(f, text="FRAM")

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            ttk.Button(top, text=i18n.tr('fram.read_range'), command=self.do_fram_read_range).pack(side="left", padx=3)
            self.btn_fram_dump_write = self._btn(top, i18n.tr('fram.write_table'), self.do_fram_write_table)
            ttk.Button(top, text=i18n.tr('fram.read_all_skip_reserved'), command=self.do_fram_read_all).pack(side="left", padx=3)
            ttk.Button(top, text=i18n.tr('fram.full_dump_including_reserved'), command=self.do_quick_backup).pack(side="left", padx=3)
            ttk.Button(top, text=i18n.tr('fram.import_ti_txt'), command=self.do_fram_import).pack(side="left", padx=3)
            ttk.Button(top, text=i18n.tr('fram.export_ti_txt'), command=self.do_fram_export).pack(side="left", padx=3)

            r = ttk.Frame(f); r.pack(fill="x", pady=3)
            ttk.Label(r, text=i18n.tr('fram.start_hex')).pack(side="left")
            self.ent_fram_s = ttk.Entry(r, width=8); self.ent_fram_s.insert(0, f"{FRAM_ADDRESS_MIN:04X}")
            self.ent_fram_s.pack(side="left", padx=4)
            ttk.Label(r, text=i18n.tr('fram.end_hex_inclusive')).pack(side="left")
            self.ent_fram_e = ttk.Entry(r, width=8); self.ent_fram_e.insert(0, f"{FRAM_ADDRESS_MAX:04X}")
            self.ent_fram_e.pack(side="left", padx=4)
            self.var_fram_range_label = tk_StringVar(
                value=i18n.tr('common.addresses_are_hexadecimal_full_range_0x_0_0x_1_2').format(format(FRAM_ADDRESS_MIN, '04X'), format(FRAM_ADDRESS_MAX, '04X'), format(FRAM_ADDRESS_MAX - FRAM_ADDRESS_MIN + 1, ',')))
            ttk.Label(r, textvariable=self.var_fram_range_label,
                      style="Subtle.TLabel").pack(side="left", padx=10)

            ops = ttk.LabelFrame(f, text=i18n.tr('fram.single_address_read_write'))
            ops.pack(fill="x", pady=3)
            g = ttk.Frame(ops); g.pack(fill="x", padx=6, pady=3)
            ttk.Label(g, text=i18n.tr('fram.fram_address_hex')).pack(side="left")
            self.ent_addr = ttk.Entry(g, width=8); self.ent_addr.insert(0, "0100")
            self.ent_addr.pack(side="left", padx=4)
            self.lbl_fram_data = ttk.Label(g, text=i18n.tr('common.data_2_byte_hex'))
            self.lbl_fram_data.pack(side="left")
            self.ent_data = ttk.Entry(g, width=10); self.ent_data.insert(0, "0000")
            self.ent_data.pack(side="left", padx=4)
            self.btn_reg_read = ttk.Button(g, text=i18n.tr('common.read_2_bytes'), command=self.do_reg_read)
            self.btn_reg_read.pack(side="left", padx=6)
            self.btn_reg_write = ttk.Button(g, text=i18n.tr('common.write_2_bytes'), command=self.do_reg_write)
            self.btn_reg_write.pack(side="left", padx=6)
            ttk.Label(g, text=i18n.tr('fram.settings_table_address_hex')).pack(side="left", padx=(14, 2))
            self.ent_taddr = ttk.Entry(g, width=8)
            table_start = self._cfg("settings_table", "start_addr")
            if table_start is not None:
                self.ent_taddr.insert(0, f"{int(table_start):04X}")
            self.ent_taddr.pack(side="left", padx=4)
            ttk.Label(g, text=i18n.tr('common.data_1_byte_hex')).pack(side="left")
            self.ent_tdata = ttk.Entry(g, width=6); self.ent_tdata.insert(0, "00")
            self.ent_tdata.pack(side="left", padx=4)
            self.btn_tab_read = self._btn(g, i18n.tr('common.read_1_byte'), self.do_tab_read)
            self.btn_tab_write = self._btn(g, i18n.tr('common.write_1_byte'), self.do_tab_write)


            left = ttk.Frame(f)
            left.pack(fill="both", expand=True, pady=4)
            head = ttk.Frame(left)
            head.pack(fill="x")
            ttk.Label(head, text=i18n.tr('fram.fram_regions_values_pending_write_only_changed_b')).pack(side="left")
            ttk.Button(head, text=i18n.tr('fram.edit_selected_region'),
                       command=self._edit_selected_fram_region).pack(side="right")
            cols = ("start", "end", "size", "name", "conf", "cur")
            tree_box, self.fram_tree = self._tree(left, cols, (
                    ("start", i18n.tr('fram.start'), 58), ("end", i18n.tr('fram.end_incl'), 58), ("size", i18n.tr('fram.size'), 48),
                    ("name", i18n.tr('fram.region'), 330), ("conf", i18n.tr('fram.confidence'), 58),
                    ("cur", i18n.tr('fram.value_preview_double_click_to_edit_the_range_pen'), 560)), 20)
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
                raise ValueError(i18n.tr('fram.0_is_not_valid_hexadecimal_1').format(name, repr(s)))

        def do_reg_read(self):
            try: addr = self._pv(self.ent_addr.get(), i18n.tr('common.address'))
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
                addr = self._pv(self.ent_addr.get(), i18n.tr('common.address'))
                d = bytes.fromhex(self.ent_data.get().replace(" ", ""))
                if len(d) != (1 if single else 2):
                    raise ValueError(i18n.tr('common.data_must_be_0_bytes').format(1 if single else 2))
            except Exception as e:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.parameter_error_0').format(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.write_external_fram_address_0x_0_1').format(format(addr, '04X'), d.hex())):
                return
            def job(cat):
                if single:
                    cat.write_fram_byte(addr, d[0])
                else:
                    cat.spw(addr, d[0], d[1])
                self.log(f"SPW {addr:04X} <- {d.hex()}")
            self.bg(job)

        def do_tab_read(self):
            try: addr = self._pv(self.ent_taddr.get(), i18n.tr('common.table_address'))
            except ValueError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            def job(cat):
                value = cat.read_fram_byte(addr)
                self.log(f"SPR {addr:04X} -> {value:02X}")
            self.bg(job)

        def do_tab_write(self):
            try:
                addr = self._pv(self.ent_taddr.get(), i18n.tr('common.table_address'))
                d = int(self.ent_tdata.get().strip(), 16)
                if not 0 <= d <= 0xFF:
                    raise ValueError(i18n.tr('common.value_must_be_0x00_0xff'))
            except Exception as e:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.parameter_error_0').format(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       i18n.tr('common.write_settings_table_0x_0_0x_1_calibration_may_b').format(format(addr, '04X'), format(d, '02X'))):
                return
            def job(cat):
                cat.write_fram_byte(addr, d)
                self.log(f"SPW {addr:04X} <- {d:02X}")
            self.bg(job)

        def _fram_tip_text(self, row, addr: int | None = None) -> str:
            start = int(row.get("start_i", 0))
            end = max(start, int(row.get("end_i", start + 1)) - 1)
            name = row.get("purpose") or row.get("name") or "—"
            values = row.get("values") or i18n.tr('fram.unconfirmed')
            evidence = row.get("evidence") or "—"
            raw_conf = row.get("confidence")
            confidence = i18n.tr(_CONFIDENCE_KEYS[raw_conf]) if raw_conf in _CONFIDENCE_KEYS else (raw_conf or i18n.tr('power.unconfirmed'))
            head = (f"0x{start:04X}–0x{end:04X}"
                    f"（{row.get('size', end - start + 1)}B）· {name}")
            if addr is not None:
                head = f"0x{addr:04X} · {head}"
            return (i18n.tr('fram.0_known_usable_values_effects_1_evidence_2_confi').format(head, values, evidence, confidence))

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
            if not detected:
                messagebox.showwarning(APP_TITLE, i18n.tr('connect.connect_the_device_and_read_the_cat_id_before_wr'))
                return False
            if expected:
                if expected not in detected:
                    messagebox.showerror(APP_TITLE,
                        i18n.tr('connect.device_id_0_does_not_match_the_current_profile_r').format(detected, expected))
                    return False
            elif not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('connect.the_current_profile_has_no_confirmed_cat_id_meas').format(detected)):
                return False
            return True

        def _fram_range(self) -> tuple[int, int]:
            s = int(self.ent_fram_s.get().strip(), 16)
            e = int(self.ent_fram_e.get().strip(), 16)
            max_addr = FRAM_ADDRESS_MAX
            min_addr = FRAM_ADDRESS_MIN
            if not min_addr <= s <= e <= max_addr:
                raise ValueError(i18n.tr('fram.require_0x_0_start_end_0x_1').format(format(min_addr, '04X'), format(max_addr, '04X')))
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
                raise ValueError(i18n.tr('fram.data_exceeds_the_fram_address_range'))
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
                text += i18n.tr('fram.0_bytes_total').format(total)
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
                messagebox.showinfo(APP_TITLE, i18n.tr('fram.select_a_fram_region_in_the_table_first'))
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
            win.title(i18n.tr('fram.edit_fram_region_0x_0_0x_1').format(format(start, '04X'), format(end, '04X')))
            win.geometry("860x620")
            win.transient(self)
            win.columnconfigure(0, weight=1)
            win.rowconfigure(1, weight=1)
            ttk.Label(win, padding=(8, 8, 8, 4), wraplength=820, justify="left", text=(
                i18n.tr('fram.region_0x_0_0x_1_2_bytes_total_each_line_is_addr').format(format(start, '04X'), format(end, '04X'), count)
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
                        raise ValueError(i18n.tr('fram.line_0_is_missing_the_address_prefix').format(lineno))
                    addr_text, bytes_text = line.split(":", 1)
                    match = _FRAM_ADDR_RE.match(addr_text.strip())
                    if not match:
                        raise ValueError(i18n.tr('fram.line_0_has_an_invalid_address_1').format(lineno, repr(addr_text.strip())))
                    addr = int(match.group(1), 16)
                    for token in bytes_text.replace(",", " ").split():
                        if token in ("--", "??"):
                            addr += 1; continue
                        token = token.rstrip("*")
                        if not _FRAM_BYTE_RE.match(token):
                            raise ValueError(i18n.tr('fram.line_0_has_invalid_bytes_1').format(lineno, repr(token)))
                        if not start <= addr <= end:
                            raise ValueError(i18n.tr('fram.line_0_address_0x_1_is_outside_the_region').format(lineno, format(addr, '04X')))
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
                self.status(i18n.tr('fram.fram_region_0x_0_0x_1_2_bytes_pending_write').format(format(start, '04X'), format(end, '04X'), changed))
                win.destroy()

            load(self.fram_new, self.fram_known, self.fram_dirty)
            btns = ttk.Frame(win, padding=8); btns.grid(row=2, column=0, sticky="ew")
            ttk.Button(btns, text=i18n.tr('fram.apply_to_pending_buffer'), command=apply).pack(side="left")
            ttk.Button(btns, text=i18n.tr('fram.reload_pending_values'),
                       command=lambda: load(self.fram_new, self.fram_known, self.fram_dirty)
                       ).pack(side="left", padx=8)
            ttk.Button(btns, text=i18n.tr('fram.load_current_device_values'),
                       command=lambda: load(self.fram_current, self.fram_known, set())
                       ).pack(side="left")
            ttk.Button(btns, text=i18n.tr('fram.cancel'), command=win.destroy).pack(side="right")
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
                                           "undocumented", "gap", i18n.tr('fram.reserved'), i18n.tr('fram.unallocated'), i18n.tr('fram.unused'))):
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
                        self.status(i18n.tr('common.reading_fram_0x_0_0x_1_2_3').format(format(a, '04X'), format(b, '04X'), x, y))
                    data = cat.read_fram(a, b, progress=prog, cancel=self.cancel, strict=True)
                    self.ui(lambda data=data, a=a: self._apply_fram_data(data, a))
                    self.log(i18n.tr('common.fram_read_complete_0x_0_0x_1_2_b').format(format(a, '04X'), format(b, '04X'), len(data)))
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
            note = (i18n.tr('common.confirmed_layout_skipping_0_b_of_reserved_area').format(format(skipped, ',')) if skipped else "")
            if not messagebox.askyesno(APP_TITLE,
                                       i18n.tr('common.will_read_fram_0x_0_0x_1_2_bytes_3_reading_may_t').format(format(FRAM_ADDRESS_MIN, '04X'), format(FRAM_ADDRESS_MAX, '04X'), format(FRAM_ADDRESS_MAX-FRAM_ADDRESS_MIN+1, ','), note)):
                return
            self._read_fram_ranges(ranges)

        def do_fram_write_table(self):
            dirty = sorted(self.fram_dirty)
            if not dirty:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.no_modified_values_in_the_table')); return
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
                    i18n.tr('common.write_back_0_bytes_1_ranges_single_byte_models_a').format(len(dirty), len(runs))):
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
                self.log(i18n.tr('common.fram_table_write_back_complete_0_bytes_1_ranges').format(len(dirty), len(runs)))
            self.bg(job)

        def do_quick_backup(self):
            path = _system_file(
                True,
                defaultextension=".txt",
                initialfile="fram_full.txt",
                filetypes=[("TI-TXT", "*.txt"), (i18n.tr('common.all'), "*.*")])
            if not path:
                return
            def job(cat):
                def prog(a, b): self.status(i18n.tr('common.backing_up_fram_0_1').format(a, b))
                start, end = FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX
                data = cat.read_fram(start, end, progress=prog, cancel=self.cancel, strict=True)
                known = bytearray(b"\x01" * len(data))
                save_bytes(path, pack_fram_ti_txt(known, bytearray(data)).encode("ascii"))
                self.ui(lambda: self._apply_fram_data(data, start))
                self.log(i18n.tr('common.full_fram_dump_0_1_2_b_ti_txt_3').format(format(start, '04X'), format(end, '04X'), len(data), path))
            self.bg(job)

        def do_fram_export(self):
            if not any(self.fram_known):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.no_data_to_export')); return
            text = pack_fram_ti_txt(self.fram_known, self.fram_new)
            runs = sum(1 for i, flag in enumerate(self.fram_known)
                       if flag and (i == 0 or not self.fram_known[i - 1]))
            path = _system_file(True, defaultextension=".txt",
                                initialfile="fram_ranges.txt",
                                filetypes=[("TI-TXT", "*.txt"), (i18n.tr('common.all'), "*.*")])
            if not path:
                return
            save_bytes(path, text.encode("ascii"))
            self.log(i18n.tr('common.fram_exported_0_1_segments_2_b_ti_txt').format(path, runs, sum(self.fram_known)))

        def do_fram_import(self):
            path = _system_file(False, filetypes=[("TI-TXT", "*.txt"),
                                                  (i18n.tr('common.legacy_binary'), "*.bin"), (i18n.tr('common.all'), "*.*")])
            if not path:
                return
            try:
                blob = load_bytes(path)
                if not blob:
                    raise ValueError(i18n.tr('common.file_is_empty'))
                head = blob[len(b"\xef\xbb\xbf"):] if blob.startswith(b"\xef\xbb\xbf") else blob
                if head.lstrip()[:1] == b"@":
                    runs = parse_fram_ti_txt(blob.decode("utf-8-sig"))
                else:
                    if len(blob) > FRAM_ADDRESS_MAX + 1:
                        raise ValueError(i18n.tr('common.file_exceeds_the_fram_address_range'))
                    runs = [(FRAM_ADDRESS_MIN, blob)]
                for addr, data in runs:
                    self._apply_fram_data(data, addr, dirty=True)
                first = min(addr for addr, _ in runs)
                last = max(addr + len(data) - 1 for addr, data in runs)
                self.ent_fram_s.delete(0, "end")
                self.ent_fram_s.insert(0, f"{first:04X}")
                self.ent_fram_e.delete(0, "end")
                self.ent_fram_e.insert(0, f"{last:04X}")
                self.log(i18n.tr('common.imported_0_1_segments_2_b').format(path, len(runs), sum(len(d) for _, d in runs)))
            except Exception as ex:
                messagebox.showerror(APP_TITLE, i18n.tr('common.import_failed_0').format(ex))

        def _tab_service(self):
            f = ttk.Frame(self.nb, padding=10)
            f._i18n_tab = "tab.service"
            self.nb.add(f, text=i18n.tr("tab.service"))

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            self.btn_sm_read_all = self._btn(top, i18n.tr('service.read_full_table_spr'), self.do_sm_read_all)
            self.btn_sm_spard = self._btn(top, i18n.tr('service.spard_full_table'), self.do_sm_spard)
            self.btn_sm_read_sel = self._btn(top, i18n.tr('service.read_selected_item'), self.do_sm_read_selected)
            self.btn_sm_write_sel = self._btn(top, i18n.tr('service.write_selected_item_fram_value'), self.do_sm_write_selected)
            self.btn_sm_spn_write = self._btn(top, i18n.tr('common.spn_write'), self.do_sm_spn_write)
            self.btn_sm_spn_read = self._btn(top, i18n.tr('common.spn_read'), self.do_sm_spn_read)
            self.var_sm_spn_save = tk.BooleanVar(value=False)
            self.chk_sm_spn_save = ttk.Checkbutton(top, text=i18n.tr('service.save_after_spn_write'),
                                                   variable=self.var_sm_spn_save)
            self.chk_sm_spn_save.pack(side="left", padx=6)
            self.btn_sm_spaet = self._btn(top, i18n.tr('service.spaet_apply_special_item'), self.do_sm_spaet)
            self.btn_sm_spawe = self._btn(top, i18n.tr('service.spawe_write_enable'), self.do_sm_spawe)
            self.btn_sm_spacl = self._btn(top, i18n.tr('service.spacl_clear'), self.do_sm_spacl)
            self.btn_sm_service = self._btn(top, i18n.tr('service.service_mode_entry'), self.do_service_mode)

            info = ttk.Frame(f); info.pack(fill="x", pady=(2, 3))
            ttk.Label(info, text=i18n.tr('service.service_menu_table')).pack(side="left", padx=(3, 4))
            self.cmb_sm_variant = ttk.Combobox(info, width=26, state="readonly")
            self.cmb_sm_variant.pack(side="left")
            self.cmb_sm_variant.bind("<<ComboboxSelected>>", self.on_sm_variant_change)
            self.var_sm_model = tk_StringVar(value="")
            ttk.Label(info, textvariable=self.var_sm_model, style="Subtle.TLabel",
                      wraplength=820, justify="left").pack(side="left", padx=10)

            # 服务菜单列：序号 / 标签 / 频段 / FRAM 地址 / 当前值 / 新值
            cols = ("n", "label", "band", "item", "cur", "new")
            tree_box, self.sm_tree = self._tree(f, cols, (
                    ("n", "N", 55), ("label", i18n.tr('service.label_firmware_ascii'), 380),
                    ("band", i18n.tr('service.band_mhz'), 82), ("item", "FRAM", 90),
                    ("cur", i18n.tr('service.current'), 55), ("new", i18n.tr('service.new_value'), 55)), 14)
            tree_box.pack(fill="both", expand=True, pady=3)
            self.sm_tree.bind("<<TreeviewSelect>>", self.on_sm_select)
            self._refresh_service_tree()

            sel = ttk.LabelFrame(f, text=i18n.tr('service.selected_item_edit_read_write_fram_0x000a_n_dire'))
            sel.pack(fill="x", pady=3)
            r1 = ttk.Frame(sel); r1.pack(fill="x", padx=6, pady=3)
            ttk.Label(r1, text="N:").pack(side="left")
            self.ent_sm_n = ttk.Entry(r1, width=6); self.ent_sm_n.pack(side="left", padx=4)
            ttk.Label(r1, text=i18n.tr('service.label')).pack(side="left")
            self.ent_sm_label = ttk.Entry(r1, width=32); self.ent_sm_label.pack(side="left", padx=4)
            ttk.Label(r1, text=i18n.tr('service.band')).pack(side="left")
            self.ent_sm_band = ttk.Entry(r1, width=8); self.ent_sm_band.pack(side="left", padx=4)
            ttk.Label(r1, text="FRAM:").pack(side="left")
            self.ent_sm_addr = ttk.Entry(r1, width=8); self.ent_sm_addr.pack(side="left", padx=4)

            r2 = ttk.Frame(sel); r2.pack(fill="x", padx=6, pady=3)
            ttk.Label(r2, text=i18n.tr('service.current_value_hex_dec')).pack(side="left")
            self.ent_sm_cur = ttk.Entry(r2, width=10); self.ent_sm_cur.pack(side="left", padx=4)
            ttk.Label(r2, text=i18n.tr('service.new_value_0_255')).pack(side="left")
            self.ent_sm_new = ttk.Entry(r2, width=10); self.ent_sm_new.pack(side="left", padx=4)

            ttk.Label(f, foreground="#a00", justify="left", wraplength=1050,
                      text=i18n.tr('service.reads_writes_use_spr_spw_without_service_mode_sp')
                      ).pack(anchor="w", pady=4)

        def _sm_variants(self):
            return self._cfg("service_menu", "variants", []) or []

        def _sm_variant_label(self):
            for item in self._sm_variants():
                if str(item.get("id")) == str(self.service_variant):
                    return item.get("label", str(item.get("id")))
            return i18n.tr('common.default')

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
            parts = [i18n.tr('common.service_menu_0_items').format(len(self.service_items))]
            if self.service_items:
                first = self.service_items[0].get("item_fram", "—")
                last = self.service_items[-1].get("item_fram", "—")
                parts.append(i18n.tr('common.address_fram_0_1').format(first, last))
            parts.extend([
                i18n.tr('common.settings_table_0x_0_0x_1_2_b').format(format(start, '04X'), format(max(start, end), '04X'), length),
                i18n.tr('common.read_write_spr_spw_without_service_mode'),
                f"SP {sp or i18n.tr('common.not_enabled')}",
            ])
            if menu.get("variants"):
                parts.append(i18n.tr('common.table_0').format(self._sm_variant_label()))
            mode = profile.get("service_mode") or {}
            if caps.get("service_mode") and profile.get("service_code") and mode.get("enter_value") is not None:
                parts.append(i18n.tr('common.entry_zzpe_0_1').format(profile['service_code'], format(int(mode['enter_value']), '02X')))
            else:
                parts.append(i18n.tr('common.entry_not_enabled'))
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
            self.log(i18n.tr('common.service_menu_table_switched_0_1_items').format(variant.get('label'), len(self.service_items)))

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
                raise ValueError(i18n.tr('common.enter_service_menu_item_n_decimal_or_0x_hex'))
            return int(t, 0) if t.lower().startswith("0x") else int(t, 10)

        def _sm_parse_value(self, text: str) -> int:
            t = text.strip().lower()
            if not t:
                raise ValueError(i18n.tr('common.value_must_not_be_empty_enter_0_255_0xnn_or_nnh'))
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
                raise ValueError(i18n.tr('common.value_must_be_0_255'))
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
            self.log(i18n.tr('common.service_menu_table_updated_0_b_1_items').format(len(tb), len(self.service_items)))

        def do_sm_read_all(self):
            start = self._cfg("settings_table", "start_addr")
            end = self._cfg("settings_table", "end_addr")
            if start is None or end is None:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.no_service_table_fram_range_configured_for_this_')); return
            def job(cat):
                def prog(a, b): self.status(i18n.tr('common.reading_service_menu_table_0_1').format(a, b))
                tb = cat.read_fram(int(start), int(end), progress=prog,
                                   cancel=self.cancel, strict=True)
                self._sm_render_table(tb)
            self.bg(job)

        def do_sm_spard(self):
            def job(cat):
                tb = cat.spa_table()
                self._sm_render_table(tb)
                self.log(i18n.tr('common.spard_full_table_read_succeeded_configured_lengt'))
            self.bg(job)

        def do_sm_read_selected(self):
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                it = next(x for x in self.service_items if x["n"] == n)
            except Exception:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.select_a_valid_service_menu_item_first')); return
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
                self.log(i18n.tr('common.service_menu_n_0_fram_0x_1_read_2').format(format(n, '03d'), format(it['item_addr'], '04X'), format(value, '02X')))
            self.bg(job)

        def do_sm_write_selected(self):
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                it = next(x for x in self.service_items if x["n"] == n)
                v = self._sm_parse_value(self.ent_sm_new.get())
            except Exception as e:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.parameter_error_0').format(e)); return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.write_service_menu_n_0_1_fram_0x_2_0x_3_this_dir').format(format(n, '03d'), it.get('label', ''), format(it['item_addr'], '04X'), format(v, '02X'))):
                return
            def job(cat):
                cat.write_fram_byte(it["item_addr"], v)
                idx = it["item_addr"] - int(self._cfg("settings_table", "start_addr", 0) or 0)
                if 0 <= idx < len(self.cal_table):
                    self.cal_table = self.cal_table[:idx] + bytes([v]) + self.cal_table[idx + 1:]
                self._sm_refresh_row(n, v)
                self.log(i18n.tr('common.service_menu_n_0_fram_0x_1_wrote_0x_2').format(format(n, '03d'), format(it['item_addr'], '04X'), format(v, '02X')))
            self.bg(job)

        def _spn_cfg(self):
            return self._cfg("service_menu", "spn", {}) or {}

        def do_sm_spn_write(self):
            cfg = self._spn_cfg()
            fmt = str(cfg.get("format", ""))
            if not fmt:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.spn_is_not_configured_for_this_model')); return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                if not 0 <= n < len(self.service_items):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.spn_item_number_is_outside_the_current_service_m')); return
            if fmt in ("h8", "h8_sentinel"):
                def job(cat):
                    r = cat.spn_write(n)
                    self.log(i18n.tr('common.spn_item_n_0_1').format(format(n, '03d'), hexs_ascii(r) if r else i18n.tr('common.no_response')))
                self.bg(job)
                return
            try:
                v = self._sm_parse_value(self.ent_sm_new.get())
            except Exception as e:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.parameter_error_0').format(e)); return
            if not self._require_device_identity():
                return
            base = int(cfg.get("index_base", 0) or 0)
            save = bool(self.var_sm_spn_save.get()) and bool(cfg.get("save_rw"))
            if not messagebox.askyesno(
                    APP_TITLE,
                    i18n.tr('common.write_spn_index_0_n_1_0x_2_3').format(n + base, format(n, '03d'), format(v, '02X'), i18n.tr('common.and_save') if save else '')):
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
                self.log(i18n.tr('common.spn_index_0_wrote_0x_1_2').format(n + base, format(v, '02X'), i18n.tr('common.save_requested') if save else ''))
            self.bg(job)

        def do_sm_spn_read(self):
            cfg = self._spn_cfg()
            fmt = str(cfg.get("format", ""))
            if not fmt or not cfg.get("read"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.spn_read_is_not_enabled_for_this_model')); return
            try:
                n = self._sm_parse_index(self.ent_sm_n.get())
                if not 0 <= n < len(self.service_items):
                    raise ValueError
            except Exception:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.spn_item_number_is_outside_the_current_service_m')); return
            base = int(cfg.get("index_base", 0) or 0)
            def job(cat):
                if fmt in ("h8", "h8_sentinel"):
                    r = cat.spn_read()
                    cur = (r[3] << 8) | r[4] if len(r) >= 5 else 0
                    self.ui(lambda: (self.ent_sm_n.delete(0, "end"),
                                     self.ent_sm_n.insert(0, str(cur))))
                    self.log(i18n.tr('common.spn_current_item_n_0').format(format(cur, '03d')))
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
                    self.log(i18n.tr('common.spn_index_0_read_value_0x_1').format(n + base, format(value, '02X')))
            self.bg(job)

        def do_sm_spaet(self):
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.send_spaet_this_triggers_settings_table_applicat')):
                return
            def job(cat):
                r = cat.spa_et()
                self.log(f"SPAET: {hexs_ascii(r) if r else i18n.tr('common.no_response')}")
            self.bg(job)

        def do_sm_spawe(self):
            def job(cat):
                r = cat.spa_we()
                self.log(f"SPAWE: {hexs_ascii(r) if r else i18n.tr('common.no_response')}")
            self.bg(job)

        def do_sm_spacl(self):
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.spacl_clears_the_settings_table_destructive_cont')):
                return
            def job(cat):
                r = cat.spa_cl()
                self._q_show_quick("SPACL", hexs_ascii(r) if r else i18n.tr('common.no_response'))
            self.bg(job)

        def _pe_addr_text(self):
            pe_start = self._cfg("pe_calibration", "address_start")
            pe_end = self._cfg("pe_calibration", "address_end")
            if pe_start is None or pe_end is None:
                return i18n.tr('pe.address_not_configured')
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
            f._i18n_tab = "tab.pe"
            self.nb.add(f, text=i18n.tr("tab.pe"))

            top = ttk.Frame(f); top.pack(fill="x", pady=3)
            ttk.Button(top, text=i18n.tr('pe.read_all_pe'), command=self.do_pe_read_all2).pack(side="left", padx=3)
            ttk.Button(top, text=i18n.tr('pe.read_selected'), command=self.do_pe_read_one).pack(side="left", padx=3)
            ttk.Button(top, text=i18n.tr('pe.write_selected'), command=self.do_pe_write_one).pack(side="left", padx=3)

            cols = ("sel", "desc", "resp", "cur")
            tree_box, self.pe_tree = self._tree(f, cols, (
                    ("sel", i18n.tr('pe.selector'), 70), ("desc", i18n.tr('pe.description'), 300),
                    ("resp", i18n.tr('pe.raw_response'), 330), ("cur", i18n.tr('pe.current_value'), 100)), 13)
            tree_box.pack(fill="both", expand=True, pady=3)
            self.pe_tree.bind("<<TreeviewSelect>>", self.on_pe_select)
            self._fill_pe_tree()

            box = ttk.LabelFrame(f, text=i18n.tr('pe.pe_write_format_pe_selector_3_char_value_05_03_0'))
            box.pack(fill="x", pady=3)
            r = ttk.Frame(box); r.pack(fill="x", padx=6, pady=4)
            ttk.Label(r, text=i18n.tr('pe.selector_2')).pack(side="left")
            self.ent_pe_sel = ttk.Entry(r, width=6); self.ent_pe_sel.pack(side="left", padx=4)
            ttk.Label(r, text=i18n.tr('pe.value_3_chars')).pack(side="left")
            self.ent_pe_val = ttk.Entry(r, width=8); self.ent_pe_val.pack(side="left", padx=4)
            ttk.Label(r, text=i18n.tr('pe.current_response')).pack(side="left")
            self.ent_pe_cur2 = ttk.Entry(r, width=34); self.ent_pe_cur2.pack(side="left", padx=4)

            self.var_pe_note = tk_StringVar(value=(
                i18n.tr('common.pe_parameter_address_0_a_pe_write_directly_chang').format(self._pe_addr_text())))
            ttk.Label(f, textvariable=self.var_pe_note, foreground="#a00",
                      justify="left", wraplength=1050).pack(anchor="w", pady=4)

        def _pe_desc(self, sel: str) -> str:
            s0, s1, m = sel[0], sel[1], sel[2]
            groups = self._cfg("pe_calibration", "group_labels", None) or {
                "0": "EQ", "2": "P-EQ"}
            group = groups.get(s0, i18n.tr('pe.group_0').format(s0))
            band = {"0": "1", "1": "2", "2": "3"}.get(s1, s1)
            kind = {"0": "FREQ", "1": "LEVEL", "2": "BWTH"}.get(m, i18n.tr('pe.mode_0').format(m))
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.pe_parametric_equalization_is_not_enabled_in_thi'))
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
                                self._pe_fill_row(sel, i18n.tr('common.error_0').format(e))
                                continue
                            if r is None:
                                self._pe_fill_row(sel, "?;")
                            else:
                                ok += 1
                                self._pe_fill_row(sel, r.decode("latin-1", "replace")
                                                  + "  " + hexs_ascii(r))
                self.log(i18n.tr('common.pe_read_complete_valid_0_1').format(ok, total))
            self.bg(job)

        def do_pe_read_one(self):
            if not self._cap("pe_calibration"):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.pe_parametric_equalization_is_not_enabled_in_thi'))
                return
            sel = self.ent_pe_sel.get().strip()
            positions = self._pe_positions()
            if len(sel) != 3 or any(c not in positions[i] for i, c in enumerate(sel)):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.selector_does_not_match_the_current_model_profil')); return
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.pe_parametric_equalization_writing_is_not_enable'))
                return
            sel = self.ent_pe_sel.get().strip()
            val = self.ent_pe_val.get().strip().upper()
            positions = self._pe_positions()
            if len(sel) != 3 or any(c not in positions[i] for i, c in enumerate(sel)):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.selector_does_not_match_the_current_model_profil')); return
            signed = len(val) == 3 and val[0] in "+-" and all("0" <= c <= "9" for c in val[1:])
            unsigned = len(val) == 3 and all("0" <= c <= "9" for c in val)
            if not (signed or unsigned):
                messagebox.showwarning(APP_TITLE, i18n.tr('common.value_must_be_xx_xx_or_xxx_3_decimal_digits')); return
            payload = sel + val
            if not self._require_device_identity(): return
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.send_pe_0_this_writes_parametric_equalization_an').format(payload)):
                return
            def job(cat):
                r = cat.pe_write_raw(payload)
                self.log(f"PE{payload}: {hexs_ascii(r) if r else i18n.tr('common.no_response')}")
            self.bg(job)

        # ---------------- Tab: 备份 ----------------
        def _tab_backup(self):
            f = ttk.Frame(self.nb, padding=10)
            f._i18n_tab = "tab.backup"
            self.nb.add(f, text=i18n.tr("tab.backup"))

            g = ttk.Frame(f); g.pack(fill="x", pady=6)
            self.bk = {}
            self.bk_widgets = {}
            def ck(key, text, row, col, default=False):
                v = tk.BooleanVar(value=default)
                cb = ttk.Checkbutton(g, text=text, variable=v)
                cb.grid(row=row, column=col, sticky="w", padx=6)
                if key in BACKUP_ITEM_TIPS:
                    ToolTip(cb, lambda tip_key=BACKUP_ITEM_TIPS[key]: i18n.tr(tip_key))
                self.bk[key] = v
                self.bk_widgets[key] = cb
            ck("ve", i18n.tr('backup.ve_version'), 0, 0, bool(self._profile_cfg().get("ve_magic")))
            ck("fd", i18n.tr('backup.fd_channels'), 0, 1, bool(self._cap("fd_read")))
            ck("kt", i18n.tr('backup.kt_status'), 0, 2, bool(self._cap("kt_read")))
            ck("pe", i18n.tr('backup.pe_parametric_equalization'), 0, 3, bool(self._cap("pe_calibration")))
            ck("table", i18n.tr('common.settings_calibration_table_0_b').format(self._cfg('settings_table', 'length') or i18n.tr('misc.not_configured')), 1, 0, bool(self._cap("fram_raw_access")))
            ck("spard", i18n.tr('backup.spard_raw_service_mode_required'), 1, 1, False)
            ck("e0", f"E0 ({self._cfg('dumps', 'e0_length') or i18n.tr('misc.not_configured')}B)", 1, 2, bool(self._cfg("dumps", "e0_length")))
            ck("e8", f"E8 ({self._cfg('dumps', 'e8_length') or i18n.tr('misc.not_configured')}B)", 1, 3, bool(self._cfg("dumps", "e8_length")))
            ck("jp", i18n.tr('backup.jp_registers'), 2, 0, bool(self._profile_cfg().get("service_code")))
            ck("mem", i18n.tr('backup.external_fram_json_mem'), 2, 1, bool(self._cap("fram_full_read")))

            rng = ttk.Frame(f); rng.pack(fill="x", pady=(0, 4))
            ttk.Label(rng, text=i18n.tr('backup.external_fram_read_range')).pack(side="left")
            self.ent_mem_s = ttk.Entry(rng, width=8)
            self.ent_mem_s.insert(0, f"{FRAM_ADDRESS_MIN:04X}")
            self.ent_mem_s.pack(side="left", padx=4)
            ttk.Label(rng, text="–").pack(side="left")
            self.ent_mem_e = ttk.Entry(rng, width=8)
            self.ent_mem_e.insert(0, f"{FRAM_ADDRESS_MAX:04X}")
            self.ent_mem_e.pack(side="left", padx=4)
            ttk.Label(rng, text=i18n.tr('backup.read_time_depends_on_the_address_range_and_baud_'),
                      foreground="#a60").pack(side="left", padx=8)

            btns = ttk.Frame(f); btns.pack(fill="x", pady=6)
            ttk.Button(btns, text=i18n.tr('backup.back_up_selected_items_json'), command=self.do_backup).pack(side="left", padx=4)
            ttk.Button(btns, text=i18n.tr('backup.load_backup_and_preview'), command=self.do_backup_load).pack(side="left", padx=4)
            self.btn_restore_table = self._btn(btns, i18n.tr('backup.restore_settings_table_dangerous'), self.do_restore_table)
            self.btn_restore_fram = self._btn(btns, i18n.tr('backup.restore_external_fram_extremely_dangerous'), self.do_restore_fram)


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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.external_fram_range_must_be_hexadecimal')); return

            def job(cat):
                def prog(i, n, msg, *a):
                    tail = f" {a[0]}/{a[1]}" if a else ""
                    self.status(f"{msg}{tail}  [{i + 1}/{n}]")
                obj = make_backup(cat, opts, progress=prog, cancel=self.cancel)
                save_json(path, obj, indent=1)
                self.last_backup = obj
                self._show_backup(obj)
                if obj.get("complete", False):
                    self.log(i18n.tr('common.backup_complete_with_no_errors_0').format(path))
                else:
                    self.log(i18n.tr('common.incomplete_backup_0_errors_review_the_result_and').format(len(obj.get('errors', [])), path))
            self.bg(job)

        def _show_backup(self, obj):
            d = obj.get("data", {})
            lines = [
                i18n.tr('backup.backup_model_0').format(json.dumps(obj.get('model', {}), ensure_ascii=False)),
                i18n.tr('backup.transport_0').format(json.dumps(obj.get('transport', {}), ensure_ascii=False)),
                i18n.tr("backup.created_complete").format(
                    obj.get('created'), i18n.tr('backup.legacy') if obj.get('complete') == 'legacy' else obj.get('complete')),
                i18n.tr("backup.scope_sections").format(
                    i18n.tr('backup.legacy') if obj.get('scope') == 'legacy' else obj.get('scope'),
                    ', '.join(obj.get('sections', []))),
            ]
            lines += [i18n.tr("backup.error_0").format(e) for e in obj.get("errors", [])]
            for k, v in d.items():
                if isinstance(v, dict) and "hex" in v:
                    lines.append(i18n.tr('backup.0_1_bytes').format(k, v.get('bytes', v.get('len', len(v['hex']) // 2))))
                elif isinstance(v, dict) and "raw_hex" in v:
                    lines.append(f"{k}: {v['raw_hex']}")
                elif isinstance(v, dict) and "error" in v:
                    lines.append(i18n.tr('backup.0_error_1').format(k, v['error']))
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
                                     i18n.tr('backup.backup_model_0_does_not_match_the_current_profil').format(saved or i18n.tr('connect.unknown'), current or i18n.tr('backup.not_selected')))
                return False
            return True

        def do_backup_load(self):
            path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
            if not path:
                return
            try:
                obj = load_json(path)
                if obj.get("format") != BACKUP_FORMAT:
                    if not messagebox.askyesno(APP_TITLE, i18n.tr('common.format_marker_mismatch_load_anyway')):
                        return
                saved_model = obj.get("model", {}).get("id")
                current_model = (self._profile_cfg() or {}).get("id")
                if saved_model and current_model and saved_model != current_model:
                    messagebox.showwarning(APP_TITLE,
                                           i18n.tr('common.this_backup_belongs_to_0_but_the_current_profile').format(saved_model, current_model))
                self.last_backup = obj
                self._show_backup(obj)
                st = obj.get("data", {}).get("settings_table", {})
                if "hex" in st:
                    self.cal_table = bytes.fromhex(st["hex"])
                self.log(i18n.tr('common.backup_loaded_0').format(path))
            except Exception as e:
                messagebox.showerror(APP_TITLE, i18n.tr('common.load_failed_0').format(e))

        def do_restore_table(self):
            if not self.last_backup:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.load_a_backup_file_first')); return
            if not self._backup_model_matches():
                return
            st = self.last_backup.get("data", {}).get("settings_table", {})
            if "hex" not in st:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_backup_contains_no_settings_table')); return
            try:
                tb = bytes.fromhex(st["hex"])
            except ValueError as e:
                messagebox.showerror(APP_TITLE, i18n.tr('common.backup_settings_table_hex_is_invalid_0').format(e)); return
            if len(tb) != int(self._cfg('settings_table', 'length', 0) or 0):
                messagebox.showerror(APP_TITLE, i18n.tr('common.backup_settings_table_length_0_1_restore_refused').format(len(tb), int(self._cfg('settings_table', 'length', 0) or 0)))
                return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       i18n.tr('common.the_0_byte_settings_table_from_the_backup_will_b').format(self._cfg('settings_table', 'length'))):
                return
            def job(cat):
                def prog(a, b): self.status(i18n.tr('common.restoring_settings_table_0_1').format(a, b))
                n = restore_table(cat, tb, progress=prog, cancel=self.cancel)
                self.log(i18n.tr('common.settings_table_restore_complete_0_bytes_verified').format(n))
            self.bg(job)

        def do_restore_fram(self):
            if not self.last_backup:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.load_a_backup_file_first')); return
            if not self._backup_model_matches():
                return
            mm = self.last_backup.get("data", {}).get("mem", {})
            if "hex" not in mm:
                messagebox.showwarning(APP_TITLE, i18n.tr('common.the_backup_contains_no_external_fram_data')); return
            try:
                start = int(mm["start"], 16)
                mem = bytes.fromhex(mm["hex"])
            except (KeyError, ValueError) as e:
                messagebox.showerror(APP_TITLE, i18n.tr('common.backup_fram_data_is_invalid_0').format(e)); return
            max_addr = FRAM_ADDRESS_MAX
            min_addr = FRAM_ADDRESS_MIN
            if not (min_addr <= start <= max_addr and start + len(mem) - 1 <= max_addr):
                messagebox.showerror(APP_TITLE, i18n.tr('common.backup_fram_address_length_is_outside_the_curren'))
                return
            if not self._require_device_identity():
                return
            if not messagebox.askyesno(APP_TITLE,
                                       i18n.tr('common.external_fram_data_will_be_written_back_to_the_d')):
                return
            if not messagebox.askyesno(APP_TITLE, i18n.tr('common.confirm_again_write_external_fram')):
                return
            def job(cat):
                def prog(a, b): self.status(i18n.tr('common.restoring_external_fram_0_1').format(a, b))
                n = restore_fram(cat, start, mem, progress=prog, cancel=self.cancel)
                self.log(i18n.tr('common.external_fram_restore_complete_0_bytes').format(n))
            self.bg(job)

        # ---------------- Tab: 终端 ----------------
        def _tab_term(self):
            f = ttk.Frame(self.nb, padding=10)
            f._i18n_tab = "tab.terminal"
            self.nb.add(f, text=i18n.tr("tab.terminal"))
            r1 = ttk.Frame(f); r1.pack(fill="x", pady=3)
            ttk.Label(r1, text=i18n.tr('terminal.ascii_command')).pack(side="left")
            self.ent_ascii = ttk.Entry(r1, width=44)
            self.ent_ascii.pack(side="left", padx=4)
            self.btn_term_ascii = ttk.Button(r1, text=i18n.tr('terminal.send'), command=self.do_ascii)
            self.btn_term_ascii.pack(side="left")
            ttk.Label(r1, text=i18n.tr('terminal.without_trailing')).pack(side="left", padx=4)

            r2 = ttk.Frame(f); r2.pack(fill="x", pady=3)
            ttk.Label(r2, text=i18n.tr('terminal.raw_bytes_hex')).pack(side="left")
            self.ent_hex = ttk.Entry(r2, width=44)
            self.ent_hex.pack(side="left", padx=4)
            self.btn_term_hex = ttk.Button(r2, text=i18n.tr('terminal.send'), command=self.do_hex)
            self.btn_term_hex.pack(side="left")
            self.var_auto_semi = tk.BooleanVar(value=True)
            ttk.Checkbutton(r2, text=i18n.tr('terminal.append_automatically'), variable=self.var_auto_semi).pack(side="left", padx=6)

            r3 = ttk.Frame(f); r3.pack(fill="x", pady=3)
            ttk.Label(r3, text=i18n.tr('terminal.read')).pack(side="left")
            self.ent_readn = ttk.Entry(r3, width=8); self.ent_readn.insert(0, "256"); self.ent_readn.pack(side="left", padx=4)
            ttk.Label(r3, text=i18n.tr('terminal.bytes_or_until_semicolon')).pack(side="left")
            ttk.Button(r3, text=i18n.tr('terminal.read_only'), command=self.do_pureread).pack(side="left", padx=6)
            ttk.Button(r3, text=i18n.tr('terminal.clear_log'), command=lambda: self.txt_term.delete("1.0", "end")).pack(side="left")

            ttk.Label(f, text=i18n.tr('terminal.frame_builder_sp_sub_protocol')).pack(anchor="w", pady=(6, 0))
            r4 = ttk.Frame(f); r4.pack(fill="x", pady=3)
            ttk.Label(r4, text="SP body(hex):").pack(side="left")
            self.ent_spbody = ttk.Entry(r4, width=30)
            self.ent_spbody.pack(side="left", padx=4)
            ttk.Button(r4, text=i18n.tr('terminal.build_raw_box'), command=self.do_build_sp).pack(side="left")
            ttk.Label(r4, text=i18n.tr('terminal.e_g_57_0123_4567_spw_0x0123_0x45_0x67'),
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.hex_parse_failed_0').format(e)); return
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
                messagebox.showwarning(APP_TITLE, i18n.tr('common.hex_parse_failed_0').format(e)); return
            try:
                frame = sp_frame(body)
            except CatError as e:
                messagebox.showwarning(APP_TITLE, str(e)); return
            self.ent_hex.delete(0, "end")
            self.ent_hex.insert(0, frame.hex())
            self.txt_term.insert("end", i18n.tr('terminal.sp_frame_0_checksum_1').format(frame.hex(), format(frame[-2], '02X')))
            self.txt_term.see("end")

    app = App()
    app.mainloop()


# ============================================================ CLI
