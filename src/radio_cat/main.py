# -*- coding: utf-8 -*-
"""应用入口。"""
import argparse
import sys

from .ui.main_window import launch_gui


def build_argparser():
    p = argparse.ArgumentParser(description="Yaesu hidden CAT")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="stdout输出调试信息")
    return p


def cli_main(argv=None) -> int:
    args = build_argparser().parse_args(argv)
    try:
        launch_gui(verbose=args.verbose)
    except Exception as e:
        print(f"无法启动 GUI: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli_main())
