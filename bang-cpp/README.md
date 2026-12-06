# Bang C++23 VM

`bang-vm` is an independent native implementation of Bang. It compiles source
into bytecode and executes it in the same process. The original `bang/` package
is the reference engine. Both implementations run the existing `.bang` files.

## Build and run

Build from the repository root with a C++23 compiler, CMake 3.25 or later, and
Boost.Multiprecision headers. CMake can use GMP when Boost is unavailable.
Use an appropriate CMake toolchain file or `Boost_ROOT` if the headers are
installed outside the compiler's search paths.

On Windows with a Visual Studio C++ toolchain:

```powershell
cmake -S bang-cpp -B bang-cpp/build/cmake
cmake --build bang-cpp/build/cmake --config Release
.\bang-cpp\build\cmake\bin\Release\bang-vm.exe .\examples\input2.bang
```

On Linux with GCC or Clang:

```sh
cmake -S bang-cpp -B bang-cpp/build/cmake -DCMAKE_BUILD_TYPE=Release
cmake --build bang-cpp/build/cmake --parallel
bang-cpp/build/cmake/bin/bang-vm examples/input2.bang
```

The GCC build script also works without CMake. Link-time optimization is
optional. The build uses the original source only to regenerate the builtin
signature table. The VM can run after the executable is moved out of the repo.

```sh
python -B bang-cpp/tools/build.py
bang-cpp/build/release/bang-vm examples/input2.bang
```

`--no-fs`, `--trace`, and `--max-call-depth N` control the same interpreter
behaviors as in the reference CLI. The native `--tokens` and `--ast` flags
print JSON for debugging. Run the Python frontend and evaluator with
`python -m bang file.bang`.

The VM uses register instructions for eligible loops and small calls.
`--no-regions` disables this tier for comparison. `--stats` reports timing,
garbage collection, and register-tier execution counters on stderr.
`docs/DESIGN.md` describes the execution and fallback contracts.
Eligible straight-line functions use call-local register slots for private
assignments. A fallback restores the completed assignments in the VM frame.

## Bytecode and verification

```sh
bang-cpp/build/release/bang-vm examples/input2.bang --compile bang-cpp/build/example.bbc
bang-cpp/build/release/bang-vm --bytecode bang-cpp/build/example.bbc
bang-cpp/build/release/bang-vm --disassemble bang-cpp/build/example.bbc
python -B bang-cpp/tools/check.py --native-source
python -B bang-cpp/tools/check.py --native-source --regressions
python -B bang-cpp/compat/check_boundaries.py
python -B bang-cpp/tools/benchmark.py --startup
# Compare against a saved executable from the previous build
python -B bang-cpp/tools/benchmark.py --baseline-bin path/to/previous/bang-vm
```

`tools/compile.py` is the reference frontend adapter for bytecode differential
testing. It emits bytecode without invoking the Python evaluator. Run
`tools/check.py` without `--native-source` to exercise this path.
The previous VM and this build both accept the version 1 `.bbc` format.
The register instructions are produced in memory after verification.

`ci/check.sh` (`ci/check.ps1` on Windows) runs the generated-file check, build,
and compatibility suites. `ci/sanitize.sh` repeats them under AddressSanitizer
and UndefinedBehaviorSanitizer, including forced garbage collection.
The suites compare against the Python engine in the current checkout.
Reports include the original reference archive hash and any differing files
from its manifest.

The results in `docs/verification/` describe the tested source snapshot,
workloads, and platform. The native engine is experimental pending wider
platform validation and the CPython performance gate. CMake configuration
and Windows execution require another environment to verify.

GMP builds dynamically link the host GMP library by default. Boost builds use
its header-only integer backend. This source distribution uses the repository
MIT license. Boost and GMP are separately installed dependencies.
