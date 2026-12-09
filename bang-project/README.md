# Bang 0.2.1 preview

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

## Import another Bang file

Put these two files next to each other.

**utils.bang**

    fn twice {x} return x * 2

**main.bang**

    import "utils.bang"
    print{utils.twice{21}}

Run the native VM on **main.bang**. It prints **42**. The same file runs from the VS Code Run button.

Paths are relative to the file that contains the import. Use **import "../lib/utils.bang" as math** to choose the name **math**. Otherwise the file stem becomes the namespace. Namespaces are initialized once per run, with dependencies initialized before each importing file. Imports and exports are file-scope declarations. A cycle is reported at the import that closes it.

By default the namespace exposes public file-scope functions, data types, and assigned names. A leading underscore keeps a name private. Add **export twice, settings** to choose the exposed names explicitly. Exported values are taken after initialization, and exported functions can close over private module state.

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
