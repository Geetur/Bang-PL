"""Exercise compiler and host boundaries using the original programs where possible."""
from __future__ import annotations

import argparse
import ast
import copy
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
NATIVE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NATIVE/'tools'))
from check import Differential, REFERENCE_ROOT, reference_snapshot
from compile import Compiler, frontend, LexerError, ParserError, SemanticError
from opcodes import OPS


def source_parameters(relative, *, prefix="test_"):
    tree = ast.parse((REFERENCE_ROOT/relative).read_text(encoding='utf-8'))
    for function in tree.body:
        if isinstance(function, ast.FunctionDef) and function.name.startswith(prefix):
            for dec in function.decorator_list:
                if isinstance(dec, ast.Call) and ast.unparse(dec.func) == 'pytest.mark.parametrize':
                    for i, source in enumerate(ast.literal_eval(dec.args[1])):
                        yield f'{function.name}[{i}]', source


def parser_cases():
    path = REFERENCE_ROOT/'bang/parsing/tests_parser/test_expr_parser_correctness.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    for method in (x for x in ast.walk(tree) if isinstance(x, ast.FunctionDef) and x.name.startswith('test_')):
        values = []
        for n in ast.walk(method):
            if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id == 'parse' and n.args:
                try:
                    value = ast.literal_eval(n.args[0])
                except (TypeError, ValueError):
                    continue
                if isinstance(value,str):
                    values.append(value)
            if isinstance(n,ast.For) and isinstance(n.iter,ast.Tuple):
                try:
                    items = ast.literal_eval(n.iter)
                except (TypeError, ValueError):
                    continue
                if all(isinstance(x,str) for x in items):
                    values.extend(items)
        for i,code in enumerate(dict.fromkeys(values)):
            yield f'{method.name}[{i}]',code


def compare_compile(binary, directory, source, *, analyze):
    path = directory/'compile.bang'
    path.write_bytes(source if isinstance(source,bytes) else source.encode())
    expected = (0,'')
    try:
        frontend(path, check=analyze)
    except (LexerError, ParserError, SemanticError) as error:
        expected = ({LexerError:1,ParserError:2,SemanticError:3}[type(error)],str(error)+'\n')
    cmd = [binary, path, '--compile', path.with_suffix('.bbc')]
    if not analyze:
        cmd.append('--no-check')
    actual = subprocess.run(cmd, capture_output=True, encoding='utf-8', timeout=30)
    got = (actual.returncode, actual.stderr)
    return None if expected == got and not actual.stdout else {'expected':expected,'actual':got,'stdout':actual.stdout}


def run_cli(binary, directory, name, code, *, stdin=b'', args=(), setup=None, environment=None):
    observations = []
    for engine in ([sys.executable, '-B', '-m', 'bang'], [binary]):
        with tempfile.TemporaryDirectory(prefix='cli-',dir=directory) as td:
            path = Path(td)
            if setup:
                setup(path)
            (path/'case.bang').write_bytes(code if isinstance(code, bytes) else code.encode('utf-8'))
            env = {**os.environ,'PYTHONPATH':str(REFERENCE_ROOT), 'PYTHONUTF8':'1'}
            env.update(environment or {})
            run = subprocess.run([*engine, 'case.bang', *args], cwd=path, env=env, input=stdin,
                                 capture_output=True, timeout=20)
            files = {p.relative_to(path).as_posix():p.read_bytes().hex()
                     for p in path.rglob('*') if p.is_file() and p.name != 'case.bang'}
            observations.append((run.returncode,run.stdout.decode('utf-8',errors='backslashreplace'),
                                 run.stderr.decode('utf-8',errors='backslashreplace'),files))
    return None if observations[0] == observations[1] else {'label':name,'python':observations[0],'native':observations[1]}


def stdin_and_files(binary, directory):
    def files(base):
        (base/'bad.txt').write_bytes(b'\xff')
        (base/'directory').mkdir()
    cases = [
        ('read/write UTF-8 and CRLF',
         'name="Ω data.txt"; n=write{"α\\r\\n\\rβ",name}; m=write{"\\n",path=name,append=true}; '
         'print{n,m,read{name,lines=true}}; print{read{name},end=""}', {}),
        ('UTF-8 decode failure', 'print{read{"bad.txt"}}', {'setup':files}),
        ('read directory', 'print{read{"directory"}}', {'setup':files}),
        ('read nonexistent file', 'print{read{"nonexistent.txt"}}', {}),
        ('write missing parent', 'write{"hello","absent/file.txt"}', {}),
        ('deny filesystem', 'write{"hello","forbidden.txt"}', {'args':('--no-fs',)}),
        ('input then read then EOF',
         'a=input{prompt="> ",strip=true}; b=read{lines=true}; c=input{eof=none}; print{a,b,c}',
         {'stdin':'\xa0  hi \xa0\nα\r\nβ\n\n'.encode(), 'args':('--no-fs',)}),
        ('input CRLF', 'print{input{},input{eof="END"}}', {'stdin': b'first\r\nsecond\r\n'}),
        ('staging deny I/O', 'x=0; e=edit x; write{"oops","blocked.txt"}; end; print{e.ok,e.error.message}', {}),
        ('script arguments, capabilities, and exit',
         'print{args{},env{"BANG_TEST_VALUE"},env{"BANG_ABSENT_TEST_VALUE",default="missing"}}; '
         'assert{clock{}>0}; exit{17}; print{"unreachable"}',
         {'args':('--no-fs','--allow-env','--allow-clock','--','Ω data.txt','--dry-run'),
          'environment':{'BANG_TEST_VALUE':'α'}}),
        ('deny environment by default', 'env{"BANG_TEST_VALUE"}',
         {'environment':{'BANG_TEST_VALUE':'α'}}),
        ('deny clock by default', 'clock{}', {}),
        ('trace statements, calls and writes',
         'fn f {x}; a=[0]; a[0]=x; return a[0]; end; y=f{3}; print{y}',
         {'args':('--trace',)}),
    ]
    for name,program,options in cases:
        yield name,run_cli(binary,directory,name,program,**options)


def loader_cases(binary, directory):
    path = directory/'module.bang'
    path.write_text('a=0; e=edit a; a=1; end; r=apply{e}')
    text, ast_roots = frontend(path)
    original = Compiler(text,ast_roots).module
    def mutate(f):
        module=copy.deepcopy(original)
        f(module)
        data=json.dumps(module).encode()
        return b'BANGBC01'+struct.pack('<Q',len(data))+data
    samples = {
        'short header': b'BANG',
        'oversize payload': b'BANGBC01'+struct.pack('<Q',2**63),
        'invalid opcode': mutate(lambda m:m['functions'][0]['code'][0].__setitem__(0,255)),
        'invalid span': mutate(lambda m:m['spans'][0].__setitem__(1,2147483647)),
        'stack underflow': mutate(lambda m:m['functions'][0]['code'][0].__setitem__(0,OPS['POP'])),
        'changed builtin signature': mutate(lambda m:m['builtins']['len'].__setitem__('required',[])),
        'stray edit grant': mutate(lambda m:m['functions'][0]['code'][0].__setitem__(0,OPS['STAGE_GRANT'])),
        'wrong region end': mutate(lambda m:m['stages'][0].__setitem__('end',3)),
        'jump into edit body': mutate(lambda m:m['functions'][0]['code'].__setitem__(0,[OPS['JUMP'],12,0])),
        'entry used as function': mutate(lambda m:m['functions'][0]['code'].__setitem__(0,[OPS['FUNCTION'],0,0])),
    }
    for name,content in samples.items():
        module=path.with_suffix('.bbc')
        module.write_bytes(content)
        run=subprocess.run([binary,'--bytecode',module],capture_output=True,encoding='utf-8',timeout=15)
        yield name, None if run.returncode==2 and run.stderr.startswith('[BytecodeError]') and not run.stdout else {
            'status':run.returncode,'stdout':run.stdout,'stderr':run.stderr}


def fault_cases(binary, directory):
    source=directory/'rollback.bang'
    source.write_text('a=[1]; b=[2]; e=edit a,b; a[0]=3; b[0]=4; end; r=apply{e}')
    output=source.with_suffix('.json')
    for point in range(5):
        output.unlink(missing_ok=True)
        run=subprocess.run([binary,source,'--fault-after',str(point),'--observe-json',output],
                           capture_output=True,encoding='utf-8',timeout=20)
        valid=run.returncode==130 and output.exists()
        if valid:
            state=json.loads(output.read_text(encoding='utf-8'))
            bindings=dict(state['globals'])
            got=[state['nodes'][bindings[name][1]]['items'] for name in ('a','b')]
            valid=got==[[['int','1']],[['int','2']]] and 'r' not in bindings
        yield f'commit interruption point {point}', None if valid else {'status':run.returncode,'stderr':run.stderr}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--native-bin',type=Path,default=NATIVE/'build/release'/('bang-vm.exe' if os.name=='nt' else 'bang-vm'))
    p.add_argument('--only',choices=['frontend','examples','io','runtime','loader','fault','work-limit'],action='append')
    p.add_argument('--output',type=Path,default=NATIVE/'results/boundaries.json')
    args=p.parse_args()
    selected=set(args.only or ('frontend','examples','io','runtime','loader'))
    binary=args.native_bin.resolve()
    build=NATIVE/'build'
    build.mkdir(exist_ok=True)
    failures=[]
    totals={}
    def result(group,label,difference):
        totals[group]=totals.get(group,0)+1
        if difference is not None:
            failures.append({'group':group,'label':label,'difference':difference})
            if len(failures)<=10:
                print(json.dumps(failures[-1], ensure_ascii=True),file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix='boundary-',dir=build) as td:
        directory=Path(td)
        if 'frontend' in selected:
            for label,code in source_parameters('bang/semantic/tests_semantic/test_semantic_correctness.py'):
                result('semantic',label,compare_compile(binary,directory,code,analyze=True))
            for label,code in parser_cases():
                result('parser',label,compare_compile(binary,directory,code,analyze=False))
            lexer_invalid=[('\0','NUL'),(b'\xff','UTF-8'),('a=1..2','multiple decimal points'),
                           ('f"{}"','empty interpolation'),('"\\λ"','unknown Unicode escape')]
            for label,code in source_parameters('bang/lexing/tests_lexer/test_lexer_correctness.py',prefix='test_malformed_interpolation_'):
                if label.startswith('test_malformed_interpolation_'):
                    lexer_invalid.append((code[0],label))
            for code,label in lexer_invalid:
                result('lexical diagnostics',label,compare_compile(binary,directory,code,analyze=False))
        if 'examples' in selected:
            for path in sorted((REFERENCE_ROOT/'examples').glob('*.bang')):
                result('examples',path.name,run_cli(binary,directory,path.name,path.read_bytes()))
            pattern=r'^\x60\x60\x60bang[ \t]*\r?\n(.*?)^\x60\x60\x60[ \t]*\r?$'
            readme=(REFERENCE_ROOT/'README.md').read_text(encoding='utf-8-sig')
            for i,code in enumerate(re.findall(pattern,readme,re.M|re.S),1):
                label=f'README code block {i}'
                result('examples',label,run_cli(binary,directory,label,code))
        if 'io' in selected:
            for label,error in stdin_and_files(binary,directory):
                result('I/O and tracing',label,error)
        if 'loader' in selected:
            for label,error in loader_cases(binary,directory):
                result('loader',label,error)
        if 'fault' in selected:
            for label,error in fault_cases(binary,directory):
                result('atomic commit',label,error)
        if 'runtime' in selected or 'work-limit' in selected:
            suite=Differential(binary,native_source=True,gc_stress='work-limit' not in selected)
            cases=[]
            if 'runtime' in selected:
                cases += [
                    ('supplied later parameter stays unbound','fn f {a=b,b=1} return a; f{b=2}'),
                    ('iteration beyond int64 with early break','n=2**100; for i n; print{i}; break; end'),
                    ('numeric boundary and signed zero','print{9223372036854775807+1,9007199254740993/3,0/-3,(2**1100)/(2**1099)}'),
                    ('unicode escaping and trimming','print{["\u00a0","\u200b"],int{"\u200942\u00a0"},float{"\u00a01.25\u2009"}}'),
                    ('reject hexadecimal float','float{"0x1p1"}'),
                    ('dict apply updates a point during iteration',
                     'd=dict{"x",1,"y",2}; e=edit d; d["x"]=3; end; for k d; if k=="x"; r=apply{e}; assert{r.ok}; end; print{d[k]}; end'),
                    ('new nested frozen keys in a staged write',
                     'd=dict{}; e=edit d; s=set{[2],frozen=true}; outer=set{[s],frozen=true}; d[outer]=7; '
                     'end; r=apply{e}; assert{r.ok}; k=set{[set{[2],frozen=true}],frozen=true}; print{d[k]}'),
                    ('shared DAG equality','a=[1]; b=[1]; print{[a,a]==[b,b]}'),
                    ('scalar call overflow resumes with a large integer',
                     'fn inc {x} return x+1; print{inc{9223372036854775807}}'),
                    ('recursive name rebinding invalidates the fast call guard',
                     'fn recur {x}; if x<2; return x; end; return recur{x-1}+recur{x-2}; end; '
                     'print{recur{10}}; saved=recur; fn replacement {x} return x+1; '
                     'recur=replacement; print{saved{5}}'),
                    ('list comparison delegates to the element ordering',
                     'a=[set{[1]}]; b=[set{[1,2]}]; print{a<b,min{[b,a]}==a,sort{[b,a]}==[a,b]}'),
                    ('loop overflow fallback','v=9223372036854775806; i=9; for i 5; v+=i; end; print{v,i}'),
                    ('region exit inside an elided scope preserves the failing index span',
                     'a=[1,2,3,4]; total=0; for i 9; if i>2; total+=a[i]; end; end'),
                    ('leaf materialization preserves a captured store and changed parameter',
                     'fn make {}; n=0; fn f {x}; n+=1; x+=1; return x/3+n; end; return f; end; '
                     'f=make{}; out=0; for i 15; out=f{9007199254740993}; end; print{out}'),
                    ('leaf fallback preserves the store before a failing operation',
                     'a=[0,0,0,0]; fn write {x}; a[0]=x; return a[x]; end; '
                     'r=0; for i 9; r=write{i}; end'),
                    ('leaf locals survive fallback and shadow globals',
                     'seed=99; fn mixed {x}; seed=x*2; shifted=seed+3; return shifted+0.5; end; '
                     'r=0; for i 13; r=mixed{i}; end; print{r,seed}'),
                    ('read before a shadowing store still sees the global',
                     'n=9; fn shadow {x}; n=n+x; twice=n*2; return twice; end; print{shadow{2},n}'),
                    ('leaf-local index failure preserves the diagnostic',
                     'a=[1,2]; fn select {i}; offset=i+1; first=a[0]; return first+a[offset]; end; '
                     'select{3}'),
                    ('callback locals can batch without rerouting captured stores',
                     'fn make {}; cell=0; fn update {x}; cell=x; doubled=x*2; return doubled; end; '
                     'fn read_cell {} return cell; return [update,read_cell]; end; '
                     'pair=make{}; r=map{range{40},pair[0]}; print{r[-1],pair[1]{}}'),
                    ('batched local callback replays a mixed item',
                     'fn adjust {x}; doubled=x*2; shifted=doubled+3; return shifted; end; '
                     'items=range{40}+[0.5]; result=map{items,adjust}; print{result[-2:]}'),
                    ('changing a callee and using independent captures at one call site',
                     'fn make {n}; fn next {v}; n+=v; return n; end; return next; end; '
                     'a=make{1}; b=make{100}; f=a; r=0; for i 10; if i==5; f=b; end; '
                     'r=f{2}; end; print{r,a{1},b{1}}'),
                    ('modular arithmetic covers negative divisors and both int64 limits',
                     'a=2**90; z=0; out=[]; for d [-9223372036854775808,-7,1,9223372036854775807]; '
                     'for i 8; z=(i-a)%d; end; out+=[z]; for i 8; z=(a+i)%d; end; out+=[z]; end; print{out}'),
                    ('Unicode iterator resumes at the right byte after a type change',
                     'out=0; step=1; for ch "Aλ🙂Aλ🙂Aλ🙂"; if ch=="🙂"; step=0.5; end; '
                     'out+=step; end; print{out}'),
                    ('writes to a global name inside a function introduce the correct local',
                     'n=41; fn work {}; for i 8; if i>2; n+=1; end; end; return n; end; print{work{},n}'),
                    ('counts retains first key and order across equal numeric types',
                     'print{counts{[1.0,1,2,2.0,1==1,"1"]}}'),
                    ('checked array operations fall back at a late mixed or overflowing element',
                     'a=[1,9223372036854775807,[3,4]]; print{a+1,5-a}; b=[1,3,0]; print{5//b}'),
                    ('GC resumes a register loop with live wide integers',
                     'base=2**83; answer=0; for i 4400; answer=(base+i)*3; end; print{answer}'),
                    ('array fusion replays the first failing operator in source order',
                     'v=[9223372036854775807, [2], "bad"]; scale=2; print{(v*scale)+1}'),
                    ('callback bailout keeps the captured write and argument order',
                     'fn make {n}; fn add {x,i}; n+=1; return x//(4-i)+n; end; return add; end; '
                     'f=make{0}; r=map{[10,20,30,40,50],transform=f,indexed=true}'),
                    ('pure callback batch preserves indexed arguments, invert and reduce seed',
                     'xs=range{70}; ys=map{xs,transform=fn {x,i} return x+i,indexed=true}; '
                     'zs=filter{ys,predicate=fn {x,i} return i%2,indexed=true,invert=true}; '
                     'print{reduce{zs,combine=fn {a,b,i} return a+b-i,initial=9,indexed=true}}'),
                    ('pure callback batch exits on a later mixed input',
                     'xs=range{70}+["last"]; print{map{xs,transform=fn {x} return x*2}}'),
                    ('induction bindings preserve empty rows and global shadowing',
                     'i=80; fn run {rows}; total=0; for row rows; for i row; total+=i*i; end; end; '
                     'return total; end; print{run{[[],[1,2],[],[-7]]},i}'),
                    ('guard tracked counter and loop binding',
                     'v=0; i=0; e=edit v; v=5; end; for i 4; v+=i; end; r=apply{e}; print{r.ok,v,i}'),
                ]
            if 'work-limit' in selected:
                cases += [(f'exact staging work for {n} iterations',
                           f'x=0; e=edit x; for i {n}; end; end; print{{e.ok}}; '
                           'if !e.ok; print{e.error.message}; end')
                          for n in (499998,499999)]
            fast_suite = Differential(binary,native_source=True) if suite.gc_stress else None
            for label,program in cases:
                ok=suite.run(program,label=label)
                result('native boundaries',label,None if ok else suite.failures[-1]['details'])
                if fast_suite:
                    ok=fast_suite.run(program,label=label)
                    result('fast paths',label,None if ok else fast_suite.failures[-1]['details'])
    snapshot=reference_snapshot()
    print(json.dumps({'cases':totals,'failures':len(failures),'reference_snapshot':snapshot}))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps({'cases':totals,'failures':failures,
                                      'reference_snapshot':snapshot},indent=2)+'\n')
    return int(bool(failures))

if __name__=='__main__':
    raise SystemExit(main())
