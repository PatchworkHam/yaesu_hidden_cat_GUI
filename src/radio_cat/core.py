#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Yaesu hidden CAT"""
from __future__ import annotations

# ------------------------------------------------------------------ 通用应用常量
APP_TITLE = "Yaesu hidden CAT"
APP_VERSION = "v2.0"
BACKUP_FORMAT = "yaesu-full-backup"
BACKUP_VERSION = 1


# ------------------------------------------------------- 按钮悬浮说明
# 键为按钮文字（唯一者）。重复文字（如多处“发送”）改为在创建处单独绑定。
BUTTON_TIPS = {
    # 全局
    "取消任务": "中断正在运行的长任务。",
    # 连接
    "刷新": "重新枚举本机串口设备并刷新下拉列表。",
    "打开": "打开下拉列表中选中的串口设备并尝试连接。",
    "关闭": "断开当前串口连接。",
    # 杂项
    "读取设备版本": "发送 VE + 当前机型配置的魔术串，读取版本串。",
    "读取设备识别信息": "发送 ID; 读取并显示实机 CAT ID；机型匹配只在连接时执行。",
    "读取维护数据": "发送 FD00<x>; 读取通道 x 的维护数据。",
    "写入维护数据（高级）": "发送 FD0020<8hex>; 写入维护数据。写操作，需确认。",
    "读取全部槽": "发送 KM1; … KMn;，读取机器内全部 CW 消息槽。",
    "写入选中槽": "发送 KM<槽><文本>;，写入当前选中槽（每槽最多 50 字符）。",
    "清空选中槽": "向选中槽写入固件终止符 0x7D（计数 0），使该槽为空。",
    "写入修改的槽": "只写输入内容与最近读取值不同的槽；空文本会清空该槽。",
    "读取缓冲余量": "发送 KT; 读取 CW 单条文本缓冲的剩余空间。",
    "写入单条文本": "发送 KT1<文本>; 写入单条 CW 文本缓冲。",
    "清空单条文本": "发送 KT0; 清空 CW 单条文本缓冲。",
    "EK 触发": "发送 EK; 触发维护操作，通常无回包。",
    "高级频率偏移微调": "发送 EO<a><sign><b><ddd>; 做频率偏移/微调。",
    "JP 读 (当前前缀)": "发送当前 JP 前缀，读取当前机型配置长度的启动/服务参数。",
    "JP 写入": "由 16 位数值自动生成互补字并写入；会改写 TS/功率位，写后回读核对。",
    "E0 读取": "发送 E0; 读取当前配置声明长度的诊断数据。",
    "E8 读取": "发送 E8; 读取当前配置声明长度的转储。",
    "SPARD 读取": "SP 帧 ARD：读取当前配置声明的设置表；通常需要先进入服务模式。",
    "SPM TR": "SP 帧 MTR：读取仪表/温度类测量值。",
    "SPM T2": "SP 帧 MT2：读取另一组测量值。",
    "SPAWE 写使能": "SP 帧 AWE：设置表写使能。",
    "SPACL 清除": "SP 帧 ACL：清除设置表。破坏性。",
    "SPAET": "SP 帧 AET：设置表相关操作，成功回 A; 否则 ?;。",
    "SPSDR 读": "发送 SPSDR，读取 SDR 数据帧。",
    "进入服务模式": "发送当前机型配置定义的服务模式命令。",    # 功率 / 频段
    "读取地区/频段": "通过 JP 读取地区码，并显示该地区的发射频段。",
    "写入地区（会重启）": "通过 JP 写入地区码；会重建区域设置并可能重启，DEV 为宽频开发区域。",
    "读取配置": "读取当前配置定义的配置字节并按其位掩码解析。",
    "写入功率/频段": "一次写入 FRAM[7] 的功率等级、频段组合与 EXP 位（保留其他位并回读）。",
    "读取标志": "读取当前机型配置声明的功率等级字节。",
    "写入等级": "把选中等级写入 FRAM 并回读；写后需整机断电重启。",
    "发送到子模块": "用下拉框选中的字段与值，经 profile.forward 转发到子模块（默认 SPTWEX 通道）。",
    "读取字段": "按子模块配置的字读取操作读选中字段；回程未打通时可能收不到回包。",
    "转发发送": "按子模块配置的转发命令把载荷原样发给子模块；不做语法检查。",
    "发送自定义": "把最下方输入框中的完整帧经 profile.forward 转发给子模块。",
    # FRAM
    "读取区间": "按起止地址用 SPR 读取外部 FRAM 并显示到表格。",
    "写入表格": "把表格中修改过的新值按连续区间写回 FRAM 并回读校验。",
    "读取全部（跳过保留区）": "读取当前机型配置定义的 FRAM；已确认布局时跳过保留区，耗时较长。",
    "完整转储（含保留区）": "读取完整外部 FRAM（含保留区）并保存为带地址的 TI-TXT。",
    "导入 TI-TXT": "导入带 @ 地址的 TI-TXT，按文件地址回填；无地址头的旧式裸 .bin 按全表从 0x0000 导入。",
    "导出 TI-TXT": "把表格中已读取的连续区间导出为 TI-TXT（文件自带地址）。",
    "读 2 字节": "用 SPR 读取当前机型配置地址范围内的 2 字节。",
    "写 2 字节": "用 SPW 写 2 字节到外部 FRAM 地址（有确认框）。",
    "读 1 字节": "用 SPR 读取当前配置定义的 FRAM 地址。",
    "写 1 字节": "用 SPW 写 1 字节到 FRAM 地址（有确认框）。写操作，影响校准。",
    # 服务菜单
    "读取整表 (SPR)": "用 SPR 直接读取服务表 FRAM 范围。",
    "SPARD 整表": "用 SPARD 按当前机型配置读取整表；通常需要先进入服务模式。",
    "读取选中项": "用 SPR 读取当前服务菜单项对应的 FRAM 字节。",
    "写入选中项 FRAM 值": "用 SPW 写 FRAM 0x000A+N；不经过服务模式。",
    "SPN 写项目号": "写服务菜单项目号 N（H8，需服务模式）。",
    "SPN 读项目号": "读当前服务菜单项目号（H8）。",
    "SPN 按索引写值": "按索引 N+1 写服务项值（索引模式）。",
    "SPN 按索引读值": "按索引 N+1 读服务项值（索引模式）。",
    "SPN 写后保存": "按配置的保存方式：直接保存，或先写值再保存。",
    "SPAET 应用特殊项": "发送 SPAET；只有特殊表头项会成功，普通项可能回 ?;。",
    "服务模式入口": "发送当前机型配置定义的服务模式命令。",
    # PE
    "读取全部 PE": "枚举当前机型配置的 PE 选择子逐个读取并列出回包。",
    "读取选中": "读取当前 PE 选择子的原始回包。",
    "写入选中": "按 PE<选择子><3 位十进制> 写参数均衡；会立即写 FRAM。",
    # 备份
    "① 备份所选项目 → JSON": "按勾选项采集数据并写入 JSON 备份文件。",
    "② 载入备份并预览": "打开 JSON 备份、校验并预览。",
    "③ 恢复设置表(危险)": "从已载入备份取设置表逐字节用 SPW 写回并校验。破坏性。",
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
    "table": "用 SPR 采集服务表 FRAM 范围。",
    "spard": "采集 SPARD 整表回包；通常需要服务模式，默认不采集。",
    "e0": "采集当前配置定义长度的诊断帧。",
    "e8": "采集当前配置定义长度的转储。",
    "jp": "采集当前机型配置长度的 JP 参数。",
    "mem": "用 SPR 逐地址采集外部 FRAM（1 或 2 字节/次，依机型）；结果存 JSON 的 mem，不是 TI-TXT。",
}


class ToolTip:
    """轻量悬浮提示；text 为函数时按鼠标位置动态生成，否则使用固定文本。"""

    def __init__(self, widget, text, delay=420, wraplength=640):
        self.widget, self.text, self.delay, self.wraplength = widget, text, delay, wraplength
        self.dynamic = callable(text)
        self.tip = self.label = self._id = self._current = None
        self._x = self._y = 0
        widget.bind("<Motion>" if self.dynamic else "<Enter>", self._motion, add="+")
        for seq in ("<Leave>", "<ButtonPress>", "<MouseWheel>"):
            widget.bind(seq, self._hide, add="+")

    def _motion(self, event=None):
        if event is not None:
            self._x, self._y = event.x_root, event.y_root
        try:
            text = self.text(event) if self.dynamic else self.text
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
        elif self.tip is not None:
            self._place()
            self.label.configure(text=text)

    def _cancel(self):
        if self._id is not None:
            try:
                self.widget.after_cancel(self._id)
            except Exception:
                pass
            self._id = None

    def _place(self):
        if self.tip is not None:
            try:
                self.tip.wm_geometry(f"+{self._x + 16}+{self._y + 14}")
            except Exception:
                pass

    def _show(self):
        if self.tip is not None or not self._current:
            return
        try:
            import tkinter as tk
            self.tip = tw = tk.Toplevel(self.widget)
            tw.wm_overrideredirect(True)
            self.label = tk.Label(
                tw, text=self._current, justify="left", background="#FBFBF2",
                relief="solid", borderwidth=1, wraplength=self.wraplength, font=("", 9))
            self.label.pack()
            self._place()
        except Exception:
            self._hide()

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
