"""Compare equivalent Bang and CPython programs with fresh state for each run."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

sys.dont_write_bytecode = True
from check import NATIVE_ROOT, REFERENCE_ROOT, reference_snapshot
from compile import frontend
from bang.runtime.evaluator import Evaluator

# The first four CPU workloads retain the algorithms in the transition plan.
CASES = {
    'fib': (
        'fn fib {n}; if n<2; return n; end; return fib{n-1}+fib{n-2}; end; result=fib{20}',
        'def fib(n):\n    if n<2: return n\n    return fib(n-1)+fib(n-2)\nresult=fib(20)',
        6765,
    ),
    'integer_loop': (
        'fn run {}; total=0; for i 20000; total+=i; end; return total; end; result=run{}',
        'def run():\n    total=0\n    for i in range(20000): total+=i\n    return total\nresult=run()',
        199990000,
    ),
    'closure': (
        'fn make {}; n=0; fn next {}; n+=1; return n; end; return next; end; '
        'counter=make{}; result=0; for i 3000; result=counter{}; end',
        'def make():\n    n=0\n    def advance():\n        nonlocal n\n        n+=1\n'
        '        return n\n    return advance\ncounter=make()\nresult=0\n'
        'for i in range(3000): result=counter()',
        3000,
    ),
    'arrays': (
        'values=range{2000}; result=sum{(values*3)+2}',
        'values=list(range(2000))\nresult=sum([x+2 for x in [x*3 for x in values]])',
        6001000,
    ),
    'bigint': (
        'result=0; value=2**90; for i 10000; result+=(value+i)%54321; end',
        'result=0\nvalue=2**90\nfor i in range(10000): result+=(value+i)%54321',
        sum((2**90+i)%54321 for i in range(10000)),
    ),
    'strings': (
        'text="abcλxyz"*1500; result=0; for ch text; if ch=="λ"; result+=1; end; end',
        'text="abcλxyz"*1500\nresult=0\nfor ch in text:\n    if ch=="λ": result+=1',
        1500,
    ),
    'counts': (
        'items=range{12000}%127; counts_by_key=counts{items}; result=counts_by_key[42]',
        'items=[i%127 for i in range(12000)]\ncounts_by_key={}\n'
        'for item in items: counts_by_key[item]=counts_by_key.get(item,0)+1\nresult=counts_by_key[42]',
        sum(i%127==42 for i in range(12000)),
    ),
    'sieve': (
        'limit=1000; marked=range{limit}*0; result=0; for p limit; if p<2 || marked[p]; '
        'continue; end; result+=1; i=p*p; while i<limit; marked[i]=1; i+=p; end; end',
        'limit=1000\nmarked=[0]*limit\nresult=0\nfor p in range(limit):\n'
        '    if p<2 or marked[p]: continue\n    result+=1\n    i=p*p\n'
        '    while i<limit:\n        marked[i]=1\n        i+=p',
        168,
    ),
    'callbacks': (
        'items=range{3000}; mapped=map{items,transform=fn {x} return x*3+1}; '
        'kept=filter{mapped,predicate=fn {x} return x%2}; '
        'result=reduce{kept,combine=fn {a,b} return a+b,initial=0}',
        'from functools import reduce\nitems=list(range(3000))\nmapped=list(map(lambda x:x*3+1,items))\n'
        'kept=list(filter(lambda x:x%2,mapped))\nresult=reduce(lambda a,b:a+b,kept,0)',
        sum(x*3+1 for x in range(3000) if (x*3+1)%2),
    ),
    'local_calls': (
        'fn adjust {x,y}; doubled=x*2; offset=y+3; total=doubled+offset; return total; end; '
        'result=0; for i 12000; result=adjust{i,2}; end',
        'def adjust(x,y):\n    doubled=x*2\n    offset=y+3\n    total=doubled+offset\n    return total\n'
        'result=0\nfor i in range(12000): result=adjust(i,2)',
        24003,
    ),
    'local_callbacks': (
        'fn adjust {x}; doubled=x*2; shifted=doubled+3; return shifted; end; '
        'items=range{10000}; values=map{items,adjust}; result=sum{values}',
        'def adjust(x):\n    doubled=x*2\n    shifted=doubled+3\n    return shifted\n'
        'items=list(range(10000))\nvalues=list(map(adjust,items))\nresult=sum(values)',
        100020000,
    ),
    'ragged_rows': (
        'grid=[[2,-1,0],[7],[],[9,-3,5,1]]; result=0; for i 600; '
        'for row grid; for x row; result+=x*x; end; end; end',
        'grid=[[2,-1,0],[7],[],[9,-3,5,1]]\nresult=0\nfor i in range(600):\n'
        '    for row in grid:\n        for x in row: result+=x*x',
        600*(4+1+49+81+9+25+1),
    ),
    'edit_apply_undo': (
        'data Point [x]; p=Point{0}; for i 50; e=edit p; p.x+=1; end; '
        'r=apply{e}; assert{r.ok}; u=undo{r.receipt}; assert{u.ok}; end; result=p.x',
        None, 0,
    ),
}

def distribution(data):
    median = statistics.median(data)
    return {'median_ns':median, 'mad_ns':statistics.median(abs(x-median) for x in data), 'samples_ns':data}

def ratio(numerator, denominator):
    ratios = [n/d for n,d in zip(numerator,denominator,strict=True)]
    rng = random.Random(289)
    draws = sorted(statistics.median(rng.choices(ratios, k=len(ratios))) for _ in range(2000))
    return {'paired_median':statistics.median(ratios), 'bootstrap_95':[draws[49],draws[1949]],
            'ratio_of_medians':statistics.median(numerator)/statistics.median(denominator)}

def execute(binary, directory, label, bang, python, expected, samples, startup, baseline=None):
    source = directory/f'{label}.bang'
    source.write_text(bang, encoding='utf-8')
    source_file, roots = frontend(source)
    module = source.with_suffix('.bbc')
    observation = source.with_suffix('.json')
    subprocess.run([binary, source, '--compile', module], check=True)
    py_code = compile(python, f'<{label}>', 'exec') if python is not None else None
    results = {'native':[], 'reference':[]}
    if baseline is not None:
        results['previous_native'] = []
    if py_code is not None:
        results['cpython'] = []
    metrics = []
    def run(engine):
        if engine == 'reference':
            start = perf_counter_ns()
            instance = Evaluator(source_file, roots)
            instance.eval_program()
            ns = perf_counter_ns()-start
            actual = instance.scope_stack[0]['result']
        elif engine == 'cpython':
            values = {}
            start = perf_counter_ns()
            exec(py_code, values)
            ns = perf_counter_ns()-start
            actual = values['result']
        else:
            executable = baseline if engine == 'previous_native' else binary
            process = subprocess.run([executable, '--bytecode', module, '--stats', '--observe-json', observation],
                                     capture_output=True, check=True, encoding='utf-8')
            stats = json.loads(process.stderr)
            ns = stats['run_ns']
            if engine == 'native':
                metrics.append(stats)
            tag, value = dict(json.loads(observation.read_text(encoding='utf-8'))['globals'])['result']
            assert tag == 'int', (label, tag, value)
            actual = int(value)
        assert actual == expected, (label, engine, expected, actual)
        return ns
    rng = random.Random(37)
    for i in range(-2, samples):
        order = list(results)
        rng.shuffle(order)
        for engine in order:
            ns = run(engine)
            if i >= 0:
                results[engine].append(ns)
        if i < 0:
            metrics.clear()
    report = {'expected':expected, 'bang_source':bang, 'cpython_source':python,
              'bang_sha256':hashlib.sha256(bang.encode()).hexdigest(),
              'execution':{e:distribution(v) for e,v in results.items()},
              'bytecode_load':distribution([m['load_ns'] for m in metrics]),
              'vm_counters':metrics[-1],
              'reference_speedup':ratio(results['reference'],results['native'])}
    if baseline is not None:
        report['previous_native_speedup'] = ratio(results['previous_native'],results['native'])
    if py_code is not None:
        report['cpython_speedup'] = ratio(results['cpython'],results['native'])
    if startup:
        cli = {'native':[], 'reference':[]}
        printed = directory/f'{label}-cli.bang'
        printed.write_text(bang+'\nprint{result}\n', encoding='utf-8')
        commands = {'native':[binary,printed], 'reference':[sys.executable,'-B','-m','bang',printed]}
        if baseline is not None:
            cli['previous_native'] = []
            commands['previous_native'] = [baseline,printed]
        if python is not None:
            cli['cpython'] = []
            commands['cpython'] = [sys.executable,'-B','-c',python+'\nprint(result)']
        for _ in range(samples):
            order=list(cli)
            rng.shuffle(order)
            for engine in order:
                start = perf_counter_ns()
                process = subprocess.run(commands[engine], check=True, capture_output=True, cwd=REFERENCE_ROOT)
                cli[engine].append(perf_counter_ns()-start)
                assert process.stdout.strip() == str(expected).encode() and not process.stderr, process
        report['source_to_exit'] = {e:distribution(v) for e,v in cli.items()}
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native-bin',type=Path,default=NATIVE_ROOT/'build/release'/('bang-vm.exe' if os.name=='nt' else 'bang-vm'))
    parser.add_argument('--baseline-bin',type=Path,help='Include a previous VM in each randomized timing round')
    parser.add_argument('--samples',type=int,default=15)
    parser.add_argument('--case',choices=CASES,action='append')
    parser.add_argument('--output',type=Path,default=NATIVE_ROOT/'results/benchmark.json')
    parser.add_argument('--startup',action='store_true')
    args = parser.parse_args()
    if args.samples < 1:
        parser.error('--samples must be positive')
    binary = args.native_bin.resolve()
    build = NATIVE_ROOT/'build'
    build.mkdir(exist_ok=True)
    cpu = platform.processor()
    if Path('/proc/cpuinfo').exists():
        cpu = next((line.split(':',1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines()
                    if line.startswith('model name')),cpu)
    report = {'machine':platform.platform(), 'cpu':cpu, 'cpython':sys.version,
              'native_version':subprocess.check_output([binary,'--version'],text=True).strip(),
              'native_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),
              'method':'Two warmups, random paired order, fresh state, no output in execution timings. GC and checks enabled.',
              'reference_snapshot':reference_snapshot(),'cases':{}}
    baseline = args.baseline_bin.resolve() if args.baseline_bin else None
    if baseline is not None:
        report['previous_native_sha256'] = hashlib.sha256(baseline.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix='benchmark-',dir=build) as work:
        for label in args.case or CASES:
            case = execute(binary,Path(work),label,*CASES[label],args.samples,args.startup,baseline)
            report['cases'][label] = case
            print(label, {e:round(v['median_ns']/1e6,3) for e,v in case['execution'].items()}, flush=True)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')

if __name__ == '__main__':
    main()
