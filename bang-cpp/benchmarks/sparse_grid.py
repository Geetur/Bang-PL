"""Compare native Bang and a Python fixed-grid model on three sparse cell writes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
PHASES = ("stage", "preview", "apply", "undo")


@dataclass(frozen=True, slots=True)
class Cell:
    # Object identity is the revision of this cell.
    value: int


Board = tuple[tuple[Cell, ...], ...]
Point = tuple[int, int]
Write = tuple[Point, int]


@dataclass(frozen=True, slots=True)
class Edit:
    base: Board
    writes: tuple[Write, ...]


def stage(board: Board, points: tuple[Point, ...]) -> Edit:
    return Edit(board, tuple(((r, c), board[r][c].value + 1) for r, c in points))


def preview(edit: Edit) -> list[list[int]]:
    view = [[cell.value for cell in row] for row in edit.base]
    for (row, column), value in edit.writes:
        view[row][column] = value
    return view


def apply(board: Board, plan: Edit) -> tuple[Board, Edit] | None:
    if any(board[r][c] is not plan.base[r][c] for (r, c), _ in plan.writes):
        return None
    changed_rows = {}
    previous = []
    for (row, column), value in plan.writes:
        if row not in changed_rows:
            changed_rows[row] = list(board[row])
        previous.append(((row, column), board[row][column].value))
        changed_rows[row][column] = Cell(value)
    updated = list(board)
    for row, contents in changed_rows.items():
        updated[row] = tuple(contents)
    next_board = tuple(updated)
    return next_board, Edit(next_board, tuple(previous))


def model(side: int, rounds: int) -> None:
    zero = Cell(0)
    board = tuple((zero,) * side for _ in range(side))
    points = ((0, 0), (side // 2, side // 2), (side - 1, side - 1))
    durations = dict.fromkeys(PHASES, 0)

    def timed(phase: str, operation: Callable, *args):
        start = perf_counter_ns()
        result = operation(*args)
        durations[phase] += perf_counter_ns() - start
        return result

    for _ in range(rounds):
        plan = timed("stage", stage, board, points)
        assert len(plan.writes) == 3
        view = timed("preview", preview, plan)
        assert all(view[row][col] == 1 for row, col in points)
        view[0][0] = 5
        assert board[0][0].value == 0
        applied = timed("apply", apply, board, plan)
        assert applied is not None
        board, receipt = applied
        assert all(board[row][col].value == 1 for row, col in points)
        restored = timed("undo", apply, board, receipt)
        assert restored is not None
        board, _ = restored
        assert all(board[row][col].value == 0 for row, col in points)
    print("OK", side, rounds)
    print(json.dumps({"edits": {
        phase: {"calls": rounds, "nanoseconds": duration}
        for phase, duration in durations.items()
    }}), file=sys.stderr)


def measure_child(command: list[str]) -> None:
    # Each measurement starts in a fresh worker, so child peak RSS is per process.
    started = perf_counter_ns()
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    wall_ns = perf_counter_ns() - started
    if result.returncode:
        raise RuntimeError(f"{command[0]} exited {result.returncode}\n{result.stderr}")
    rss_kib = None
    if sys.platform in ("linux", "darwin"):
        import resource

        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        rss_kib = rss / 1024 if sys.platform == "darwin" else rss
    reports = [json.loads(line) for line in result.stderr.splitlines()]
    print(json.dumps({
        "output": result.stdout.strip(), "wall_ns": wall_ns, "peak_rss_kib": rss_kib,
        "profile": next(report["edits"] for report in reports if "edits" in report),
        "vm_stats": next((report for report in reports if "instructions" in report), None),
    }))


def run_sample(command: list[str], side: int, rounds: int) -> dict:
    result = subprocess.run(
        [sys.executable, "-B", str(__file__), "--measure", *command],
        capture_output=True, text=True, check=True, timeout=125,
    )
    sample = json.loads(result.stdout)
    if sample["output"] != f"OK {side} {rounds}":
        raise ValueError("benchmark versions disagree on grid state")
    if any(sample["profile"][phase]["calls"] != rounds for phase in PHASES):
        raise ValueError("expected exactly one measured operation per phase and round")
    return sample


def summarize(samples: list[dict]) -> dict:
    median_phase = {
        phase: statistics.median(
            sample["profile"][phase]["nanoseconds"] / sample["profile"][phase]["calls"] / 1_000
            for sample in samples
        ) for phase in PHASES
    }
    peaks = [sample["peak_rss_kib"] for sample in samples if sample["peak_rss_kib"] is not None]
    return {
        "phase_us": median_phase,
        "peak_rss_mib": statistics.median(peaks) / 1024 if peaks else None,
        "wall_ms": statistics.median(sample["wall_ns"] for sample in samples) / 1_000_000,
    }


def main() -> None:
    if sys.argv[1:2] == ["--model"]:
        model(*map(int, sys.argv[2:]))
        return
    if sys.argv[1:2] == ["--measure"]:
        measure_child(sys.argv[2:])
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vm", type=Path, required=True)
    parser.add_argument("--sizes", type=int, nargs="+", default=[32, 128, 256])
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if min(args.sizes) < 3 or min(args.rounds, args.repeats) < 1:
        parser.error("sizes must be at least 3 and rounds and repeats must be positive")

    vm = str(args.vm.resolve())
    metadata = {
        "host": platform.platform(), "machine": platform.machine(),
        "python": platform.python_version(),
        "vm": subprocess.check_output([vm, "--version"], text=True).strip(),
        "vm_sha256": hashlib.sha256(Path(vm).read_bytes()).hexdigest(),
        "cpu_count": os.cpu_count(),
        "rounds": args.rounds,
        "repeats": args.repeats,
        "cases": [],
    }
    source = (HERE / "sparse_grid.bang").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="bang-grid-bench-") as directory:
        for side in args.sizes:
            program = Path(directory) / "case.bang"
            program.write_text(f"side = {side}\nrounds = {args.rounds}\n{source}", encoding="utf-8")
            commands = {
                "bang": [vm, str(program), "--no-fs", "--edit-stats", "--stats"],
                "python": [
                    sys.executable, "-B", str(__file__), "--model", str(side), str(args.rounds)
                ],
            }
            samples = {name: [] for name in commands}
            for _ in range(args.repeats):
                for name, command in commands.items():
                    samples[name].append(run_sample(command, side, args.rounds))
            metadata["cases"].append({
                "side": side, "writes": 3, "samples": samples,
                **{name: summarize(measurements) for name, measurements in samples.items()},
            })
            for name, measurements in samples.items():
                case = summarize(measurements)
                elapsed = ", ".join(f"{phase} {case['phase_us'][phase]:.2f} µs" for phase in PHASES)
                peak = case["peak_rss_mib"]
                memory = f"{peak:.2f} MiB peak RSS" if peak is not None else "peak RSS unavailable"
                print(f"{side}x{side} {name:6s} {elapsed}, {memory}", flush=True)
    if args.out:
        args.out.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
