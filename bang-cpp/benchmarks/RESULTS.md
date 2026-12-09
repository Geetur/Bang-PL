# Sparse grid benchmark

Both implementations stage exactly three increments on a fixed-shape integer grid, materialize a detached preview, apply a checked edit, and undo it using its receipt. They check the board after each phase. The Python implementation keeps immutable rows with per-cell revision objects and copies only affected rows when committing. Its preview copies the entire grid.

Five fresh processes per engine and size each performed twenty round trips. Each phase is the median of the five per-run means, in microseconds. Peak RSS is the median process high-water mark, in MiB. The full sample set includes wall times and native VM collection counts. The measured VM was the C++23 static Linux x64 build, paired with CPython 3.12.16.

| Grid | Runtime | Stage (µs) | Preview (µs) | Apply (µs) | Undo (µs) | Peak RSS (MiB) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 32×32 | Bang C++ VM | 143.40 | 9.05 | 52.67 | 106.27 | 14.12 |
| 32×32 | CPython | 1.04 | 24.28 | 3.52 | 2.92 | 14.12 |
| 128×128 | Bang C++ VM | 4,618.85 | 84.92 | 685.92 | 3,954.93 | 69.32 |
| 128×128 | CPython | 1.20 | 297.28 | 6.22 | 4.48 | 14.12 |
| 256×256 | Bang C++ VM | 4,884.28 | 304.20 | 906.59 | 3,172.51 | 159.45 |
| 256×256 | CPython | 1.45 | 1,220.47 | 9.98 | 6.27 | 15.00 |

At 256×256, Bang materialized the preview 4.0× as fast. Staging and undo account for most of the time measured inside Bang's four edit operations. Bang's stage opens by capturing and cloning the reachable graph and closes by freezing the transition. Its undo inverts a plan and applies the resulting transition. The Python model can keep the old grid by reference and allocate rows only for cells that change.

The first VM optimization to try is sharing immutable row states across snapshots and copying rows on the first staged write. Re-run this workload to measure the effect on stage, undo, and peak RSS. Keep alias identity, stale revision detection, detached previews, and disjoint undo in the conformance checks. Only optimize the validator or commit path after measuring it separately.

## Reproduce

From the repository root, run:

    python bang-cpp/benchmarks/sparse_grid.py --vm bang-cpp/build/release/bang-vm --out sparse-grid-local.json

Use the native executable for your platform. The program checks identical output and call counts before recording measurements.
