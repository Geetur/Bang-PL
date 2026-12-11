# Bang 0.3.1 preview

The platform kit includes a native CLI, a VS Code extension with the same VM bundled in it, and a working grid project. The project uses separate modules, a dependency lock, and two executable tests.

## First install

1. Extract the kit for your platform.
2. In VS Code 1.85 or newer, choose **Extensions → … → Install from VSIX** and select the included VSIX.
3. Open the **grid-project** folder and open **src/main.bang**. Click **Run Current File**.
4. Run **Bang: Test Project** in the Command Palette. Both test files should pass.

The platform extension runs, checks, and tests with its bundled VM. It checks the active unsaved buffer against the saved files in the project. The terminal task saves open files before executing the project.

Use the standalone VM from the same archive if you prefer a terminal.

    .\bin\bang-vm.exe --project .\grid-project
    .\bin\bang-vm.exe --project .\grid-project --check
    .\bin\bang-vm.exe --project .\grid-project --test

On Linux and macOS use **./bin/bang-vm** and **./grid-project**.

## Choose a block style

Use **`use indent`** on the first code line to close blocks by indentation. Blank lines and comments may come before the directive.

```bang
use indent

grid = [[0, 0]]
proposal = edit grid
    if grid[0, 1] == 0
        grid[0, 1] = 7

print{preview{proposal}}
```

The outer level starts at the left margin. Each multiline body starts on the next code line and extends its header's whitespace prefix. Statements in the same block share a prefix. A dedent returns to an enclosing prefix. **`elif`** and **`else`** align with their **`if`**. Use **`none`** for an intentionally empty body. Blank lines, comments, and continuation lines inside balanced delimiters do not close blocks.

**`use end`** selects explicit block endings and is the default. An explicit **`end`** statement is an error in an indentation-style file. Strings and labels such as **`print{value, end=""}`** are valid in either style. Each imported file selects its own style.

## Import another Bang file

Put these two files next to each other.

**utils.bang**

    fn twice {x} return x * 2

**main.bang**

    import "utils.bang"
    print{utils.twice{21}}

Run the native VM on **main.bang**. It prints **42**. The same file runs from the VS Code Run button.

Paths are relative to the file that contains the import. Use **import "../lib/utils.bang" as math** to choose the name **math**. Otherwise the file stem becomes the namespace. Namespaces are initialized once per run, with dependencies initialized before each importing file. Imports and exports are file-scope declarations. A cycle is reported at the import that closes it.

By default the namespace exposes public file-scope functions, data types, and assigned names. A leading underscore keeps a name private. Add **export twice, settings** to choose the exposed names explicitly. Exported values are taken after initialization, and exported functions can close over private module state. Accessing a name outside the namespace's exports reports the module's source path and its available exports.

## Native CLI exit codes

| Code | Meaning |
| --- | --- |
| `0` | The command completed successfully. |
| `1` | The standalone input file could not be opened, a lexer error occurred, or at least one file failed in a completed `--test` run. |
| `2` | A parse error, invalid command-line option, bytecode error, or project setup error such as a stale dependency lock. |
| `3` | A semantic or import error, including a missing or unreadable imported file, duplicate alias, or import cycle. |
| `4` | A runtime error, including access to an unexported module member. |
| `70` | The VM ran out of memory. |
| `130` | Execution was interrupted. |

An error in an imported file's source keeps its usual stage code. For example, a parse error in the imported file returns `2` and points to that file. A missing import returns `3` and points to the import declaration. A script can also choose its own status from `0` through `255` with `exit{code}`.

## Process text and data

Save this as **report.bang** to count normalized labels in the first column of a CSV file.

```bang
[path] = args{}
rows = parse_csv{read{path}}
rows = filter{rows, predicate=fn {row} return len{row} > 0}
labels = map{rows, transform=fn {row} return lower{strip{row[0]}}}
print{stringify_json{counts{labels}, indent=2}}
```

Run it with **bang-vm report.bang -- labels.csv**. The Python reference command is **bang report.bang -- labels.csv**.

| Builtins | Behavior |
| --- | --- |
| `keys`, `values` | Return arrays in dictionary insertion order. |
| `reverse`, `unique` | Reverse a string or an iterable, or keep the first occurrence of each equal item. |
| `flatten` | Expand nested arrays by `depth=1` levels by default. A depth of zero copies the top-level array. Expanding a cycle raises a diagnostic. |
| `first`, `last` | Return an endpoint in iteration order. Empty input returns `default=` or `none`. |
| `prod` | Multiply numeric items with an optional `initial=` multiplier. The default multiplier is 1. |
| `round`, `floor`, `ceil`, `sqrt`, `pi`, `gcd` | `round{x}` rounds to the nearest integer with ties to even. `round{x,digits=2}` sets decimal precision. `floor` and `ceil` return integers. `gcd{a,b}` takes two integers and returns a nonnegative integer. |
| `strip`, `replace`, `lower`, `upper` | Trim Unicode whitespace or the character set supplied in `chars=`. Replace `old` with `new`, optionally limiting replacements with `count=`. Convert case using Unicode. |
| `startswith`, `endswith`, `find`, `split` | Test a prefix or suffix, or return the first match's zero-based character index. `find` takes optional `start=` and exclusive `stop=` bounds and returns -1 for a miss. `split` defaults to whitespace and accepts `sep=` and `maxsplit=`. |
| `parse_json`, `stringify_json` | Convert JSON text to and from numbers, booleans, `none`, strings, arrays, and dictionaries with string keys. Parsing requires unique object keys and finite numbers. Integer precision is preserved through 4,300 decimal digits. Serialization accepts `indent=0` through `indent=16`. |
| `parse_csv`, `stringify_csv` | Read rows of string fields and write arrays of rows, with quoted fields, escaped quotes, and embedded line endings. Both accept a one-character `sep=`. The writer uses CRLF row endings and writes `none` as an empty field. |

## Pass arguments and control process access

- **`args{}`** returns a fresh array of argument strings. Place program arguments after **--** so flags such as **--dry-run** pass through verbatim. A normal VS Code Run supplies an empty array.
- **`env{"NAME", default=none}`** reads an environment variable with **--allow-env**. **`clock{}`** returns Unix seconds with **--allow-clock**. Each capability is off by default. Put the enabling flags before **--**.
- **`exit{code}`** stops the current program with an integer status from 0 through 255. **`exit{}`** uses status 0.
- **`random{}`** advances a per-run deterministic sequence and returns a float in **[0, 1)**. Each run starts at seed 0. **`random{seed=42}`** resets the sequence and returns its first sample.

`--no-fs` controls file reads and writes. Environment and clock access, explicit exit, and sampling run outside edit staging.

## Use heaps and deques

- **`heap{values}`** creates a min-heap. **`heap{max=true}`** creates an empty max-heap. Push with **`heap_push{queue, value, priority=2}`**. The priority defaults to the value, and priorities within a nonempty heap are all numeric or all strings. Equal priorities come out in insertion order.
- **`deque{values}`** creates a double-ended queue. **`deque_push{queue, value}`** appends at the back, and **`front=true`** pushes at the front. Peek and pop use the front by default. Pass **`front=false`** for the back.
- **`heap_peek`**, **`heap_pop`**, **`deque_peek`**, and **`deque_pop`** return **`default=`** or **`none`** when empty. **`len{queue}`** returns the size. Push returns the same queue. Queue operations that inspect or change contents run outside edit staging.

## Test and lock a project

A **bang.json** is useful for test discovery and dependency locking. The grid example declares only these project settings.

    {
      "version": 1,
      "entry": "src/main.bang",
      "dependencies": ["vendor/tiles.bang"],
      "tests": ["tests/merge.bang", "tests/undo.bang"]
    }

The entry and the tests import their helpers in source. The native VM can also run **src/main.bang** directly. For a project test run, use **bang-vm --project . --test** from the project directory. Each file starts with a fresh VM and can use normal **assert{condition}** statements. Existing projects can keep their manifest-declared modules and imports.

Commit the manifest, lock, and vendored source together. A path in **dependencies** pins that file and its transitive imports. The lock records SHA-256 digests and resolved import paths. Hashes normalize line endings for Windows and Linux checkouts. After reviewing a dependency update, run **bang-vm --project . --lock**.

The source runner maps diagnostics to the original files. Line fields on edit values, execution traces, and saved bytecode use the linked program's lines. The editor checks the active unsaved file against saved dependencies and adds clickable import paths.

## Use Python data in Bang

The Python data bridge converts Python numbers, strings, booleans, lists, dictionaries with string keys, and None to a Bang module. A Python producer can use its libraries and export data with **write_module**.

From the repository root, the shipped producer runs with Python's **statistics** module.

    python .\\examples\\grid-project\\python\\export_tiles.py .\\examples\\grid-project\\vendor\\costs.bang

Then add the import to **src/main.bang** and read the value.

    import "../vendor/costs.bang" as cost_data
    print{cost_data.costs["mean"]}

Add **vendor/costs.bang** to the project's **dependencies** and regenerate the lock if you want to pin that file.

A JSON file can also serve as the source data.

    python .\\bang-project\\tools\\python_data.py .\\values.json .\\values.bang --name values

## Build release packages

The **Bang preview packages** workflow builds Windows x64, Linux x64, and Apple Silicon kits with GitHub Actions. After you add this update to your repo, run it from the Actions tab. Download the kit and platform VSIX from each successful job and attach them to your release. The workflow also generates SHA-256 checksums.

For a local build on a machine with the C++ toolchain, run from the repository root:

    python .\bang-cpp\tools\build.py
    python .\bang-project\tools\check_release.py --vm .\bang-cpp\build\release\bang-vm.exe
    python .\bang-project\tools\package_release.py --vm .\bang-cpp\build\release\bang-vm.exe --target win32-x64

Use the corresponding native executable and target on Linux or macOS. The packager verifies the binary architecture and VM version. It writes the platform kit and VSIX under **dist/**.

## Reproduce the sparse-grid benchmark

The benchmark stages exactly three cell changes, previews the full board, applies the edit, and undoes it. The Python model uses immutable rows, per-cell revisions, and an inverse receipt. Each engine asserts the resulting grid state through the sequence.

    python .\bang-cpp\benchmarks\sparse_grid.py --vm .\bang-cpp\build\release\bang-vm.exe --out sparse-grid.json

The JSON includes each sample, medians, and peak process memory on Linux and macOS. See **bang-cpp/benchmarks/RESULTS.md** for the measured comparison and suggested VM work.
