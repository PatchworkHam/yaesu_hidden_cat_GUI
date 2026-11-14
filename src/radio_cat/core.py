#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Yaesu Hedden CAT

A profile-driven serial CAT utility. Model-specific identities, response lengths,
memory maps, bit fields, capability flags, service tables and power tables are
loaded from external JSON/data files. This module re-exports the shared transport
API and holds application constants and UI hints.

Requires Python 3 and pyserial. Tkinter is used for the desktop UI.
All write operations can affect radio configuration or calibration. Use only
profile entries supported by evidence for the connected model, and back up
before writing. Static firmware analysis is not equivalent to real-device
validation.
"""
from __future__ import annotations

# ------------------------------------------------------------------ 通用应用常量
APP_TITLE = "Yaesu Hedden CAT"
APP_VERSION = "v1.3"
BACKUP_FORMAT = "yaesu-full-backup"
BACKUP_VERSION = 1

# 机型配置 API 在此重新导出，界面统一从 core 取用
from .profiles import (
    FRAM_ADDRESS_MIN, FRAM_ADDRESS_MAX,
    PROFILES_PATH, get_rig_value, effective_ranges,
    pwr_bits_from_text, fmt_ranges,
    load_rig_profiles, save_rig_profiles, load_fram_regions, load_service_items,
)

# 串口链路与命令层单独成文件，便于其它程序复用。
from .transport import *  # noqa: F401,F403


# ------------------------------------------------------- 按钮悬浮说明
# 键为按钮文字（唯一者）。重复文字（如多处“发送”）改为在创建处单独绑定。
BUTTON_TIPS = {
    # 全局
    "取消任务": "中断正在运行的长任务。",
    # 连接
    "刷新": "重新枚举本机串口设备并刷新下拉列表。",
    "打开": "按所选串口参数打开；打开后按钮变为“关闭”。",
    "关闭": "断开当前串口连接。",
    # 高级维护
    "读取设备版本": "发送 VE + 当前机型配置的魔术串，读取版本串。只读。",
    "读取设备识别信息": "发送 ID; 读取并显示实机 CAT ID（只读）；机型匹配只在连接时执行。",
    "读取维护数据": "发送 FD00<x>; 读取通道 x 的维护数据。只读。",
    "写入维护数据（高级）": "发送 FD0020<8hex>; 写入维护数据。写操作，需确认。",
    "读取全部槽": "发送 KM1; … KMn;，读取机器内全部 CW 消息槽。只读。",
    "写入选中槽": "发送 KM<槽><文本>;，写入当前选中槽（每槽最多 50 字符）。写操作。",
    "清空选中槽": "向选中槽写入固件终止符 0x7D（计数 0），使该槽为空。写操作。",
    "写入修改的槽": "只写输入内容与最近读取值不同的槽；空文本会清空该槽。写操作。",
    "读取缓冲余量": "发送 KT; 读取 CW 单条文本缓冲的剩余空间。只读。",
    "写入单条文本": "发送 KT1<文本>; 写入单条 CW 文本缓冲。写操作。",
    "清空单条文本": "发送 KT0; 清空 CW 单条文本缓冲。写操作。",
    "EK 触发": "发送 EK; 触发维护操作，通常无回包。",
    "高级频率偏移微调": "发送 EO<a><sign><b><ddd>; 做频率偏移/微调。写操作。",
    "JP 读 (当前前缀)": "发送当前 JP 前缀，读取当前机型配置长度的启动/服务参数。只读。",
    "JP 写入": "由 16 位数值自动生成互补字并写入；会改写 TS/功率位，写后回读核对。",
    "E0 读取": "发送 E0; 读取当前配置声明长度的诊断数据。只读。",
    "E8 读取": "发送 E8; 读取当前配置声明长度的转储。只读。",
    "SPARD 读取": "SP 帧 ARD：读取当前配置声明的设置表；通常需要先进入服务模式。只读。",
    "SPM TR": "SP 帧 MTR：读取仪表/温度类测量值。只读。",
    "SPM T2": "SP 帧 MT2：读取另一组测量值。只读。",
    "SPN 读取当前项": "SP 帧 N FF FF：读取当前服务菜单项目编号。只读。",
    "SPAWE 写使能": "SP 帧 AWE：设置表写使能。",
    "SPACL 清除": "SP 帧 ACL：清除设置表。破坏性。",
    "SPAET": "SP 帧 AET：设置表相关操作，成功回 A; 否则 ?;。",
    "SPN 写": "发送 SPN N；会切换波段/模式，需要服务模式。",
    "SPSDR 读": "发送 SPSDR，读取 SDR 数据帧。",
    "进入服务模式（会复位）": "发送当前机型配置定义的服务模式命令；可能立即复位设备。",
    # 仪表盘 / 功率 / 频段
    "刷新仪表盘": "重新读取机型、版本、地区和功率配置。",
    "读取地区/频段": "通过 JP 读取地区码，并显示该地区的发射频段。",
    "写入地区（会重启）": "通过 JP 写入地区码；会重建区域设置并可能重启，DEV 为宽频开发区域。",
    "发送隐藏命令": "发送当前机型声明的隐藏命令原始 ASCII 帧。",
    "读取配置": "读取当前配置定义的配置字节并按其位掩码解析。",
    "写入功率等级": "只写 FRAM[7] 的功率等级位（保留其他位并回读）。",
    "写入 TS/EXP": "按当前配置定义的 TS/EXP 位写入。",
    # FRAM
    "读取区间": "按起止地址用 SPR 读取外部 FRAM 并显示到表格。",
    "写入表格": "把表格中修改过的新值按连续区间写回 FRAM 并回读校验。",
    "读取全部（跳过保留区）": "读取当前机型配置定义的 FRAM；已确认布局时跳过保留区，耗时较长。",
    "完整转储（含保留区）": "读取完整外部 FRAM（含保留区）并保存为带地址的 TI-TXT。",
    "导入 TI-TXT": "导入带 @ 地址的 TI-TXT，按文件地址回填；无地址头的旧式裸 .bin 按全表从 0x0000 导入。",
    "导出 TI-TXT": "把表格中已读取的连续区间导出为 TI-TXT（文件自带地址）。",
    "读 2 字节": "用 SPR 读取当前机型配置地址范围内的 2 字节。只读。",
    "写 2 字节": "用 SPW 写 2 字节到外部 FRAM 地址（有确认框）。写操作。",
    "读 1 字节": "用 SPr 读取当前配置定义的设置表地址。只读。",
    "写 1 字节": "用 SPw 写 1 字节到设置表地址（有确认框）。写操作，影响校准。",
    "读内部状态": "用 SPr 特殊地址读取内部状态。只读。",
    "我已备份相关 FRAM 区域": "高风险写入前的确认；请先保存并检查当前机型的 FRAM 备份。",
    # 服务菜单
    "读取整表 (SPr 配置长度)": "用 SPr 按当前机型配置逐字节读取设置表。只读。",
    "SPARD 整表": "用 SPARD 按当前机型配置读取整表；通常需要先进入服务模式。",
    "读取选中项": "读取当前服务菜单映射指定项目的校准字节。",
    "写入选中项校准值": "用 SPw 按当前机型映射写入项目值；可选写后 SPAET。",
    "SPN 选择/应用 N": "发送 SPN N，选择/应用服务项目并切换当前波段/模式（需服务模式）。",
    "SPAET 应用特殊项": "发送 SPAET；只有特殊表头项会成功，普通项可能回 ?;。",
    "读取服务菜单索引/子码": "只读服务菜单项目号与子码（地址依机型配置）。",
    "SPN 读当前 N": "发送 SPN FF FF，读取当前服务菜单项目编号。",
    "服务模式入口": "发送当前机型配置定义的服务模式命令；可能立即复位设备。",
    # PE
    "读取全部 PE": "枚举当前机型配置的 PE 选择子逐个读取并列出回包。只读。",
    "读取选中": "读取当前 PE 选择子的原始回包。",
    "写入选中": "按 PE<选择子><值> 写 PE；会改校准。",
    # 备份
    "① 备份所选项目 → JSON": "按勾选项采集数据并写入 JSON 备份文件。",
    "② 载入备份并预览": "打开 JSON 备份、校验并预览。",
    "③ 恢复设置表(危险)": "从已载入备份取设置表逐字节 SPw 写回并校验。破坏性。",
    "④ 恢复外部 FRAM(极危险)": "从 JSON 备份的 mem 字段取外部 FRAM 数据写回（按机型 SP 宽度；两次确认）。TI-TXT 文件请用 FRAM 页导入。",
    # 终端
    "构造→原始框": "按 body 计算校验并补 ; 生成完整 SP 帧，填入“原始字节”框。",
    "纯读": "不发送数据，仅读取指定字节数。",
    "清空记录": "清空终端页显示记录。",
}

BACKUP_ITEM_TIPS = {
    "ve": "采集版本 / ID 串。",
    "fd": "采集 FD000/001/002 三个通道。",
    "kt": "采集 CW 文本缓冲状态。",
    "pe": "采集当前机型配置的 PE 读数。",
    "table": "用 SPr 采集当前机型配置的设置表。",
    "spard": "采集 SPARD 整表回包；通常需要服务模式，默认不采集。",
    "e0": "采集当前配置定义长度的诊断帧。",
    "e8": "采集当前配置定义长度的转储。",
    "jp": "采集当前机型配置长度的 JP 参数。",
    "mem": "用 SPR 逐地址采集外部 FRAM（1 或 2 字节/次，依机型）；结果存 JSON 的 mem，不是 TI-TXT。",
}


class ToolTip:
    """轻量级悬浮提示。"""

    def __init__(self, widget, text, delay=450):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.tip = None
        self._id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        try:
            self._id = self.widget.after(self.delay, self._show)
        except Exception:
            self._id = None

    def _cancel(self):
        if self._id is not None:
            try:
                self.widget.after_cancel(self._id)
            except Exception:
                pass
            self._id = None

    def _show(self):
        if self.tip is not None:
            return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            tw = __import__("tkinter").Toplevel(self.widget)
        except Exception:
            return
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        lbl = __import__("tkinter").Label(
            tw, text=self.text, justify="left", background="#ffffe0",
            relief="solid", borderwidth=1, font=("", 9))
        lbl.pack()
        self.tip = tw

    def _hide(self, _event=None):
        self._cancel()
        if self.tip is not None:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None


class HoverToolTip:
    """按鼠标位置动态生成文本的悬浮提示（用于 FRAM 区域/字节）。"""

    def __init__(self, widget, text_fn, delay=420, wraplength=640):
        self.widget = widget
        self.text_fn = text_fn
        self.delay = delay
        self.wraplength = wraplength
        self.tip = None
        self.label = None
        self._id = None
        self._current = None
        self._x = 0
        self._y = 0
        widget.bind("<Motion>", self._motion, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<MouseWheel>", self._hide, add="+")

    def _motion(self, event):
        self._x, self._y = event.x_root, event.y_root
        try:
            text = self.text_fn(event)
        except Exception:
            text = None
        if not text:
            self._hide()
            return
        if text != self._current:
            self._current = text
            self._cancel()
            try:
                self._id = self.widget.after(self.delay, self._show)
            except Exception:
                self._id = None
        if self.tip is not None:
            self._place()
            if self.label is not None:
                try:
                    self.label.configure(text=text)
                except Exception:
                    pass

    def _cancel(self):
        if self._id is not None:
            try:
                self.widget.after_cancel(self._id)
            except Exception:
                pass
            self._id = None

    def _place(self):
        if self.tip is None:
            return
        try:
            self.tip.wm_geometry(f"+{self._x + 16}+{self._y + 14}")
        except Exception:
            pass

    def _show(self):
        if self.tip is not None or not self._current:
            return
        try:
            tk = __import__("tkinter")
            tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            lbl = tk.Label(
                tw, text=self._current, justify="left", background="#ffffe0",
                relief="solid", borderwidth=1, wraplength=self.wraplength,
                font=("", 9))
            lbl.pack()
            self.tip = tw
            self.label = lbl
            self._place()
        except Exception:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None
            self.label = None

    def _hide(self, _event=None):
        self._cancel()
        self._current = None
        if self.tip is not None:
            try:
                self.tip.destroy()
            except Exception:
                pass
            self.tip = None
            self.label = None



# ============================================================ 备份 / 恢复
# ============================================================ GUI
