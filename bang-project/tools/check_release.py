"""Check the native preview project flow in a fresh writable directory."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def check_imports(run, workspace: Path) -> None:
    source = workspace / "source imports"
    source.mkdir()
    helpers = source / "helpers"
    helpers.mkdir()
    math = helpers / "math.bang"
    math.write_text("fn twice {x} return x * 2\n_hidden = 8\n", encoding="utf-8")
    counter = source / "counter.bang"
    counter_text = (
        'use indent\nexport next\nprint{"initialized"}\n_count = 40\npublic = 7\n'
        "fn next {}\n    _count += 1\n    return _count\n"
    )
    counter.write_text(counter_text, encoding="utf-8")
    entry = source / "main.bang"
    entry_text = (
        'import "helpers/math.bang"\n'
        'import "counter.bang" as first\n'
        'import "./counter.bang" as second\n'
        "print{math.twice{21}}\n"
        "print{first.next{}, second.next{}}\n"
    )
    entry.write_text(entry_text, encoding="utf-8")
    expected = "initialized\n42\n41 42\n"
    assert run(entry).stdout == expected
    compiled = workspace / "imports.bbc"
    assert run(entry, "--compile", compiled).stdout == ""
    assert run("--bytecode", compiled).stdout == expected
    entry.write_text(
        "use indent\n" + entry_text + 'if true\n    print{"dedented imports work"}\n',
        encoding="utf-8",
    )
    assert run(entry).stdout == expected + "dedented imports work\n"
    same_line = (
        'use indent\nimport "helpers/math.bang"\nif true\n    print{\n'
        '"λ"}; print{math.twice{21}}\n'
    )
    entry.write_text(same_line, encoding="utf-8")
    assert run(entry).stdout == "λ\n42\n"
    entry.write_text(entry_text, encoding="utf-8")

    check_args = ("--check", "--stdin", "--diagnostics-json")
    unsaved = source / "unsaved.bang"
    pending = entry_text + 'write{"must stay unexecuted", "import-write.txt"}\n'
    assert json.loads(run(*check_args, unsaved, source=pending).stdout) == []
    assert not unsaved.exists() and not (workspace / "import-write.txt").exists()

    def diagnostic(text: str, status: int):
        [error] = json.loads(run(*check_args, entry, source=text, status=status).stdout)
        return error

    bad_suffix = same_line.replace("math.twice{21}", "missing")
    bad = diagnostic(bad_suffix, 3)
    assert Path(bad["file"]) == entry
    assert (bad["line"], bad["start"]) == (5, bad_suffix.splitlines()[4].index("missing") + 1)

    counter.write_text(counter_text + "end\n", encoding="utf-8")
    invalid_end = diagnostic(entry_text, 2)
    assert Path(invalid_end["file"]) == counter
    assert (invalid_end["line"], invalid_end["start"]) == (9, 1)
    assert "unexpected 'end'" in invalid_end["message"]
    counter.write_text(counter_text, encoding="utf-8")

    missing = diagnostic('import "missing.bang"\n', 3)
    assert (missing["kind"], missing["line"], missing["start"]) == ("ImportError", 1, 8)
    assert missing["message"] == "cannot import 'missing.bang'"
    assert "[FileError]" in run(source / "missing.bang", status=1).stderr
    assert "relative .bang path" in diagnostic('import "script.py"\n', 3)["message"]
    duplicate = diagnostic(
        'import "helpers/math.bang"\nimport "counter.bang" as math\n', 3
    )
    assert "duplicate import alias" in duplicate["message"]
    nested = diagnostic('fn demo {}\n    import "counter.bang"\nend\n', 2)
    assert nested["line"] == 2 and "file scope" in nested["message"]
    assert "not defined" in diagnostic("export absent\n", 3)["message"]
    hyphen = source / "with-dash.bang"
    hyphen.write_text("value = 2\n", encoding="utf-8")
    assert "as name" in diagnostic('import "with-dash.bang"\n', 3)["message"]
    assert json.loads(run(*check_args, entry, source='import "with-dash.bang" as dash\n').stdout) == []

    (workspace / "external.bang").write_text("public = 42\n", encoding="utf-8")
    outside = run(
        *check_args, "--import-root", source, entry,
        source='import "../external.bang"\n', status=3,
    )
    assert "inside the source root" in json.loads(outside.stdout)[0]["message"]
    assert run(*check_args, entry, source='import "../external.bang"\n').returncode == 0

    another = helpers / "more.bang"
    another.write_text('import "../counter.bang" as reused\nfn read_next {} return reused.next{}\n',
                       encoding="utf-8")
    entry.write_text(entry_text + 'import "helpers/more.bang"\nprint{more.read_next{}}\n',
                     encoding="utf-8")
    assert run(entry).stdout == expected + "43\n"

    private = source / "private.bang"
    private.write_text(entry_text + "print{math._hidden}\n", encoding="utf-8")
    message = "module 'helpers/math.bang' has no field '_hidden'; available fields: twice"
    failure = run(private, status=4).stderr
    assert message in failure and "__bang_project_" not in failure
    run(private, "--compile", compiled)
    assert message in run("--bytecode", compiled, status=4).stderr
    private.write_text(entry_text + "print{first.public}\n", encoding="utf-8")
    assert "module 'counter.bang' has no field 'public'; available fields: next" in run(
        private, status=4
    ).stderr

    math.write_text("fn twice {x}\n    return x +\nend\n", encoding="utf-8")
    broken = diagnostic(entry_text, 2)
    assert Path(broken["file"]) == math and broken["line"] == 2
    math.write_text("fn twice {x} return 1 / x\n", encoding="utf-8")
    entry.write_text('import "helpers/math.bang"\nprint{math.twice{0}}\n', encoding="utf-8")
    assert f"{math.as_posix()}:1:" in run(entry, status=4).stderr

    counter.write_text('import "helpers/more.bang"\n', encoding="utf-8")
    cycle = diagnostic(entry_text, 3)
    assert "import cycle" in cycle["message"] and Path(cycle["file"]) == another


def check(vm: Path, workspace: Path) -> None:
    project = workspace / "grid project"
    shutil.copytree(ROOT / "examples/grid-project", project)

    def run(*args: str | Path, source: str | None = None, status: int = 0):
        result = subprocess.run(
            [str(vm), *map(str, args)], cwd=workspace,
            input=source, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        assert result.returncode == status, (
            result.args, result.returncode, result.stdout, result.stderr
        )
        return result

    entry = project / "src/main.bang"
    module = project / "src/grid.bang"
    lock = project / "bang.lock"
    vendor = project / "vendor/tiles.bang"

    expected_digest = hashlib.sha256(vendor.read_text(encoding="utf-8").encode()).hexdigest()
    assert json.loads(lock.read_text())["sources"]["vendor/tiles.bang"] == expected_digest
    assert "Undone, wall kept  A.B. / ...#" in run(entry).stdout
    assert "Undone, wall kept  A.B. / ...#" in run("--project", project).stdout
    assert "2/2 test files passed" in run("--project", project, "--test").stdout

    unsaved = 'write{"should never run", "created.txt"}\n' + entry.read_text(encoding="utf-8")
    check_args = ("--check", "--stdin", "--diagnostics-json", "--project", project)
    assert json.loads(run(*check_args, entry, source=unsaved).stdout) == []
    assert not (workspace / "created.txt").exists() and not (project / "created.txt").exists()
    assert "should never run" not in entry.read_text(encoding="utf-8")

    bad = 'print{f"😀 {unknown}"}\n' + module.read_text(encoding="utf-8")
    [diagnostic] = json.loads(run(*check_args, module, source=bad, status=3).stdout)
    assert Path(diagnostic["file"]) == module
    assert (diagnostic["kind"], diagnostic["line"], diagnostic["start"]) == ("SemanticError", 1, 12)

    runtime_error = project / "tests/merge.bang"
    runtime_error.write_text('assert{false, message="expected test failure"}\n', encoding="utf-8")
    failure = run("--project", project, "--test", status=1)
    assert "FAIL tests/merge.bang" in failure.stdout and "PASS tests/undo.bang" in failure.stdout
    assert f"{runtime_error.as_posix()}:1:1: BANG ERROR" in failure.stderr

    original = vendor.read_bytes()
    vendor.write_bytes(original.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    run("--project", project, "--check")
    vendor.write_bytes(original + b"\n# Changed dependency\n")
    mismatch = run("--project", project, "--check", status=2)
    assert "dependency lock is missing or changed" in mismatch.stderr
    run("--project", project, "--lock")
    run("--project", project, "--check")
    vendor.write_bytes(original)
    run("--project", project, "--lock")

    manifest = project / "bang.json"
    setup = json.loads(manifest.read_text(encoding="utf-8"))
    vendor.write_bytes(b'import "../src/grid.bang"\n' + original)
    assert "import cycle" in run("--project", project, "--check", status=3).stderr
    vendor.write_bytes(original)
    setup["dependencies"] = ["../outside.bang"]
    (workspace / "outside.bang").write_text("outside = 2\n", encoding="utf-8")
    manifest.write_text(json.dumps(setup), encoding="utf-8")
    assert "path must stay inside" in run("--project", project, "--check", status=2).stderr

    generated = project / "vendor/costs.bang"
    producer = ROOT / "examples/grid-project/python/export_tiles.py"
    subprocess.run(
        [sys.executable, "-B", str(producer), str(generated)],
        check=True, cwd=workspace, timeout=20,
    )
    setup["dependencies"] = ["vendor/costs.bang", "src/grid.bang"]
    manifest.write_text(json.dumps(setup), encoding="utf-8")
    previous = entry.read_text(encoding="utf-8")
    verify_data = 'assert{cost_data.costs["mean"] == 5.0 && cost_data.costs["cells"] == [2, 5, 8]}\n'
    entry.write_text('import "../vendor/costs.bang" as cost_data\n' + previous + verify_data,
                     encoding="utf-8")
    run("--project", project, "--lock")
    run("--project", project)
    assert "vendor/tiles.bang" in json.loads(lock.read_text())["sources"]
    vendor.write_bytes(original + b"\n# changed transitive import\n")
    assert "dependency lock" in run("--project", project, "--check", status=2).stderr

    legacy = workspace / "legacy manifest"
    legacy.mkdir()
    legacy_module = legacy / "math.bang"
    legacy_entry = legacy / "main.bang"
    legacy_manifest = legacy / "bang.json"
    legacy_module.write_text("fn double {x} return x * 2\n", encoding="utf-8")
    legacy_entry.write_text("print{math.double{21}}\n", encoding="utf-8")
    legacy_config = {
        "version": 1,
        "entry": "main.bang",
        "modules": {"math": {"file": "math.bang", "exports": ["double"]}},
        "uses": ["math"],
        "dependencies": ["math"],
    }
    legacy_manifest.write_text(json.dumps(legacy_config), encoding="utf-8")
    run("--project", legacy, "--lock")
    assert run("--project", legacy).stdout == "42\n"
    legacy_entry.write_text("print{math._hidden}\n", encoding="utf-8")
    assert "module 'math.bang' has no field '_hidden'" in run("--project", legacy, status=4).stderr

    del legacy_config["dependencies"]
    legacy_manifest.write_text(json.dumps(legacy_config), encoding="utf-8")
    legacy_module.unlink()
    [missing_module] = json.loads(
        run("--project", legacy, "--check", "--diagnostics-json", status=3).stdout
    )
    assert missing_module["kind"] == "ImportError" and Path(missing_module["file"]) == legacy_entry
    assert "cannot read" in missing_module["message"] and "math.bang" in missing_module["message"]

    check_imports(run, workspace)

    measured = workspace / "profile.bang"
    measured.write_text(
        'a=[0]\np=edit a\n  a[0]=1\nend\n'
        'assert{preview{p} == [1]}\nc=apply{p}\nassert{c.ok && undo{c.receipt}.ok}\n',
        encoding="utf-8",
    )
    reported = run(measured, "--edit-stats")
    assert all(value["calls"] == 1 for value in json.loads(reported.stderr)["edits"].values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vm", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="Bang preview smoke ") as directory:
        check(args.vm.resolve(), Path(directory).resolve())
    print("Source imports, projects, native diagnostics, locks, Python data, and edit timings passed.")


if __name__ == "__main__":
    main()
