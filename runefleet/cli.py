"""Runefleet command line."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from aetheragents import cli


def build_parser() -> argparse.ArgumentParser:
    return cli.build_parser(prog="runefleet")


def main(argv: Sequence[str] | None = None) -> int:
    return cli.main(argv, prog="runefleet")


if __name__ == "__main__":
    raise SystemExit(main())
