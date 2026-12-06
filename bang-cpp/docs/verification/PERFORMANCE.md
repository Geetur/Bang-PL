# C++23 VM performance

This run compared the new VM, the executable from the first VM archive,
the Bang Python interpreter, and CPython 3.12.16. The native
builds used GCC 14.2 and GMP on an AMD EPYC 7763. Each workload
used two warmups and 21 randomized paired samples on one logical CPU.
Every timed process or evaluator had fresh state and a checked result.
Execution times exclude source compilation, bytecode loading, startup,
and output. Ratios use the median of the paired samples.

| Workload | Optimized VM | Previous VM | Speed vs. previous VM | CPython | Speed vs. CPython |
| --- | ---: | ---: | ---: | ---: | ---: |
| Recursive Fibonacci | 0.370 ms | 0.500 ms | 1.27× | 1.276 ms | 4.00× |
| Integer accumulation | 0.044 ms | 0.158 ms | 3.18× | 1.054 ms | 22.16× |
| Captured counter | 0.190 ms | 0.650 ms | 3.42× | 0.482 ms | 1.96× |
| Array arithmetic and sum | 0.073 ms | 0.096 ms | 1.22× | 0.176 ms | 2.51× |
| Large-integer modular arithmetic | 0.331 ms | 5.148 ms | 15.44× | 1.869 ms | 5.82× |
| Unicode string scan | 0.234 ms | 0.979 ms | 4.68× | 0.446 ms | 2.31× |
| Dictionary counts | 0.656 ms | 1.565 ms | 2.17× | 1.367 ms | 2.07× |
| Prime sieve | 0.108 ms | 0.540 ms | 4.62× | 0.291 ms | 2.45× |
| Map, filter, and reduce | 0.442 ms | 2.209 ms | 4.83× | 0.884 ms | 1.98× |
| Ragged array traversal | 0.735 ms | 1.409 ms | 2.12× | 0.678 ms | 0.94× |
| Stage, apply, and undo | 1.937 ms | 2.188 ms | 1.19× | — | — |

The optimized VM improved on the previous VM in all 11 workloads,
with a 2.95× geometric-mean speedup. It beat CPython
in 9 of 10 CPU workloads with a 2.98× geometric mean.
The 1.10× per-workload CPython target remains open on ragged-array traversal,
which reached 0.94×. That workload enters the inner loop
2,400 times for rows of zero to four elements, where per-loop costs
make up a larger fraction of the run.

The largest improvement came from eliminating intermediate large integers
in modular expressions. Register instructions reduce dispatch and repeated
scope searches in the sieve, string scan, and captured counter. The checked
array kernels fuse adjacent scalar operations. Counting uses a single key
lookup per item, and pure callbacks reuse bound registers across elements.
The edit engine moves snapshots into receipts to avoid redundant copies.

Source-to-exit medians across the workloads ranged from 2.62 to 6.62 ms.
A separate LTO trial was slower on several workloads, including ragged
traversal. The measurements above use the standard release build.

`benchmark.json` contains the programs, raw timing samples, uncertainty
intervals, heap and dispatch counters, and source-to-exit timings.
`profile.json` retains the original native profiles. `heap-retention.json`
records up to 5,000 stage/apply/undo cycles with live and peak VM object
counts. The live count is sampled before a scheduled collection.

Run the same timing comparison from the repository root.

```sh
python -B bang-cpp/tools/benchmark.py --startup --samples 21 --baseline-bin path/to/previous/bang-vm
```

## Functions with local variables

A follow-up against the VM from the optimized archive added two workloads
with ordinary assignments inside small functions. This run used a GCC/GMP
release build on an AMD EPYC 9V74 and CPython 3.12.16. It used 21 paired
execution samples per case, with two warmups and result checks.

| Workload | Previous VM | Updated VM | CPython | Speed vs. previous VM |
| --- | ---: | ---: | ---: | ---: |
| 12,000 positional calls with three locals | 3.508 ms | 0.740 ms | 1.209 ms | 4.56× |
| 10,000 map callbacks with two locals | 2.215 ms | 0.494 ms | 0.887 ms | 4.62× |

The register tier reserves private slots for eligible straight-line
functions and materializes committed locals on a guard exit. Callback
batches reuse the binding map when writes stay private. Functions with
complex control flow, named arguments, or defaults follow existing call
paths. The paired ratios describe these two workloads.

`local-functions-benchmark.json` records both programs, raw timings, and
the repeat of the existing eleven cases. Reproduce the two new workloads
with a previous VM executable.

```sh
python -B bang-cpp/tools/benchmark.py --case local_calls --case local_callbacks --samples 21 --baseline-bin path/to/previous/bang-vm
```
