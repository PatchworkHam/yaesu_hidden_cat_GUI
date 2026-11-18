# 机型配置说明

每个机型一个 JSON 文件，放在本目录，文件名即 `id`。程序启动时加载
`profiles/*.json`，逐项校验；结构不合法的配置会被跳过并在终端给出警告。
模板见 `profile-template.json.example`。

配置里只写数据，不写代码；界面、命令与地址都从配置读取。

---

## 1. 顶层字段

| 字段 | 说明 |
|---|---|
| `id` | 唯一标识，仅字母、数字、下划线、连字符 |
| `name` | 显示名称 |
| `cat_id` | `ID;` 回包中的机型串，用于连接时自动匹配 |
| `ve_magic` | `VE` 查询使用的魔术串 |
| `service_code` | `JP` / `ZZ` 共用的 4 位十六进制服务码 |
| `serial` | 串口默认参数：`baud_default`、`data_bits`、`parity`、`stop_bits`、`flow_control_mode` |
| `responses` | 各命令回包长度：`id_length`、`ve_length`、`jp_length`、`fd_length` 等 |
| `fram` | `config_pair_addr`、`sp_mode`（`pair` 或 `single_byte`） |
| `power` | 功率 / 频段模型，见 §2 |
| `settings_table` | 设置表范围：`start_addr`、`end_addr`、`length` |
| `dumps` | `e0_length`、`e8_length` |
| `service_menu` | 服务菜单表与 SPN 配置，见 §4 |
| `service_mode` | 服务模式入口值 `enter_value` |
| `pe_calibration` | PE 参数均衡的选择子、地址与映射 |
| `data_files` | 数据文件相对路径，见 §5 |
| `capabilities` | 功能开关，见 §6 |
| `hidden_commands` | 该机型可用的隐藏命令列表 |
| `submodules` | 子模块定义，见 §3 |
| `verified` | 是否已实机核对 |

---

## 2. 功率 / 频段

`power.model` 三选一：

| 值 | 含义 |
|---|---|
| `bitfield` | 功率等级、TS、EXP 是同一配置字节的位域 |
| `region` | 地区码选择发射频段与功率上限行 |

### 2.1 位域模型

`power_mask`、`ts_mask`、`exp_bit`、`exp_mask`、`exp_value`、`exp_on_values`、
`levels`、`ts_tables`、`exp_table`、`mode_tables`、`ts_invalid`、`ts_conditional`。

### 2.2 地区模型

```json
"region": {
  "note": "",
  "codes": {
    "0x0000": {"name": "", "row": 0, "bands": [[1.8, 2.0]], "bands_note": ""}
  },
  "cap_rows": [[100, 100, 50, 25, 25]]
}
```

- `codes`：地区码 → 名称、功率上限行 `row`、发射频段 `bands`（MHz）。
- `bands` 为空时可用 `bands_note` 说明原因。
- `cap_rows`：功率上限行表，列数与机型一致。

### 2.3 功率等级字节（`class_flags`）

只在配置了该段的机型出现，未配置则不显示。

```json
"class_flags": {
  "exclusive": true,
  "on": 1,
  "off": 0,
  "note": "",
  "items": [
    {"id": "p1", "name": "100 W", "addr": "0x3CA3",
     "sync": {"module": "pa", "field": "model_id", "value": "0xD8B1"}},
    {"id": "p2", "name": "50 W", "addr": "0x3CA4",
     "sync": {"module": "pa", "field": "model_id", "value": "0x4B1F"}}
  ]
}
```

- `items[].addr`：FRAM 地址（十六进制字符串或整数）。
- 写入时选中项写 `on`；`exclusive=true` 时其余已声明项写 `off`。
- `sync`：写入该等级后，自动把 `module` / `field` 写成 `value`；
  `value` 必须是该字段 `values` 中的键。

---

## 3. 子模块（`submodules`）

子模块是主控之外的处理器。代码不写死任何模块名，全部由配置描述；
数组为空时“子模块”页自动禁用。

```json
"submodules": [{
  "id": "pa",
  "name": "",
  "frame_prefix": "EXT3",
  "note": "",
  "forward": {
    "command": "SPT",
    "direction": "W",
    "key": "EX",
    "key_from_payload": true,
    "max_payload": 32,
    "note": ""
  },
  "direct": {
    "read_command": "JP",
    "read_key": "XXXX",
    "read_response_length": 25,
    "read_value_offset": 6,
    "read_value_length": 4,
    "read_warning": "",
    "write_command": "JP",
    "write_key": "XXXX",
    "write_value_length": 4,
    "write_complement": true
  },
  "ops": {
    "write_byte": {"name": "MW"},
    "read_word": {"name": "MR"}
  },
  "fields": [
    {"id": "model_id", "name": "", "offset": 1, "size": 2,
     "endian": "big", "values": {"0000": ""},
     "write": {"op": "write_byte"}}
  ]
}]
```

| 段 | 说明 |
|---|---|
| `frame_prefix` | 子模块帧前缀 |
| `forward` | 转发命令；`key_from_payload=true` 表示载荷前 2 字符同时充当命令键 |
| `direct` | 可选的直接读/写标识命令；`write_complement=true` 自动补反码 |
| `ops.write_byte` | 按字节写的操作名，参数固定为 4 位十六进制偏移与值 |
| `ops.read_word` | 读 16 位字的操作名，参数为 4 位十六进制偏移 |
| `fields` | 已知字段：偏移、字节数、端序、已知取值、写操作 |

子模块页的所有发送都走 `forward`；`direct` 仅供程序调用或备用。
`fields[].values` 是值的唯一定义处，界面只列这些取值。

---

## 4. 服务菜单

```json
"service_menu": {
  "default_variant": "a",
  "variants": [
    {"id": "a", "label": "", "data_key": "service_items"}
  ],
  "spn": {
    "format": "index_rw",
    "index_base": 1,
    "read": true,
    "read_length": 6,
    "save_rw": "S",
    "save_writes_value": false
  }
}
```

`variants` 可切换多张服务菜单表；`data_key` 指向 `data_files` 中的键。

---

## 5. 数据文件

```json
"data_files": {
  "fram_map": "data/<model>/fram_map.csv",
  "service_items": "data/<model>/service_items.csv",
  "service_items_100w": "data/<model>/service_items_100w.csv"
}
```

路径相对 `src/radio_cat/`，且必须位于该目录内。

---

## 6. 功能开关（`capabilities`）

未开启的开关会让对应页签或按钮自动隐藏/禁用。常用项：

| 键 | 作用 |
|---|---|
| `quick_commands` | 高级维护页 |
| `fram_raw_access` / `fram_raw_write` / `fram_full_read` | FRAM 页与备份 |
| `service_menu` / `service_mode` | 服务菜单与入口 |
| `pe_calibration` | PE 参数均衡 |
| `jp_write` | 地区码 / JP 写入 |
| `power_config_read` / `power_class_write` / `ts_exp_write` | 功率与频段写入 |
| `full_backup` | 备份与恢复页 |
| `fd_read` / `fd_write` / `kt_read` / `kt_write` / `ek` / `eo` | 维护命令 |
| `spa_we` / `spa_rd` / `spa_cl` / `spa_et` | 服务模式下的 SP 操作 |
| `spm_tr` / `spm_t2` / `spsdr` | 测量与 SDR 读取 |

---

## 7. 编写与校验

1. 复制 `profile-template.json.example` 为 `<id>.json`；
2. 只填写已确认的字段，未知项留 `null` 或空；
3. 启动程序或执行 `load_rig_profiles()` 检查结构；
4. 涉及写入的字段先在只读路径确认，再实机验证。

配置结构不合法时，程序会跳过该文件并输出警告，不影响其他机型。
