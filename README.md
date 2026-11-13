# Yaesu Hedden CAT

配置驱动的 Yaesu CAT 桌面工具
隐藏 CAT 命令、FRAM 读写、功率/频段、服务菜单与 PE 校准
支持完整备份与恢复。每个机型使用独立配置。

> 仅供个人研究使用；请遵守所在国家/地区的法律法规，使用风险自负。

![连接与机型选择](img/screenshot-1.webp)

## 功能

- 连接后按权威 CAT ID 校验机型，并自动切换到匹配的机型配置；随后跳到仪表盘显示机型、版本、地区、功率配置。
- 位域机型（FT-891/FTDX10）读取与写入功率等级、TS 频段组合、临时 EXP 扩频，实时预览将写入的 FRAM[7] 字节（十六进制/二进制）。
- 区域机型（FT-710/FTX-1）在“功率 / 频段”页只读写地区码及其对应的功率上限/发射频段；地区码下方表格列出每个区域的上限与频段，选中行后按“写入地区”即可切换。PC / AC 不在本页读写。
- FRAM 页整合区域说明与全表读写：显示现有值与待写值，可导入/导出 `.bin`，支持表格内直接编辑；按机型自动选择成对或单字节 SPR/SPW。
- 备份与恢复用户设置、FRAM、TS/PWR 等；JSON 完整备份含校验信息。
- 配置驱动的分机型能力：不支持的页签与按钮自动隐藏/禁用；隐藏命令面板可发送当前机型声明的原始帧。
- PE 校准页（TX AUDIO EQ/P-EQ）与服务菜单页，按机型能力开放；FT-710/FTX-1 服务菜单使用单字节 FRAM 直接读写。
- 真机验证状态：FT-891 / FTDX10 已通过；FT-710 / FTX-1 尚未做真机验证。仪表盘和顶部栏会显示该标签。

![高级维护](img/screenshot-2.webp)

## 运行

### 需要
+ Python 3.10+
+ Tkinter
+ pyserial
+ brain

```bash
cd src
python -m pip install -r requirements.txt
python main.py
```

***打包后的在release***

无界面备份示例（端口与波特率按电台实际设置修改）：

```bash
python main.py --model ft891 --port /dev/ttyUSB0 --baud 38400 --backup backup.json
```


![功率 / 频段](img/screenshot-3.webp)

## 目录结构

- `src/radio_cat/main.py`：应用启动入口
- `src/radio_cat/transport.py`：串口与 CAT 命令/帧协议（可独立复用）
- `src/radio_cat/core.py`：常量、校验/解析辅助与提示文本
- `src/radio_cat/file_ops.py`：备份、恢复及 JSON/二进制文件操作
- `src/radio_cat/profiles.py`：机型配置加载、结构校验与机型数据加载
- `src/radio_cat/ui/main_window.py`：桌面界面
- `src/radio_cat/profiles/*.json`：每个机型独立配置（FT-891 / FTDX10 / FT-710 / FTX-1）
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
- 数据校验：FRAM 分区边界与各机型 `fram/fram_map.csv` 一致；设置/校准表长度为
  FT-710 261 B、FT-891 302 B、FTDX10 371 B、FTX-1 255 B，均与 FRAM 分区边界吻合；
  服务菜单项为 FT-710 261、FTDX10 294、FT-891 226、FTX-1 255（10 W 表；
  100 W 机的 195 项表在 `FTX-1/service_menu/服务菜单项目表_100W.csv`）。

## 许可证

PolyForm Noncommercial License 1.0.0，见 `LICENSE`。
