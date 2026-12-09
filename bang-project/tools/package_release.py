"""Package a platform VSIX, native CLI, and runnable starter project."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]


def add(archive: ZipFile, path: str, contents: bytes, executable: bool = False) -> None:
    entry = ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0))
    entry.create_system = 3
    entry.external_attr = (0o100755 if executable else 0o100644) << 16
    entry.compress_type = ZIP_DEFLATED
    archive.writestr(entry, contents)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vm", type=Path, required=True)
    parser.add_argument(
        "--target", required=True, choices=["win32-x64", "linux-x64", "darwin-arm64"]
    )
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    vm = args.vm.resolve()
    version = json.loads((ROOT / "bang-vscode/package.json").read_text(encoding="utf-8"))["version"]
    actual = subprocess.check_output([str(vm), "--version"], text=True)
    if f" VM {version} " not in actual:
        parser.error(f"the VM version must match extension version {version}")

    args.out.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, "-B", str(ROOT / "bang-vscode/tools/package.py"),
        "--native", str(vm), "--target", args.target, "--out", str(args.out),
    ], check=True)
    vsix = args.out / f"bang-language-{version}-{args.target}.vsix"
    kit = args.out / f"Bang-{version}-{args.target}.zip"
    exe = "bang-vm.exe" if args.target.startswith("win32-") else "bang-vm"
    quick_start = rf"""# Bang {version}

1. Extract this archive.
2. In desktop VS Code 1.85 or newer, choose **Extensions → … → Install from VSIX**.
   Select **{vsix.name}**.
3. Open the **grid-project** folder. Open **src/main.bang** and click **Run Current File**.
4. Run **Bang: Test Project** from the Command Palette to run both test files.

The platform VSIX includes the VM used for Run, project tests, and live checking.

## Terminal

From the extracted folder in Windows PowerShell, run:

    .\bin\bang-vm.exe --project .\grid-project
    .\bin\bang-vm.exe --project .\grid-project --test

On Linux and macOS, run:

    ./bin/bang-vm --project ./grid-project
    ./bin/bang-vm --project ./grid-project --test

The example imports its helpers from its Bang source. You can run its entry directly:

    .\bin\bang-vm.exe .\grid-project\src\main.bang

On Linux and macOS use **./bin/bang-vm ./grid-project/src/main.bang**.

The example previews two moves, commits both, and undoes the commit while preserving a wall.
"""
    example = ROOT / "examples/grid-project"
    with ZipFile(kit, "w") as archive:
        add(archive, "QUICKSTART.md", quick_start.encode("utf-8"))
        add(archive, "LICENSE", (ROOT / "LICENSE").read_bytes())
        add(archive, f"bin/{exe}", vm.read_bytes(), executable=True)
        add(archive, vsix.name, vsix.read_bytes())
        for item in sorted(example.rglob("*")):
            relative = item.relative_to(example)
            if not item.is_file() or {"__pycache__", "python"} & set(relative.parts):
                continue
            add(archive, f"grid-project/{relative.as_posix()}", item.read_bytes())

    checksums = args.out / f"SHA256SUMS-{args.target}.txt"
    checksums.write_text("".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in (kit, vsix)
    ), encoding="utf-8")
    print(kit)


if __name__ == "__main__":
    main()
