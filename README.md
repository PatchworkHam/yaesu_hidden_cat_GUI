# Yaesu Hedden CAT

配置驱动的 Yaesu CAT 桌面工具
隐藏 CAT 命令、FRAM 读写、功率/频段、服务菜单与 PE 校准
支持完整备份与恢复。每个机型使用独立配置。

> 仅供个人研究使用；请尊重所在国家/地区的法律法规，使用风险自负。

![仪表盘](img/screenshot-1.webp)

## 功能

- 连接支持本地串口与 TCP 串口桥（填 `host:port`，如 ser2net）；连接后按 CAT ID 自动匹配机型并跳到仪表盘显示机型、版本、地区、功率配置。
- 位域机型读取与写入功率等级、TS 频段组合、临时 EXP 扩频，实时预览将写入的 FRAM[7] 字节（十六进制/二进制）。
- 区域机型在“功率 / 频段”页只读写地区码及其对应的功率上限/发射频段；地区码下方表格列出每个区域的上限与频段，选中行后按“写入地区”即可切换。
- FRAM 页整合区域说明与全表读写：显示现有值与待写值，可用 TI-TXT 导入/导出（文件自带地址，只导出已读取区间），也兼容无地址头的旧式裸 `.bin`（按全表从 `0x0000` 回填）；双击区域可查看并编辑该区域全部字节（不再只限前几个字节）；按机型自动选择成对或单字节 SPR/SPW。
- 备份与恢复用户设置、FRAM、TS/PWR 等；JSON 完整备份含校验信息。外部 FRAM 有两条保存路径：JSON 的 `mem` 字段（供“④ 恢复外部 FRAM”使用）与 FRAM 页的 TI-TXT（供“导入 TI-TXT”使用）。
- 配置驱动的分机型能力：不支持的页签与按钮自动隐藏/禁用；隐藏命令面板可发送当前机型声明的原始帧。
- PE 校准页（TX AUDIO EQ/P-EQ）与服务菜单页，按机型能力开放；服务菜单通过 SPr/SPw 直接读写项目地址与应用地址（按机型 SP 宽度），FTX-1 可在 195 项（100 W）与 255 项（10 W）表之间切换。

![FRAM读写](img/screenshot-2.webp)

## 运行

### 需要
+ Python 3.10+
+ Tkinter 与 BLT（系统包，用apt或dnf）
+ pyserial
+ brain

```bash
# Fedora
sudo dnf install python3-tkinter tk blt

# Debian / Ubuntu
sudo apt install python3-tk tk8.6-blt2.5

cd src
python -m pip install -r requirements.txt
python main.py
```

***打包后的在release***

![备份恢复](img/screenshot-3.webp)

## 目录结构

- `src/radio_cat/main.py`：应用启动入口
- `src/radio_cat/transport.py`：串口/TCP 链路与 CAT 命令/帧协议
- `src/radio_cat/core.py`：常量、校验/解析辅助与提示文本
- `src/radio_cat/file_ops.py`：备份、恢复及 JSON/TI-TXT 文件操作
- `src/radio_cat/profiles.py`：机型配置加载、结构校验与机型数据加载
- `src/radio_cat/ui/main_window.py`：桌面界面
- `src/radio_cat/profiles/*.json`：每个机型独立配置
- `src/radio_cat/profiles/profile-template.json.example`：机型配置模板（含 `fram.sp_mode`、`power.model`、地区码结构）
- `src/radio_cat/data/<model>/`：机型的 FRAM 映射、地区表与服务菜单数据
- `img/`：界面截图
- `packaging/`：PyInstaller spec 与 Linux/Windows 打包脚本
- `dist/`、`build/`：构建产物与构建缓存

## 可执行文件

```bash
./packaging/build-linux.sh     # Linux
./packaging/build-windows.sh   # Windows（在 Linux 上通过 Wine 构建）
```

构建缓存均在 `build/`，可删除。

## 安全说明

- FRAM、校准与维护写入都有风险，写入前请先保存并核对备份。
- 各机型支持的命令、地址与值域见对应配置文件。
- FTX-1 默认使用 100 W / 13.8 V 的 195 项服务菜单表；10 W / 电池机型为 255 项，可在服务菜单页切换。数据分别在 `src/radio_cat/data/ftx1/service_items_100w.csv` 与 `service_items.csv`。

## 许可证

PolyForm Noncommercial License 1.0.0，见 `LICENSE`。
