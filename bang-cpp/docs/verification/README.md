# Verification record

The reference is the uploaded `Bang-PL-main (17).zip`.
`../../reference_manifest.json` records the archive hash and the hashes of
all 46 original files. The package preserves the original entries and
their archive metadata. The compatibility tools read the reference suites
directly.

| Surface | Verification |
| --- | --- |
| Original interpreter | 257 parser and regression unittest methods passed |
| Native source | 390 existing evaluator cases and 14,137 regression comparisons passed |
| Previous bytecode emitter | 390 existing evaluator cases passed |
| Register tier disabled | The same 390 evaluator cases passed with `--no-regions` |
| Mixed runtime inputs | 888 seeded comparisons passed across both register-tier modes |
| Frontend and examples | 309 semantic cases, 111 parser snippets, 19 lexical diagnostics, and 16 example programs matched |
| Runtime boundaries | Checked fallback diagnostics, captured stores, tracked writes, Unicode iteration, edit work accounting, stdin, file effects, and tracing |
| Sanitizers | 390 evaluator cases in each GC mode, 1,137 focused regression comparisons with forced GC, and runtime and loader checks passed |
| Atomic commit | Five injected interruptions restored the original object state under the sanitizer build |

The differential runner compares exit status, ordered stdout and stderr,
diagnostic spans, and a graph of visible state. The graph preserves
aliases, cycles, record constructors, dictionary order, and value types.
Sets compare by membership. The full regression run allowed a different
order of identical conflict rows in 708 cases. The Python reference can
produce either enumeration order across processes, as recorded in
`conflict-order-reference.json`. Ordered output and diagnostics were
compared as written.

The release binary was built on Linux x86-64 with GCC 14.2 and GMP.
AddressSanitizer and UndefinedBehaviorSanitizer ran with leak detection
disabled because LeakSanitizer fails under the host's process tracer.
The sanitizer JSON files identify the binary and test modes.
Windows/MSVC, CMake, and the Boost backend still need platform verification.

`PERFORMANCE.md` summarizes the benchmark. `benchmark.json` contains
paired measurements and executable hashes. `profile.json` contains the
instrumented profiles of the original native binary that guided the changes.

## Local variables in the register tier

The follow-up uses `Bang-PL-main (19).zip`. The Linux GCC/GMP release
build passed 14,137 regression comparisons and all 390 evaluator cases
with each frontend. The boundary suite also passed with optimizations
enabled and with forced collection. Added cases cover global shadowing,
captured writes, and restoring locals before evaluating a failed guard
in the stack VM. ASan and UBSan passed the runtime and loader boundary
checks and 390 evaluator cases with forced collection. The harness
reports differences from the initial reference archive while testing the
current checkout.

See `local-functions-benchmark.json` for the updated executable hash,
the two call workloads, and the rerun of the earlier benchmarks.
