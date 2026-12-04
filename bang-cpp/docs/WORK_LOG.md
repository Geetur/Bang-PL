# Implementation checkpoint

The C++23 VM accepts Bang source and bytecode through one executable.
The source pipeline, runtime, edit engine, compatibility harness, and
build settings live in this directory. The supplied archive remains the
reference and its 46 original files pass the byte inventory check.

The release build was exercised on Linux x86-64 with GCC 14.2 and GMP.
The compatibility harness reuses the existing reference tests and
compares effects, ordered output, source diagnostics, and final visible
state with aliases and cycles. See `verification/README.md` for the
release checks and `verification/PERFORMANCE.md` for the speed results.

The subsequent optimization pass added a guarded register tier, shared call
entry for functional builtins, checked array fusion, and exact modular
arithmetic that can avoid large temporary integers. The work also removed
copies in edit projection and commit preparation. The performance report
compares this source against the executable from the first VM archive.

Linux with GCC and GMP is the verified build. Windows/MSVC and the Boost
backend still require platform validation.
