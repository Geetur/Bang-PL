"""Direct compiler bootstrap for machines without CMake. CMake is also supported."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parents[1]
p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--debug', action='store_true')
p.add_argument('--sanitize', action='store_true')
p.add_argument('--lto', action='store_true')
p.add_argument('--compiler', default=os.environ.get('CXX', 'g++'))
args = p.parse_args()
subprocess.run([sys.executable, '-B', str(root/'tools/generate.py')], check=True)
build = root/'build'/('sanitize' if args.sanitize else 'debug' if args.debug else 'release')
build.mkdir(parents=True, exist_ok=True)
binary = build/('bang-vm.exe' if os.name == 'nt' else 'bang-vm')
flags = ['-std=c++23', '-O0' if args.debug else '-O2' if args.sanitize else '-O3',
         '-g' if args.debug or args.sanitize else '-DNDEBUG', '-fno-fast-math',
         '-Wall', '-Wextra', '-Wno-misleading-indentation', '-I'+str(root/'generated'),
         '-I'+str(root/'src')]
if args.debug or args.sanitize:
    flags += ['-DBANG_VM_TEST_CONTROLS=1']
if args.sanitize:
    flags += ['-fsanitize=address,undefined', '-fno-omit-frame-pointer']
if args.lto:
    flags += ['-flto']
headers = subprocess.run([args.compiler, '-std=c++23', '-x', 'c++', '-fsyntax-only', '-'],
                         input='#include <boost/multiprecision/cpp_int.hpp>\n', text=True,
                         capture_output=True)
libraries = ['-municode'] if os.name == 'nt' else []
if headers.returncode:
    flags += ['-DBANG_USE_GMP=1']
    libraries += ['-lgmpxx', '-lgmp']
sources = sorted((root/'src').glob('*.cpp'))
header_bytes = b''.join(p.read_bytes() for d in ('src', 'generated') for p in sorted((root/d).glob('*.hpp')))
recipe = json.dumps([args.compiler, flags, libraries]).encode() + header_bytes
def compile_one(source):
    obj = build/(source.stem+'.o')
    stamp = obj.with_suffix('.sha256')
    digest = hashlib.sha256(recipe+source.read_bytes()).hexdigest()
    if not obj.exists() or not stamp.exists() or stamp.read_text() != digest:
        result = subprocess.run([args.compiler, *flags, '-c', str(source), '-o', str(obj)],
                                capture_output=True, text=True)
        if result.returncode:
            sys.stderr.write(result.stdout+result.stderr)
            raise subprocess.CalledProcessError(result.returncode, result.args)
        if result.stderr:
            (build/(source.stem+'.warnings')).write_text(result.stderr)
        stamp.write_text(digest)
    return obj
with ThreadPoolExecutor(max_workers=3) as workers:
    objects = list(workers.map(compile_one, sources))
temporary = binary.with_suffix('.tmp')
subprocess.run([args.compiler, *flags, *map(str, objects), *libraries, '-o', str(temporary)], check=True)
os.replace(temporary, binary)
print(binary)

