#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1
python -B bang-cpp/tools/generate.py --check
python -B bang-cpp/tools/build.py
python -B bang-cpp/tools/check.py --native-source
python -B bang-cpp/tools/check.py --native-source --regressions
python -B bang-cpp/compat/check_boundaries.py
