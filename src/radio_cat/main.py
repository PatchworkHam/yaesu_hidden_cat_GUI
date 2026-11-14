# -*- coding: utf-8 -*-
"""Application entry point."""
import argparse
import sys

from .core import *
from .ui.main_window import launch_gui


def build_argparser():
    p = argparse.ArgumentParser(description="Yaesu Hedden CAT")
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
