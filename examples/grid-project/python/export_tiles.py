"""Example of exporting Python-calculated data for use in a Bang module."""

import sys
from pathlib import Path
from statistics import fmean

repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "bang-project/tools"))
from python_data import write_module  # noqa: E402


def main() -> None:
    output = Path(sys.argv[1]) if len(sys.argv) == 2 else Path("costs.bang")
    write_module(output, {"costs": {"cells": [2, 5, 8], "mean": fmean([2, 5, 8])}})


if __name__ == "__main__":
    main()
