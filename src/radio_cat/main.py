# -*- coding: utf-8 -*-
"""应用入口。"""
import argparse
import sys

from . import i18n
from .ui.main_window import launch_gui


def build_argparser():
    p = argparse.ArgumentParser(description="Yaesu hidden CAT")
    p.add_argument("-v", "--verbose", action="store_true",
                   help=i18n.tr('cli.write_debug_information_to_stdout'))
    return p


def cli_main(argv=None) -> int:
    i18n.init()
    args = build_argparser().parse_args(argv)
    try:
        launch_gui(verbose=args.verbose)
    except Exception as e:
        print(i18n.tr('cli.failed_to_start_gui_0').format(e), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(cli_main())
