# Yaesu hidden CAT

[简体中文](README.md) | English

A configuration-driven CAT desktop tool: serial / TCP connection, hidden CAT
commands, FRAM read/write, power and bands, service menu, PE calibration, and
full backup and restore.

Each model has its own configuration file; the UI shows or hides features
according to the configuration, and features that are not declared never
appear.

> For personal research only; follow the laws and regulations of your country
> or region, and use at your own risk.

![Command output](img/screenshot-1.webp)

## Features

- Serial or TCP serial-bridge connection; the profile is matched automatically by CAT ID (on mismatch it reports an error and disconnects). After connecting, the command output pane at the bottom shows the device version, power levels, and band information.
- Power / Bands: read and write power levels, region codes, or band combinations according to the configuration.
- Modules: select fields and values with drop-downs and send them to the target module through the configured forwarding command; custom commands are also supported.
- Command output is shown at the bottom of the window and its height is draggable; it is read-only and can be selected and copied. The terminal tab keeps its own output.
- FRAM: view and edit by region, with SPR/SPW, TI-TXT import/export, and full-table backup.
- Service menu and PE calibration: enabled by the configuration.
- Backup & Restore: complete JSON backups with checksum information.
- Multi-language support: UI and configuration display text come from `src/radio_cat/lang/*.json`; switch between Chinese and English from the `|||` → Language menu.

![FRAM read/write](img/screenshot-2.webp)

## Running
Requirements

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

## Executables

```bash
./packaging/build-linux.sh     # Linux
./packaging/build-windows.sh   # Windows (built on Linux through Wine)
```

**Nuitka** compiles Python to C and then to native machine code, improving
runtime efficiency and reducing package size.
The first Windows build downloads MinGW64 automatically through Wine.

All build caches live in `build/` and can be deleted.

![Backup and restore](img/screenshot-3.webp)

## Directory layout

- `src/radio_cat/main.py`: application entry point
- `src/radio_cat/transport.py`: serial/TCP link and CAT command/frame protocol
- `src/radio_cat/core.py`: constants, validation/parsing helpers, and hint text
- `src/radio_cat/file_ops.py`: backup, restore, and JSON/TI-TXT file operations
- `src/radio_cat/profiles.py`: configuration loading and data-file reading
- `src/radio_cat/ui/main_window.py`: desktop UI
- `src/radio_cat/lang/*.json`: UI language files
- `src/radio_cat/profiles/*.json`: per-model configuration
- `src/radio_cat/profiles/profile-template.json.example`: configuration template
- `src/radio_cat/data/<model>/`: model data (FRAM map, region tables, service menu)
- `img/`: UI screenshots
- `packaging/`: packaging scripts
- `dist/`, `build/`: build artifacts and caches

## Configuration

Configuration fields, capability switches, and data files are documented in
[`src/radio_cat/profiles/README.md`](src/radio_cat/profiles/README.md).

## Safety notes

- FRAM, calibration, and maintenance writes are risky; back up and verify before operating.
- Supported commands, addresses, and value ranges are determined entirely by the configuration files.
- Anything not declared in the configuration is never sent by the UI.

## License

GNU General Public License v3.0, see `LICENSE`.
