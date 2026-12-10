"""Read-only differential runner for the existing Bang language cases."""
from __future__ import annotations
import argparse
import ast
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
NATIVE_ROOT = Path(__file__).resolve().parents[1]
REFERENCE_ROOT = NATIVE_ROOT.parent
sys.path.insert(0, str(REFERENCE_ROOT))
from compile import Compiler, frontend, LexerError, ParserError, SemanticError
from bang.runtime.evaluator import Evaluator, EvaluatorError
from bang.runtime.stdlib import ProgramExit
from bang.runtime import evaluator_nodes as values
from bang.diagnostics import type_name


def encode_reference(runner):
    ids, queue = {}, []
    def encode(v):
        if v is None:
            return ['none']
        if type(v) is bool:
            return ['bool', int(v)]
        if type(v) is int:
            return ['int', str(v)]
        if type(v) is float:
            return ['float', str(v)]
        if type(v) is str:
            return ['str', v]
        key = id(v)
        if key not in ids:
            ids[key] = len(ids)
            queue.append(v)
        return ['ref', ids[key]]
    globals_ = [[name, encode(v)] for name, v in runner.scope_stack[0].items()]
    nodes = []
    for v in queue:
        node = {'kind': type_name(v)}
        typ = type(v)
        if typ in (list, set, frozenset):
            node['items'] = [encode(x) for x in v]
        elif typ is dict:
            node['items'] = [[encode(k), encode(x)] for k, x in v.items()]
        elif typ is values.runtime_instance:
            node.update(name=v.of.name, schema=encode(v.of),
                        fields=[[k, encode(x)] for k, x in v.fields.items()])
        elif typ is values.runtime_dataclass:
            node.update(name=v.name, fields=list(v.fields))
            if v is values._CONFLICT_TYPE:
                node['builtin_schema'] = 'EditConflict'
            elif v is values._CHANGE_TYPE:
                node['builtin_schema'] = 'EditChange'
        elif typ is values.runtime_function:
            node.update(name=v.name, line=v.line)
        elif typ is values.runtime_builtin:
            node['name'] = v.name
        elif typ is values.RuntimeEditError:
            node.update(error_kind=v.kind, message=v.message, line=v.line, column=v.column,
                        end_column=v.end_column, source=v.source, diagnostic=v.diagnostic)
        elif typ is values.RuntimeEdit:
            node.update(ok=int(v.error is None), count=len(v.writes), error=encode(v.error))
        elif typ is values.RuntimeEditReceipt:
            node['edit'] = encode(v.transition)
        elif typ is values.RuntimeEditResult:
            node.update(ok=int(v.ok), receipt=encode(v.receipt), error=encode(v.error),
                        conflict_count=len(v.issues))
        nodes.append(node)
    return {'globals': globals_, 'nodes': nodes}


def compare_graphs(left, right, *, conflict_row_order=False):
    forward, reverse = {}, {}
    def compare(first, second):
        pending = [(first, second)]
        while pending:
            a, b = pending.pop()
            if isinstance(a, list) and isinstance(b, list):
                if len(a) != len(b):
                    return False
                if len(a) == 2 and a[0] == b[0] == 'ref':
                    x, y = a[1], b[1]
                    if x in forward:
                        if forward[x] != y:
                            return False
                        continue
                    if y in reverse:
                        return False
                    forward[x], reverse[y] = y, x
                    pending.append((left['nodes'][x], right['nodes'][y]))
                else:
                    pending.extend(reversed(list(zip(a, b))))
            elif isinstance(a, dict) and isinstance(b, dict):
                if a.keys() != b.keys():
                    return False
                def conflict_rows(graph, node):
                    if node.get('kind') != 'array' or not node.get('items'):
                        return False
                    for item in node['items']:
                        if not isinstance(item, list) or len(item) != 2 or item[0] != 'ref':
                            return False
                        row = graph['nodes'][item[1]]
                        if row.get('kind') != 'record':
                            return False
                        schema = graph['nodes'][row['schema'][1]]
                        if schema.get('builtin_schema') != 'EditConflict':
                            return False
                    return True
                unordered = a.get('kind') in ('set', 'frozen set')
                unordered |= conflict_row_order and conflict_rows(left, a) and conflict_rows(right, b)
                if unordered:
                    xs, ys = a['items'], b['items']
                    if len(xs) != len(ys):
                        return False
                    remaining = list(ys)
                    for x in xs:
                        for i, y in enumerate(remaining):
                            saved_forward, saved_reverse = dict(forward), dict(reverse)
                            if compare(x, y):
                                remaining.pop(i)
                                break
                            forward.clear()
                            forward.update(saved_forward)
                            reverse.clear()
                            reverse.update(saved_reverse)
                        else:
                            return False
                else:
                    pending.extend(reversed([(a[k], b[k]) for k in a]))
            elif type(a) is not type(b) or a != b:
                return False
        return True
    return compare(left['globals'], right['globals'])


class Differential:
    def __init__(self, binary, *, gc_stress=False, native_source=False, no_regions=False):
        self.binary = Path(binary).resolve()
        self.gc_stress = gc_stress
        self.no_regions = no_regions
        self.native_source = native_source
        parent = NATIVE_ROOT/'build'/'compat'
        parent.mkdir(parents=True, exist_ok=True)
        self.directory = Path(tempfile.mkdtemp(prefix='run-', dir=parent))
        self.count = 0
        self.failures = []
        self.conflict_order_variations = 0

    def run(self, code, *, label='', analyze=False, compare_state=True, stdin='', runtime_options=None):
        self.count += 1
        path = self.directory/'case.bang'
        bytecode = path.with_suffix('.bbc')
        observation = path.with_suffix('.json')
        path.write_text(code, encoding='utf-8')
        runtime_options = runtime_options or {}
        output, errors = io.StringIO(), io.StringIO()
        status = 0
        diagnostic = ''
        runner = None
        try:
            source, roots = frontend(path, check=analyze)
        except (LexerError, ParserError, SemanticError) as error:
            if not self.native_source:
                return self.failure(label, code, 'frontend/emitter', str(error))
            status = {LexerError: 1, ParserError: 2, SemanticError: 3}[type(error)]
            diagnostic = str(error)+'\n'
        except Exception as error:
            return self.failure(label, code, 'frontend/emitter', repr(error))
        if status == 0:
            if not self.native_source:
                try:
                    module = Compiler(source, roots).module
                    data = json.dumps(module, ensure_ascii=False, separators=(',', ':')).encode()
                    bytecode.write_bytes(b'BANGBC01'+struct.pack('<Q', len(data))+data)
                except Exception as error:
                    return self.failure(label, code, 'emitter', repr(error))
            runner = Evaluator(source, roots, **runtime_options)
            old_stdin = sys.stdin
            sys.stdin = io.StringIO(stdin)
            try:
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    runner.eval_program()
            except ProgramExit as stop:
                status = stop.code
            except EvaluatorError as error:
                status, diagnostic = 4, str(error)+'\n'
            except Exception as error:
                return self.failure(label, code, 'reference-host-error', repr(error))
            finally:
                sys.stdin = old_stdin
        command = [str(self.binary)]
        if self.native_source:
            command.append(str(path))
            if not analyze:
                command.append('--no-check')
        else:
            command.extend(('--bytecode', str(bytecode)))
        command.extend(('--observe-json', str(observation)))
        if self.no_regions:
            command.append('--no-regions')
        if self.gc_stress:
            command.append('--gc-stress')
        if runtime_options.get('allow_fs') is False:
            command.append('--no-fs')
        if runtime_options.get('trace'):
            command.append('--trace')
        if runtime_options.get('max_call_depth') is not None:
            command += ['--max-call-depth', str(runtime_options['max_call_depth'])]
        if runtime_options.get('allow_env'):
            command.append('--allow-env')
        if runtime_options.get('allow_clock'):
            command.append('--allow-clock')
        if runtime_options.get('program_args'):
            command.extend(('--', *runtime_options['program_args']))
        observation.unlink(missing_ok=True)
        try:
            native = subprocess.run(command, capture_output=True, text=True, input=stdin,
                                    encoding='utf-8', timeout=20)
        except subprocess.TimeoutExpired:
            return self.failure(label, code, 'native-timeout', '')
        if native.returncode != status:
            return self.failure(label, code, 'exit', {'python':status,'native':native.returncode,
                                                     'python_error':diagnostic,'native_error':native.stderr})
        if native.stdout != output.getvalue():
            return self.failure(label, code, 'stdout', {'python':output.getvalue(),'native':native.stdout})
        if native.stderr != errors.getvalue()+diagnostic:
            return self.failure(label, code, 'diagnostic', {'python':errors.getvalue()+diagnostic,'native':native.stderr})
        if compare_state and runner is not None:
            actual = json.loads(observation.read_text(encoding='utf-8'))
            if 'module_source' in actual and actual['module_source'] != source.rstrip('\0'):
                return self.failure(label, code, 'module-source-mismatch', actual['module_source'])
            expected = encode_reference(runner)
            if not compare_graphs(expected, actual):
                if compare_graphs(expected, actual, conflict_row_order=True):
                    self.conflict_order_variations += 1
                else:
                    return self.failure(label, code, 'state', {'python':expected,'native':actual})
        return True

    def failure(self, label, code, category, details):
        entry = {'label':label,'category':category,'program':code,'details':details}
        self.failures.append(entry)
        if len(self.failures) <= 12:
            print(json.dumps(entry, ensure_ascii=False), file=sys.__stderr__, flush=True)
        return False


def parameter_cases():
    path = REFERENCE_ROOT/'bang/runtime/tests_evaluator/test_evaluator_correctness.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    for function in tree.body:
        if not isinstance(function, ast.FunctionDef):
            continue
        for decorator in function.decorator_list:
            if isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == 'pytest.mark.parametrize':
                for i, program in enumerate(ast.literal_eval(decorator.args[1])):
                    yield f'{function.name}[{i}]', program


def reference_snapshot():
    manifest = json.loads((NATIVE_ROOT/'reference_manifest.json').read_text(encoding='utf-8'))
    changed = {}
    for name, digest in manifest['files'].items():
        try:
            actual = hashlib.sha256((REFERENCE_ROOT/name).read_bytes()).hexdigest()
        except FileNotFoundError:
            actual = None
        if actual != digest:
            changed[name] = actual
    return {'archive_sha256':manifest['archive_sha256'],
            'matching_files':len(manifest['files'])-len(changed),
            'changed_files':changed}


def regression_programs(suite, *, generated=True, pattern=None):
    """Reuse unchanged unittest code in an isolated *test* namespace.

    Its compile helper mirrors applicable programs to the two engines. The
    original unittest assertions still exercise the actual reference objects.
    The report distinguishes program parity from reference test-method counts.
    """
    import inspect
    import types
    import unittest
    from bang.tests import test_regressions as original
    namespace = dict(vars(original))
    state = {'label':'', 'enabled':False, 'excluded':[], 'mirrored':0}
    original_compile = original.compile_program
    def observed_compile(code, *, analyze=True, **options):
        # Host-side fixture mutation needs dedicated isolated I/O comparisons.
        has_io = any(word in code for word in ('read{','read {','write{','write {','input{','input {'))
        if state['enabled'] and not has_io and suite.native_source:
            suite.run(code, label=state['label'], analyze=analyze and suite.native_source,
                      runtime_options=options)
            state['mirrored'] += 1
        runner = original_compile(code, analyze=analyze, **options)
        if state['enabled'] and not has_io and not suite.native_source:
            suite.run(code, label=state['label'], runtime_options=options)
            state['mirrored'] += 1
        return runner
    namespace['compile_program'] = observed_compile
    methods = unittest.TestSuite()
    for clsname in ('RegressionTests', 'EditTests', 'DistinctValueTests'):
        cls = getattr(original, clsname)
        replacements = {}
        for name, member in vars(cls).items():
            if inspect.isfunction(member):
                rebound = types.FunctionType(member.__code__, namespace, member.__name__,
                                             member.__defaults__, member.__closure__)
                rebound.__kwdefaults__ = member.__kwdefaults__
                replacements[name] = rebound
        adapter = type('ReadOnly'+clsname, (cls,), replacements)
        for name in unittest.defaultTestLoader.getTestCaseNames(cls):
            if pattern is not None and pattern not in clsname+'.'+name:
                continue
            text = inspect.getsource(getattr(cls, name))
            reason = None
            if not generated and 'test_generated_' in name:
                state['excluded'].append({'method':clsname+'.'+name,
                                          'reason':'generated scenarios disabled for this focused run'})
                continue
            for marker in ('MAX_EDIT_', 'MAX_CALL_DEPTH', 'patch(', 'patch.object', 'gc.collect',
                           'weakref', 'setrecursionlimit', 'Broken', 'redirect_stdout',
                           'redirect_stderr', 'sys.stdin', 'read{', 'write{'):
                if marker in text:
                    reason = 'host-specific setup/instrumentation: '+marker
                    break
            case = adapter(name)
            if reason:
                state['excluded'].append({'method':clsname+'.'+name,'reason':reason})
            original_run = case.run
            def run_case(result=None, *, case=case, original_run=original_run,
                         enabled=reason is None, label=clsname+'.'+name):
                state['enabled'], state['label'] = enabled, label
                return original_run(result)
            case.run = run_case
            methods.addTest(case)
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=0).run(methods)
    return {'reference_methods':result.testsRun,'reference_success':result.wasSuccessful(),
            'reference_details':stream.getvalue(),'mirrored_programs':state['mirrored'],
            'host_specific_methods':state['excluded']}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--native-bin', type=Path, default=NATIVE_ROOT/'build/release'/('bang-vm.exe' if os.name == 'nt' else 'bang-vm'))
    p.add_argument('--no-regions', action='store_true')
    p.add_argument('--gc-stress', action='store_true')
    p.add_argument('--native-source', action='store_true')
    p.add_argument('--output', type=Path)
    p.add_argument('--limit', type=int)
    p.add_argument('--regressions', action='store_true')
    p.add_argument('--no-generated', action='store_true')
    p.add_argument('--regression-filter')
    args = p.parse_args()
    suite = Differential(args.native_bin, gc_stress=args.gc_stress, native_source=args.native_source, no_regions=args.no_regions)
    started = time.perf_counter()
    regression_report = None
    if args.regressions:
        regression_report = regression_programs(suite, generated=not args.no_generated,
                                                pattern=args.regression_filter)
    else:
        for i, (label, program) in enumerate(parameter_cases()):
            if args.limit is not None and i >= args.limit:
                break
            suite.run(program, label=label)
    report = {'cases':suite.count,'passed':suite.count-len(suite.failures),
              'failed':len(suite.failures),'seconds':time.perf_counter()-started,
              'native_binary':str(suite.binary),
              'native_sha256':hashlib.sha256(suite.binary.read_bytes()).hexdigest(),
              'gc_stress':args.gc_stress, 'no_regions':args.no_regions,
              'native_source':args.native_source,
              'asan_options':os.environ.get('ASAN_OPTIONS'),
              'conflict_row_order_variations':suite.conflict_order_variations,
              'comparison_policy':{'arrays':'ordered',
                                   'sets':'unordered',
                                   'builtin_conflict_collections':'all row contents and aliases match; enumeration order reported separately'},
              'reference_snapshot':reference_snapshot(),'failures':suite.failures,
              'regressions':regression_report}
    directory = NATIVE_ROOT/'results'
    directory.mkdir(exist_ok=True)
    filename = ('regressions' if args.regressions else 'parameters')+('-source' if args.native_source else '')+('-gc' if args.gc_stress else '')+('-no-regions' if args.no_regions else '')+'.json'
    payload = json.dumps(report, indent=2)
    (args.output or directory/filename).write_text(payload)
    (suite.directory/'report.json').write_text(payload)
    print(json.dumps({k:v for k,v in report.items() if k not in ('failures','regressions')}))
    if regression_report:
        print(regression_report['reference_details'])
    return int(bool(suite.failures) or regression_report is not None and not regression_report['reference_success'])


if __name__ == '__main__':
    raise SystemExit(main())

