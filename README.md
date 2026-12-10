# Yaesu hidden CAT

简体中文 | [English](README.en.md)

配置驱动的 CAT 桌面工具：串口 / TCP 连接、隐藏 CAT 命令、FRAM 读写、
功率与频段、服务菜单、PE 参数均衡，以及完整备份与恢复。

每个机型使用独立的配置文件；界面按配置自动显示或隐藏功能，未声明的
功能不会出现。

> 仅供个人研究使用；请遵守所在国家/地区的法律法规，使用风险自负。

![命令返回](img/screenshot-1.webp)

## 功能

- 串口或 TCP 串口桥连接；按 CAT ID 自动匹配配置（不匹配则报错并断开），连接后在下方命令返回窗口显示设备版本、功率等级与频段信息。
- 功率 / 频段：按配置读写功率等级、地区码或频段组合。
- 子模块：用下拉框选择字段与值，经配置的转发命令发送到目标模块；也可发送自定义命令。
- 命令返回统一显示在窗口底部，可拖拽调整高度；只读，可选择复制；终端页保留独立输出。
- FRAM：按区域查看与编辑，支持 SPR/SPW、TI-TXT 导入导出与整表备份。
- 服务菜单与 PE 参数均衡：按配置开放。
- 备份与恢复：JSON 完整备份，含校验信息。
- 多语言支持：界面文本与配置显示文本由 `src/radio_cat/lang/*.json` 提供，可在 `|||` → 语言中切换中英文。

![FRAM读写](img/screenshot-2.webp)

## 运行
要求

+ Python 3.10+
+ Tkinter
+ BLT
+ pyserial
+ Нормальный мозг

```bash
# Fedora
sudo dnf install python3-tkinter tk blt

# Debian / Ubuntu
sudo apt install python3-tk tk8.6-blt2.5

cd src
python -m pip install -r requirements.txt
python main.py
```

## 可执行文件

```bash
./packaging/build-linux.sh     # Linux
./packaging/build-windows.sh   # Windows（在 Linux 上通过 Wine 构建）
```

使用 **Nuitka** 把 Python 编译成 C，再编译为原生机器码。增加运行效率减少打包尺寸。
Windows 首次构建会通过 Wine 自动下载 MinGW64。

构建缓存均在 `build/`，可删除。

![备份恢复](img/screenshot-3.webp)

## 目录结构

- `src/radio_cat/main.py`：应用启动入口
- `src/radio_cat/transport.py`：串口/TCP 链路与 CAT 命令/帧协议
- `src/radio_cat/core.py`：常量、校验/解析辅助与提示文本
- `src/radio_cat/file_ops.py`：备份、恢复及 JSON/TI-TXT 文件操作
- `src/radio_cat/profiles.py`：配置加载与数据文件读取
- `src/radio_cat/ui/main_window.py`：桌面界面
- `src/radio_cat/lang/*.json`：界面语言文件
- `src/radio_cat/profiles/*.json`：每个机型独立配置
- `src/radio_cat/profiles/profile-template.json.example`：配置模板
- `src/radio_cat/data/<model>/`：机型数据（FRAM 映射、地区表、服务菜单）
- `img/`：界面截图
- `packaging/`：打包脚本
- `dist/`、`build/`：构建产物与缓存

## 配置

配置字段、能力开关与数据文件说明见
[`src/radio_cat/profiles/README.md`](src/radio_cat/profiles/README.md)。

## 安全说明

- FRAM、校准与维护写入都有风险，操作前请先备份并核对。
- 支持的命令、地址与值域完全由配置文件决定。
- 未在配置中声明的内容不会被界面发送。

## 许可证
引用请标注来源为本仓库

GNU General Public License v3.0，见 `LICENSE`。
