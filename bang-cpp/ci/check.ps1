$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "../..")
$env:PYTHONDONTWRITEBYTECODE = "1"
function Invoke-Checked([scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Command failed with exit $LASTEXITCODE" }
}
Invoke-Checked { python -B bang-cpp/tools/generate.py --check }
Invoke-Checked { cmake -S bang-cpp -B bang-cpp/build/cmake }
Invoke-Checked { cmake --build bang-cpp/build/cmake --config Release }
$Binary = "bang-cpp/build/cmake/bin/Release/bang-vm.exe"
Invoke-Checked { python -B bang-cpp/tools/check.py --native-bin $Binary --native-source }
Invoke-Checked { python -B bang-cpp/tools/check.py --native-bin $Binary --native-source --regressions }
Invoke-Checked { python -B bang-cpp/compat/check_boundaries.py --native-bin $Binary }
