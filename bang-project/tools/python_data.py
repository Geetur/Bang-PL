"""Export Python data as a deterministic Bang module. Python 3.10+."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import tempfile
from pathlib import Path

ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\b": "\\b",
    "\f": "\\f",
    "\v": "\\v",
}
RESERVED = {
    "if", "elif", "else", "for", "while", "break", "continue", "return", "end",
    "fn", "data", "edit", "in", "error", "true", "false", "none",
}


def bang_literal(value: object) -> str:
    """Encode JSON-shaped data using the existing Bang literal syntax."""
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        if "\0" in value:
            raise ValueError("Bang source cannot contain a NUL character")
        return '"' + "".join(ESCAPES.get(char, char) for char in value) + '"'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("exported numbers must be finite")
        return "float{" + bang_literal(repr(value)) + "}"
    if isinstance(value, list | tuple):
        return "[" + ", ".join(bang_literal(item) for item in value) + "]"
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        pairs = [[key, item] for key, item in value.items()]
        return "dict{" + bang_literal(pairs) + "}"
    raise ValueError(f"cannot export {type(value).__name__}; use JSON-shaped data")


def write_module(path: Path, exports: dict[str, object]) -> None:
    """Write a module whose named values can be declared as project exports."""
    lines = []
    for name, value in exports.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or name in RESERVED:
            raise ValueError(f"invalid export name {name!r}")
        if name in {"dict", "float"}:
            raise ValueError(f"export name {name!r} is used by the data encoder")
        lines.append(f"{name} = {bang_literal(value)}\n")
    contents = "".join(lines).encode("utf-8")
    path = Path(path)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=path.name + ".", delete=False
    ) as output:
        temp = Path(output.name)
        try:
            output.write(contents)
            output.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("json_file", type=Path)
    parser.add_argument("module", type=Path)
    parser.add_argument("--name", default="value", help="Bang value to export")
    args = parser.parse_args()
    try:
        data = json.loads(args.json_file.read_text(encoding="utf-8"))
        write_module(args.module, {args.name: data})
    except (ValueError, OSError, RecursionError) as error:
        parser.exit(1, f"Python data export failed: {error}\n")


if __name__ == "__main__":
    main()
