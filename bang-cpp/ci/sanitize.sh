#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1
python -B bang-cpp/tools/build.py --sanitize
binary=bang-cpp/build/sanitize/bang-vm
python -B bang-cpp/tools/check.py --native-bin "$binary" --native-source
python -B bang-cpp/tools/check.py --native-bin "$binary" --native-source --gc-stress
python -B bang-cpp/tools/check.py --native-bin "$binary" --native-source --regressions --no-generated
python -B bang-cpp/compat/check_boundaries.py --native-bin "$binary" --only runtime --only loader --only fault
