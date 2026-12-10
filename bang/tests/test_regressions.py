"""End-to-end regressions that assert output, errors, and scope cleanup."""

import contextlib
import errno
import gc
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bang.builtin_specs import SPECS
from bang.cli import run_file
from bang.lexing.lexer import Lexer
from bang.parsing.control_flow_parser import ControlFlowParser
from bang.parsing.expression_parser import ExpressionParser, ParserError
from bang.runtime.evaluator import Evaluator, EvaluatorError
from bang.semantic.semantic_analysis import SemanticAnalysis, SemanticError


def run_documented_program(path):
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(
        [sys.executable, "-m", "bang", str(path)],
        cwd=root,
        input="Ada\n42\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        timeout=10,
    )


def compile_program(code, *, analyze=True, **runtime_options):
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "program.bang"
        source.write_text(code, encoding="utf-8")
        lexer = Lexer(source)
        parser = ExpressionParser(lexer.tokenizer(), lexer.text)
        parser.split()
        parser.loading_into_algos()
        roots = ControlFlowParser(lexer.text, parser.post_SYA).blockenize()
        if analyze:
            SemanticAnalysis(lexer.text, roots).walk_program()
        return Evaluator(lexer.text, roots, **runtime_options)


class RegressionTests(unittest.TestCase):
    def test_array_scalar_arithmetic_and_multiset_subtraction(self):
        self.assert_output(
            'print{[2,4,6]+2,[2,4,6]-2,[2,4,6]*2,[2,4,6]/4}; '
            'print{10-[2,4,6],12/[2,4,6],2**[1,2,3]}; '
            'print{[1,2]+[3,4],[1,1,2,3]-[1,3],[1,2,1,1]-[1,1]}; '
            'a=[[1,2],[3]]; b=a+2; b[0][0]=99; print{a,b}',
            '[4, 6, 8] [0, 2, 4] [4, 8, 12] [0.5, 1.0, 1.5]\n'
            '[8, 6, 4] [6.0, 3.0, 2.0] [2, 4, 8]\n'
            '[1, 2, 3, 4] [1, 2] [2, 1]\n[[1, 2], [3]] [[99, 4], [5]]\n',
        )

    def test_array_removal_preserves_retained_object_identities(self):
        evaluator = compile_program(
            'data P [n]; p=P{1}; a=[p,p,[1],[1],none,error{"a"},error{"b"}]; '
            'b=a-[p,[1],error]'
        )
        evaluator.eval_program()
        v = evaluator.scope_stack[0]
        self.assertEqual(len(v['b']), 4)
        self.assertIs(v['b'][0], v['a'][1])
        self.assertIs(v['b'][1], v['a'][3])
        self.assertIsNone(v['b'][2])
        self.assertIs(v['b'][3], v['a'][6])
        self.assertEqual(len(v['a']), 7)

    def test_generated_array_scalar_operations_and_removal_match_models_1000_cases(self):
        from collections import Counter
        import operator

        rng = random.Random(861031)
        operations = (('+', operator.add), ('-', operator.sub), ('*', operator.mul),
                      ('/', operator.truediv), ('//', operator.floordiv),
                      ('%', operator.mod), ('**', operator.pow))
        for trial in range(1000):
            symbol, operation = operations[trial % len(operations)]
            values = [rng.randrange(1, 6) for _ in range(rng.randrange(7))]
            scalar = rng.randrange(1, 6)
            left = [rng.randrange(6) for _ in range(rng.randrange(12))]
            right = [rng.randrange(6) for _ in range(rng.randrange(8))]
            counts, removed = Counter(right), []
            for value in left:
                if counts[value]:
                    counts[value] -= 1
                else:
                    removed.append(value)
            with self.subTest(trial=trial, symbol=symbol):
                evaluator = compile_program(
                    f'a={values}; forward=a{symbol}{scalar}; backward={scalar}{symbol}a; '
                    f'removed={left}-{right}'
                )
                evaluator.eval_program()
                v = evaluator.scope_stack[0]
                self.assertEqual(v['forward'], [operation(x, scalar) for x in values])
                self.assertEqual(v['backward'], [operation(scalar, x) for x in values])
                self.assertEqual(v['removed'], removed)
                self.assertEqual(v['a'], values)

    def test_mutual_forward_references_and_runtime_declaration_order(self):
        self.assert_output(
            'fn even {n}; if n==0; return true; end; return odd{n-1}; end; '
            'fn odd {n}; if n==0; return false; end; return even{n-1}; end; '
            'print{even{100},odd{101}}; '
            'fn factory {}; fn first {x} return second{x}+1; '
            'fn second {x} return x*2; return first; end; f=factory{}; print{f{4}}; '
            'fn later_call {} return future{7}; fn future {x,y} return x+y; '
            'future=fn args return args[0]; print{later_call{}}',
            '1 1\n9\n7\n',
        )
        with self.assertRaisesRegex(EvaluatorError, "variable not initialized 'later'"):
            compile_program('fn first {} return later{}; first{}; fn later {} return 1').eval_program()
        with self.assertRaisesRegex(SemanticError, 'typo'):
            compile_program('fn first {} return typo{}; first{}')

    def test_function_name_assignment_shadows_globals_and_preserves_private_captures(self):
        self.assert_output(
            'x=7; a=1; b=2; fn target {} return 1; '
            'fn local {}; x=x+1; x+=2; [a,b]=[8,9]; '
            'fn target {} return 2; return [x,a,b,target{}]; end; '
            'print{local{},local{},x,a,b,target{}}; '
            'fn maker {seed}; value=seed; fn advance {amount}; value+=amount; '
            'return value; end; return advance; end; '
            'left=maker{0}; right=maker{10}; print{left{2},left{3},right{4}}; '
            'values=[1]; fn mutate {}; append{values,2}; values=[9]; return values; end; '
            'print{mutate{},values}',
            '[10, 8, 9, 2] [10, 8, 9, 2] 7 1 2 1\n2 5 14\n[9] [1, 2]\n',
        )

    def test_explicit_edits_can_update_global_bindings_and_keep_undo_checked(self):
        self.assert_output(
            'x=1; fn proposal {}; return edit x; x=9; end; end; '
            'e=proposal{}; print{x,e.after}; r=apply{e}; print{r.ok,x}; '
            'print{undo{r.receipt}.ok,x}; '
            'fn private_plan {}; x=3; return edit x; x=4; end; end; '
            'p=private_plan{}; q=apply{p}; print{q.ok,x,p.after}',
            '1 9\n1 9\n1 1\n1 1 4\n',
        )

    def test_generated_function_shadowing_and_private_closures_500_cases(self):
        rng = random.Random(137852)
        for trial in range(500):
            initial, delta = rng.randrange(-100, 101), rng.randrange(-20, 21)
            with self.subTest(trial=trial):
                evaluator = compile_program(
                    f'value={initial}; fn local {{}}; value+={delta}; return value; end; '
                    'first=local{}; second=local{}; '
                    'fn factory {value}; fn bump {delta}; value+=delta; return value; end; '
                    'return bump; end; counter=factory{value}; '
                    f'private_first=counter{{{delta}}}; private_second=counter{{{delta}}}'
                )
                evaluator.eval_program()
                v = evaluator.scope_stack[0]
                self.assertEqual(v['value'], initial)
                self.assertEqual((v['first'], v['second']), (initial + delta,) * 2)
                self.assertEqual((v['private_first'], v['private_second']),
                                 (initial + delta, initial + 2 * delta))

    def test_trace_flag_reports_execution_on_stderr_without_changing_results(self):
        root = Path(__file__).resolve().parents[2]
        code = ('fn increment {x} return x+1; a=[increment{1}]; '
                'e=edit a; a[0]=3; end; r=apply{e}; u=undo{r.receipt}; '
                'bad=edit a; assert{false,message="captured"}; end; print{a,bad.ok}')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'trace.bang'
            path.write_text(code, encoding='utf-8')
            base = [sys.executable, '-m', 'bang', str(path), '--no-fs']
            plain = subprocess.run(base, cwd=root, text=True, capture_output=True, timeout=15)
            traced = subprocess.run(base + ['--trace'], cwd=root, text=True, capture_output=True, timeout=15)
        self.assertEqual((plain.returncode, traced.returncode), (0, 0))
        self.assertEqual(plain.stdout, '[2] 0\n')
        self.assertEqual(traced.stdout, plain.stdout)
        self.assertEqual(plain.stderr, '')
        for event in ('statement', 'call increment', 'return', 'edit.begin', 'edit.ready',
                      'apply.ok', 'edit.failed'):
            self.assertIn(event, traced.stderr)
        self.assertNotIn("doesn't support", traced.stderr)
        self.assertNotIn('object at 0x', traced.stderr)
        self.assertTrue(all(len(line) <= 320 for line in traced.stderr.splitlines()))

    def test_unavailable_trace_stream_preserves_execution_and_application_receipts(self):
        class BrokenStream:
            def write(self, text):
                if 'apply.ok' in text:
                    raise OSError('diagnostic stream failed after commit')
                return len(text)

        evaluator = compile_program('a=[1]; e=edit a; a[0]=2; end; r=apply{e}', trace=True)
        with patch('sys.stderr', BrokenStream()):
            evaluator.eval_program()
        values = evaluator.scope_stack[0]
        self.assertEqual(values['a'], [2])
        self.assertTrue(values['r'])
        self.assertIsNotNone(values['r'].receipt)
        self.assertFalse(evaluator.trace)

    def test_modulo_precedence_signs_arrays_and_compound_assignment(self):
        self.assert_output(
            'print{17%5,-17%5,17%-5,-17%-5,5.5%2,true%2}; '
            'print{20%6*3,20*3%7,2**3%3,20%6%3,2+17%5}; '
            'print{[5,8]%3,10%[3,4],[[5,7],[8,10]]%2,[]%3}; '
            'a=[23,12]; a%=5; print{a}; a[0]%=2; print{a}',
            '2 3 -3 -2 1.5 1\n6 4 2 2 4\n'
            '[2, 2] [1, 2] [[1, 1], [0, 0]] []\n[3, 2]\n[1, 2]\n',
        )

    def test_modulo_compound_assignment_evaluates_target_and_rhs_once_in_order(self):
        self.assert_output(
            'visits=[]; a=[23]; '
            'fn target {}; append{visits,"base"}; return a; end; '
            'fn index {}; append{visits,"index"}; return 0; end; '
            'fn rhs {}; append{visits,"rhs"}; return 7; end; '
            'target{}[index{}]%=rhs{}; print{a,visits}; print{f"mod={17%5}"}',
            '[2] [\'base\', \'index\', \'rhs\']\nmod=2\n',
        )

    def test_modulo_tokens_preserve_spans_and_strings(self):
        from bang.lexing.lexer_tokens import T_MODULO_ENUM_VAL, T_MODULO_ASSIGN_ENUM_VAL

        evaluator = compile_program('x=17%5; x%=2; text="100%"')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mod.bang'
            path.write_text('x=17%5; x%=2; text="100%"', encoding='utf-8')
            tokens = Lexer(path).tokenizer()
        actual = [(t.type_enum_id, t.value, t.column_start, t.column_end) for t in tokens
                  if t.type_enum_id in (T_MODULO_ENUM_VAL, T_MODULO_ASSIGN_ENUM_VAL)]
        self.assertEqual(actual, [(T_MODULO_ENUM_VAL, '%', 5, 6),
                                  (T_MODULO_ASSIGN_ENUM_VAL, '%=', 10, 12)])
        evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['text'], '100%')

    def test_generated_integer_modulo_matches_floor_identity_1000_cases(self):
        rng = random.Random(731019)
        for trial in range(1000):
            bits = (8, 64, 256, 512)[trial % 4]
            left = rng.getrandbits(bits) * (-1 if rng.randrange(2) else 1)
            right = (rng.getrandbits(bits // 2) or 1) * (-1 if rng.randrange(2) else 1)
            with self.subTest(trial=trial, left=left, right=right):
                evaluator = compile_program(f'a={left}; r=a%({right}); a%=({right})')
                evaluator.eval_program()
                values = evaluator.scope_stack[0]
                self.assertEqual(values['r'], left % right)
                self.assertEqual(values['a'], left % right)
                self.assertEqual(left, (left // right) * right + values['r'])

    def test_modulo_float_broadcast_shapes_and_invalid_values(self):
        rng = random.Random(86170)
        for trial in range(200):
            left = rng.randrange(-10000, 10001) / 8
            right = (rng.randrange(-1000, 1001) or 1) / 8
            evaluator = compile_program(f'a=float{{"{left}"}}%float{{"{right}"}}')
            evaluator.eval_program()
            self.assertEqual(evaluator.scope_stack[0]['a'], left % right)
        for code in ('none%2', '"x"%2', '2%error', '[1,"x"]%2', 'dict{}%2',
                     '[]%["x"]', '[none]%[]'):
            for analyze in (True, False):
                with self.subTest(code=code, analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError):
                        compile_program(code, analyze=analyze).eval_program()
        for code in ('1%0', '1%false', '5%[2,0]'):
            with self.subTest(code=code), self.assertRaises(EvaluatorError):
                compile_program(code).eval_program()
        self.assert_output('a=[7,8]; e=edit a; a%=0; end; '
                           'print{e.ok,e.error.message,a}', '0 modulo by zero [7, 8]\n')

    def test_modulo_handles_deep_arrays_and_rejects_cycles(self):
        self.assert_output(
            'a=17; for i 1500; a=[a]; end; b=a%5; '
            'for i 1500; b=b[0]; end; print{b}; '
            'a=[]; append{a,a}; e=edit a; a%=2; end; '
            'print{e.ok,e.error.message}',
            '2\n0 invalid operator operands or numeric result: array arithmetic cannot contain cycles\n',
        )

    def test_abs_and_array_helpers_support_positional_named_and_alias_forms(self):
        self.assert_output(
            'a=[]; alias=a; first=append{input=a,value=none}; '
            'second=extend{a,values=[2,3]}; removed=pop{input=a,index=1}; '
            'last=pop{a}; print{a,alias,first,second,removed,last}; '
            'print{abs{-17},abs{input=-2.5},map{[-3,0,2],abs}}; '
            'add=append; add{a,4}; extend{a,"xy"}; print{a,pop{a,0}}',
            '[none] [none] [none] [none] 2 3\n17 2.5 [3, 0, 2]\n'
            '[4, \'x\', \'y\'] none\n',
        )

    def test_array_helpers_change_caller_arrays_and_invalidate_alias_facts(self):
        self.assert_output(
            'a=[]; alias=a; fn grow {xs}; append{xs,"a"}; extend{xs,["b","c"]}; end; '
            'grow{a}; print{alias[2]+"!"}; result=append{a,"d"}; '
            'append{result,"e"}; print{alias[4]+"!"}; '
            'removed=pop{a,0}; print{removed,a}; extend{a,a}; print{a}',
            'c!\ne!\na [\'b\', \'c\', \'d\', \'e\']\n'
            '[\'b\', \'c\', \'d\', \'e\', \'b\', \'c\', \'d\', \'e\']\n',
        )

    def test_invalid_array_helper_calls_preserve_targets(self):
        for code in ('abs{none}', 'abs{[]}', 'append{none,1}', 'extend{[],1}',
                     'pop{[],index=1.5}', 'append{[]}', 'extend{[]}',
                     'pop{[],unknown=0}', 'append{[],1,value=2}'):
            for analyze in (True, False):
                with self.subTest(code=code, analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError):
                        compile_program(code, analyze=analyze).eval_program()
        for call in ('pop{a,99}', 'pop{a,-99}', 'extend{a,none}'):
            evaluator = compile_program('a=[1,2]; '+call, analyze=False)
            with self.subTest(call=call), self.assertRaises(EvaluatorError):
                evaluator.eval_program()
            self.assertEqual(evaluator.scope_stack[0]['a'], [1, 2])

    def test_array_helper_edits_apply_undo_redo_and_track_aba(self):
        self.assert_output(
            'a=[1,2]; alias=a; e=edit a; append{a,3}; extend{a,[4,5]}; '
            'removed=pop{a,0}; a[:]%=3; end; print{e.ok,a,e.after}; '
            'r=apply{e}; print{r.ok,a,alias}; u=undo{r.receipt}; print{u.ok,a}; '
            'redo=undo{u.receipt}; print{redo.ok,a}; '
            'stale=edit a; a[0]=99; end; append{a,7}; pop{a}; '
            'blocked=apply{stale}; print{blocked.ok,a}',
            '1 [1, 2] [2, 0, 1, 2]\n1 [2, 0, 1, 2] [2, 0, 1, 2]\n'
            '1 [1, 2]\n1 [2, 0, 1, 2]\n0 [2, 0, 1, 2]\n',
        )

    def test_array_helper_payload_identity_and_cycles_survive_edit_freezing(self):
        evaluator = compile_program(
            'a=[]; payload=[1]; e=edit a; append{a,payload}; append{a,a}; end; '
            'r=apply{e}; actual=array{a}; view=e.after; u=undo{r.receipt}'
        )
        evaluator.eval_program()
        v = evaluator.scope_stack[0]
        self.assertTrue(v['r'])
        self.assertTrue(v['u'])
        self.assertEqual(v['a'], [])
        self.assertIs(v['actual'][0], v['payload'])
        self.assertIs(v['actual'][1], v['a'])
        self.assertIs(v['view'][1], v['view'])

    def test_array_helper_effects_require_declared_edit_targets_through_helpers(self):
        for statement in ('append{other,2}', 'extend{other,[2]}', 'pop{other}',
                          'helper{other}', 'map{[2],fn {x} return append{other,x}}'):
            evaluator = compile_program(
                'a=[0]; other=[1]; fn helper {xs}; append{xs,2}; end; '
                f'e=edit a; append{{a,9}}; {statement}; end; continued=1'
            )
            evaluator.eval_program()
            with self.subTest(statement=statement):
                v = evaluator.scope_stack[0]
                self.assertFalse(v['e'])
                self.assertIn('undeclared target', v['e'].error.message)
                self.assertEqual((v['a'], v['other'], v['continued']), ([0], [1], 1))

    def test_generated_array_helper_edit_sequences_match_list_model_500_cases(self):
        rng = random.Random(731852)
        for trial in range(500):
            initial = [rng.randrange(-20, 21) for _ in range(rng.randrange(5))]
            expected, body = list(initial), []
            for _ in range(8):
                kind, value = rng.randrange(5), rng.randrange(-20, 21)
                if kind == 0:
                    body.append(f'append{{a,abs{{{value}}}}}')
                    expected.append(abs(value))
                elif kind == 1:
                    body.append(f'extend{{a,[{value},{-value}]}}')
                    expected.extend([value, -value])
                elif kind == 2 and expected:
                    index = rng.randrange(-len(expected), len(expected))
                    body.append(f'pop{{a,index={index}}}')
                    expected.pop(index)
                elif kind == 3:
                    body.append('extend{a,a}')
                    expected.extend(list(expected))
                else:
                    divisor = value or 1
                    body.append(f'a[:]%={divisor}')
                    expected = [x % divisor for x in expected]
            with self.subTest(trial=trial, body=body):
                evaluator = compile_program(
                    f'a={initial}; e=edit a; '+ '; '.join(body) + '; end; '
                    'r=apply{e}; actual=array{a}; u=undo{r.receipt}'
                )
                evaluator.eval_program()
                v = evaluator.scope_stack[0]
                self.assertTrue(v['e'])
                self.assertTrue(v['r'])
                self.assertEqual(v['actual'], expected)
                self.assertTrue(v['u'])
                self.assertEqual(v['a'], initial)

    def test_standard_library_inputs_accept_positional_and_named_forms(self):
        cases = (
            ('enumerate', '["a","b"]', ',start=1', "[[1, 'a'], [2, 'b']]\n"),
            ('zip', '[[1,2],[3,4]]', ',strict=true', '[[1, 3], [2, 4]]\n'),
            ('any', '[0,2]', ',predicate=fn {x} return x>1', '1\n'),
            ('all', '[1,2]', ',predicate=fn {x} return x>0', '1\n'),
            ('items', 'dict{"a",1}', '', "[['a', 1]]\n"),
            ('get', 'dict{"a",1}', ',key="b",default=9', '9\n'),
            ('array', '"ab"', '', "['a', 'b']\n"),
            ('str', '[1,true,none]', '', '[1, 1, none]\n'),
            ('float', '"1.25"', '', '1.25\n'),
            ('join', '["a","b"]', ',sep="-"', 'a-b\n'),
            ('assert', 'true', ',message="unused"', 'none\n'),
            ('counts', '[1,-1,2]', ',key=fn {x} return x*x', '{1: 2, 4: 1}\n'),
            ('group_by', '["a","bb","c"]', ',key=len', "{1: ['a', 'c'], 2: ['bb']}\n"),
        )
        for name, value, options, expected in cases:
            for prefix in ('', 'input='):
                code = f'print{{{name}{{{prefix}{value}{options}}}}}'
                with self.subTest(code=code): self.assert_output(code, expected)

    def test_collection_helpers_are_eager_shallow_and_support_destructuring(self):
        self.assert_output(
            'values=[[1],[2]]; indexed=enumerate{values,start=-2}; indexed[0,1,0]=9; '
            'zipped=zip{[values,["a","b"]]}; zipped[1,0,0]=8; '
            'copy=array{values}; copy[0,0]=7; '
            'mapping=dict{"a",[1]}; pairs=items{mapping}; pairs[0,1,0]=3; '
            'pairs[0,0]="changed"; print{values,indexed,zipped,copy,mapping}; '
            'for [index,value] enumerate{"ab",start=1}; print{index,value}; end; '
            'for [name,score] zip{[["Ada","Lin"],[42,37]]}; print{name,score}; end; '
            'for [key,value] items{dict{"x",5}}; print{key,value}; end; '
            'print{array{},array{dict{"a",1,"b",2}},zip{[]},zip{[[],[]]},'
            'zip{[[1,2],[3]],strict=false}}',
            "[[7], [8]] [[-2, [7]], [-1, [8]]] [[[7], 'a'], [[8], 'b']] "
            "[[7], [8]] {'a': [3]}\n1 a\n2 b\nAda 42\nLin 37\nx 5\n"
            "[] ['a', 'b'] [] [] [[1, 3]]\n",
        )

    def test_any_all_short_circuit_predicates_and_snapshot_the_input(self):
        self.assert_output(
            'visits=[]; fn check {x}; append{visits,x}; return x; end; '
            'print{any{[0,1,2],predicate=check},visits}; visits=[]; '
            'print{all{[1,0,2],predicate=check},visits}; '
            'print{any{[]},all{[]},any{[0,none,[]]},all{[1,"x",[0]]}}; '
            'values=[1,2]; visits=[]; '
            'fn change {x}; append{visits,x}; values[:]=[]; return x==2; end; '
            'print{any{values,predicate=change},visits,values}; '
            'print{any{[],predicate=fn {a,b} return a},'
            'all{[],predicate=fn {a,b} return a}}',
            '1 [0, 1]\n0 [1, 0]\n0 1 0 1\n1 [1, 2] []\n0 1\n',
        )

    def test_dictionary_helpers_keep_defaults_references_and_first_key_order(self):
        self.assert_output(
            'fallback=[]; found=get{dict{},"missing",fallback}; found[:]=[9]; '
            'n=[0]; fn mark args; n[0]+=1; return 99; end; '
            'print{get{dict{"a",0},key="a",default=mark{}},n[0],fallback,get{dict{},"x"}}; '
            'print{counts{"abaca"},counts{[true,1,false,none]}}; '
            'rows=[["Ada",2],["Lin",1],["Max",2]]; '
            'groups=group_by{rows,key=fn {row} return row[1]}; groups[2,0,0]="A"; '
            'print{groups,rows}; '
            'print{counts{[]},group_by{[],key=fn {a,b} return a}}; '
            'key=set{[1],frozen=true}; print{get{dict{key,"yes"},key=key}}',
            '0 1 [9] none\n'
            "{'a': 3, 'b': 1, 'c': 1} {1: 2, 0: 1, none: 1}\n"
            "{2: [['A', 2], ['Max', 2]], 1: [['Lin', 1]]} "
            "[['A', 2], ['Lin', 1], ['Max', 2]]\n{} {}\nyes\n",
        )

    def test_string_float_and_join_use_bang_formatting_and_strict_conversion(self):
        self.assert_output(
            'data Box [value]; box=Box{}; box.value=box; '
            'print{str{box},str{len},str{[true,none,1==1]}}; '
            'print{float{true},float{false},float{" .5 "},float{"5."},float{"-1e2"}}; '
            'print{map{["1.25","-2"],transform=float},'
            'join{map{[1,2,3],transform=str},sep=","},join{"ab",sep="-"},join{[]}}',
            'Box{value=Box{...}} <builtin len> [1, none, 1]\n'
            '1.0 0.0 0.5 5.0 -100.0\n[1.25, -2.0] 1,2,3 a-b \n',
        )
        for text in ('', 'nan', 'inf', '-Infinity', '1e9999', '1_000', '１２', '1.2.3'):
            with self.subTest(text=text), self.assertRaises(EvaluatorError):
                compile_program('float{'+json.dumps(text,ensure_ascii=False)+'}').eval_program()

    def test_assert_messages_are_eager_and_failures_have_source_locations(self):
        self.assert_output(
            'n=[0]; fn message args; n[0]+=1; return "unused"; end; '
            'print{assert{true,message=message{}},n[0]}', 'none 1\n',
        )
        error = self.assert_diagnostic(
            'x=1\nassert{x>2,message="expected a larger value"}', EvaluatorError,
            'assertion failed: expected a larger value', 'assert',
        )
        self.assertNotIn('Traceback',str(error))

    def test_utf8_read_write_roundtrips_overwrite_append_and_line_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'dátá.txt'
            quoted=json.dumps(str(path),ensure_ascii=False)
            text='é\r\nx\ry\n'
            code=(f'first=write{{input={json.dumps(text,ensure_ascii=False)},path={quoted}}}; '
                  f'raw=read{{input={quoted}}}; lines=read{{{quoted},lines=true}}; '
                  f'second=write{{"z",path={quoted},append=true}}; after=read{{{quoted}}}')
            evaluator=compile_program(code)
            self.assertFalse(path.exists(), 'The checker must not perform file I/O')
            evaluator.eval_program()
            values=evaluator.scope_stack[0]
            self.assertEqual((values['first'],values['second']),(8,1))
            self.assertEqual(values['raw'],text)
            self.assertEqual(values['lines'],['é','x','y'])
            self.assertEqual(values['after'],text+'z')
            self.assertEqual(path.read_bytes(),(text+'z').encode('utf-8'))
            self.assert_output(
                f'print{{write{{"",path={quoted}}},read{{{quoted},lines=true}}}}', '0 []\n',
            )
            self.assertEqual(path.read_bytes(),b'')
            created=Path(directory)/'append-created.txt'
            evaluator=compile_program(
                'write{"new",path='+json.dumps(str(created))+',append=true}'
            )
            evaluator.eval_program()
            self.assertEqual(created.read_bytes(),b'new')
            for content,expected in (('',[]),('\n',['']),('a\n\n',['a','']),('a\rb',['a','b'])):
                path.write_bytes(content.encode('utf-8'))
                evaluator=compile_program(f'result=read{{{quoted},lines=true}}')
                evaluator.eval_program()
                self.assertEqual(evaluator.scope_stack[0]['result'],expected)

    def test_file_errors_are_bang_diagnostics_and_invalid_options_do_not_truncate(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'keep.txt'; path.write_bytes(b'keep')
            quoted=json.dumps(str(path))
            for code in (f'write{{1,path={quoted}}}', f'write{{"bad",path={quoted},append=2}}'):
                for analyze in (True,False):
                    with self.subTest(code=code,analyze=analyze):
                        with self.assertRaises(SemanticError if analyze else EvaluatorError):
                            compile_program(code,analyze=analyze).eval_program()
                        self.assertEqual(path.read_bytes(),b'keep')
            bad=Path(directory)/'invalid.txt'; bad.write_bytes(b'\xff')
            missing=Path(directory)/'missing.txt'
            cases=(
                f'read{{{json.dumps(str(missing))}}}',
                f'read{{{json.dumps(str(bad))}}}',
                f'read{{{json.dumps(directory)}}}',
                f'write{{"x",path={json.dumps(directory)}}}',
                f'write{{"x",path={json.dumps(str(Path(directory)/"absent"/"x"))}}}',
            )
            for code in cases:
                with self.subTest(code=code),self.assertRaises(EvaluatorError) as caught:
                    compile_program(code).eval_program()
                self.assertNotIn('Traceback',str(caught.exception))
            self.assertFalse(missing.exists())

    def test_new_builtins_reject_invalid_shapes_options_and_duplicate_inputs(self):
        cases=(
            'enumerate{1}', 'enumerate{[],start=1.5}', 'zip{1}', 'zip{[1]}',
            'any{1}', 'all{[],predicate=0}', 'items{[]}', 'get{[] ,key=0}',
            'get{dict{},key=[]}', 'array{1}', 'str{}', 'float{[]}', 'join{[1]}',
            'join{[],sep=0}', 'assert{true,message=0}', 'counts{[[]]}',
            'group_by{[]}', 'group_by{[],key=0}', 'read{1}', 'read{"x",lines=2}',
            'write{"x"}', 'write{1,path="unused"}', 'write{"x",path=1}',
            'keys{[]}', 'values{"x"}', 'reverse{1}', 'flatten{1}', 'lower{2}',
            'replace{"text",1,"x"}', 'parse_json{1}', 'split{"x",sep=1}', 'env{1}',
        )
        for code in cases:
            for analyze in (True,False):
                with self.subTest(code=code,analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError):
                        compile_program(code,analyze=analyze).eval_program()
        for code in ('zip{[[1,2],[3]]}', 'group_by{[1],key=fn {x} return []}',
                     'counts{[1],key=fn {x} return []}', 'sqrt{-1}', 'round{1,digits=1.5}',
                     'prod{[1,"x"]}', 'flatten{[],depth=-1}', 'split{"x",sep=""}',
                     'a=[]; append{a,a}; flatten{a}', r'parse_json{"{\"a\": 1, \"a\": 2}"}',
                     'parse_json{"01"}', 'parse_json{"1e400"}', 'env{"PATH"}', 'clock{}',
                     r'parse_csv{"\"unterminated"}', 'stringify_csv{[1]}',
                     'stringify_json{dict{1,"a"}}', 'a=[]; append{a,a}; stringify_json{a}',
                     'heap_push{heap{[1]},"x"}', 'deque_pop{[]}', 'exit{-1}'):
            with self.subTest(code=code),self.assertRaises(EvaluatorError):
                compile_program(code).eval_program()
        inputs={
            'enumerate':'[]','zip':'[]','any':'[]','all':'[]','items':'dict{}',
            'get':'dict{},key="x"','array':'[]','str':'1','float':'1','join':'[]',
            'assert':'true','counts':'[]','group_by':'[],key=len','read':'"unused"',
            'write':'"unused",path="unused"',
        }
        for name,arguments in inputs.items():
            for tail in (',unknown_option=true',',input=[]'):
                for analyze in (True,False):
                    with self.subTest(name=name,tail=tail,analyze=analyze):
                        with self.assertRaises(SemanticError if analyze else EvaluatorError) as caught:
                            compile_program(name+'{'+arguments+tail+'}',analyze=analyze).eval_program()
                        expected='unknown_option' if 'unknown_option' in tail else 'multiple values'
                        self.assertIn(expected,caught.exception.msg)

    def test_new_callbacks_snapshot_invalidate_captures_and_restore_scopes_on_failure(self):
        for call in ('any{[1],predicate=change}','all{[1],predicate=change}',
                     'counts{[1],key=change}','group_by{[1],key=change}'):
            with self.subTest(call=call):
                self.assert_output(
                    ('fn test_scope {}; '+('value=1; fn change {x}; value="done"; return x; end; '
                    +call+'; print{value+"!"}')+'; end; test_scope{}'), 'done!\n',
                )
        self.assert_output(
            ('fn test_scope {}; '+('values=[1,2]; visits=[]; '
            'fn key {x}; append{visits,x}; values[:]=[]; return x; end; '
            'print{group_by{values,key=key},visits,values}')+'; end; test_scope{}'),
            '{1: [1], 2: [2]} [1, 2] []\n',
        )
        for call in ('any{[0,1,2],predicate=fail}','all{[0,1,2],predicate=fail}',
                     'counts{[0,1,2],key=fail}','group_by{[0,1,2],key=fail}'):
            evaluator=compile_program(
                'n=[0]; fn fail {x}; n[0]+=1; return 1/0; end; '
                'fn outer args; for i 1; return '+call+'; end; end; outer{}'
            )
            with self.subTest(call=call),self.assertRaises(EvaluatorError): evaluator.eval_program()
            self.assertEqual(evaluator.scope_stack[0]['n'][0],1)
            self.assertEqual((len(evaluator.scope_stack),evaluator.func_depth,evaluator.loop_depth),(1,0,0))

    def test_scripting_collection_math_and_unicode_helpers(self):
        self.assert_output(
            'd=dict{"b",2,"a",1}; print{keys{d},values{d},reverse{"α😀x"}}; '
            'print{unique{[[1],[1],true,1,2]},flatten{[[1,[2]],3]},'
            'flatten{[[1,[2]],3],depth=2},first{[]},last{[],default=9}}; '
            'print{first{"αb"},last{["x","y"]},prod{[]},prod{[3,4],initial=2},'
            'prod{[9223372036854775808,2]}}; '
            'print{round{2.5},round{-3.5},round{2.675,digits=2},round{-0.1,digits=0},'
            'floor{-1.25},ceil{-1.25},sqrt{81},gcd{-18,24},pi{}>3.14}; '
            'print{strip{"\u2003 x \u00a0"},strip{"_αxα_",chars="_α"},'
            'replace{"abcabc","ab","!",count=1},replace{"α","",".",count=2}}; '
            'print{lower{"ΟΣ Σ AΣ́ İ"},upper{"Straße"},startswith{"αβ","α"},'
            'endswith{"αβ","β"},find{"a😀b","b"},find{"a","",stop=-9}}; '
            'print{split{"  a   b  ",maxsplit=1},split{"a,,b",sep=","},'
            'split{"a:b:c",sep=":",maxsplit=1}}',
            "['b', 'a'] [2, 1] x😀α\n"
            "[[1], 1, 2] [1, [2], 3] [1, 2, 3] none 9\n"
            "α y 1 24 18446744073709551616\n"
            "2 -4 2.67 -0.0 -2 -1 9.0 6 1\n"
            "x x !cabc .α.\n"
            "ος σ aς́ i̇ STRASSE 1 1 2 0\n"
            "['a', 'b  '] ['a', '', 'b'] ['a', 'b:c']\n",
        )

    def test_scripting_data_round_trips_and_queue_order(self):
        self.assert_output(
            r'''
            obj=parse_json{"{\"z\":9223372036854775808,\"b\":true,\"n\":null,\"a\":[0,0.0]}"}
            assert{keys{obj}==["z","b","n","a"]}
            assert{stringify_json{obj}=="{\"z\":9223372036854775808,\"b\":true,\"n\":null,\"a\":[0,0.0]}"}
            assert{stringify_json{[1,2],indent=2}=="[\n  1,\n  2\n]"}
            assert{parse_json{"\"\\ud83d\\ude00\""}=="😀"}
            rows=[["α","a,b","a\"b","x\ny"],[""],[],[none,true,3]]
            assert{parse_csv{stringify_csv{rows}}==[rows[0],[""],[],["","1","3"]]}
            assert{parse_csv{stringify_csv{[["a§b","c"]],sep="§"},sep="§"}==[["a§b","c"]]}
            h=heap{}
            heap_push{h,"first",priority=2}
            heap_push{h,"lowest",priority=1}
            heap_push{h,"second",priority=2}
            assert{len{h}==3 && heap_peek{h}=="lowest"}
            assert{[heap_pop{h},heap_pop{h},heap_pop{h}]==["lowest","first","second"]}
            assert{heap_pop{h,default=9}==9 && heap_pop{heap{[2,9,1],max=true}}==9}
            heap_push{h,[5],priority=0}
            assert{heap_pop{h}[0]==5}
            q=deque{[1,2]}
            deque_push{q,0,front=true}
            assert{len{q}==3 && deque_peek{q,front=false}==2}
            assert{[deque_pop{q},deque_pop{q,front=false},deque_pop{q}]==[0,2,1]}
            assert{deque_peek{q}==none}
            deque_push{q,[8]}
            assert{deque_pop{q}[0]==8}
            print{"data ready"}
            ''',
            "data ready\n",
        )

    def test_scripting_process_state_is_reproducible_and_explicit(self):
        self.assert_output(
            'a=random{seed=-1}; b=random{}; assert{a==random{seed=-1} && b==random{}}; '
            'assert{0<=a && a<1 && args{}==[]}; '
            'q=deque{[1]}; x=0; t=edit x; deque_pop{q}; end; '
            'print{t.ok,deque_peek{q}}; t=edit x; exit{7}; end; print{t.ok}; '
            'random{seed=-1}; draw=random; t=edit x; x=draw{}; end; assert{!t.ok && random{}==b}',
            '0 1\n0\n',
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "process.bang"
            source.write_text(
                'assert{args{}==["two words","--flag"]}; '
                'assert{env{"BANG_TEST_VALUE"}=="α"}; assert{clock{}>0}; exit{17}\n',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"BANG_TEST_VALUE": "α"}):
                status = run_file(
                    str(source), program_args=("two words", "--flag"),
                    allow_env=True, allow_clock=True, no_fs=True,
                )
            self.assertEqual(status, 17)

    def test_every_builtin_shadows_locally_without_replacing_the_default(self):
        for name in SPECS:
            with self.subTest(name=name):
                evaluator=compile_program(
                    f'fn local args; {name}=42; return {name}; end; '
                    f'result=local{{}}; original={name}'
                )
                evaluator.eval_program()
                self.assertEqual(evaluator.scope_stack[0]['result'],42)
                self.assertNotIn(name,evaluator.scope_stack[0])
                self.assertIs(evaluator.scope_stack[0]['original'],evaluator.built_in_functions[name])
        self.assert_output(
            'if true; [len,sum]=[7,8]; print{len,sum}; end; '
            'for len [1,2]; print{len}; end; print{len{"abc"},sum{[1,2]}}; '
            'fn maker args; fn len args return 42; return len; end; '
            'custom=maker{}; print{custom{},len{"a"}}; '
            'fn constructor args; data len [value]; return len; end; '
            'C=constructor{}; print{C{9}.value,len{[]}}',
            '7 8\n1\n2\n3 3\n42 1\n9 0\n',
        )

    def test_builtin_shadowing_keeps_user_captures_late_bindings_and_aliases(self):
        self.assert_output(
            'fn maker args; len=0; fn next args; len+=1; return len; end; return next; end; '
            'counter=maker{}; print{counter{},counter{},len{"abc"}}; '
            'alias=len; fn change args; alias=fn args return 8; end; change{}; '
            'print{alias{"abc"},len{"abc"}}; '
            'fn local args; len=len; return len{"abc"}; end; print{local{}}',
            '1 2 3\n3 3\n3\n',
        )
        self.assert_output(
            'fn late args return len{1,2}; len=fn args return 9; print{late{}}', '9\n',
        )
        self.assert_output(
            'len=0; fn bump args; len+=1; end; bump{}; bump{}; print{len}', '0\n',
        )
        evaluator=compile_program('len+=1',analyze=False)
        with self.assertRaises(EvaluatorError): evaluator.eval_program()
        self.assertNotIn('len',evaluator.scope_stack[0])
        with self.assertRaises(EvaluatorError) as caught:
            compile_program('fn f {len=len{"abc"}} return len; f{}').eval_program()
        self.assertIn('read before binding',caught.exception.msg)

    def test_repository_examples_have_the_documented_cli_outcome(self):
        root = Path(__file__).resolve().parents[2]
        examples = sorted((root / "examples").glob("*.bang"))
        self.assertTrue(examples, "No example programs were found")
        expected_errors = {
            "input.bang": (3, "operator '+' does not support string and number"),
        }
        self.assertTrue(set(expected_errors) <= {path.name for path in examples})
        for path in examples:
            with self.subTest(example=path.name):
                result = run_documented_program(path)
                expected_code, message = expected_errors.get(path.name, (0, ""))
                self.assertEqual(
                    result.returncode, expected_code, result.stdout + result.stderr,
                )
                if message:
                    self.assertIn(message, result.stderr)
                    self.assertIn('"1" + 5', result.stderr)
                else:
                    self.assertEqual(result.stderr, "")

    def test_readme_bang_blocks_run_and_match_documented_output(self):
        root = Path(__file__).resolve().parents[2]
        readme = (root / "README.md").read_text(encoding="utf-8-sig")
        blocks = list(re.finditer(
            r"^```bang[ \t]*\r?\n(.*?)^```[ \t]*\r?$", readme, re.MULTILINE | re.DOTALL,
        ))
        self.assertTrue(blocks, "No executable Bang blocks were found in the README")
        with tempfile.TemporaryDirectory() as directory:
            for index, block in enumerate(blocks, 1):
                line = readme.count("\n", 0, block.start()) + 1
                with self.subTest(block=index, line=line):
                    source = Path(directory) / f"readme-{index}.bang"
                    source.write_text(block.group(1), encoding="utf-8")
                    result = run_documented_program(source)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(result.stderr, "")
                    expected = re.match(
                        r"\s*Output:\s*```text\r?\n(.*?)^```[ \t]*\r?$",
                        readme[block.end():], re.MULTILINE | re.DOTALL,
                    )
                    if expected:
                        self.assertEqual(result.stdout, expected.group(1))

    def assert_output(self, code, expected):
        evaluator = compile_program(code)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            evaluator.eval_program()
        self.assertEqual(output.getvalue(), expected)
        self.assertEqual(len(evaluator.scope_stack), 1)
        self.assertEqual(evaluator.loop_depth, 0)
        return evaluator

    def assert_diagnostic(self, code, expected_type, message, selector, *, analyze=True):
        with self.assertRaises(expected_type) as caught:
            evaluator = compile_program(code, analyze=analyze)
            evaluator.eval_program()
        error = caught.exception
        row = len(code.splitlines())
        line = code.splitlines()[-1]
        start = line.rindex(selector) + 1
        self.assertEqual((error.row, error.start, error.end),
                         (row, start, start + len(selector)))
        self.assertIn(message, error.msg)
        self.assertNotIn('\0', str(error))
        return error

    def test_false_elif_is_skipped(self):
        self.assert_output('if false; print{1}; elif false; print{2}; end', "")

    def test_else_runs_after_false_elif(self):
        self.assert_output(
            'if false; print{1}; elif false; print{2}; else; print{3}; end',
            "3\n",
        )

    def test_first_true_elif_is_selected(self):
        self.assert_output(
            'if false; print{0}; elif false; print{1}; '
            'elif true; print{2}; else; print{3}; end', "2\n",
        )

    def test_single_end_nested_branches_and_control_transfers(self):
        cases = (
            ("if true; if false; print{1}; else; print{2}; end; print{3}; "
             "else; print{0}; end; print{4}", "2\n3\n4\n"),
            ("if false; if true; print{0}; end; elif true; for i 2; "
             "if i == 0; print{10}; else; print{11}; end; end; print{12}; "
             "else; print{0}; end; print{13}", "10\n11\n12\n13\n"),
            ("total = 0; for i 5; if i == 0; continue; elif i == 3; break; "
             "else; total += i; end; total += 10; end; print{total}", "23\n"),
            ("i = 0; total = 0; while i < 5; i += 1; if i == 1; continue; "
             "elif i == 4; break; else; total += i; end; end; print{total}", "5\n"),
            ("fn f {x}; for i 1; if x == 0; return 10; elif x == 1; return 20; "
             "else; return 30; end; end; return 99; end; print{f{0},f{1},f{2}}",
             "10 20 30\n"),
            ("if true; elif false; else; end; if false; elif true; else; end; "
             "if false; else; end; print{1}", "1\n"),
            ("if false\n print{0}\nelif true\n # selected branch\n print{1}\n"
             "else\n print{0}\nend\nprint{2}", "1\n2\n"),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                evaluator = self.assert_output(code, expected)
                self.assertEqual(evaluator.func_depth, 0)

    def test_single_end_conditions_are_lazy_and_branch_locals_do_not_escape(self):
        self.assert_output(
            'fn probe {value}; print{value}; return value; end; '
            'if probe{0}; print{"wrong"}; elif probe{1}; print{"selected"}; '
            'elif probe{2}; print{"wrong"}; else; print{"wrong"}; end; print{"after"}',
            '0\n1\nselected\nafter\n',
        )
        self.assert_output(
            'if true; print{"selected"}; elif 1 / 0; print{"wrong"}; end',
            'selected\n',
        )
        for code in (
            "if true; local = 1; else; local = 2; end; print{local}",
            "if false; local = 1; elif true; print{local}; end",
            "if false; local = 1; else; print{local}; end",
        ):
            with self.subTest(code=code), self.assertRaises(SemanticError):
                compile_program(code)

    def test_single_end_cli_reports_structure_errors_without_a_traceback(self):
        cases = (
            ("for i 1\nif true\nelse\n", 2, "missing 'end' for 'if'"),
            ("if true\nelse\nend\nend", 4, "no matching open block"),
            ("if false\nelse\nelif true\nend", 3, "else must be the last branch"),
        )
        for code, row, message in cases:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "program.bang"
                source.write_text(code, encoding="utf-8")
                diagnostic = io.StringIO()
                with contextlib.redirect_stderr(diagnostic):
                    self.assertEqual(run_file(str(source)), 2)
                self.assertIn(f"Line {row},", diagnostic.getvalue())
                self.assertIn(message, diagnostic.getvalue())
                self.assertNotIn("Traceback", diagnostic.getvalue())

    def test_indent_mode_closes_nested_blocks_on_dedent_and_eof(self):
        self.assert_output(
            '# The header may follow comments and blank lines.\n\nuse indent # layout\n'
            'fn double {x} return x * 2\n'
            'fn update {cells}\n'
            '    return edit cells\n'
            '        for [index, delta] [[0, 1], [1, 3]]\n'
            '            if index == 0\n'
            '                cells[index] += double{delta}\n'
            '            elif (\nindex == 1\n)\n'
            '                cells[index] += [\n0,\ndelta,\n][1]\n'
            '            else\n'
            '                none\n'
            'cells = [2, 5]\n'
            'proposal = update{cells}\n'
            'print{preview{proposal}, cells, "end", end="!"}\n'
            'if true\n'
            '\tprint{apply{proposal}.ok}; print{cells}',
            "[4, 8] [2, 5] end!1\n[4, 8]\n",
        )
        self.assert_output('use indent\nif true\n    print{\n"λ"}; print{2}', "λ\n2\n")
        self.assert_output("use end\nif true\nprint{42}\nend", "42\n")
        self.assert_output("use=1; indent=2; if true; print{use+indent}; end", "3\n")

    def test_indent_mode_reports_layout_errors_at_the_original_tokens(self):
        for code, row, column, message in (
            ("use indent\nif true\nprint{1}", 3, 1, "expected an indented body after 'if'"),
            ("use indent\nwhile true", 2, 1, "expected an indented body after 'while'"),
            ("use indent\nif true\n    print{1}\nend", 4, 1, "unexpected 'end'"),
            ("use indent\n    print{1}", 2, 5, "unexpected indentation"),
            (
                "use indent\nif true\n    if true\n        none\n      print{1}",
                5, 7, "dedent does not match an enclosing indentation level",
            ),
            ("use indent\nif true\n    none\n    else\n        none", 4, 5, "must align"),
            ("use indent\nif true; print{1}", 2, 10, "expected an indented body"),
            ("none\nuse indent", 2, 1, "must be on the first code line"),
            ("use indent; print{1}", 1, 1, "must be alone on its line"),
            ("if true\n    none", 1, 1, "missing 'end'"),
        ):
            with self.subTest(code=code), self.assertRaises(ParserError) as failure:
                compile_program(code)
            error = failure.exception
            self.assertEqual((error.row, error.start), (row, column))
            self.assertIn(message, error.msg)

    def test_and_short_circuits(self):
        self.assert_output("print{false && (1 / 0)}", "0\n")

    def test_multiline_expressions_work_across_language_constructs(self):
        cases = (
            (
                'fn transform {\n input,\n frozen=false,\n}\n return [input,frozen]\nend\n'
                'values = [1,2]\nresult = transform{\n input = values,\n frozen = true,\n}\n'
                'grid = [\n [1,2,3],\n [4,5,6],\n]\nprint{result,grid}',
                '[[1, 2], 1] [[1, 2, 3], [4, 5, 6]]\n',
            ),
            (
                'fn total args {\n bias = sum{\n args,\n},\n}\n'
                'return sum{args} + bias\nend\n'
                'print{\n total{\n 1,\n 2,\n bias=(\n 4 +\n 1\n),\n},\n total{1,2},\n}',
                '8 6\n',
            ),
            (
                'data Box [\n value,\n next\n]\nbox = Box{\n [\n 1,\n 2,\n],\n}\n'
                'box.value[\n 0\n] += (\n 4 +\n 5\n)\n'
                '[\n a,\n b\n] = box.value\nprint{a,b}',
                '10 2\n',
            ),
            (
                'x = 0\nwhile (\n x <\n 2\n)\n x += 1\nend\n'
                'for value [\n 1,\n 2,\n]\n'
                'if (\n value == 1\n)\n print{\n value + x,\n}\n'
                'elif (\n value == 2\n)\n print{value+x}\nend\nend\n'
                'if (\n false && (1/0)\n)\n print{0}\nend',
                '3\n4\n',
            ),
            (
                'fn make args; return [[[len]]]; end\nprint{\n'
                'make{\n}[\n0\n][\n0\n][\n0\n]{\n"ab",\n},\n}',
                '2\n',
            ),
            (
                'fn mark {label,value}; print{label}; return value; end\n'
                'fn pair {\n a,\n b=mark{\n "default",\n 9,\n},\n}\n'
                'return [a,b]\nend\n'
                'print{\n pair{\n mark{\n "first",\n 1,\n},\n'
                'b=mark{\n "second",\n 2,\n},\n},\n}',
                'first\nsecond\n[1, 2]\n',
            ),
            (
                'print{\n [],\n dict{\n},\n set{\n},\n "# []{}();",\n}\n'
                'x = 1\n+2\nprint{x}; print{\n 3\n}; print{4}',
                '[] {} set() # []{}();\n1\n3\n4\n',
            ),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                evaluator = self.assert_output(code, expected)
                self.assertEqual(evaluator.func_depth, 0)

    def test_multiline_cli_errors_keep_physical_line_numbers(self):
        for code, status, row in (
            ('print{\n [1,2}\n}', 2, 2),
            ('print{\n 1\n', 2, 1),
            ('x = [\n missing,\n]\n', 3, 2),
            ('fn zero args; return 0; end\nprint{\n 1 / zero{\n }\n}', 4, 3),
        ):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / 'program.bang'
                source.write_text(code, encoding='utf-8')
                diagnostic = io.StringIO()
                with contextlib.redirect_stderr(diagnostic):
                    self.assertEqual(run_file(str(source)), status)
                self.assertIn(f'Line {row},', diagnostic.getvalue())
                self.assertIn(code.splitlines()[row - 1].strip(), diagnostic.getvalue())
                self.assertNotIn('Traceback', diagnostic.getvalue())

    def test_or_short_circuits(self):
        self.assert_output("print{true || (1 / 0)}", "1\n")

    def test_logic_preserves_operand_values(self):
        self.assert_output('x = "hello" || "world"; print{x + "!", [] || [2]}',
                           "hello! [2]\n")

    def test_compound_rhs_runs_once(self):
        self.assert_output(
            "fn tick args; print{7}; return 1; end; x = 0; x += tick{}; print{x}",
            "7\n1\n",
        )

    def test_compound_index_and_rhs_run_once_in_order(self):
        self.assert_output(
            'fn where args; print{"index"}; return 0; end; '
            'fn value args; print{"rhs"}; return 3; end; '
            'xs = [1]; xs[where{}] += value{}; print{xs}',
            "index\nrhs\n[4]\n",
        )

    def test_compound_field_base_runs_once(self):
        self.assert_output(
            'data Box [value]; b = Box{1}; '
            'fn get args; print{"target"}; return b; end; '
            'fn value args; print{"rhs"}; return 2; end; '
            'get{}.value += value{}; print{b.value}',
            "target\nrhs\n3\n",
        )

    def test_nested_compound_destructuring_rhs_runs_once(self):
        self.assert_output(
            'fn values args; print{"rhs"}; return [3,[4]]; end; '
            '[a,[b]] = [1,[2]]; [a,[b]] += values{}; print{a,b}',
            "rhs\n4 6\n",
        )

    def test_function_result_can_be_destructured(self):
        self.assert_output(
            "fn pair args; return [1,2]; end; [a,b] = pair{}; print{a,b}", "1 2\n",
        )

    def test_nested_dynamic_destructuring(self):
        self.assert_output(
            "fn pair args; return [1,[2]]; end; [a,[b]] = pair{}; print{a,b}",
            "1 2\n",
        )

    def test_unknown_array_shape_can_be_destructured(self):
        self.assert_output("[a,b] = [1] + [2]; print{a,b}", "1 2\n")

    def test_dynamic_unpack_checks_length_at_runtime(self):
        with self.assertRaises(EvaluatorError):
            compile_program("fn pair args; return [1]; end; [a,b] = pair{}").eval_program()

    def test_branch_type_changes_do_not_poison_following_code(self):
        self.assert_output('x = 1; if false; x = "s"; end; print{x + 1}', "2\n")

    def test_branches_start_from_independent_type_environments(self):
        self.assert_output(
            'x = 1; if false; x = "s"; elif false; print{x + 1}; '
            'else; print{x + 1}; end; print{x + 1}', "2\n2\n",
        )

    def test_function_definition_does_not_assign_outer_types(self):
        self.assert_output('x = 1; fn f args; x = "s"; end; print{x + 1}', "2\n")

    def test_while_local_does_not_escape(self):
        with self.assertRaises(SemanticError):
            compile_program("while false; x = 1; end; print{x}")

    def test_while_updates_existing_outer_binding(self):
        self.assert_output("x = 0; while x < 2; x += 1; end; print{x}", "2\n")

    def test_while_type_change_is_conservative(self):
        self.assert_output('x = 1; while false; x = "s"; end; print{x + 1}', "2\n")

    def test_loop_can_carry_a_record_initialized_on_an_earlier_iteration(self):
        self.assert_output(
            "data Node [value,next]; head = none; tail = none; for i 3; "
            "node = Node{i}; if head == none; [head,tail] = [node,node]; "
            'else; tail.next = node; tail = node; end; end; print{head.next.value}',
            "1\n",
        )

    def test_for_bound_is_checked(self):
        with self.assertRaises(SemanticError):
            compile_program("for i missing; end")

    def test_dynamic_callee_arguments_are_checked(self):
        with self.assertRaises(SemanticError):
            compile_program("fn f args; return len; end; f{}{missing}")

    def test_function_cannot_break_its_callers_loop(self):
        with self.assertRaises(SemanticError):
            compile_program("for i 1; fn f args; break; end; f{}; end")

    def test_runtime_also_rejects_cross_function_break(self):
        evaluator = compile_program("for i 1; fn f args; break; end; f{}; end", analyze=False)
        with self.assertRaises(EvaluatorError):
            evaluator.eval_program()
        self.assertEqual(evaluator.loop_depth, 0)
        self.assertEqual(len(evaluator.scope_stack), 1)

    def test_continue_unwinds_if_scope(self):
        self.assert_output(
            "i = 0; total = 0; while i < 3; i += 1; "
            "if i == 1; local = 9; continue; end; total += i; end; print{total}",
            "5\n",
        )

    def test_return_unwinds_loop_and_if_scopes(self):
        self.assert_output(
            "fn f args; for i 3; if i == 1; return i; end; end; return 9; end; print{f{}}",
            "1\n",
        )

    def test_true_division_broadcasts_in_operand_order(self):
        self.assert_output("print{2 / [4,8], [4,8] / 2}",
                           "[0.5, 0.25] [2.0, 4.0]\n")

    def test_floor_division_broadcasts_in_operand_order(self):
        self.assert_output("print{9 // [2,4], [9,8] // 2}", "[4, 2] [4, 4]\n")

    def test_broadcast_zero_numerator_is_valid(self):
        self.assert_output("print{0 / [4,8]}", "[0.0, 0.0]\n")

    def test_broadcast_zero_denominator_is_rejected(self):
        with self.assertRaises(EvaluatorError):
            compile_program("print{2 / [4,0]}").eval_program()

    def test_division_rejects_incompatible_shapes(self):
        for op in ('*', '/', '//', '%', '**'):
            for analyze in (True, False):
                with self.subTest(op=op, analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError):
                        compile_program(f'[1,2] {op} [3,4]', analyze=analyze).eval_program()

    def test_nested_index_has_the_selected_elements_type(self):
        self.assert_output("a = [[1,2],[3,4]]; print{a[0][1] + 1}", "3\n")

    def test_string_division_has_array_result_type(self):
        self.assert_output('x = "a b" / " "; print{x + ["c"]}', "['a', 'b', 'c']\n")

    def test_indirect_mutations_invalidate_shared_type_facts(self):
        cases = [
            'a=[1]; d=dict{"x",a}; d["x"][0]="hi"; print{a[0]+"!"}',
            'data P [x]; p=P{1}; d=dict{"p",p}; d["p"].x="hi"; print{p.x+"!"}',
            'a=[1]; b=min{[a]}; b[0]="hi"; print{a[0]+"!"}',
            'a=[1]; b=sort{[a]}[0]; b[0]="hi"; print{a[0]+"!"}',
            'data P [x]; p=P{1}; b=([p]+[])[0]; b.x="hi"; print{p.x+"!"}',
            'data P [x]; p=P{1}; for item [p]; item.x="hi"; print{p.x+"!"}; end',
            'a=[1]; b=max{[a]}; [b[0]]=["hi"]; print{a[0]+"!"}',
            'a=["h"]; d=dict{"x",a}; d["x"][0]+="i"; print{a[0]+"!"}',
        ]
        for code in cases:
            with self.subTest(code=code):
                self.assert_output(code, "hi!\n")

    def test_control_flow_preserves_or_widens_record_aliases(self):
        for control in ('if true; end', 'for i 0; end', 'while false; end'):
            code = 'data P [x]; p=P{0}; q=p; '+control+'; p.x="s"; q.x=1; print{p.x+1}'
            with self.subTest(control=control):
                self.assert_output(code, "2\n")
                # Proven sharing should still diagnose a known invalid operation.
                with self.assertRaises(SemanticError):
                    compile_program(code.replace('p.x+1', 'p.x+"!"'))
        for condition, expression, expected in (
            ('true', 'p.x+1', '2\n'), ('false', 'p.x+"!"', 's!\n'),
        ):
            with self.subTest(condition=condition):
                self.assert_output(
                    'data P [x]; p=P{0}; q=P{0}; if '+condition+'; q=p; end; '
                    'p.x="s"; q.x=1; print{'+expression+'}', expected,
                )

    def test_dictionary_iteration_mutation_is_controlled(self):
        for body in ('d["b"]=2', 'grow{}', 'd["b"]=2; continue'):
            code = 'd=dict{"a",1}; fn grow args; d["b"]=2; end; for k d; '+body+'; end'
            with self.subTest(body=body):
                evaluator = compile_program(code)
                with self.assertRaisesRegex(EvaluatorError, 'changed during iteration'):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.loop_depth, 0)
                self.assertEqual(evaluator.func_depth, 0)
        for code, expected in (
            ('d=dict{"a",1}; for k d; d[k]+=1; end; print{d["a"]}', '2\n'),
            ('d=dict{"a",1}; for k d; d["b"]=2; break; end; print{len{d}}', '2\n'),
            ('for k dict{}; print{k}; end', ''),
        ):
            with self.subTest(code=code):
                self.assert_output(code, expected)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'iteration.bang'
            source.write_text('d=dict{"a",1}\nfor k d\nd["b"]=2\nend\n', encoding='utf-8')
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                self.assertEqual(run_file(str(source)), 4)
            self.assertIn('[EvaluatorError] Line 2,', error.getvalue())
            self.assertNotIn('Traceback', error.getvalue())

    def test_numeric_results_remain_finite_across_arrays_and_builtins(self):
        expressions = [
            'big*2', '[big]*2', 'big*[2,3]', '[2,3]*big',
            '[big]/tiny', 'big/[tiny,tiny]', '[big,big]/tiny',
            '[big]//tiny', 'sum{[big,big]}', 'sum{[big,big]}', 'sum{set{[big,big*0.9]}}',
            '(-1)**0.5',
        ]
        for expression in expressions:
            with self.subTest(expression=expression):
                evaluator = compile_program('big=10.0**308; tiny=10.0**-308; '+expression)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
        self.assert_output(
            'big=10.0**308; print{[big]*1,sum{[big,-big]},sum{[]},[0]/2,[]*big}',
            '[1e+308] 0.0 0 [0.0] []\n',
        )

    def test_variadic_and_declared_function_interfaces_coexist(self):
        self.assert_output(
            'fn legacy args; return args; end; '
            'fn f {input,frozen=false}; return [input,frozen]; end; '
            'fn empty {}; return 7; end; '
            'print{legacy{},legacy{1,2},f{[1,2]},f{3,true},'
            'f{4,frozen=true},f{frozen=true,input=5},empty{}}',
            '[] [1, 2] [[1, 2], 0] [3, 1] [4, 1] [5, 1] 7\n',
        )
        self.assert_output(
            'fn f args {frozen=false}; return [args,frozen]; end; '
            'print{f{1,2},f{1,2,frozen=true},f{1,2,true},f{},f{frozen=true}}',
            '[[1, 2], 0] [[1, 2], 1] [[1, 2, 1], 0] [[], 0] [[], 1]\n',
        )

    def test_declared_parameters_work_through_first_class_function_values(self):
        for callee in ('f', 'alias', '[f][0]', 'box.callback', 'get{}'):
            with self.subTest(callee=callee):
                self.assert_output(
                    'fn f {x,y=2}; return x+y; end; alias=f; '
                    'data Box [callback]; box=Box{f}; fn get args; return f; end; '
                    'print{'+callee+'{y=4,x=3}}', '7\n',
                )
                self.assert_output(
                    'fn f args {offset=2}; return sum{args}+offset; end; alias=f; '
                    'data Box [callback]; box=Box{f}; fn get args; return f; end; '
                    'print{'+callee+'{1,2,offset=4}}', '7\n',
                )
        self.assert_output(
            'fn make {start=0}; fn next {step=1}; start+=step; return start; end; '
            'return next; end; a=make{}; b=make{start=10}; '
            'print{a{},a{step=2},b{},b{2}}', '1 3 11 13\n',
        )

    def test_defaults_are_fresh_lazy_and_use_lexical_parameter_scope(self):
        cases = [
            ('fn f {a=[0]}; a[0]+=1; return a; end; print{f{},f{}}', '[1] [1]\n'),
            ('x=1; fn f {a=x}; return a; end; x=2; print{f{}}', '2\n'),
            ('fn f {a,b=a+1,c=b+1}; return [a,b,c]; end; print{f{4},f{4,c=9}}',
             '[4, 5, 6] [4, 5, 9]\n'),
            ('x=8; fn f {x=2}; x+=1; return x; end; print{f{},x}', '3 8\n'),
            ('n=[0]; fn tick args; n[0]+=1; return n[0]; end; fn f {x=tick{}}; return x; end; '
             'print{f{0},f{false},f{none},n[0],f{},n[0]}', '0 0 none 0 1 1\n'),
            ('fn f items {count=len{items},state=[0]}; state[0]+=1; '
             'return [items,count,state[0]]; end; print{f{1,2},f{3,count=0}}',
             '[[1, 2], 2, 1] [[3], 0, 1]\n'),
            ('args=[99]; frozen=8; fn f args {frozen=false}; args[0]+=1; '
             'frozen=2; return [args,frozen]; end; print{f{1},args,frozen}',
             '[[2], 2] [99] 8\n'),
        ]
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_keyword_values_and_defaults_preserve_evaluation_order(self):
        self.assert_output(
            'fn mark args; print{args[0]}; return args[1]; end; '
            'fn f {a=mark{"default-a",1},b=mark{"default-b",2},c=mark{"default-c",3}}; '
            'return [a,b,c]; end; print{f{c=mark{"c",30},b=mark{"b",20}}}',
            'c\nb\ndefault-a\n[1, 20, 30]\n',
        )
        self.assert_output(
            'fn original {x}; return x+1; end; fn other {x}; return x+10; end; '
            'f=original; fn change args; f=other; return 1; end; print{f{x=change{}}}',
            '2\n',
        )
        self.assert_output(
            'x=7; fn f {x}; return x; end; print{f{x=9},x}', '9 7\n',
        )
        self.assert_output(
            'fn mark args; print{args[0]}; return args[1]; end; '
            'fn f args {a=mark{"default",len{args}},b=0}; return [args,a,b]; end; '
            'print{f{mark{"first",1},mark{"second",2},b=mark{"option",3}}}',
            'first\nsecond\noption\ndefault\n[[1, 2], 2, 3]\n',
        )

    def test_invalid_argument_bindings_have_static_and_runtime_checks(self):
        cases = [
            'fn f {x}; return x; end; f{}',
            'fn f {}; end; f{1}',
            'fn f {x}; end; f{other=1}',
            'fn f {x}; end; f{1,x=2}',
            'fn f args; end; f{x=1}',
            'len{x=[1]}',
            'data P [x]; P{x=1}',
            'fn f args {frozen=false}; end; f{1,2,other=true}',
            'fn f args {frozen}; end; f{1,2,true}',
            'fn f args {frozen=false}; end; f{args=[1,2]}',
        ]
        for code in cases:
            with self.subTest(code=code):
                with self.assertRaises(SemanticError):
                    compile_program(code)
                evaluator = compile_program(code, analyze=False)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.func_depth, 0)
        for code in ('fn f {a=b,b=1}; end', 'x=9; fn f {a=x,x=1}; end'):
            with self.subTest(code=code), self.assertRaises(SemanticError):
                compile_program(code)

    def test_default_failures_restore_call_state(self):
        for code in (
            'fn f {x=1/0}; return x; end; f{}',
            'fn f {x=f{}}; return x; end; f{}',
            'fn f args {x=1/0}; end; f{1,2}',
        ):
            with self.subTest(code=code):
                evaluator = compile_program(code)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.loop_depth, 0)
                self.assertEqual(evaluator.func_depth, 0)
        evaluator = compile_program('x=9; fn f {a=x,x=1}; end; f{}', analyze=False)
        with self.assertRaisesRegex(EvaluatorError, 'read before binding'):
            evaluator.eval_program()
        self.assertEqual(len(evaluator.scope_stack), 1)

    def test_collection_boundary_regressions(self):
        cases = [
            ('a=["hi",1]; d=dict{"a",a}; [d["a"][1],b]=a; print{b+"!"}', 'hi!\n'),
            ('a=["hi",1]; fn get args; a[1]="hi"; return a; end; '
             '[get{}[0],b]=a; print{b+"!"}', 'hi!\n'),
            ('print{len{dict{set{[1,1,2]}}},len{dict{set{[true,1,2]}}}}', '1 1\n'),
            ('print{sort{[]},sort{set{}}}', '[] []\n'),
            ('data P [x]; p=P{1}; print{min{[p]}==p,max{[p]}==p}', '1 1\n'),
        ]
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_for_destructuring_patterns_match_assignment_rules(self):
        cases = (
            ('results=[["Ada",10],["Lin",20]]; '
             'for [name,score] results; print{name,score}; end', 'Ada 10\nLin 20\n'),
            ('for [a,[b,c]] [[1,[2,3,9]],[4,[5,6],7]]; print{a,b,c}; end',
             '1 2 3\n4 5 6\n'),
            ('for [\n name,\n [score,bonus],\n] (\n'
             ' [["Ada",[10,2]],["Lin",[20,3]]]\n)\nprint{name,score+bonus}\nend',
             'Ada 12\nLin 23\n'),
            ('for [] [[],[1],[2,3]]; print{1}; end; '
             'for [a,b] []; print{a,b}; end', '1\n1\n1\n'),
            ('for [x,x] [[1,2],[3,4]]; print{x}; end', '2\n4\n'),
            ('a=[0]; b=[0]; for [x,x[0]] [[a,3],[b,4]]; end; print{a,b}',
             '[3] [4]\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_for_destructuring_evaluates_bound_once_and_targets_in_order(self):
        cases = (
            ('fn rows args; print{"rows"}; return [[1,2],[3,4]]; end; '
             'fn slot args; print{"slot"}; return 0; end; '
             'data Box [x]; box=Box{0}; xs=[0]; '
             'for [box.x,xs[slot{}]] rows{}; print{box.x,xs[0]}; end',
             'rows\nslot\n1 2\nslot\n3 4\n'),
            ('row=["hi",1]; for [row[1],value] [row]; print{value+"!"}; end', 'hi!\n'),
            ('row=["hi",1]; fn touch args; print{"touch"}; row[1]="hi"; return row; end; '
             'for [touch{}[0],value] [row]; print{value+"!"}; end', 'touch\nhi!\n'),
            ('rows=[[1,2],[3,4]]; for [rows,x] rows; print{rows,x}; end; print{rows}',
             '1 2\n3 4\n3\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_for_destructuring_preserves_scope_and_control_flow(self):
        cases = (
            ('a=9; b=9; for [a,b] [[1,2],[3,4]]; end; print{a,b}', '3 4\n'),
            ('total=0; for [a,b] [[0,9],[1,2],[2,3],[3,4]]; '
             'if a==0; continue; end; if a==3; break; end; total+=a+b; end; print{total}',
             '8\n'),
            ('fn find args; for [name,score] args[0]; if score>10; return name; end; end; '
             'return "none"; end; print{find{[["Ada",10],["Lin",20]]}}', 'Lin\n'),
            ('for [a,b] [[1,2]]; for [a,c] [[3,4]]; print{a,b,c}; end; print{a,b}; end',
             '3 2 4\n3 2\n'),
            ('fns=[]; for [a,b] [[1,2],[3,4]]; fn get args; return [a,b]; end; '
             'fns += [get]; end; print{fns[0]{},fns[1]{}}', '[3, 4] [3, 4]\n'),
            ('value=1; for [value,unused] [[2,0],["s",0]]; end; print{value+"!"}', 's!\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                evaluator = self.assert_output(code, expected)
                self.assertEqual(evaluator.func_depth, 0)
        for code in (
            'for [a,b] [[1,2]]; end; print{a}',
            'a=0; for [a,b] [[1,2]]; end; print{b}',
            'for [missing[0],x] [[1,2]]; end',
            'xs=[0]; for [xs[missing],x] [[1,2]]; end',
            'for [rows,x] rows; end',
        ):
            with self.subTest(code=code), self.assertRaises(SemanticError):
                compile_program(code)

    def test_for_destructuring_failures_restore_loop_and_function_state(self):
        cases = (
            'for [a,b] [1]; end',
            'for [a,b] [[1]]; end',
            'for [a,[b]] [[1,[]]]; end',
            'for [a,[b]] [[1,"x"]]; end',
            'for [] [1]; end',
            'xs=[0]; for [xs[5],b] [[1,2]]; end',
            'data Box [x]; box=Box{}; for [box.y,b] [[1,2]]; end',
            'fn bad args; for [a,b] [[1]]; end; end; bad{}',
        )
        for code in cases:
            with self.subTest(code=code):
                evaluator = compile_program(code)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.loop_depth, 0)
                self.assertEqual(evaluator.func_depth, 0)
        evaluator = compile_program(
            'a=0; b=0; count=0; for [a,[b]] [[1,[2]],[3,[]]]; count+=1; end'
        )
        with self.assertRaisesRegex(EvaluatorError, 'not enough values to unpack'):
            evaluator.eval_program()
        self.assertEqual([evaluator.scope_stack[0][name] for name in ('a', 'b', 'count')], [3, 2, 1])
        self.assertEqual(len(evaluator.scope_stack), 1)
        self.assertEqual(evaluator.loop_depth, 0)

    def test_named_and_anonymous_short_function_interfaces(self):
        cases = (
            ('fn power {x} return x*x; fn first args return args[0]; '
             'fn total args {offset=0} return sum{args}+offset; '
             'print{power{5},first{9,8},total{1,2,offset=4}}', '25 9 7\n'),
            ('power=fn {x} return x*x; first=fn args return args[0]; '
             'total=fn args {offset=0} return sum{args}+offset; '
             'print{power{x=5},first{9,8},total{1,2,offset=4}}', '25 9 7\n'),
            ('fn options {x=2} return x; f=fn options {x=2} return [options,x]; '
             'print{options{},f{1,2,x=3}}', '2 [[1, 2], 3]\n'),
            ('fn apply {f,x} return f{x}; '
             'handlers=[fn {x} return x+1,fn {x} return x*2]; '
             'data Box [f]; box=Box{fn {x} return x+3}; '
             'mapping=dict{"square",fn {x} return x*x}; '
             'print{apply{fn {x} return x*x,5},handlers[0]{4},handlers[1]{4},'
             'box.f{4},mapping["square"]{3}}', '25 5 8 7 9\n'),
            ('fn power {\n x,\n factor=1,\n} return (\n x*x*\n factor\n)\n'
             'f=fn {\n x,\n} return (\n x+\n 1\n)\n'
             'print{\n power{\n 3,\n factor=2,\n},\n'
             '(fn args return sum{args}){\n 4,\n 5,\n},\n f{2},\n}', '18 9 3\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_short_functions_reuse_closures_defaults_and_recursion(self):
        cases = (
            ('fn mark {label,value}; print{label}; return value; end; '
             'f=fn {x=mark{"default",3}} return mark{"body",x}; print{"made"}; '
             'print{f{x=mark{"arg",5}},f{}}', 'made\narg\nbody\ndefault\nbody\n5 3\n'),
            ('fn bump {xs}; xs[0]+=1; return xs[0]; end; '
             'f=fn {xs=[0]} return bump{xs}; shared=[0]; '
             'print{f{},f{},f{shared},f{shared}}', '1 1 1 2\n'),
            ('x=2; f=fn {a=x,b=a+1} return [a,b,x]; x=7; print{f{},f{0},x}',
             '[7, 8, 7] [0, 1, 7] 7\n'),
            ('fn make {x} return fn {y=1} return x+y; a=make{2}; b=make{7}; '
             'print{a{},a{3},b{},b{0}}', '3 5 8 7\n'),
            ('fn factory args; n=[0]; fn tick ignored; n[0]+=1; return n[0]; end; '
             'return fn {} return tick{}; end; a=factory{}; b=factory{}; '
             'print{a{},a{},b{}}', '1 2 1\n'),
            ('x=1; fn move args; x=2; return 0; end; '
             'print{(fn {v} return x){move{}}}', '1\n'),
            ('fn fact {n} return (n<=1 && 1) || n*fact{n-1}; '
             'other=fn {n} return (n<=1 && 1) || n*other{n-1}; '
             'print{fact{6},other{6}}', '720 720\n'),
            ('fn invoke {f=fn {x} return x+1,x=4} return f{x}; print{invoke{}}', '5\n'),
            ('a=fn {} return 1; b=a; c=fn {} return 1; print{a==b,a==c}', '1 0\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                evaluator = self.assert_output(code, expected)
                self.assertNotIn(None, evaluator.scope_stack[0])
                self.assertEqual(evaluator.func_depth, 0)

    def test_short_functions_respect_expression_and_block_boundaries(self):
        cases = (
            ('fn outer args; for [x,y] [[1,2],[3,4]]; fn scale {z} return z*2; '
             'if x==3; return (fn {v} return scale{v}+y){x}; end; end; return 0; end; '
             'print{outer{}}', '10\n'),
            ('fs=[]; for value [1,2]; fs += [fn {} return value]; end; '
             'print{fs[0]{},fs[1]{}}', '2 2\n'),
            ('print{(fn {} return 1+2*3){},(fn {x} return -x*2){3},'
             '(fn {} return [1,sum{[2,3]}]){}[1],'
             '((fn {x} return fn {y} return x+y){3}){4}}', '7 -6 5 7\n'),
            ('fn outer args; unused=fn {} return 99; return 1; end; print{outer{}}', '1\n'),
            ('f=fn {} return 1/0; print{"created"}', 'created\n'),
            ('fn a {x}; return x+1; end; fn b {x} return a{x}+1; '
             'fn c {x}; return b{x}+1; end; print{c{1}}', '4\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                evaluator = self.assert_output(code, expected)
                self.assertEqual(evaluator.func_depth, 0)

    def test_slice_reads_use_exclusive_clamped_bounds_and_shallow_copies(self):
        cases = (
            ('values=[0,1,2,3,4,5]; print{values[1:5],values[::-1],values[::2]}',
             '[1, 2, 3, 4] [5, 4, 3, 2, 1, 0] [0, 2, 4]\n'),
            ('a=[0,1,2,3]; print{a[-3:-1],a[-99:99],a[99:],a[3:1],'
             'a[:-1:-1],a[3:0:-2],a[::true],a[0:2],[][::2]}',
             '[1, 2] [0, 1, 2, 3] [] [] [] [3, 1] [0, 1, 2, 3] [0, 1] []\n'),
            ('print{"abcdef"[1:5:2],"café🙂"[::-1],""[:],[[1,2],[3,4]][1:][0][::-1]}',
             'bd 🙂éfac  [4, 3]\n'),
            ('a=[[1],[2]]; b=a[:]; b[0][0]=9; b[1]=[8]; print{a,b}',
             '[[9], [2]] [[9], [8]]\n'),
            ('a=[0,1,2,3]; print{a[\n 1:\n 4:\n 2\n]}', '[1, 3]\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_slice_assignments_preserve_aliases_and_validate_extended_lengths(self):
        cases = (
            ('a=[0,1,2,3]; b=a; a[1:3]=[9]; a[1:1]=[7,8]; '
             'a[-1:]=[]; print{a,b}', '[0, 7, 8, 9] [0, 7, 8, 9]\n'),
            ('a=[0,1,2,3,4]; a[::2]=[9,8,7]; print{a}; a[::-1]=a; print{a}',
             '[9, 1, 8, 3, 7]\n[7, 3, 8, 1, 9]\n'),
            ('a=[1,2,3]; a[1:2]+=[8]; print{a}; a[0:2]*=2; print{a}',
             '[1, 2, 8, 3]\n[2, 4, 8, 3]\n'),
            ('a=[1,2]; a[:]=a; a[1:1]=a; print{a}', '[1, 1, 2, 2]\n'),
            ('a=[1]; a[:]=["ok"]; print{a[0]+"!"}', 'ok!\n'),
            ('a=[[1],[2]]; for [a[:],value] [[[3,4],9]]; print{a,value}; end',
             '[3, 4] 9\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_slice_expressions_evaluate_once_in_existing_assignment_order(self):
        self.assert_output(
            'a=[0,1,2,3]; fn base args; print{"base"}; return a; end; '
            'fn mark {label,value}; print{label}; return value; end; '
            'print{base{}[mark{"start",0}:mark{"stop",4}:mark{"step",2}]}; '
            'base{}[mark{"target",1}:3]=mark{"rhs",[9]}; '
            'base{}[mark{"target",1}:2]+=mark{"rhs",[8]}; print{a}',
            'base\nstart\nstop\nstep\n[0, 2]\nrhs\nbase\ntarget\n'
            'base\ntarget\nrhs\n[0, 9, 8, 3]\n',
        )

    def test_slice_errors_are_checked_statically_and_dynamically(self):
        for code in (
            'a=[1,2]; a[::0]', 'a=[1,2]; a[::false]', 'a=[1,2]; a[::none]',
            'a=[1,2]; a[1.0:]', 'a=[1,2]; a[:"x"]', 'a=[1,2]; a[::[]]',
            'dict{}[:]', 'set{}[:]', 'a=1; a[:]', 'a=[1,2]; a[:]=1',
            'a=[1,2]; a[::2]=[]', 'a="abc"; a[:]=[1]',
        ):
            with self.subTest(code=code):
                with self.assertRaises(SemanticError):
                    compile_program(code)
                evaluator = compile_program(code, analyze=False)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
        evaluator = compile_program(
            'a=[1,2]; fn replace {value}; a[::2]=value; end; replace{[]}'
        )
        with self.assertRaises(EvaluatorError):
            evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['a'], [1, 2])
        self.assertEqual(len(evaluator.scope_stack), 1)
        self.assertEqual(evaluator.func_depth, 0)

    def test_interpolated_strings_compose_with_bang_expressions_and_escapes(self):
        cases = (
            ('name="Ada"; score=42; print{f"{name} scored {score} points"}',
             'Ada scored 42 points\n'),
            ('x=3; print{f"{{{x}}}","{x}",f"{{}}",f"",f"no fields"}',
             '{3} {x} {}  no fields\n'),
            ('values=[1,2,3,4]; print{f"{sum{values[1::2]}}:{len{"ab"}}"}', '6:2\n'),
            ('x=4; print{f"outer {f"inner {x}"}"}', 'outer inner 4\n'),
            ('print{f"{(fn {x} return x*x){3}} {dict{"a",1}} {1<2} {none}"}',
             "9 {'a': 1} 1 none\n"),
            (r'print{"a\nb",f"say \"hi\"\\{2}","\\q"}', 'a\nb say "hi"\\2 \\q\n'),
            ('fn label {x,text=f"value={x}"} return text; print{label{3},label{4,"custom"}}',
             'value=3 custom\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_interpolation_fields_evaluate_and_format_once_from_left_to_right(self):
        self.assert_output(
            'a=[1,2]; n=[0]; fn change args; n[0]+=1; a[0]=9; return n[0]; end; '
            'print{f"{a}|{change{}}|{a}|{change{}}"}; print{n[0]}',
            '[1, 2]|1|[9, 2]|2\n2\n',
        )
        evaluator = compile_program(
            'n=[0]; fn fail args; return 1/0; end; fn later args; n[0]+=1; return n[0]; end; '
            'fn outer args; for i 1; return f"{fail{}} {later{}}"; end; end; outer{}'
        )
        with self.assertRaises(EvaluatorError):
            evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['n'][0], 0)
        self.assertEqual(len(evaluator.scope_stack), 1)
        self.assertEqual(evaluator.func_depth, 0)
        self.assertEqual(evaluator.loop_depth, 0)

    def test_slice_and_interpolation_cli_errors_point_into_the_original_source(self):
        cases = (
            ('\nprint{\n  f"value={missing}"\n}', 3, 3, 'variable not initialized'),
            ('\nprint{\n  f"value={1+}"\n}', 2, 3, 'operand'),
            ('fn zero args; return 0; end\nprint{\n  f"value={1/zero{}}"\n}',
             4, 3, 'zero'),
            ('\nprint{\n  f"{[1,2][::0]}"\n}', 3, 3, 'slice step'),
            ('\nprint{\n  f"bad }"\n}', 1, 3, "single '}'"),
        )
        for code, status, row, message in cases:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / 'program.bang'
                source.write_text(code, encoding='utf-8')
                diagnostic = io.StringIO()
                with contextlib.redirect_stderr(diagnostic):
                    self.assertEqual(run_file(str(source)), status)
                text = diagnostic.getvalue()
                self.assertIn(f'Line {row},', text)
                self.assertIn(message, text)
                self.assertIn(code.splitlines()[row - 1].strip(), text)
                self.assertNotIn('Traceback', text)

    def test_short_function_errors_preserve_binding_checks_and_scope_cleanup(self):
        for code in (
            'fn f {x} return x; f{}', 'f=fn {} return 1; f{1}',
            '(fn {x} return x){other=1}', 'f=fn args return 0; f{x=1}',
            'f=fn args {offset} return offset; f{1,2}',
            'fn f {x} return x; f{1,x=2}',
        ):
            with self.subTest(code=code):
                with self.assertRaises(SemanticError):
                    compile_program(code)
                evaluator = compile_program(code, analyze=False)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.loop_depth, 0)
                self.assertEqual(evaluator.func_depth, 0)

        for code in (
            'f=fn {x=missing} return x', 'f=fn {x=y,y=1} return x',
            'f=fn {x=x} return x', 'f=fn {} return missing',
        ):
            with self.subTest(code=code), self.assertRaises(SemanticError):
                compile_program(code)
        for code in (
            'f=fn {x=1/0} return x; f{}', 'f=fn {x} return 1/x; f{0}',
            'fn bad {x} return 1/x; bad{0}',
            'fn outer args; for i 1; return (fn {} return 1/0){}; end; end; outer{}',
            'f=fn {self} return self{self}; f{f}',
            'f=fn {x=f{}} return x; f{}',
        ):
            with self.subTest(code=code):
                evaluator = compile_program(code)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.loop_depth, 0)
                self.assertEqual(evaluator.func_depth, 0)

    def test_readable_functions_builtins_and_constructors_keep_their_identity(self):
        cases = (
            ('fn power {x} return x*x; square=fn {x} return x*x; alias=square; '
             'print{power,square,alias,alias==square,alias{3}}',
             '<fn power> <fn square> <fn square> 1 9\n'),
            ('copy=len; len=sum; print{copy,len,copy{"abc"},len{[1,2]}}',
             '<builtin len> <builtin sum> 3 3\n'),
            ('print{print,len,sum,min,max,sort,set,dict,range}',
             '<builtin print> <builtin len> <builtin sum> <builtin min> <builtin max> '
             '<builtin sort> <builtin set> <builtin dict> <builtin range>\n'),
            ('\nprint{fn {x} return x}\nfn factory args; return fn {} return 1; end\n'
             'produced=factory{}; print{produced}',
             '<anonymous fn at line 2>\n<anonymous fn at line 3>\n'),
            ('data Point [x,y]; P=Point; p=P{1,2}; data Point [z]; print{P,Point,p}',
             '<data Point [x, y]> <data Point [z]> Point{x=1, y=2}\n'),
            ('fn f {x} return x; a=[f,len]; b=[a[0],a[0],a[1],a[1]]; '
             'print{b,b[0]==f,b[2]==len,b[2]{"abc"}}',
             '[<fn f>, <fn f>, <builtin len>, <builtin len>] 1 1 3\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_readable_values_are_consistent_in_records_containers_and_interpolation(self):
        cases = (
            ('data Person [name,score]; p=Person{"Ada",42}; print{p,[p],dict{"p",p},set{[p]}}; '
             'print{f"{p}|{[p]}|{len}"}',
             "Person{name='Ada', score=42} [Person{name='Ada', score=42}] "
             "{'p': Person{name='Ada', score=42}} {Person{name='Ada', score=42}}\n"
             "Person{name='Ada', score=42}|[Person{name='Ada', score=42}]|<builtin len>\n"),
            ('data Empty []; print{Empty,Empty{},[],dict{},set{},"raw",["quoted"],'
             'true,false,none,1<2}',
             "<data Empty []> Empty{} [] {} set() raw ['quoted'] 1 0 none 1\n"),
            ('fn f args return 0; print{dict{f,len},set{[f]},[fn {} return 0]}',
             '{<fn f>: <builtin len>} {<fn f>} [<anonymous fn at line 1>]\n'),
            ('data Box [x]; b=Box{1}; fn change args; b.x=9; return 0; end; '
             'print{f"{b}|{change{}}|{b}"}', 'Box{x=1}|0|Box{x=9}\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_readable_printing_handles_cycles_shared_data_and_deep_values(self):
        self.assert_output(
            'data Node [value,next]; n=Node{1}; n.next=n; print{n}; '
            'a=[0]; a[0]=a; print{a}; d=dict{}; d["self"]=d; print{d}; '
            'shared=[1]; print{[shared,shared]}; '
            'data Holder [items]; h=Holder{[]}; h.items=[h]; print{h}; '
            'print{f"{n}|{d}"}',
            'Node{value=1, next=Node{...}}\n[[...]]\n'
            "{'self': {...}}\n[[1], [1]]\nHolder{items=[Holder{...}]}\n"
            "Node{value=1, next=Node{...}}|{'self': {...}}\n",
        )
        self.assert_output('a=0; for i 1500; a=[a]; end; print{a}',
                           '[' * 1500 + '0' + ']' * 1500 + '\n')

    def test_comma_indexing_supports_reads_writes_calls_and_existing_slices(self):
        cases = (
            ('a=[[[0,1],[2,3]],[[4,5],[6,7]]]; '
             'print{a[1,0,1],a[1][0][1],a[1,0][1],a[-1,-1,-1]}; '
             'a[1,0,1]=9; a[0,1,0]+=10; print{a}',
             '5 5 5 7\n[[[0, 1], [12, 3]], [[4, 9], [6, 7]]]\n'),
            ('d=dict{"row",[10,20]}; print{d["row",1],["abc"][0,1],[[9]][0,0,]}',
             '20 b 9\n'),
            ('data Box [items]; b=Box{[[1,2],[3,4]]}; fn make args return b; '
             'fn choose {a,b} return a+b; print{make{}.items[choose{0,1},[0,1][0]]}; '
             'b.items[\n 0,\n 1,\n] *= 3; print{b.items}',
             '3\n[[1, 6], [3, 4]]\n'),
            ('a=[[[1,2]],[[3,4]]]; print{a[1,0][::-1],a[:][0,0]}; '
             'a[1,0][:]=[8]; print{a}', '[4, 3] [1, 2]\n[[[1, 2]], [[8]]]\n'),
            ('a=[[0]]; [a[0,0],other]=[3,4]; '
             'for [a[0,0],other] [[5,6]]; print{a,other}; end', '[[5]] 6\n'),
            ('a=[[len]]; print{a[0,0]{"abc"},f"{a[0,0]}"}', '3 <builtin len>\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_comma_indexing_preserves_interleaved_access_and_assignment_order(self):
        self.assert_output(
            'a=[[1,2]]; fn base args; print{"base"}; return a; end; '
            'fn mark {label,value}; print{label}; return value; end; '
            'print{base{}[mark{"first",0},mark{"second",1}]}; '
            'base{}[mark{"first",0},mark{"second",1}]=mark{"rhs",9}; '
            'base{}[mark{"first",0},mark{"second",1}]+=mark{"rhs",3}; print{a}',
            'base\nfirst\nsecond\n2\nrhs\nbase\nfirst\nsecond\n'
            'base\nfirst\nsecond\nrhs\n[[1, 12]]\n',
        )
        evaluator = compile_program(
            'n=0; fn first args; return 9; end; '
            'fn second args; n+=1; return 0; end; '
            'fn outer args; return [[1]][first{},second{}]; end; outer{}'
        )
        with self.assertRaises(EvaluatorError):
            evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['n'], 0)
        self.assertEqual(len(evaluator.scope_stack), 1)
        self.assertEqual(evaluator.func_depth, 0)

    def test_comma_indexing_reports_the_same_access_errors_as_chained_indexing(self):
        for access in ('[0,9]', '[0,"bad"]', '[0,1.5]', '[0,0,0]'):
            with self.subTest(access=access):
                code = 'a=[[1]]; a' + access
                with self.assertRaises(SemanticError):
                    compile_program(code)
                evaluator = compile_program(code, analyze=False)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(len(evaluator.scope_stack), 1)
        code = 'a=[[1]]\nprint{\n a[0,:]\n}'
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'program.bang'
            source.write_text(code, encoding='utf-8')
            diagnostic = io.StringIO()
            with contextlib.redirect_stderr(diagnostic):
                self.assertEqual(run_file(str(source)), 2)
            self.assertIn('Line 3,', diagnostic.getvalue())
            self.assertIn('put slices in separate brackets', diagnostic.getvalue())
            self.assertNotIn('Traceback', diagnostic.getvalue())


    def test_index_diagnostics_identify_the_failed_level_in_reads_and_assignments(self):
        for access, selector, message in (
            ('g[1][9]', '9', 'index 9 out of bounds at level 2 (length 1)'),
            ('g[1,9]', '9', 'index 9 out of bounds at level 2 (length 1)'),
            ('g[1,][9]', '9', 'index 9 out of bounds at level 2 (length 1)'),
            ('g[1,-2]', '-2', 'index -2 out of bounds at level 2 (length 1)'),
            ('g[1,(4 + 5)]', '(4 + 5)', 'index 9 out of bounds at level 2 (length 1)'),
            ('g[1][0][2]', '2', 'cannot index number at level 3'),
            ('g[1,"bad"]', '"bad"', 'index at level 2 must be an integer'),
            ('g[1,1.5]', '1.5', 'index at level 2 must be an integer'),
        ):
            for suffix in ('', '=50', '+=50'):
                for analyze in (True, False):
                    code = 'g=[[1,2,3],[4]]\n' + access + suffix
                    # Unary/binary arithmetic is deliberately not constant-folded.
                    known = selector not in ('-2', '(4 + 5)')
                    expected = SemanticError if analyze and known else EvaluatorError
                    with self.subTest(code=code, analyze=analyze):
                        self.assert_diagnostic(code, expected, message, selector, analyze=analyze)

    def test_index_diagnostics_cover_strings_dictionaries_and_original_source_spans(self):
        cases = (
            ('g=["abc"]\ng[0,9]', '9', 'index 9 out of bounds at level 2 (length 3)'),
            ('g=dict{"row",dict{}}\ng["row","missing"]', '"missing"',
             "key 'missing' not found at level 2"),
            ('g=dict{}\ng[[]]', '[]', 'dictionary key at level 1 must be hashable'),
            ('g=dict{}\ng[[]]=1', '[]', 'dictionary key at level 1 must be hashable'),
            ('g=["abc"]\ng[0,1]="x"', '1', 'strings are immutable'),
            ('g=[[1]]\nprint{f"value={g[0,9]}"}', '9',
             'index 9 out of bounds at level 2 (length 1)'),
            ('g=[[1]]\ng[\n 0,\n (4 + 5)]', '(4 + 5)',
             'index 9 out of bounds at level 2 (length 1)'),
            ('g=[[1]]\ng[0,10**5000]', '10**5000', 'index <large integer> out of bounds'),
        )
        for code, selector, message in cases:
            with self.subTest(code=code):
                self.assert_diagnostic(
                    code, EvaluatorError, message, selector, analyze=False
                )
        self.assert_output('d=dict{}; d["new"]=7; print{d["new"]}', '7\n')

    def test_index_diagnostics_preserve_effects_and_use_the_current_failure_length(self):
        prefix = (
            'n=[0]; g=[[1]]; '
            'fn row args; n[0]+=1; return 0; end; '
            'fn col args; n[0]+=10; return 9; end; '
            'fn rhs args; n[0]+=100; return 3; end\n'
        )
        for access in ('g[row{},col{}]', 'g[row{}][col{}]'):
            for suffix, expected in (('', 11), ('=rhs{}', 111), ('+=rhs{}', 11)):
                code = prefix + access + suffix
                evaluator = compile_program(code)
                with self.subTest(code=code), self.assertRaises(EvaluatorError) as caught:
                    evaluator.eval_program()
                self.assertEqual(evaluator.scope_stack[0]['n'][0], expected)
                self.assertIn('index 9 out of bounds at level 2 (length 1)', caught.exception.msg)
                self.assertEqual(caught.exception.start, code.splitlines()[-1].index('col{}') + 1)
                self.assertEqual(len(evaluator.scope_stack), 1)
                self.assertEqual(evaluator.func_depth, 0)
        self.assert_diagnostic(
            'g=[[1,2]]; fn rhs args; g[0][:]=[]; return 1; end\ng[0,1]+=rhs{}',
            EvaluatorError, 'index 1 out of bounds at level 2 (length 0)', '1',
        )
        evaluator = compile_program(
            'n=[0]; fn later args; n[0]+=1; return 0; end; '
            'fn first args return 9; g=[[1]]; g[first{},later{}]'
        )
        with self.assertRaises(EvaluatorError):
            evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['n'][0], 0)
        self.assert_diagnostic('g=[[1]]\ng[0,1/0]', EvaluatorError, 'division by zero', '/',
                               analyze=False)

    def test_slice_diagnostics_locate_each_bound_and_explain_replacement_lengths(self):
        for selector, offending, message in (
            ('"bad":', '"bad"', 'slice start must be an integer'),
            (':"bad"', '"bad"', 'slice stop must be an integer'),
            ('::"bad"', '"bad"', 'slice step must be an integer'),
            ('::(2-2)', '(2-2)', 'slice step cannot be zero'),
        ):
            for analyze in (True, False):
                with self.subTest(selector=selector, analyze=analyze):
                    self.assert_diagnostic(
                        'a=[1,2,3]\na[' + selector + ']',
                        SemanticError if analyze and offending != '(2-2)' else EvaluatorError,
                        message, offending, analyze=analyze,
                    )
        for analyze in (True, False):
            self.assert_diagnostic(
                'a=[[1,2,3,4]]\na[0][::2]=[8]',
                SemanticError if analyze else EvaluatorError,
                'extended slice assignment length mismatch at level 2 (expected 2 values, got 1)',
                '::2', analyze=analyze,
            )
        evaluator = compile_program(
            'n=[0]; fn mark {v}; n[0]+=v; return v; end; a=[1]; a["bad":mark{1}:mark{2}]',
            analyze=False,
        )
        with self.assertRaises(EvaluatorError):
            evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['n'][0], 3)

    def test_field_diagnostics_locate_the_failed_member_and_list_available_fields(self):
        prefix = 'data Box [child,value]; b=Box{Box{0,1},2}\n'
        for access, selector, message in (
            ('b.child.missing', 'missing', "has no field 'missing'; available fields: child, value"),
            ('b.value.missing', 'missing', "cannot access field 'missing' on number"),
        ):
            for suffix in ('', '=5', '+=5'):
                for analyze in (True, False):
                    with self.subTest(access=access, suffix=suffix, analyze=analyze):
                        self.assert_diagnostic(
                            prefix + access + suffix,
                            SemanticError if analyze else EvaluatorError,
                            message, selector, analyze=analyze,
                        )
        self.assert_diagnostic('d=dict{"key",1}\nd.key', SemanticError,
                               'use indexing for dictionary keys', 'key')

    def test_call_and_operator_diagnostics_explain_argument_interfaces_and_bang_types(self):
        for code, message in (
            ('f=fn power {x} return x; f{5}',
             "'x' is a named option: use x=...; positional arguments are collected in 'power'"),
            ('fn f {x} return x; f{1,2}', 'expected at most 1, got 2'),
            ('fn f {frozen=false} return frozen; f{frezen=true}', 'declared parameters: frozen'),
            ('x=1; x{}', 'attempt to call a non-function (got number)'),
            ('[1]+"x"', "operator '+' does not support array and string"),
            ('-"x"', "unary '-' requires a number (got string)"),
        ):
            for analyze in (True, False):
                with self.subTest(code=code, analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError) as caught:
                        compile_program(code, analyze=analyze).eval_program()
                    self.assertIn(message, caught.exception.msg)
                    self.assertNotIn('<class', caught.exception.msg)
        for code, message in (
            ('len{1}', 'got number'),
            ('len{1,2}', 'expected at most 1, got 2'),
            ('range{1,2,3,4}', 'expected at most 3, got 4'),
            ('range{0,3,0}', 'range step cannot be zero'),
            ('min{1,"x"}', 'min expects comparable key values (got number and string)'),
        ):
            with self.subTest(code=code), self.assertRaises(EvaluatorError) as caught:
                compile_program(code, analyze=False).eval_program()
            self.assertIn(message, caught.exception.msg)
            self.assertNotIn('<class', caught.exception.msg)

    def test_cli_diagnostics_remove_the_sentinel_and_align_carets_after_tabs(self):
        for code, status in (
            ('\t@', 1), ('\t1 +', 2), ('\tmissing', 3),
            ('\tfn fail args return 1/0; fail{}', 4),
        ):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / 'program.bang'
                source.write_text(code, encoding='utf-8')
                diagnostic = io.StringIO()
                with contextlib.redirect_stderr(diagnostic):
                    self.assertEqual(run_file(str(source)), status)
                output = diagnostic.getvalue()
                self.assertNotIn('\0', output)
                self.assertNotIn('Traceback', output)
                self.assertTrue(output.splitlines()[2].startswith('\t'))


    def test_boolean_output_is_numeric_in_all_display_contexts(self):
        self.assert_output(
            'data Box [value]; '
            'print{true,false,none,1==1,1==2,!0,!1}; '
            'print{[true,1==1,false,1==2,none],Box{1<2},dict{1==1,"yes"},set{[1==1]}}; '
            'print{f"{true}|{false}|{none}|{1==1}|{1==2}|{[1<2]}"}; print{"True False"}',
            '1 0 none 1 0 1 0\n'
            "[1, 1, 0, 0, none] Box{value=1} {1: 'yes'} {1}\n"
            '1|0|none|1|0|[1]\nTrue False\n',
        )

    def test_int_converts_numbers_and_checked_decimal_strings(self):
        self.assert_output(
            'print{int{"42"},int{" -42 "},int{"+7"},int{3.9},int{-3.9},'
            'int{true},int{false},int{1==1},int{"0003"}}; '
            'convert=int; print{convert{"5"}+1}',
            '42 -42 7 3 -3 1 0 1 3\n6\n',
        )
        for code in (
            'int{}', 'int{none}', 'int{1,2}', 'int{[]}', 'int{""}', 'int{"+"}',
            'int{"3.5"}', 'int{"0x10"}', 'int{"1_000"}', 'int{"１２"}',
            'int{"' + '1' * 4301 + '"}',
        ):
            with self.subTest(code=code[:80]), self.assertRaises(EvaluatorError):
                compile_program(code, analyze=False).eval_program()

    def test_input_reads_lines_and_reports_eof_without_a_python_traceback(self):
        with patch('sys.stdin', io.StringIO('Ada\n 42 \n\n')):
            self.assert_output(
                'name=input{"Name: "}; score=int{input{"Score: "}}; blank=input{}; '
                'print{f"{name}:{score}",len{blank}}',
                'Name: Score: Ada:42 0\n',
            )
        for code, supplied, message in (
            ('input{}', '', 'input reached end of input'),
            ('input{1}', 'unused\n', 'input prompt must be a string'),
            ('input{"a","b"}', '', 'expected at most 1, got 2'),
        ):
            with self.subTest(code=code), patch('sys.stdin', io.StringIO(supplied)):
                with self.assertRaises(EvaluatorError) as caught:
                    compile_program(code, analyze=False).eval_program()
                self.assertIn(message, caught.exception.msg)
        with patch('builtins.input', side_effect=OSError('unavailable')):
            with self.assertRaises(EvaluatorError) as caught:
                compile_program('input{}').eval_program()
            self.assertIn('could not read standard input', caught.exception.msg)

    def test_eager_functional_builtins_support_bang_callables_and_empty_arrays(self):
        cases = (
            ('values=[1,2,3,4]; '
             'print{map{fn {x} return x*x,values},filter{fn {x} return x>2,values},'
             'reduce{fn {acc,x} return acc+x,values,0},map{int,["10","20"]}}',
             '[1, 4, 9, 16] [3, 4] 10 [10, 20]\n'),
            ('fn fold {a,b} return a*10+b; '
             'print{reduce{fold,[1,2,3]},reduce{fold,[1,2,3],0},'
             'reduce{fold,[],0},reduce{fold,[],none},reduce{fold,[9]}}', '123 123 0 none 9\n'),
            ('fn pair {a,b} return a+b; fn identity {x} return x; '
             'print{map{pair,[]},filter{pair,[]},reduce{pair,[],[]},'
             'filter{identity,[0,1,none,2]},map{len,["a","abc"]}}',
             '[] [] [] [1, 2] [1, 3]\n'),
            ('data Box [value]; values=map{Box,[1,2]}; print{values}; '
             'm=map; int=fn {x} return x+1; print{m{int,[1,2]}}',
             '[Box{value=1}, Box{value=2}]\n[2, 3]\n'),
        )
        for code, expected in cases:
            with self.subTest(code=code):
                self.assert_output(code, expected)

    def test_functional_builtins_snapshot_traversal_and_preserve_nested_references(self):
        self.assert_output(
            ('fn test_scope {}; '+('values=[1,2]; visits=[]; '
            'fn change {x}; append{visits,x}; values[:]=[10,20,30]; return x; end; '
            'print{map{change,values},values,visits}; '
            'values=[1,2]; visits=[]; '
            'fn keep {x}; append{visits,x}; values[:]=[]; return true; end; '
            'print{filter{keep,values},values,visits}')+'; end; test_scope{}'),
            '[1, 2] [10, 20, 30] [1, 2]\n[1, 2] [] [1, 2]\n',
        )
        self.assert_output(
            ('fn test_scope {}; '+('a=[[1],[2]]; fn change {x}; x[0]+=10; return x; end; '
            'b=map{change,a}; b[0][0]=99; c=filter{fn {x} return true,a}; '
            'c[1][0]=88; print{a,b,c}; '
            'initial=[]; result=reduce{fn {a,b} return a,[],initial}; '
            'result[:]=[9]; print{initial}')+'; end; test_scope{}'),
            '[[99], [88]] [[99], [88]] [[99], [88]]\n[9]\n',
        )
        for name, parameters in (
            ('map', 'fn {item} return change{}'),
            ('filter', 'fn {item} return change{}'),
            ('reduce', 'fn {acc,item} return change{}'),
        ):
            with self.subTest(name=name):
                self.assert_output(
                    ('fn test_scope {}; '+('value=1; fn change args; value="done"; return 1; end; '
                    + name + '{' + parameters + ',[1,2]}; print{value+"!"}')+'; end; test_scope{}'),
                    'done!\n',
                )

    def test_functional_builtin_errors_stop_callbacks_and_restore_scopes(self):
        for code in (
            'map{}', 'map{len}', 'map{len,[],0}', 'filter{1,[]}', 'map{input=1,transform=len}',
            'reduce{1,[1,2]}', 'reduce{input=1,combine=sum}', 'reduce{sum,[],0,0}',
        ):
            for analyze in (True, False):
                with self.subTest(code=code, analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError):
                        compile_program(code, analyze=analyze).eval_program()
        for code in (
            'reduce{sum,[]}', 'map{fn {a,b} return a,[1]}',
            'reduce{fn {x} return x,[1,2]}',
        ):
            with self.subTest(code=code), self.assertRaises(EvaluatorError):
                compile_program(code).eval_program()
        for name, signature in (
            ('map', '{x}'), ('filter', '{x}'), ('reduce', '{acc,x}'),
        ):
            code = (
                'n=[0]; fn fail ' + signature + '; n[0]+=1; return 1/x; end; '
                'fn outer args; for i 1; return ' + name + '{fail,[1,0,2]}; end; end; outer{}'
            )
            evaluator = compile_program(code)
            with self.subTest(name=name), self.assertRaises(EvaluatorError):
                evaluator.eval_program()
            self.assertEqual(evaluator.scope_stack[0]['n'][0], 1 if name == 'reduce' else 2)
            self.assertEqual(len(evaluator.scope_stack), 1)
            self.assertEqual(evaluator.func_depth, 0)
            self.assertEqual(evaluator.loop_depth, 0)


    def test_builtin_input_keyword_matches_positional_input_with_options(self):
        cases = (
            ('print{[1,2],spread=true,sep="|",end="!"}',
             'print{input=[1,2],spread=true,sep="|",end="!"}', '1|2!'),
            ('print{len{[1,2,3],where=fn {x} return x>1}}',
             'print{len{input=[1,2,3],where=fn {x} return x>1}}', '2\n'),
            ('print{int{"ff",base=16}}', 'print{int{input="ff",base=16}}', '255\n'),
            ('print{sum{[1,2,3],initial=10,transform=fn {x} return x*x}}',
             'print{sum{input=[1,2,3],initial=10,transform=fn {x} return x*x}}', '24\n'),
            ('print{set{[1,2,2],transform=fn {x} return x+1,frozen=true}}',
             'print{set{input=[1,2,2],transform=fn {x} return x+1,frozen=true}}',
             'frozen{2, 3}\n'),
            ('print{dict{[["a",1],["b",2]],strict=true}}',
             'print{dict{input=[["a",1],["b",2]],strict=true}}', "{'a': 1, 'b': 2}\n"),
            ('print{min{[1,2,3],key=fn {x} return -x}}',
             'print{min{input=[1,2,3],key=fn {x} return -x}}', '3\n'),
            ('print{max{[],default=0}}', 'print{max{input=[],default=0}}', '0\n'),
            ('print{sort{["a","bbb","cc"],key=len,reverse=true}}',
             'print{sort{input=["a","bbb","cc"],key=len,reverse=true}}', "['bbb', 'cc', 'a']\n"),
            ('print{range{5,start=1,step=2,inclusive=true}}',
             'print{range{input=5,start=1,step=2,inclusive=true}}', '[1, 3, 5]\n'),
            ('print{map{[2,3],transform=fn {x,i} return x+i,indexed=true}}',
             'print{map{input=[2,3],transform=fn {x,i} return x+i,indexed=true}}', '[2, 4]\n'),
            ('print{filter{[0,1,2],predicate=fn {x} return x,invert=true}}',
             'print{filter{input=[0,1,2],predicate=fn {x} return x,invert=true}}', '[0]\n'),
            ('print{reduce{[2,3],combine=fn {a,x,i} return a+x+i,initial=10,indexed=true}}',
             'print{reduce{input=[2,3],combine=fn {a,x,i} return a+x+i,initial=10,indexed=true}}',
             '16\n'),
        )
        for positional, named, expected in cases:
            for code in (positional, named):
                with self.subTest(code=code): self.assert_output(code, expected)
        for call in ('input{"Prompt: ",strip=true}', 'input{input="Prompt: ",strip=true}',
                     'input{prompt="Prompt: ",strip=true}'):
            with self.subTest(call=call), patch('sys.stdin', io.StringIO('  value  \n')):
                self.assert_output('print{'+call+'}', 'Prompt: value\n')

    def test_builtin_binding_preserves_aliases_source_order_and_caller_variables(self):
        self.assert_output(
            'm=map; map=fn {x} return x; input=[1,2]; frozen=9; '
            'print{m{input=input,transform=fn {x} return x+1},frozen}; '
            'fn mark {label,value}; print{label}; return value; end; '
            'print{m{transform=mark{"callback",fn {x} return x*2},'
            'input=mark{"input",[2,3]}}}; '
            'set{[8],frozen=true}; print{frozen}',
            '[2, 3] 9\ncallback\ninput\n[4, 6]\n9\n',
        )
        self.assert_output(
            'fn unique args {input=args[0],frozen=false} '
            'return set{input=input,frozen=frozen}; '
            'print{unique{[2,2]},unique{input=[2,2],frozen=true}}',
            '{2} frozen{2}\n',
        )
        evaluator = compile_program(
            'n=[0]; fn mark {value}; n[0]+=1; return value; end; '
            'fn run args return sum{mark{[1]},input=mark{[2]}}; run{}'
        )
        with self.assertRaises(EvaluatorError): evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['n'][0], 2)
        self.assertEqual(len(evaluator.scope_stack), 1)

    def test_functional_builtins_accept_input_first_and_unambiguous_legacy_order(self):
        self.assert_output(
            'fn twice {x} return x*2; fn add {a,b} return a+b; '
            'fn get args return twice; fn values args return [1,2]; '
            'fn apply {a,b} return map{a,b}; '
            'print{map{[1,2],twice},map{twice,[1,2]},map{get{},[1,2]},map{twice,values{}},'
            'apply{[1,2],twice},apply{twice,[1,2]}}; '
            'print{reduce{[1,2],add,0},reduce{add,[1,2],0},'
            'map{"ab",transform=fn {x} return x+"!"}}',
            "[2, 4] [2, 4] [2, 4] [2, 4] [2, 4] [2, 4]\n3 3 ['a!', 'b!']\n",
        )
        self.assert_output(
            'print{filter{[4,5,6],predicate=fn {x,i} return i!=1,indexed=true},'
            'reduce{input=[],combine=fn {a,b} return a+b,initial=none}}', '[4, 6] none\n',
        )

    def test_frozen_sets_are_hashable_printable_and_closed_under_set_operations(self):
        evaluator = self.assert_output(
            'a=set{[1,2],frozen=true}; b=set{[2,3]}; c=a+b; d=b+a; '
            'mapping=dict{a,"found"}; outer=set{[a]}; '
            'print{a,c,d,a-b,b-a,a==set{[1,2]},a in outer,mapping[a],len{a},sum{a}}; '
            'total=0; for value a; total+=value; end; print{total}; '
            'data Box [value]; box=Box{}; cyc=set{[box],frozen=true}; box.value=cyc; print{cyc}',
            'frozen{1, 2} frozen{1, 2, 3} {1, 2, 3} frozen{1} {3} 1 1 found 2 3\n'
            '3\nfrozen{Box{value=frozen{...}}}\n',
        )
        self.assertIs(type(evaluator.scope_stack[0]['c']), frozenset)
        self.assertIs(type(evaluator.scope_stack[0]['d']), set)
        self.assertEqual(len(evaluator.scope_stack[0]['outer']), 1)
        for code in ('a=set{[1],frozen=true}; a[0]=9',
                     'a=set{[1],frozen=true}; a.value=9'):
            with self.subTest(code=code), self.assertRaises(EvaluatorError):
                compile_program(code, analyze=False).eval_program()

    def test_sort_options_preserve_aliasing_stability_and_single_callback_evaluation(self):
        self.assert_output(
            'a=[[2,"a"],[1,"b"],[2,"c"]]; alias=a; n=[0]; '
            'fn key {row}; n[0]+=1; return row[0]; end; '
            'copy=sort{a,key=key}; print{copy,a,n[0]}; '
            'result=sort{input=a,key=key,reverse=true,in_place=true}; '
            'result[0][1]="changed"; print{a,alias,n[0]}',
            "[[1, 'b'], [2, 'a'], [2, 'c']] [[2, 'a'], [1, 'b'], [2, 'c']] 3\n"
            "[[2, 'changed'], [2, 'c'], [1, 'b']] [[2, 'changed'], [2, 'c'], [1, 'b']] 6\n",
        )
        evaluator = compile_program('a=[1,"x"]; fn run args return sort{a,in_place=true}; run{}')
        with self.assertRaises(EvaluatorError): evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['a'], [1, 'x'])
        self.assert_output(
            'data Box [value]; box=Box{["a",2]}; sort{box.value,in_place=true,key=fn {x} return 0}; '
            'print{box.value[0]+"!"}', "a!\n",
        )

    def test_builtin_extensions_handle_empty_inputs_pair_modes_and_base_conversion(self):
        self.assert_output(
            'd=dict{"a",1,"b",2}; print{dict{input=d},dict{[["a",1],["b",2]]},'
            'dict{["a","b"],values=[1,2]},dict{"a",1,"a",2}}; '
            'print{int{"0xff",base=0},int{"101",base=2},int{"z",base=36},int{" -10 ",base=16}}; '
            'print{range{start=5,stop=1,step=-2,inclusive=true},range{[1,5],step=2}}; '
            'print{sum{[],initial=""},min{[],default=none},set{},set{frozen=true}}',
            "{'a': 1, 'b': 2} {'a': 1, 'b': 2} {'a': 1, 'b': 2} {'a': 2}\n"
            '255 5 35 -16\n[5, 3, 1] [1, 3]\n none set() frozen{}\n',
        )
        self.assert_output(
            'print{sum{"abc"},sum{["a","b"],initial="!"},'
            'sum{[[1],[2]],initial=[]},sum{[set{[1]},set{[2]}]}}',
            'abc !ab [1, 2] {1, 2}\n',
        )

    def test_builtin_modifiers_reject_unknown_duplicate_and_invalid_options(self):
        both = (
            'set{[1],input=[2]}', 'sum{[1],input=[2]}', 'print{1,input=2}',
            'input{input="a",prompt="b"}', 'range{input=5,stop=6}',
            'set{[1],frozn=true}', 'sort{[1],reverse=2}', 'set{[1],frozen=1.0}',
            'print{1,sep=0}', 'print{1,end=none}', 'len{[1],where=0}',
            'map{[1],transform=0}', 'map{[1],fn {x} return x,transform=fn {x} return x}',
            'sort{"abc",in_place=true}', 'range{1,5,start=0}',
            'sum{}', 'sum{1}', 'sum{1,2}', 'set{1}', 'set{1,2}',
        )
        for code in both:
            for analyze in (True, False):
                with self.subTest(code=code, analyze=analyze):
                    with self.assertRaises(SemanticError if analyze else EvaluatorError):
                        compile_program(code, analyze=analyze).eval_program()
        for code in (
            'dict{["a"],values=[1,2]}', 'dict{"a",1,"a",2,strict=true}',
            'int{"10",base=1}', 'int{1,base=16}', 'range{[1,5],start=0}',
            'print{1,2,spread=true}', 'set{[[]],transform=fn {x} return x,frozen=true}',
        ):
            with self.subTest(code=code), self.assertRaises(EvaluatorError):
                compile_program(code, analyze=False).eval_program()

    def test_builtin_callbacks_invalidate_changed_facts_and_stop_on_failure(self):
        for operation in (
            'len{[1],where=change}', 'sum{[1],transform=change}',
            'set{[1],transform=change}', 'min{[1],key=change}',
            'max{[1],key=change}', 'sort{[1],key=change}',
        ):
            with self.subTest(operation=operation):
                self.assert_output(
                    ('fn test_scope {}; '+('value=1; fn change {x}; value="done"; return x; end; '
                    + operation + '; print{value+"!"}')+'; end; test_scope{}'), 'done!\n',
                )
        for operation in ('len{[1,0,2],where=fail}', 'sum{[1,0,2],transform=fail}',
                          'set{[1,0,2],transform=fail}', 'sort{[1,0,2],key=fail}'):
            evaluator = compile_program(
                'n=[0]; fn fail {x}; n[0]+=1; return 1/x; end; '
                'fn run args; for i 1; return '+operation+'; end; end; run{}'
            )
            with self.subTest(operation=operation), self.assertRaises(EvaluatorError):
                evaluator.eval_program()
            self.assertEqual(evaluator.scope_stack[0]['n'][0], 2)
            self.assertEqual(len(evaluator.scope_stack), 1)
            self.assertEqual(evaluator.func_depth, 0)
            self.assertEqual(evaluator.loop_depth, 0)


class IORuntimeTests(unittest.TestCase):
    def run_code(self, source, *, stdin="", **options):
        evaluator = compile_program(source, **options)
        output = io.StringIO()
        stream = io.StringIO(stdin)
        with patch("sys.stdin", stream), contextlib.redirect_stdout(output):
            evaluator.eval_program()
        self.assertFalse(stream.closed)
        self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                         (1, 0, 0))
        return evaluator, output.getvalue()

    def test_stdin_reads_are_eager_portable_and_do_not_run_during_checking(self):
        with patch("sys.stdin") as stream:
            evaluator = compile_program("text=read{}")
            stream.read.assert_not_called()
        evaluator, _ = self.run_code("text=read{}; rest=read{}", stdin="é\r\na\r\nb\n")
        self.assertEqual(evaluator.scope_stack[0]["text"], "é\r\na\r\nb\n")
        self.assertEqual(evaluator.scope_stack[0]["rest"], "")

    def test_stdin_line_mode_preserves_blank_lines_and_other_unicode_separators(self):
        for text, expected in (("", []), ("\n", [""]), ("a\n\n", ["a", ""]),
                               ("a\r\n\r\nb\rc\n", ["a", "", "b", "c"]),
                               ("a\u2028b", ["a\u2028b"])):
            with self.subTest(text=text):
                evaluator, _ = self.run_code("rows=read{lines=true}", stdin=text)
                self.assertEqual(evaluator.scope_stack[0]["rows"], expected)

    def test_input_and_read_share_the_existing_text_stream(self):
        evaluator, _ = self.run_code(
            "first=input{}; rest=read{}; eof=input{eof=none}", stdin="first\nsecond\nthird\n"
        )
        self.assertEqual(evaluator.scope_stack[0]["first"], "first")
        self.assertEqual(evaluator.scope_stack[0]["rest"], "second\nthird\n")
        self.assertIsNone(evaluator.scope_stack[0]["eof"])

    def test_input_eof_option_allows_streaming_without_losing_blank_lines(self):
        evaluator, _ = self.run_code(
            "rows=[]; while true; line=input{eof=none}; "
            "if line==none; break; end; rows+=[line]; end",
            stdin="a\n\nb\n",
        )
        self.assertEqual(evaluator.scope_stack[0]["rows"], ["a", "", "b"])
        evaluator, _ = self.run_code("fallback=[]; result=input{eof=fallback}")
        self.assertIs(evaluator.scope_stack[0]["result"], evaluator.scope_stack[0]["fallback"])

    def test_eof_fallback_is_an_eager_argument_and_does_not_mask_stream_errors(self):
        evaluator, _ = self.run_code(
            "n=[0]; fn fallback {}; n[0]+=1; return 99; end; result=input{eof=fallback{}}",
            stdin="hello\n",
        )
        self.assertEqual(evaluator.scope_stack[0]["result"], "hello")
        self.assertEqual(evaluator.scope_stack[0]["n"][0], 1)
        evaluator = compile_program("input{eof=none}")
        with patch("builtins.input", side_effect=OSError(errno.EIO, "host-specific text")):
            with self.assertRaises(EvaluatorError) as caught:
                evaluator.eval_program()
        self.assertIn("could not read standard input", caught.exception.msg)
        self.assertNotIn("host-specific text", caught.exception.msg)

    def test_filesystem_permissions_apply_to_aliases_fields_returns_and_callbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.txt"
            path.write_bytes(b"keep")
            quoted = json.dumps(str(path))
            sources = (
                f"read{{{quoted}}}",
                f"alias=read; alias{{input={quoted}}}",
                f"data Box [f]; box=Box{{read}}; box.f{{{quoted}}}",
                f"fn getter {{}} return read; getter{{}}{{{quoted}}}",
                f"map{{[{quoted}],transform=read}}",
                f'write{{"changed",path={quoted}}}',
                f'alias=write; alias{{"changed",path={quoted},append=true}}',
            )
            for source in sources:
                with self.subTest(source=source):
                    evaluator = compile_program(source, allow_fs=False)
                    with patch("builtins.open", side_effect=AssertionError("file was opened")):
                        with self.assertRaises(EvaluatorError) as caught:
                            evaluator.eval_program()
                    self.assertIn("filesystem access is disabled", caught.exception.msg)
                    self.assertEqual(path.read_bytes(), b"keep")
                    self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth), (1, 0))

    def test_restricted_execution_still_allows_stdin_and_user_shadowing(self):
        evaluator, _ = self.run_code(
            "first=input{}; rows=read{lines=true}; "
            "fn local {}; read=fn {} return 42; return read{}; end; custom=local{}",
            stdin="first\na\nb\n", allow_fs=False,
        )
        self.assertEqual(evaluator.scope_stack[0]["rows"], ["a", "b"])
        self.assertEqual(evaluator.scope_stack[0]["custom"], 42)

    def test_filesystem_errors_have_portable_messages_and_source_locations(self):
        cases = (
            (FileNotFoundError(errno.ENOENT, "raw missing message"), "does not exist"),
            (PermissionError(errno.EACCES, "raw permission message"), "permission denied"),
            (IsADirectoryError(errno.EISDIR, "raw directory message"), "directory"),
            (OSError(errno.ENOSPC, "raw disk message"), "no space"),
            (OSError(123456, "raw unknown message"), "I/O operation failed"),
        )
        for error, message in cases:
            for source in ('read{"missing"}', 'write{"text",path="missing"}'):
                evaluator = compile_program(source)
                with self.subTest(error=error, source=source):
                    with patch("builtins.open", side_effect=error):
                        with self.assertRaises(EvaluatorError) as caught:
                            evaluator.eval_program()
                    self.assertIn(message, caught.exception.msg)
                    self.assertNotIn("[Errno", str(caught.exception))
                    self.assertNotIn("raw ", str(caught.exception))
                    self.assertEqual(caught.exception.row, 1)

    def test_failed_encoding_and_denied_writes_do_not_truncate_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "keep.txt"
            path.write_bytes(b"keep")
            source = 'write{read{},path=' + json.dumps(str(path)) + '}'
            evaluator = compile_program(source)
            with patch("sys.stdin", io.StringIO("\ud800")):
                with self.assertRaises(EvaluatorError) as caught:
                    evaluator.eval_program()
            self.assertIn("cannot be encoded", caught.exception.msg)
            self.assertEqual(path.read_bytes(), b"keep")

    def test_closed_stdin_produces_a_bang_diagnostic(self):
        stream = io.StringIO()
        stream.close()
        evaluator = compile_program("read{}")
        with patch("sys.stdin", stream), self.assertRaises(EvaluatorError) as caught:
            evaluator.eval_program()
        self.assertIn("closed stream", caught.exception.msg)

    def test_deep_recursion_uses_explicit_frames_and_keeps_python_limit_unchanged(self):
        previous = sys.getrecursionlimit()
        evaluator, _ = self.run_code(
            "fn count {n}; if n; result=count{n-1}; return result+1; end; return 0; end; "
            "answer=count{1500}", max_call_depth=2000,
        )
        self.assertEqual(evaluator.scope_stack[0]["answer"], 1500)
        self.assertEqual(sys.getrecursionlimit(), previous)

    def test_default_depth_is_1024_and_limits_fail_cleanly(self):
        self.assertEqual(Evaluator.MAX_CALL_DEPTH, 1024)
        evaluator, _ = self.run_code(
            "fn f {n}; if n; return f{n-1}; end; return 7; end; answer=f{1000}"
        )
        self.assertEqual(evaluator.scope_stack[0]["answer"], 7)
        for options, depth in (({}, 1024), ({"max_call_depth": 12}, 12)):
            evaluator = compile_program(
                "fn f {n}; if n; return f{n-1}; end; return 0; end; f{1100}", **options
            )
            with self.subTest(depth=depth), self.assertRaises(EvaluatorError) as caught:
                evaluator.eval_program()
            self.assertIn(f"call depth exceeds the limit of {depth}", caught.exception.msg)
            self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                             (1, 0, 0))

    def test_recursion_through_builtin_callbacks_uses_the_same_frame_stack(self):
        expressions = (
            "map{[n-1],transform=f}[0]",
            "reduce{[n-1],combine=fn {a,b} return f{b},initial=0}",
            "sum{[n-1],transform=f}",
            "sort{[n-1],key=f}[0]+1",
            "any{[n-1],predicate=f}",
            "all{[n-1],predicate=f}",
            "len{[n-1],where=f}",
            "filter{[n-1],predicate=f}[0]+1",
            "min{[n-1],key=f}+1",
            "max{[n-1],key=f}+1",
            "len{set{[n-1],transform=f}}",
            "len{counts{[n-1],key=f}}",
            "len{group_by{[n-1],key=f}}",
        )
        for expression in expressions:
            with self.subTest(expression=expression):
                evaluator, _ = self.run_code(
                    "fn f {n}; if n; return " + expression + "; end; return 1; end; "
                    "answer=f{400}"
                )
                self.assertIn(evaluator.scope_stack[0]["answer"], (1, 400))

    def test_defaults_and_complex_assignment_can_suspend_for_deep_calls(self):
        evaluator, _ = self.run_code(
            "fn f {n,x=n && f{n-1}} return x; answer=f{400}"
        )
        self.assertEqual(evaluator.scope_stack[0]["answer"], 0)
        evaluator, _ = self.run_code(
            "fn f {n}; if n; box=[0]; box[0]=f{n-1}+1; return box[0]; end; "
            "return 0; end; answer=f{400}"
        )
        self.assertEqual(evaluator.scope_stack[0]["answer"], 400)

    def test_deep_errors_and_interruptions_restore_all_execution_state(self):
        for operation, expected in (("1/0", EvaluatorError), ("input{}", KeyboardInterrupt)):
            evaluator = compile_program(
                "fn f {n}; for i 1; if n; return f{n-1}; end; return " + operation + "; "
                "end; end; f{400}"
            )
            with patch("builtins.input", side_effect=KeyboardInterrupt):
                with self.subTest(operation=operation), self.assertRaises(expected):
                    evaluator.eval_program()
            self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                             (1, 0, 0))

    def test_cli_permissions_stdin_and_configurable_depth(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "program.bang"

            def invoke(code, *options, stdin=""):
                source.write_text(code, encoding="utf-8")
                return subprocess.run(
                    [sys.executable, "-m", "bang", str(source), *options],
                    cwd=root, input=stdin, capture_output=True, text=True,
                    encoding="utf-8", timeout=15,
                    env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                )

            result = invoke("print{read{lines=true}}", "--no-fs", stdin="a\n\nb\n")
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (0, "['a', '', 'b']\n", ""))
            result = invoke('alias=read; alias{"missing"}', "--no-fs")
            self.assertEqual(result.returncode, 4)
            self.assertIn("filesystem access is disabled", result.stderr)
            program = "fn f {n}; if n; return f{n-1}; end; return 7; end; print{f{1200}}"
            result = invoke(program, "--max-call-depth", "1500")
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "7\n", ""))
            result = invoke(program, "--max-call-depth", "12")
            self.assertEqual(result.returncode, 4)
            self.assertIn("limit of 12", result.stderr)
            for invalid in ("0", "-1", "nope"):
                result = invoke("0", "--max-call-depth", invalid)
                self.assertEqual(result.returncode, 2)
                self.assertIn("positive integer", result.stderr)
                self.assertNotIn("Traceback", result.stderr)


class EditTests(unittest.TestCase):
    def assert_failed(self, evaluator, message=None, name='e'):
        change = evaluator.scope_stack[0][name]
        self.assertFalse(change)
        self.assertEqual(change.public_field('ok'), 0)
        self.assertEqual(len(change), 0)
        self.assertIsNotNone(change.error)
        if message is not None:
            self.assertRegex(change.error.message, message)
        return change

    def evaluate(self, code, **options):
        evaluator = compile_program(code, **options)
        evaluator.eval_program()
        self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                         (1, 0, 0))
        self.assertIsNone(evaluator._edit_context)
        return evaluator, evaluator.scope_stack[0]

    def test_stage_preview_apply_undo_and_redo(self):
        _, values = self.evaluate(
            'a=[1,2]; alias=a; e=edit a; a[0]=9; end; '
            'original=array{a}; old=e.before; new=preview{e}; new[0]=77; '
            'r=apply{e}; applied=array{a}; again=apply{e}; '
            'u=undo{r.receipt}; restored=array{a}; redo=undo{u.receipt}; '
            'same=r.receipt.edit==e; summary=changes{e}; summary[0].after=88'
        )
        self.assertEqual(values['original'], [1, 2])
        self.assertEqual(values['old'], [1, 2])
        self.assertEqual(values['applied'], [9, 2])
        self.assertEqual(values['restored'], [1, 2])
        self.assertIs(values['a'], values['alias'])
        self.assertEqual(values['a'], [9, 2])
        self.assertTrue(values['r'])
        self.assertFalse(values['again'])
        self.assertTrue(values['redo'])
        self.assertTrue(values['same'])
        self.assertEqual(values['e'].change_values()[0].fields['after'], 9)

    def test_preview_preserves_aliases_cycles_and_is_detached(self):
        _, v = self.evaluate(
            'a=[0,1]; a[0]=a; alias=a; e=edit a; a[1]=8; end; '
            'before=e.before; after=e.after; after[1]=99; r=apply{e}'
        )
        self.assertIs(v['before'][0], v['before'])
        self.assertEqual(v['before'][1], 1)
        self.assertIs(v['after'][0], v['after'])
        self.assertIs(v['a'][0], v['a'])
        self.assertIs(v['a'], v['alias'])
        self.assertEqual(v['a'][1], 8)

    def test_root_binding_replacement_and_multiple_targets(self):
        _, v = self.evaluate(
            'a=[1]; alias=a; n=2; e=edit a,n; a=[9]; n=7; end; '
            'r=apply{e}; changed=array{a}; u=undo{r.receipt}'
        )
        self.assertEqual(v['changed'], [9])
        self.assertIs(v['a'], v['alias'])
        self.assertEqual(v['n'], 2)
        self.assertEqual(v['e'].before.preview(v['e'].roots), [[1], 2])
        self.assertTrue(v['u'])

    def test_array_and_record_independent_writes_merge(self):
        for setup, root, first, second, expected in (
            ('a=[0,0]', 'a', 'a[0]=1', 'a[-1]=2', [1, 2]),
            ('data P [x,y]; a=P{0,0}', 'a', 'a.x=1', 'a.y=2', {'x': 1, 'y': 2}),
            ('a=dict{"x",0,"y",0}', 'a', 'a["x"]=1', 'a["y"]=2', {'x': 1, 'y': 2}),
        ):
            with self.subTest(setup=setup):
                _, v = self.evaluate(
                    f'{setup}; x=edit {root}; {first}; end; y=edit {root}; {second}; end; '
                    'both=x+y; reverse=y+x; same=both==reverse; included=x<=both; '
                    'issues=conflicts{x,y}; r=apply{both}'
                )
                actual = v['a'].fields if hasattr(v['a'], 'fields') else v['a']
                self.assertEqual(actual, expected)
                self.assertTrue(v['same'])
                self.assertTrue(v['included'])
                self.assertEqual(v['issues'], [])
                self.assertTrue(v['r'])

    def test_identical_writes_deduplicate_and_subtraction_keeps_guards(self):
        _, v = self.evaluate(
            'data P [x,y]; p=P{0,0}; x=edit p; p.x=1; end; '
            'same=edit p; p.x=1; end; y=edit p; p.y=2; end; '
            'both=x+y; equal=x==same; identity=(x+x)==x; '
            'deduplicated=len{x+same}; commutes=(x+same)==(same+x); '
            'rest=both-x; count=len{rest}; r=apply{rest}'
        )
        self.assertFalse(v['equal'])
        self.assertTrue(v['identity'])
        self.assertEqual(v['deduplicated'], 1)
        self.assertTrue(v['commutes'])
        self.assertEqual(v['count'], 1)
        self.assertEqual(v['p'].fields, {'x': 0, 'y': 2})
        self.assertTrue(v['r'])

    def test_write_write_and_read_write_conflicts_are_structured(self):
        for second in ('p.x=2', 'p.y=p.x+1'):
            with self.subTest(second=second):
                _, v = self.evaluate(
                    f'data P [x,y]; p=P{{0,0}}; a=edit p; p.x=1; end; '
                    f'b=edit p; {second}; end; issues=conflicts{{a,b}}'
                )
                kinds = {row.fields['kind'] for row in v['issues']}
                self.assertIn('write_write' if second == 'p.x=2' else 'read_write', kinds)
                self.assertEqual(v['p'].fields, {'x': 0, 'y': 0})

    def test_conflicting_merge_and_dependent_subtraction_raise_cleanly(self):
        for code in (
            'data P [x]; p=P{0}; a=edit p; p.x=1; end; b=edit p; p.x=2; end; c=a+b',
            'data P [x,y]; p=P{0,0}; a=edit p; p.x=1; end; '
            'b=edit a; p.y=p.x+1; end; c=compose{a,b}; rest=c-a',
        ):
            with self.subTest(code=code):
                evaluator = compile_program(code)
                with self.assertRaises(EvaluatorError):
                    evaluator.eval_program()
                self.assertEqual(evaluator.scope_stack[0]['p'].fields['x'], 0)

    def test_stale_values_and_aba_do_not_apply(self):
        for mutation in ('a[0]=7', 'a[0]=7; a[0]=1', 'a[:]=[1,2]', 'sort{a,in_place=true}'):
            with self.subTest(mutation=mutation):
                _, v = self.evaluate(
                    f'a=[1,2]; e=edit a; a[0]=5; end; {mutation}; '
                    'before=array{a}; r=apply{e}; after=array{a}; issues=conflicts{e}'
                )
                self.assertFalse(v['r'])
                self.assertEqual(v['before'], v['after'])
                self.assertTrue(v['issues'])
                self.assertEqual(v['issues'][0].fields['kind'], 'stale')

    def test_stale_read_dependency_and_checked_undo(self):
        _, v = self.evaluate(
            'a=[1,2]; e=edit a; a[0]=a[1]+1; end; a[1]=8; stale=apply{e}; '
            'fresh=edit a; a[0]=9; end; r=apply{fresh}; a[0]=10; '
            'u=undo{r.receipt}; current=array{a}'
        )
        self.assertFalse(v['stale'])
        self.assertFalse(v['u'])
        self.assertEqual(v['current'], [10, 8])

    def test_undo_preserves_unrelated_field_changes(self):
        _, v = self.evaluate(
            'data P [x,y]; p=P{0,0}; e=edit p; p.x=1; end; '
            'r=apply{e}; p.y=7; u=undo{r.receipt}'
        )
        self.assertTrue(v['u'])
        self.assertEqual(v['p'].fields, {'x': 0, 'y': 7})

    def test_undo_validates_removed_payloads_before_restoring_them(self):
        _, v = self.evaluate(
            'old=[1]; box=[old]; e=edit box; box[0]=[2]; end; '
            'r=apply{e}; old[0]=9; u=undo{r.receipt}'
        )
        self.assertFalse(v['u'])
        self.assertEqual(v['box'], [[2]])

    def test_large_point_edit_inverse_does_not_create_cross_dependencies(self):
        _, v = self.evaluate(
            'a=range{500}; e=edit a; for i 500; a[i]=i+1; end; end; '
            'r=apply{e}; reverse=inverse{r.receipt}; u=apply{reverse}'
        )
        self.assertTrue(v['r'])
        self.assertTrue(v['u'])
        self.assertEqual(v['a'], list(range(500)))
        self.assertLess(sum(map(len, v['reverse'].dependencies.values())), 2000)

    def test_structural_edits_conflict_conservatively(self):
        for statement in ('a[:]=[3,4,5]', 'a[::2]=[4]', 'sort{a,in_place=true}'):
            with self.subTest(statement=statement):
                _, v = self.evaluate(
                    f'a=[2,1]; x=edit a; {statement}; end; '
                    'y=edit a; a[1]=8; end; issues=conflicts{x,y}; count=len{x}'
                )
                self.assertTrue(v['issues'])
                self.assertEqual(v['count'], 1)
                self.assertEqual(v['a'], [2, 1])

    def test_successor_composition_and_associativity(self):
        _, v = self.evaluate(
            'data P [x,y,z]; p=P{0,0,0}; a=edit p; p.x=1; end; '
            'b=edit a; p.y=p.x+1; end; c=edit b; p.z=p.y+1; end; '
            'early=apply{b}; u=compose{compose{a,b},c}; v=compose{a,compose{b,c}}; '
            'same=u==v; issues=conflicts{a,b,sequential=true}; r=apply{u}'
        )
        self.assertFalse(v['early'])
        self.assertTrue(v['same'])
        self.assertEqual(v['issues'], [])
        self.assertTrue(v['r'])
        self.assertEqual(v['p'].fields, {'x': 1, 'y': 2, 'z': 3})

    def test_successor_can_apply_after_predecessor(self):
        _, v = self.evaluate(
            'a=[1]; first=edit a; a[0]+=2; end; '
            'next=edit first; a[0]*=3; end; r=apply{first}; s=apply{next}'
        )
        self.assertTrue(v['r'])
        self.assertTrue(v['s'])
        self.assertEqual(v['a'], [9])

    def test_successor_requires_even_unread_predecessor_writes(self):
        _, v = self.evaluate(
            'a=[0,0]; first=edit a; a[0]=1; end; '
            'next=edit first; a[1]=2; end; early=apply{next}; '
            'r=apply{first}; s=apply{next}'
        )
        self.assertFalse(v['early'])
        self.assertTrue(v['r'])
        self.assertTrue(v['s'])
        self.assertEqual(v['a'], [1, 2])

    def test_array_successor_composes_structural_and_point_writes(self):
        for first, second, expected in (
            ('a[:]=[4,5,6]', 'a[1]=9', [4, 9, 6]),
            ('a[0]=4', 'a[:]=[a[0],9,8]', [4, 9, 8]),
            ('a[:]=[4,5,6]', 'a[:]=[a[2],a[0]]', [6, 4]),
        ):
            with self.subTest(first=first):
                _, v = self.evaluate(
                    f'a=[1,2]; x=edit a; {first}; end; y=edit x; {second}; end; '
                    'z=compose{x,y}; r=apply{z}; applied=array{a}; u=undo{r.receipt}'
                )
                self.assertTrue(v['r'])
                self.assertEqual(v['applied'], expected)
                self.assertTrue(v['u'])
                self.assertEqual(v['a'], [1, 2])

    def test_effects_through_aliases_callbacks_and_root_selectors_are_blocked(self):
        for operation in ('print{1}', 'input{}', 'read{}', 'write{"unused","x"}',
                          'alias{1}', 'map{[1],fn {x} return alias{x}}'):
            with self.subTest(operation=operation):
                evaluator = compile_program(f'a=[0]; alias=print; e=edit a; {operation}; end')
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    evaluator.eval_program()
                self.assert_failed(evaluator, 'not allowed')
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(evaluator.scope_stack[0]['a'], [0])
                self.assertIsNone(evaluator._edit_context)
                self.assertEqual(len(evaluator.scope_stack), 1)
        evaluator = compile_program('a=[0]; fn bad {}; a[0]=9; return a; end; e=edit bad{}; end')
        evaluator.eval_program()
        self.assert_failed(evaluator, 'undeclared target')
        self.assertEqual(evaluator.scope_stack[0]['a'], [0])

    def test_external_mutation_rejected_even_through_aliases(self):
        for statement in ('other[0]=9', 'alias[0]=9', 'helper{}'):
            with self.subTest(statement=statement):
                evaluator = compile_program(
                    'a=[0]; other=[1]; alias=other; fn helper {}; other[0]=9; end; '
                    f'e=edit a; a[0]=2; {statement}; end'
                )
                evaluator.eval_program()
                self.assert_failed(evaluator, 'undeclared target')
                self.assertEqual(evaluator.scope_stack[0]['a'], [0])
                self.assertEqual(evaluator.scope_stack[0]['other'], [1])

    def test_helper_closures_see_staged_data_and_private_state(self):
        _, v = self.evaluate(
            'a=[1]; fn twice {} return a[0]*2; e=edit a; a[0]=3; a[0]=twice{}; end; '
            'fn make {}; n=0; fn increment {}; n+=1; return n; end; return increment; end; '
            'counter=make{}; c=edit counter; counter{}; end; '
            'r=apply{e}; s=apply{c}; count=counter{}'
        )
        self.assertEqual(v['a'], [6])
        self.assertTrue(v['s'])
        self.assertEqual(v['count'], 2)

    def test_function_root_does_not_grant_write_access_to_globals(self):
        for setup, statement, name, expected in (
            ('outside=0', 'outside=9', 'outside', 0),
            ('outside=[0]', 'outside[0]=9', 'outside', [0]),
        ):
            with self.subTest(statement=statement):
                evaluator = compile_program(
                    f'{setup}; fn f {{}}; {statement}; end; e=edit f; f{{}}; end'
                )
                evaluator.eval_program()
                if statement == 'outside=9':
                    self.assertTrue(evaluator.scope_stack[0]['e'])
                    self.assertEqual(len(evaluator.scope_stack[0]['e']), 0)
                else:
                    self.assert_failed(evaluator, 'undeclared target')
                self.assertEqual(evaluator.scope_stack[0][name], expected)

    def test_interpolation_iteration_and_callback_reads_are_guarded(self):
        for statement in (
            'target[0]=f"{source}"',
            'for item source; target[0]+=item; end',
            'target[0]=sum{source}',
            'target[0]=map{source,fn {item} return item*2}',
        ):
            with self.subTest(statement=statement):
                _, v = self.evaluate(
                    f'target=[0]; source=[1,2]; e=edit target; {statement}; end; '
                    'source[1]=3; r=apply{e}'
                )
                self.assertFalse(v['r'])
                self.assertEqual(v['target'], [0])

    def test_edit_equality_and_subset_ignore_root_presentation_order(self):
        from dataclasses import replace

        evaluator, v = self.evaluate(
            'a=0; b=0; x=edit a,b; a=1; b=1; end; '
            'y=edit b,a; a=1; b=1; end; same=x==y; included=x<=y && y<=x'
        )
        self.assertFalse(v['same'])
        self.assertFalse(v['included'])
        reordered = replace(v['x'], roots=tuple(reversed(v['x'].roots)))
        self.assertEqual(v['x'], reordered)
        self.assertTrue(evaluator._edit_subset(v['x'], reordered))
        self.assertTrue(evaluator._edit_subset(reordered, v['x']))

    def test_capabilities_are_readonly_and_runtime_owned(self):
        for destination in ('e.count', 'r.ok', 'r.receipt.edit'):
            with self.subTest(destination=destination):
                evaluator = compile_program(
                    f'a=[0]; e=edit a; a[0]=1; end; r=apply{{e}}; {destination}=0'
                )
                with self.assertRaisesRegex(EvaluatorError, 'read-only'):
                    evaluator.eval_program()
        first, v = self.evaluate('a=[0]; e=edit a; a[0]=1; end')
        second = compile_program('0')
        with self.assertRaisesRegex(EvaluatorError, 'this runtime'):
            second._apply_edit(v['e'], first.roots[-1].meta_data)

    def test_effects_in_defaults_and_live_queries_are_blocked(self):
        for operation in ('f{}', 'apply{prior}', 'undo{receipt}', 'conflicts{prior}'):
            with self.subTest(operation=operation):
                evaluator = compile_program(
                    'a=[0]; prior=edit a; a[0]=1; end; receipt=apply{prior}.receipt; '
                    'fn f {x=print{1}} return x; '
                    f'e=edit a; {operation}; end'
                )
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    evaluator.eval_program()
                self.assert_failed(evaluator)
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(evaluator.scope_stack[0]['a'], [1])

    def test_bare_edits_discard_changes_and_pure_selectors_can_find_targets(self):
        _, v = self.evaluate(
            'a=[0]; edit a; a[0]=7; end; fn choose {} return a; '
            'e=edit choose{}; a[0]=3; end; r=apply{e}'
        )
        self.assertTrue(v['r'])
        self.assertEqual(v['a'], [3])

    def test_staging_interruption_restores_scopes_and_data(self):
        evaluator = compile_program('a=[0]; e=edit a; a[0]=1; end')
        with patch.object(evaluator, '_finish_edit', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['a'], [0])
        self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                         (1, 0, 0))
        self.assertIsNone(evaluator._edit_context)

    def test_change_locations_are_the_assignment_locations(self):
        _, v = self.evaluate('a=0\ne=edit a\na=1\nend\nrows=changes{e}')
        self.assertEqual(v['rows'][0].fields['line'], 3)
        self.assertEqual(v['rows'][0].fields['column'], 1)

    def test_invalid_edit_syntax_is_diagnosed(self):
        for code in ('edit', 'edit ,', 'a=[0]; edit a,; end', 'a=[0]; edit a',
                     'a=[0]; e=edit a; else; end', 'a=[0]; return edit a; end'):
            with self.subTest(code=code):
                with self.assertRaises(Exception) as failure:
                    compile_program(code)
                self.assertIn(type(failure.exception).__name__, ('ParserError', 'SemanticError'))

    def test_new_closure_payloads_are_rewired_and_guarded(self):
        _, v = self.evaluate(
            'box=[0]; e=edit box; private=10; fn f {}; private+=1; return private; end; '
            'box[0]=f; end; r=apply{e}; first=box[0]{}; second=box[0]{}; u=undo{r.receipt}'
        )
        self.assertEqual((v['first'], v['second']), (11, 12))
        self.assertFalse(v['u'])

    def test_new_nested_payload_and_mutable_dictionary_keys(self):
        _, v = self.evaluate(
            'data Key [n]; k=Key{1}; d=dict{k,[0]}; e=edit d; '
            'd[k]=[d[k],d[k]]; k.n=2; end; r=apply{e}; p=e.after'
        )
        self.assertTrue(v['r'])
        self.assertEqual(v['k'].fields['n'], 2)
        self.assertIs(v['d'][v['k']][0], v['d'][v['k']][1])
        self.assertEqual(next(iter(v['p'])).fields['n'], 2)

    def test_equal_numeric_mapping_keys_share_one_location(self):
        _, v = self.evaluate(
            'd=dict{false,1}; a=edit d; d[0]=3; end; '
            'b=edit d; d[false]=4; end; issues=conflicts{a,b}; r=apply{a}'
        )
        self.assertTrue(v['issues'])
        self.assertTrue(v['r'])
        self.assertEqual(v['d'], {0: 3})

    def test_frozen_container_keys_preserve_record_aliases(self):
        _, v = self.evaluate(
            'data Key [n]; k=Key{1}; frozen=set{[k],frozen=true}; d=dict{frozen,0}; '
            'e=edit d; d[frozen]=4; k.n=2; end; r=apply{e}; after=e.after'
        )
        self.assertTrue(v['r'])
        self.assertEqual(v['d'][v['frozen']], 4)
        self.assertEqual(v['k'].fields['n'], 2)
        cloned = next(iter(next(iter(v['after']))))
        self.assertIsNot(cloned, v['k'])
        self.assertEqual(cloned.fields['n'], 2)

    def test_edit_return_destinations_and_compound_assignment(self):
        _, v = self.evaluate(
            'data P [x,y]; p=P{0,0}; fn plan {amount}; '
            'return edit p; p.x=amount; end; end; '
            'box=[plan{3}]; box[0]+=edit p; p.y=4; end; r=apply{box[0]}'
        )
        self.assertTrue(v['r'])
        self.assertEqual(v['p'].fields, {'x': 3, 'y': 4})

    def test_empty_edit_and_pure_inverse(self):
        _, v = self.evaluate(
            'a=[1]; empty=edit a; end; n=len{empty}; r=apply{empty}; '
            'e=edit a; a[0]=5; end; inv=inverse{e}; early=apply{inv}; '
            's=apply{e}; u=apply{inv}'
        )
        self.assertEqual(v['n'], 0)
        self.assertTrue(v['r'])
        self.assertFalse(v['early'])
        self.assertTrue(v['u'])
        self.assertEqual(v['a'], [1])

    def test_edit_errors_restore_execution_state(self):
        for operation in ('1/0', 'a[99]=1', 'int{"bad"}'):
            with self.subTest(operation=operation):
                evaluator = compile_program(
                    f'a=[1]; fn f {{}}; e=edit a; a[0]=2; {operation}; end; '
                    'return e; end; result=f{}; after=7'
                )
                evaluator.eval_program()
                self.assert_failed(evaluator, name='result')
                self.assertEqual(evaluator.scope_stack[0]['after'], 7)
                self.assertEqual(evaluator.scope_stack[0]['a'], [1])
                self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                                 (1, 0, 0))
                self.assertIsNone(evaluator._edit_context)

    def test_control_flow_cannot_escape_edit_but_helper_returns_work(self):
        with self.assertRaises(Exception) as failure:
            compile_program('a=[0]; fn f {}; e=edit a; return 1; end; end')
        self.assertEqual(type(failure.exception).__name__, 'ParserError')
        for body in ('break', 'continue', 'nested=edit a; end'):
            with self.subTest(body=body):
                evaluator, _ = self.evaluate(f'a=[0]; e=edit a; {body}; end')
                self.assert_failed(evaluator)
        _, v = self.evaluate(
            'a=[0]; e=edit a; fn f {x} return x+1; '
            'for i 3; if i==1; continue; end; a[0]+=f{i}; end; end; r=apply{e}'
        )
        self.assertEqual(v['a'], [4])

    def test_staging_limits_include_empty_loops_objects_items_and_writes(self):
        for field, limit, program in (
            ('MAX_EDIT_STEPS', 50, 'a=[0]; e=edit a; while true; end; end'),
            ('MAX_EDIT_STEPS', 50, 'a=[0]; e=edit a; for i 1000; end; end'),
            ('MAX_EDIT_OBJECTS', 2, 'a=[[0],[1]]; e=edit a; end'),
            ('MAX_EDIT_ITEMS', 4, 'a=[0,1,2,3,4]; e=edit a; end'),
            ('MAX_EDIT_WRITES', 1, 'a=[0,0]; e=edit a; a[0]=1; a[1]=2; end'),
        ):
            with self.subTest(field=field, program=program):
                evaluator = compile_program(program)
                with patch.object(Evaluator, field, limit):
                    evaluator.eval_program()
                self.assert_failed(evaluator, 'limit|too many')
                self.assertIsNone(evaluator._edit_context)
                self.assertEqual(len(evaluator.scope_stack), 1)

    def test_merged_plans_obey_the_write_limit(self):
        evaluator = compile_program(
            'a=[0,0]; x=edit a; a[0]=1; end; y=edit a; a[1]=2; end; z=x+y'
        )
        with patch.object(Evaluator, 'MAX_EDIT_WRITES', 1):
            with self.assertRaisesRegex(EvaluatorError, 'change limit'):
                evaluator.eval_program()
        self.assertEqual(evaluator.scope_stack[0]['a'], [0, 0])

    def test_apply_commit_failure_rolls_back_values_and_revisions(self):
        evaluator, v = self.evaluate(
            'a=[0]; b=[1]; e=edit a,b; a[0]=2; b[0]=3; end'
        )
        change = v['e']
        versions = {anchor: anchor.stamps() for anchor, _ in change.writes}
        original = evaluator._commit_edit_object
        calls = 0

        def interrupt(anchor, state):
            nonlocal calls
            calls += 1
            original(anchor, state)
            if calls == 2:
                raise KeyboardInterrupt

        metadata = evaluator.roots[-1].meta_data
        with patch.object(evaluator, '_commit_edit_object', side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                evaluator._apply_edit(change, metadata)
        self.assertEqual((v['a'], v['b']), ([0], [1]))
        self.assertEqual({anchor: anchor.stamps() for anchor in versions}, versions)
        self.assertTrue(evaluator._apply_edit(change, metadata))

    def test_live_edit_handles_release_without_retaining_history(self):
        evaluator, v = self.evaluate('a=[1]; e=edit a; a[0]=2; end')
        self.assertTrue(evaluator._edit_handles)
        del v['e']
        gc.collect()
        self.assertEqual(len(evaluator._edit_handles), 0)

    def test_commit_revision_interruption_rolls_back_every_target(self):
        from bang.runtime.evaluator_nodes import EditAnchor

        evaluator, v = self.evaluate('a=[0]; b=[1]; e=edit a,b; a[0]=2; b[0]=3; end')
        change = v['e']
        versions = {anchor: anchor.stamps() for anchor, _ in change.writes}
        original = EditAnchor.__setattr__
        interrupted = False

        def interrupt(anchor, name, value):
            nonlocal interrupted
            original(anchor, name, value)
            if name == 'versions' and anchor in versions and not interrupted:
                interrupted = True
                raise KeyboardInterrupt

        with patch.object(EditAnchor, '__setattr__', interrupt):
            with self.assertRaises(KeyboardInterrupt):
                evaluator._apply_edit(change, evaluator.roots[-1].meta_data)
        self.assertEqual((v['a'], v['b']), ([0], [1]))
        self.assertEqual({anchor: anchor.stamps() for anchor in versions}, versions)
        self.assertTrue(evaluator._apply_edit(change, evaluator.roots[-1].meta_data))

    def test_random_independent_merge_apply_and_undo(self):
        rng = random.Random(72489)
        for trial in range(60):
            start = [rng.randrange(-20, 21) for _ in range(5)]
            indices = rng.sample(range(5), 3)
            ends = [rng.randrange(-20, 21) for _ in indices]
            plans = '; '.join(
                f'{name}=edit a; a[{index}]={value}; end'
                for name, index, value in zip(('x', 'y', 'z'), indices, ends)
            )
            expected = list(start)
            for index, value in zip(indices, ends):
                expected[index] = value
            with self.subTest(trial=trial):
                _, v = self.evaluate(
                    f'a={start}; {plans}; combined=(x+y)+z; '
                    'same=combined==(x+(y+z)); r=apply{combined}; '
                    'result=array{a}; u=undo{r.receipt}'
                )
                self.assertTrue(v['same'])
                self.assertTrue(v['r'])
                self.assertEqual(v['result'], expected)
                self.assertTrue(v['u'])
                self.assertEqual(v['a'], start)

    def test_first_runtime_error_aborts_the_entire_edit(self):
        evaluator, v = self.evaluate(
            'a=[0]; b=[1]; e=edit a,b; a[0]=7; b[0]=8; '
            'a[0]=1/0; a[0]=99; b[0]=100; int{"later error"}; end; continued=1'
        )
        self.assert_failed(evaluator, 'division by zero')
        self.assertEqual((v['a'], v['b'], v['continued']), ([0], [1], 1))
        self.assertEqual(v['e'].change_values(), [])
        self.assertEqual(v['e'].reads, frozenset())
        self.assertEqual(v['e'].before.states, {})

    def test_failed_edit_holds_readonly_source_diagnostics(self):
        evaluator, v = self.evaluate(
            'a=[0]\ne=edit a\n    a[0]=1/0\n    missing{}\nend\n'
            'message=e.error.message; source=e.error.source; line=e.error.line; '
            'column=e.error.column; diagnostic=e.error.diagnostic; '
            'attempt=edit a; e.error.message="overwritten"; end'
        )
        self.assert_failed(evaluator, 'division by zero')
        self.assertEqual(v['message'], 'division by zero')
        self.assertEqual(v['line'], 3)
        self.assertEqual(v['source'].strip(), 'a[0]=1/0')
        self.assertGreater(v['column'], 0)
        self.assertIn('[EvaluatorError] Line 3', v['diagnostic'])
        self.assert_failed(evaluator, 'read-only', name='attempt')

    def test_runtime_failure_in_helper_callback_and_default_stops_callers(self):
        for setup, operation in (
            ('fn f {}; a[0]=7; return 1/0; end', 'f{}'),
            ('fn f {x=1/0} return x', 'f{}'),
            ('fn f {x}; a[0]+=1; return 10/x; end', 'map{[1,0,2],f}'),
            ('fn f {n}; if n; return f{n-1}; end; return 1/0; end', 'f{200}'),
        ):
            with self.subTest(operation=operation, setup=setup):
                evaluator, v = self.evaluate(
                    f'a=[0]; {setup}; e=edit a; {operation}; a[0]=99; end; continued=1'
                )
                self.assert_failed(evaluator, 'division by zero')
                self.assertEqual((v['a'], v['continued']), ([0], 1))

    def test_failed_edits_propagate_through_algebra_and_successors(self):
        evaluator, v = self.evaluate(
            'a=[0]; bad=edit a; 1/0; end; later=edit a; int{"bad"}; end; '
            'good=edit a; a[0]=9; end; '
            'plans=[bad+good,good+bad,bad-good,good-bad,compose{bad,good},'
            'compose{good,bad},inverse{bad},bad+later,compose{bad,later}]; '
            'next=edit bad; a[0]=77; end; plans[:]=plans+[next]; '
            'for plan plans; assert{plan.error==bad.error}; '
            'r=apply{plan}; assert{!r.ok && r.receipt==none && r.error==bad.error}; end; '
            'acc=bad; acc+=edit a; a[0]=10; end'
        )
        self.assert_failed(evaluator, 'division by zero', name='bad')
        self.assert_failed(evaluator, 'division by zero', name='acc')
        self.assertIs(v['acc'].error, v['bad'].error)
        self.assertEqual(v['a'], [0])

    def test_failure_and_empty_success_have_distinct_status(self):
        evaluator, v = self.evaluate(
            'a=[0]; good=edit a; end; bad=edit a; 1/0; end; '
            'assert{good && good.ok && good.error==none}; assert{!bad && !bad.ok}; '
            'assert{len{good}==0 && len{bad}==0}; r=apply{bad}; '
            'same=r.error==bad.error; view=preview{bad}; rows=changes{bad}; '
            'issues=conflicts{good,bad}; issues[0].message="changed"; '
            'live=conflicts{bad}; before=bad.before; after=bad.after'
        )
        self.assert_failed(evaluator, 'division by zero', name='bad')
        self.assertTrue(v['same'])
        self.assertIs(v['view'], v['bad'].error)
        self.assertIs(v['before'], v['bad'].error)
        self.assertIs(v['after'], v['bad'].error)
        self.assertEqual(v['rows'], [])
        self.assertEqual(v['live'][0].fields['kind'], 'staging_error')
        self.assertEqual(v['live'][0].fields['message'], 'division by zero')

    def test_semantic_value_errors_are_deferred_to_edit_execution(self):
        for body, expected in (
            ('missing{}', "not initialized 'missing'"),
            ('map{[1],2}', 'must be callable'),
            ('sort{[1],inplace=true}', "no option 'inplace'"),
            ('read{none}', 'not allowed'),
        ):
            with self.subTest(body=body):
                evaluator, v = self.evaluate(
                    f'a=[0]; e=edit a; {body}; end; continued=1'
                )
                self.assert_failed(evaluator, expected)
                self.assertEqual((v['a'], v['continued']), ([0], 1))
        _, v = self.evaluate('a=[0]; e=edit a; if false; missing{}; end; a[0]=2; end')
        self.assertTrue(v['e'])
        self.assertIsNone(v['e'].error)

    def test_root_selector_failure_is_captured_before_body(self):
        for root, setup, expected in (
            ('missing', '', 'not initialized'),
            ('a[99]', '', 'out of bounds'),
            ('choose{}', 'fn choose {} return 1/0;', 'division by zero'),
        ):
            with self.subTest(root=root):
                evaluator, v = self.evaluate(
                    f'a=[0]; {setup} e=edit {root}; a[0]=9; end; continued=1'
                )
                self.assert_failed(evaluator, expected)
                self.assertEqual((v['a'], v['continued']), ([0], 1))

    def test_failed_return_edit_and_failed_edit_inside_loop_can_recover_outside(self):
        _, v = self.evaluate(
            'a=[0]; fn plan {n}; return edit a; a[0]=10/n; end; end; '
            'failures=0; successes=0; '
            'for n [0,2,0,5]; proposal=plan{n}; if proposal.ok; '
            'successes+=apply{proposal}.ok; else; failures+=1; end; end'
        )
        self.assertEqual((v['failures'], v['successes'], v['a']), (2, 2, [2.0]))

    def test_failed_edits_release_the_abandoned_graph(self):
        evaluator, _ = self.evaluate(
            'a=[0]; e=edit a; local=[[1],[2]]; a[0]=local; 1/0; end'
        )
        self.assert_failed(evaluator)
        gc.collect()
        self.assertEqual(len(evaluator._edit_handles), 0)

    def test_runtime_errors_outside_edits_still_raise(self):
        evaluator = compile_program('a=[0]; e=edit a; 1/0; end; 2/0')
        with self.assertRaisesRegex(EvaluatorError, 'division by zero'):
            evaluator.eval_program()
        self.assert_failed(evaluator)

    def test_call_depth_failure_does_not_poison_the_next_attempt(self):
        evaluator, v = self.evaluate(
            'a=[0]; fn recurse {} return recurse{}; '
            'bad=edit a; a[0]=9; recurse{}; end; '
            'good=edit a; a[0]=3; end; r=apply{good}', max_call_depth=8
        )
        self.assert_failed(evaluator, 'call depth', name='bad')
        self.assertTrue(v['r'])
        self.assertEqual(v['a'], [3])

    def test_freeze_failure_becomes_a_failed_value_without_partial_writes(self):
        evaluator = compile_program('a=[0]; e=edit a; a[0]=9; end; continued=1')
        with patch.object(evaluator, '_finish_edit', side_effect=ValueError('snapshot limit')):
            evaluator.eval_program()
        self.assert_failed(evaluator, 'snapshot limit')
        self.assertEqual(evaluator.scope_stack[0]['a'], [0])
        self.assertEqual(evaluator.scope_stack[0]['continued'], 1)
        self.assertIsNone(evaluator._edit_context)

    def test_cli_reports_captured_failure_as_data_and_exits_successfully(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'program.bang'
            source.write_text(
                'a=[0]; e=edit a; a[0]=7; 1/0; a[0]=9; end; '
                'print{e.ok,e.error.message,a}; print{"continued"}', encoding='utf-8'
            )
            result = run_documented_program(source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '0 division by zero [0]\ncontinued\n')
        self.assertEqual(result.stderr, '')

    def test_random_structural_successor_composition_matches_reference(self):
        rng = random.Random(831)
        for trial in range(60):
            start = [rng.randrange(9) for _ in range(3)]
            expected, plans = list(start), []
            for position in range(3):
                if rng.randrange(2):
                    index, value = rng.randrange(len(expected)), rng.randrange(9)
                    statement = f'a[{index}]={value}'
                    expected[index] = value
                else:
                    expected = [rng.randrange(9) for _ in range(rng.randrange(1, 6))]
                    statement = f'a[:]={expected}'
                name = 'xyz'[position]
                predecessor = 'a' if position == 0 else 'xyz'[position - 1]
                plans.append(f'{name}=edit {predecessor}; {statement}; end')
            with self.subTest(trial=trial):
                _, v = self.evaluate(
                    f'a={start}; ' + '; '.join(plans) + '; '
                    'u=compose{compose{x,y},z}; v=compose{x,compose{y,z}}; '
                    'same=u==v; r=apply{u}; result=array{a}; restored=undo{r.receipt}'
                )
                self.assertTrue(v['same'])
                self.assertTrue(v['r'])
                self.assertTrue(v['restored'])
                self.assertEqual(v['result'], expected)
                self.assertEqual(v['a'], start)

    def test_temporary_scope_collection_cannot_reclassify_new_payloads(self):
        # Short-lived named closures create collectable frame cycles. Their
        # addresses can be reused by arrays/maps allocated later in the edit.
        for trial in range(8):
            with self.subTest(trial=trial):
                _, v = self.evaluate(
                    'box=[none,none,none]; '
                    'fn make {x}; fn inner {} return x; return inner; end; '
                    'e=edit box; for i 1000; make{i}; end; '
                    'box[0]=range{80}; box[1]=dict{"message","preserved","nested",[1,2,3]}; '
                    'box[2]=make{40}; end; assert{e.ok}; '
                    'view=preview{e}; r=apply{e}; escaped=box[2]{}; '
                    'applied=array{box[0]}; mapping=box[1]; u=undo{r.receipt}'
                )
                self.assertTrue(v['r'])
                self.assertTrue(v['u'])
                self.assertEqual(v['box'], [None, None, None])
                self.assertEqual(v['applied'], list(range(80)))
                self.assertEqual(v['mapping'], {'message': 'preserved', 'nested': [1, 2, 3]})
                self.assertEqual(v['view'][1], v['mapping'])
                self.assertEqual(v['escaped'], 40)


    def test_shared_debits_and_credits_are_conflicts_not_deduplicated_operations(self):
        for first, second in ((0, 2), (2, 0)):
            for debit in (False, True):
                with self.subTest(first=first, debit=debit):
                    a, b = ((1, first), (1, second)) if debit else ((first, 1), (second, 1))
                    _, v = self.evaluate(
                        'balances=[100,100,100]; '
                        f'a=edit balances; balances[{a[0]}]-=10; balances[{a[1]}]+=10; end; '
                        f'b=edit balances; balances[{b[0]}]-=10; balances[{b[1]}]+=10; end; '
                        'issues=conflicts{a,b}; failed=edit balances; merged=a+b; end; '
                        'r=apply{failed}; continued=1'
                    )
                    self.assertIn('read_write', {row.fields['kind'] for row in v['issues']})
                    self.assertFalse(v['failed'])
                    self.assertFalse(v['r'])
                    self.assertEqual(v['balances'], [100, 100, 100])
                    self.assertEqual(v['continued'], 1)

    def test_independent_identical_increments_have_distinct_origins(self):
        for statement in ('a[0]+=10', 'a[0]=a[0]+10', 'a[0]+=0'):
            with self.subTest(statement=statement):
                _, v = self.evaluate(
                    f'a=[100]; x=edit a; {statement}; end; y=edit a; {statement}; end; '
                    'different=x!=y; issues=conflicts{x,y}; self_issues=conflicts{x,x}; '
                    'identity=(x+x)==x; r=apply{x+x}'
                )
                self.assertTrue(v['different'])
                self.assertTrue(v['issues'])
                self.assertEqual(v['self_issues'], [])
                self.assertTrue(v['identity'])
                self.assertTrue(v['r'])
                self.assertEqual(v['a'], [100 if statement == 'a[0]+=0' else 110])

    def test_identical_blind_writes_do_not_hide_control_flow_dependencies(self):
        _, v = self.evaluate(
            'data P [x,y]; p=P{0,0}; a=edit p; p.x=1; end; '
            'b=edit p; if p.x==0; p.y=7; end; p.x=1; end; issues=conflicts{a,b}'
        )
        self.assertTrue(v['issues'])
        self.assertEqual(v['p'].fields, {'x': 0, 'y': 0})

    def test_ordered_shared_credit_preserves_total_and_checked_undo(self):
        _, v = self.evaluate(
            'a=[100,100,100]; x=edit a; a[0]-=10; a[1]+=10; end; '
            'y=edit x; a[2]-=10; a[1]+=10; end; '
            'r=apply{compose{x,y}}; actual=array{a}; u=undo{r.receipt}'
        )
        self.assertEqual(v['actual'], [90, 120, 90])
        self.assertEqual(sum(v['actual']), 300)
        self.assertTrue(v['u'])
        self.assertEqual(v['a'], [100, 100, 100])

    def test_shared_ordered_subplans_can_be_reused_in_parallel(self):
        _, v = self.evaluate(
            'data P [x,y,z]; p=P{0,0,0}; x=edit p; p.x+=1; end; '
            'y=edit x; p.y=p.x+2; end; ordered=compose{x,y}; '
            'z=edit p; p.z+=3; end; combined=(ordered+z)+ordered; '
            'same=combined==(ordered+z); included=ordered<=combined; '
            'issues=conflicts{combined,ordered}; r=apply{combined}'
        )
        self.assertTrue(v['same'])
        self.assertTrue(v['included'])
        self.assertEqual(v['issues'], [])
        self.assertTrue(v['r'])
        self.assertEqual(v['p'].fields, {'x': 1, 'y': 3, 'z': 3})

    def test_independent_inverse_attempts_do_not_hide_overlapping_reads(self):
        _, v = self.evaluate(
            'a=[1]; e=edit a; a[0]+=1; end; r=apply{e}; '
            'x=inverse{r.receipt}; y=inverse{r.receipt}; '
            'issues=conflicts{x,y}; identity=(x+x)==x; u=apply{x+x}'
        )
        self.assertTrue(v['issues'])
        self.assertTrue(v['identity'])
        self.assertTrue(v['u'])
        self.assertEqual(v['a'], [1])

    def test_subtracted_readonly_origins_cannot_launder_independent_increments(self):
        _, v = self.evaluate(
            'a=[100]; x=edit a; a[0]+=10; end; y=edit a; a[0]+=10; end; '
            'gx=x-x; gy=y-y; left=compose{gx,y}; right=compose{gy,x}; '
            'issues=conflicts{left,right}; e=edit a; candidate=left+right; end; r=apply{e}'
        )
        self.assertTrue(v['issues'])
        self.assertFalse(v['e'])
        self.assertFalse(v['r'])
        self.assertEqual(v['a'], [100])

    def test_origin_metadata_is_private_and_does_not_retain_predecessor_plans(self):
        import weakref

        evaluator, v = self.evaluate(
            'a=[0,0]; x=edit a; a[0]+=1; end; y=edit a; a[1]+=1; end; '
            'combined=x+y; e=edit a; probe=combined.origins; end'
        )
        self.assert_failed(evaluator)
        refs = [weakref.ref(v[name]) for name in ('x', 'y')]
        del v['x'], v['y']
        gc.collect()
        self.assertTrue(all(ref() is None for ref in refs))
        result = evaluator._apply_edit(v['combined'], evaluator.roots[-1].meta_data)
        self.assertTrue(result)
        self.assertEqual(v['a'], [1, 1])

    def test_readonly_origin_accumulation_is_bounded(self):
        evaluator, v = self.evaluate(
            'a=[]; x=edit a; end; y=edit a; end; z=edit a; end'
        )
        metadata = evaluator.roots[-1].meta_data
        with patch.object(Evaluator, 'MAX_EDIT_ITEMS', 5):
            combined = evaluator._combine_edits(v['x'], v['y'], metadata)
            with self.assertRaisesRegex(ValueError, 'provenance limit'):
                evaluator._combine_edits(combined, v['z'], metadata)
        self.assertEqual(v['a'], [])

    def test_commit_interruptions_restore_all_container_kinds_and_revisions(self):
        from bang.runtime.evaluator_nodes import EditAnchor

        for exception in (RuntimeError, KeyboardInterrupt):
            for phase, count in (('objects', 4), ('revisions', 16)):
                for stop in range(1, count + 1):
                    with self.subTest(exception=exception.__name__, phase=phase, stop=stop):
                        evaluator, v = self.evaluate(
                            'data P [x]; p=P{1}; a=[2]; d=dict{"x",3}; binding=4; '
                            'e=edit p,a,d,binding; p.x=11; a[0]=12; d["x"]=13; '
                            'binding=14; end'
                        )
                        change = v['e']
                        stamps = {anchor: anchor.stamps() for anchor, _ in change.writes}
                        commit, setter, calls = evaluator._commit_edit_object, EditAnchor.__setattr__, 0

                        def interrupted_commit(anchor, state):
                            nonlocal calls
                            commit(anchor, state)
                            calls += 1
                            if calls == stop:
                                raise exception('injected commit interruption')

                        def interrupted_setter(anchor, name, value):
                            nonlocal calls
                            setter(anchor, name, value)
                            if anchor in stamps and name in ('epoch', 'shape', 'versions', 'slots'):
                                calls += 1
                                if calls == stop:
                                    raise exception('injected revision interruption')

                        interruption = (
                            patch.object(evaluator, '_commit_edit_object', interrupted_commit)
                            if phase == 'objects' else
                            patch.object(EditAnchor, '__setattr__', interrupted_setter)
                        )
                        with interruption, self.assertRaises(exception):
                            evaluator._apply_edit(change, evaluator.roots[-1].meta_data)
                        self.assertEqual((v['p'].fields, v['a'], v['d'], v['binding']),
                                         ({'x': 1}, [2], {'x': 3}, 4))
                        self.assertEqual({anchor: anchor.stamps() for anchor in stamps}, stamps)
                        self.assertTrue(evaluator._apply_edit(change, evaluator.roots[-1].meta_data))

    def test_generated_parallel_merges_match_both_serial_orders_4000_cases(self):
        # The oracle executes ordinary Python operations. It knows nothing about
        # edit footprints, origins, logical revisions, or the merge algorithm.
        rng = random.Random(310419)

        def operation():
            return rng.randrange(6), rng.randrange(4), rng.randrange(4), rng.randrange(-3, 6)

        def render(steps, name):
            code = []
            for kind, i, j, n in steps:
                left, right = f'{name}[{i}]', f'{name}[{j}]'
                code.append((
                    f'{left}={n}', f'{left}+={n}', f'{left}*={n}',
                    f'{left}={right}+({n})',
                    f'if {right}>0; {left}+=1; else; {left}-=1; end',
                    f'[{left},{right}]=[{right},{left}]',
                )[kind])
            return '; '.join(code)

        def execute(initial, steps):
            values = list(initial)
            for kind, i, j, n in steps:
                if kind == 0:
                    values[i] = n
                elif kind == 1:
                    values[i] += n
                elif kind == 2:
                    values[i] *= n
                elif kind == 3:
                    values[i] = values[j] + n
                elif kind == 4:
                    values[i] += 1 if values[j] > 0 else -1
                else:
                    values[i], values[j] = values[j], values[i]
            return values

        accepted = rejected = 0
        for trial in range(4000):
            start = [rng.randrange(-5, 9) for _ in range(4)]
            left = [operation() for _ in range(rng.randrange(1, 4))]
            right = [operation() for _ in range(rng.randrange(1, 4))]
            definitions = ''
            first, second = render(left, 'a'), render(right, 'alias')
            if trial % 3 == 0:
                definitions = (f'fn change_left {{xs}}; {render(left, "xs")}; end; '
                               f'fn change_right {{xs}}; {render(right, "xs")}; end; ')
                first, second = 'change_left{a}', 'change_right{alias}'
            with self.subTest(trial=trial, start=start, left=left, right=right):
                _, v = self.evaluate(
                    f'a={start}; alias=a; {definitions}'
                    f'x=edit a; {first}; end; y=edit a; {second}; end; '
                    'issues=conflicts{x,y}; backwards=conflicts{y,x}; '
                    'initial=array{a}; identity=(x+x)==x; self_issues=conflicts{x,x}; '
                    'actual=[]; view=[]; r=none; u=none; commutes=false; '
                    'if !issues; merged=x+y; reverse=y+x; commutes=merged==reverse; '
                    'view=preview{merged}; r=apply{merged}; actual=array{a}; '
                    'u=undo{r.receipt}; end'
                )
                self.assertEqual(v['initial'], start)
                self.assertIs(v['alias'], v['a'])
                self.assertTrue(v['identity'])
                self.assertEqual(v['self_issues'], [])
                self.assertEqual(bool(v['issues']), bool(v['backwards']))
                if v['issues']:
                    rejected += 1
                else:
                    accepted += 1
                    ab = execute(execute(start, left), right)
                    ba = execute(execute(start, right), left)
                    self.assertEqual(v['actual'], ab)
                    self.assertEqual(v['actual'], ba)
                    self.assertEqual(v['view'], ab)
                    self.assertTrue(v['commutes'])
                    self.assertTrue(v['r'])
                    self.assertTrue(v['u'])
                self.assertEqual(v['a'], start)
        self.assertGreater(accepted, 100)
        self.assertGreater(rejected, 100)

    def test_generated_sequential_structural_chains_match_reference_1500_cases(self):
        rng = random.Random(813420)
        for trial in range(1500):
            initial = [rng.randrange(-5, 9) for _ in range(rng.randrange(1, 6))]
            expected, total, plans = list(initial), 0, []
            for stage, name in enumerate(('x', 'y', 'z')):
                kind, value = rng.randrange(6), rng.randrange(-5, 9)
                if kind < 2 and expected:
                    index = rng.randrange(len(expected))
                    if kind == 0:
                        body = f'box.values[{index}]={value}'
                        expected[index] = value
                    else:
                        body = f'box.values[{index}]+={value}'
                        expected[index] += value
                elif kind == 2:
                    body = f'box.values[len{{box.values}}:]=[{value}]'
                    expected.append(value)
                elif kind == 3 and expected:
                    body = 'box.values[-1:]=[]'
                    expected.pop()
                elif kind == 4:
                    expected = [rng.randrange(-5, 9) for _ in range(rng.randrange(5))]
                    body = f'box.values[:]={expected}'
                else:
                    body = 'box.total=sum{box.values}'
                    total = sum(expected)
                predecessor = 'box' if stage == 0 else ('x', 'y')[stage - 1]
                plans.append(f'{name}=edit {predecessor}; {body}; end')
            with self.subTest(trial=trial, plans=plans):
                _, v = self.evaluate(
                    f'data Box [values,total]; box=Box{{{initial},0}}; alias=box.values; '
                    + '; '.join(plans) + '; '
                    'left=compose{compose{x,y},z}; right=compose{x,compose{y,z}}; '
                    'same=left==right; identity=(left+left)==left; '
                    'r=apply{left}; actual=array{box.values}; total=box.total; '
                    'u=undo{r.receipt}; undone=array{box.values}; undone_total=box.total; '
                    'redo=undo{u.receipt}; repeated=array{box.values}; final=undo{redo.receipt}'
                )
                self.assertTrue(v['same'])
                self.assertTrue(v['identity'])
                self.assertTrue(v['r'])
                self.assertEqual(v['actual'], expected)
                self.assertEqual(v['total'], total)
                self.assertTrue(v['u'])
                self.assertEqual(v['undone'], initial)
                self.assertEqual(v['undone_total'], 0)
                self.assertTrue(v['redo'])
                self.assertTrue(v['final'])
                self.assertEqual(v['repeated'], expected)
                self.assertEqual(v['box'].fields, {'values': initial, 'total': 0})
                self.assertIs(v['alias'], v['box'].fields['values'])

    def test_generated_composition_retains_untouched_observations_1500_cases(self):
        rng = random.Random(962301)
        for trial in range(1500):
            size = rng.randrange(2, 9)
            initial = [rng.randrange(20) for _ in range(size)]
            changed, observed = rng.sample(range(size), 2)
            replacement, later = rng.randrange(30), initial[observed] + 100
            kind = trial % 3
            if kind == 0:
                setup, declaration = str(initial), ''
                first, sibling = f'box.values[{changed}]', f'box.values[{observed}]'
                read = 'sum{box.values}' if trial % 2 else 'str{box.values}'
            elif kind == 1:
                setup = 'dict{' + ','.join(f'{i},{v}' for i, v in enumerate(initial)) + '}'
                declaration = ''
                first, sibling = f'box.values[{changed}]', f'box.values[{observed}]'
                read = 'str{box.values}'
            else:
                declaration = 'data Fields [' + ','.join(f'f{i}' for i in range(size)) + ']; '
                setup = 'Fields{' + ','.join(map(str, initial)) + '}'
                first, sibling = f'box.values.f{changed}', f'box.values.f{observed}'
                read = 'str{box.values}'
            helper = 'fn summarize {value} return str{value}; ' if trial % 2 else ''
            if helper:
                read = 'summarize{box.values}'
            with self.subTest(trial=trial, kind=kind, changed=changed, observed=observed):
                _, v = self.evaluate(
                    declaration + f'data Box [values,total]; box=Box{{{setup},0}}; ' + helper
                    + f'x=edit box; {first}={replacement}; end; '
                    f'y=edit x; box.total={read}; end; combined=compose{{x,y}}; '
                    f'{sibling}={later}; r=apply{{combined}}'
                )
                self.assertFalse(v['r'])
                self.assertIsNone(v['r'].receipt)
                self.assertTrue(v['r'].issues)
                self.assertEqual(v['box'].fields['total'], 0)
                values = v['box'].fields['values']
                expected = list(initial)
                expected[observed] = later
                actual = list(values.fields.values()) if kind == 2 else (
                    list(values.values()) if kind == 1 else values
                )
                self.assertEqual(actual, expected)

    def test_generated_stale_aba_and_unrelated_writes_1000_cases(self):
        rng = random.Random(682310)
        for trial in range(1000):
            initial = [rng.randrange(20) for _ in range(4)]
            source, destination, unrelated = rng.sample(range(4), 3)
            aba = trial % 2 == 0
            mutation = (f'a[{source}]+=1; a[{source}]-=1' if aba else
                        f'a[{unrelated}]+=1')
            with self.subTest(trial=trial, aba=aba):
                _, v = self.evaluate(
                    f'a={initial}; e=edit a; a[{destination}]=a[{source}]+5; end; '
                    f'{mutation}; r=apply{{e}}'
                )
                self.assertEqual(bool(v['r']), not aba)
                expected = list(initial)
                if not aba:
                    expected[unrelated] += 1
                    expected[destination] = initial[source] + 5
                self.assertEqual(v['a'], expected)

    def test_generated_shared_subplans_and_subtraction_1000_cases(self):
        rng = random.Random(781521)
        for trial in range(1000):
            initial = [rng.randrange(-10, 11) for _ in range(3)]
            deltas = [rng.randrange(-5, 6) for _ in range(3)]
            statements = '; '.join(
                f'{name}=edit a; a[{i}]+={delta}; end'
                for i, (name, delta) in enumerate(zip(('x', 'y', 'z'), deltas))
            )
            with self.subTest(trial=trial):
                _, v = self.evaluate(
                    f'a={initial}; {statements}; '
                    'left=(x+y)+(x+z); right=x+(y+z); same=left==right; '
                    'included=x<=left && y<=left && z<=left; identity=(left+left)==left; '
                    'rest=left-x; restored=(rest+x)==left; '
                    'r=apply{left}; actual=array{a}; u=undo{r.receipt}'
                )
                self.assertTrue(v['same'])
                self.assertTrue(v['included'])
                self.assertTrue(v['identity'])
                self.assertTrue(v['restored'])
                self.assertTrue(v['r'])
                self.assertTrue(v['u'])
                self.assertEqual(v['actual'], [a + b for a, b in zip(initial, deltas)])
                self.assertEqual(v['a'], initial)

    def test_generated_failures_discard_all_writes_and_keep_first_error_1000_cases(self):
        rng = random.Random(713622)
        errors = ('1/0', 'a[99]=1', 'int{"bad"}', 'outside[0]=8',
                  'read{}', 'sum{[1,"bad"]}', 'apply{prior}', 'nested=edit a; end')
        for trial in range(1000):
            initial = [rng.randrange(30) for _ in range(3)]
            operation = errors[trial % len(errors)]
            with self.subTest(trial=trial, operation=operation):
                evaluator, v = self.evaluate(
                    f'a={initial}; outside=[0]; prior=edit a; a[0]=9; end; '
                    f'e=edit a; a[0]=101; a[1]=102; {operation}; a[2]=103; end; '
                    'r=apply{e}; sticky=e+prior; successor=edit e; 2/0; end; continued=1'
                )
                self.assert_failed(evaluator)
                self.assertFalse(v['r'])
                self.assertIs(v['r'].error, v['e'].error)
                self.assertIs(v['sticky'].error, v['e'].error)
                self.assertIs(v['successor'].error, v['e'].error)
                self.assertEqual(v['a'], initial)
                self.assertEqual(v['outside'], [0])
                self.assertEqual(v['continued'], 1)

    def test_generated_algebra_cannot_hide_shared_credits_1000_cases(self):
        rng = random.Random(813852)
        wrappers = ('{p}', 'compose{{{p}-{p},{p}}}', 'compose{{{q}-{q},{p}}}',
                    '(({p}+noise)-noise)',
                    'compose{{({q}+noise)-({q}+noise),{p}}}')
        for trial in range(1000):
            initial = [rng.randrange(100, 1000) for _ in range(4)]
            amount = rng.randrange(1, 30)
            first = wrappers[rng.randrange(len(wrappers))].format(p='x', q='y')
            second = wrappers[rng.randrange(len(wrappers))].format(p='y', q='x')
            with self.subTest(trial=trial, first=first, second=second):
                _, v = self.evaluate(
                    f'a={initial}; x=edit a; a[0]-={amount}; a[1]+={amount}; end; '
                    f'y=edit a; a[2]-={amount}; a[1]+={amount}; end; '
                    f'noise=edit a; a[3]+={rng.randrange(1, 8)}; end; '
                    f'left={first}; right={second}; '
                    'issues=conflicts{left,right}; failed=edit a; combined=left+right; end; '
                    'r=apply{failed}'
                )
                self.assertTrue(v['left'])
                self.assertTrue(v['right'])
                self.assertTrue(v['issues'])
                self.assertFalse(v['failed'])
                self.assertFalse(v['r'])
                self.assertEqual(v['a'], initial)


class DistinctValueTests(unittest.TestCase):
    def evaluate(self, code, *, analyze=True):
        evaluator = compile_program(code, analyze=analyze)
        evaluator.eval_program()
        self.assertEqual((len(evaluator.scope_stack), evaluator.func_depth, evaluator.loop_depth),
                         (1, 0, 0))
        self.assertIsNone(evaluator._edit_context)
        return evaluator.scope_stack[0]

    def test_none_and_error_equality_matrix(self):
        for analyze in (True, False):
            with self.subTest(analyze=analyze):
                v = self.evaluate(
                    'values=[none,error,error{"A"},error{"B"},0,1,false,true,""]; '
                    'matrix=[]; for a values; row=[]; for b values; row+=[a==b]; end; '
                    'matrix+=[row]; end; unequal=none!=0 && none!=false && none!=error',
                    analyze=analyze,
                )
                groups = [0, 1, 1, 1, 2, 3, 2, 3, 4]
                self.assertEqual(v['matrix'], [[a == b for b in groups] for a in groups])
                self.assertTrue(v['unequal'])

    def test_no_value_results_are_none_and_numeric_zero_survives(self):
        v = self.evaluate(
            'fn nothing {}; end; data Box [value]; box=Box{}; '
            'a=nothing{}; b=box.value; c=get{dict{},"missing"}; d=assert{true}; '
            'e=print{"",end=""}; zero=0; length=len{[]}; total=sum{[]}; '
            'minimum=min{[],default=none}; maximum=max{[],default=none}'
        )
        for name in ('a', 'b', 'c', 'd', 'e', 'minimum', 'maximum'):
            self.assertIsNone(v[name], name)
        for name in ('zero', 'length', 'total'):
            self.assertIs(type(v[name]), int)
            self.assertEqual(v[name], 0)

    def test_none_is_a_supplied_argument_not_an_omitted_argument(self):
        v = self.evaluate(
            'n=[0]; fn fallback {}; n[0]+=1; return 7; end; '
            'fn choose {value=fallback{}} return value; '
            'a=choose{none}; b=choose{value=none}; before=n[0]; c=choose{}; '
            'fn required {value} return value; d=required{none}; '
            'found=get{dict{"key",none},"key",default=8}; '
            'initial=reduce{[],fn {a,b} return a+b,initial=none}'
        )
        for name in ('a', 'b', 'd', 'found', 'initial'):
            self.assertIsNone(v[name], name)
        self.assertEqual((v['before'], v['n'][0], v['c']), (0, 1, 7))

    def test_none_rejects_numeric_operations_indexes_bounds_and_flags(self):
        for expression in (
            'none+1', '1-none', 'none*2', 'none/2', '-none', '+none',
            '[1][none]', '"x"[none]', '[1][none:]', '[1][:none]', '[1][::none]',
            'range{none}', 'enumerate{[],start=none}', 'int{none}', 'float{none}',
            'sort{[],reverse=none}',
        ):
            for analyze in (True, False):
                with self.subTest(expression=expression, analyze=analyze):
                    with self.assertRaises((SemanticError, EvaluatorError)):
                        self.evaluate(expression, analyze=analyze)

    def test_none_is_falsy_and_error_values_survive_fallbacks(self):
        v = self.evaluate(
            'n=[0]; fn mark {}; n[0]+=1; return 7; end; '
            'a=none && mark{}; b=none || mark{}; failure=error{"keep"}; '
            'c=failure || mark{}; absent=!none; if none; n=99; end'
        )
        self.assertIsNone(v['a'])
        self.assertEqual((v['n'][0], v['b'], v['absent']), (1, 7, True))
        self.assertIs(v['c'], v['failure'])

    def test_users_can_construct_return_and_compare_errors(self):
        v = self.evaluate(
            'fn check {value}; if value<0; return error{message="negative"}; end; '
            'if value==0; return none; end; return value; end; '
            'a=check{-1}; b=check{0}; c=check{2}; selected=""; '
            'if a==error; selected=a.message; end; '
            'different=error{"different"}; same=a==different; '
            'k=a.kind; line=a.line; generic=error.message; empty=error{}'
        )
        self.assertEqual(v['selected'], 'negative')
        self.assertIsNone(v['b'])
        self.assertEqual(v['c'], 2)
        self.assertTrue(v['same'])
        self.assertIsNot(v['a'], v['different'])
        self.assertEqual(v['different'].message, 'different')
        self.assertEqual((v['k'], v['generic'], v['empty'].message), ('user', '', ''))
        self.assertGreater(v['line'], 0)

    def test_error_constructor_aliases_and_callbacks_use_normal_binding(self):
        v = self.evaluate(
            'factory=error; a=factory{"A"}; b=factory{message="B"}; '
            'values=map{["C","D"],factory}; '
            'data Result [value,error,edit]; result=Result{none,a,none}; '
            'message=result.error.message; missing=result.value; untouched=result.edit'
        )
        self.assertEqual([v['a'].message, v['b'].message], ['A', 'B'])
        self.assertEqual([item.message for item in v['values']], ['C', 'D'])
        self.assertEqual(v['message'], 'A')
        self.assertIsNone(v['missing'])
        self.assertIsNone(v['untouched'])

    def test_invalid_error_construction_has_bang_diagnostics(self):
        for expression in ('error{none}', 'error{1}', 'error{"a","b"}',
                           'error{unknown="x"}', 'error{"a",message="b"}',
                           '(error{"data"}){"not a constructor"}'):
            for analyze in (True, False):
                with self.subTest(expression=expression, analyze=analyze):
                    with self.assertRaises((SemanticError, EvaluatorError)):
                        self.evaluate(expression, analyze=analyze)

    def test_errors_are_immutable_values_and_construction_does_not_throw(self):
        v = self.evaluate(
            'a=[none]; failure=error{"locked"}; proposal=edit a; '
            'a[0]=failure; end; r=apply{proposal}; '
            'attempt=edit a; failure.message="overwritten"; end'
        )
        self.assertTrue(v['proposal'])
        self.assertTrue(v['r'])
        self.assertIs(v['a'][0], v['failure'])
        self.assertEqual(v['failure'].message, 'locked')
        self.assertFalse(v['attempt'])
        self.assertIn('read-only', v['attempt'].error.message)

    def test_error_equality_is_consistent_inside_collections_and_hash_keys(self):
        v = self.evaluate(
            'a=error{"A"}; b=error{"B"}; '
            'arrays=[a,none]==[b,none]; membership=error in [a]; '
            'unique=set{[a,b,error,none,0,false]}; '
            'd=dict{a,1,b,2,none,3,0,4}; by_error=d[error]; by_none=d[none]; '
            'by_zero=d[false]; key_message=items{d}[0,0].message; '
            'counts_map=counts{[a,b,error,none,0,false]}; '
            'error_count=counts_map[error]; none_count=counts_map[none]; '
            'zero_count=counts_map[0]; '
            'folded=len{dict{set{[none,0]}}}'
        )
        self.assertTrue(v['arrays'])
        self.assertTrue(v['membership'])
        self.assertEqual((len(v['unique']), len(v['d'])), (3, 3))
        self.assertEqual((v['by_error'], v['by_none'], v['by_zero']), (2, 3, 4))
        self.assertEqual(v['key_message'], 'A')
        self.assertEqual((v['error_count'], v['none_count'], v['zero_count']), (3, 1, 2))
        self.assertEqual(v['folded'], 1)
        with self.assertRaises(EvaluatorError):
            self.evaluate('dict{error{"A"},1,error{"B"},2,strict=true}')

    def test_none_and_zero_keys_can_merge_as_independent_existing_locations(self):
        v = self.evaluate(
            'd=dict{none,0,0,0}; first=edit d; d[none]=1; end; '
            'second=edit d; d[0]=2; end; issues=conflicts{first,second}; '
            'r=apply{first+second}; before=first.before; after=first.after; '
            'rows=changes{first}'
        )
        self.assertEqual(v['issues'], [])
        self.assertTrue(v['r'])
        self.assertEqual(v['d'], {None: 1, 0: 2})
        self.assertEqual(v['before'], {None: 0, 0: 0})
        self.assertEqual(v['after'], {None: 1, 0: 0})
        self.assertEqual(v['rows'][0].fields['key'], 'none')

    def test_edits_can_replace_none_with_error_and_undo_it(self):
        v = self.evaluate(
            'value=none; proposal=edit value; value=error{"payload"}; end; '
            'r=apply{proposal}; message=value.message; '
            'valid=proposal.error==none && r.error==none; u=undo{r.receipt}; '
            'failed=edit value; 1/0; end; rejected=apply{failed}; '
            'checks=failed.error==error && rejected.error==error && rejected.receipt==none'
        )
        self.assertIsNone(v['value'])
        self.assertEqual(v['message'], 'payload')
        self.assertTrue(v['u'])
        self.assertTrue(v['valid'])
        self.assertTrue(v['checks'])
        self.assertIs(v['rejected'].error, v['failed'].error)

    def test_equal_error_status_does_not_allow_overwriting_plan_diagnostics(self):
        v = self.evaluate(
            'a=[0]; first=edit a; assert{false,message="first"}; end; '
            'second=edit a; assert{false,message="second"}; end; '
            'same_status=first.error==second.error; different_plans=first!=second; '
            'combined=first+second; successor=edit combined; a[0]=9; end'
        )
        self.assertTrue(v['same_status'])
        self.assertTrue(v['different_plans'])
        self.assertIs(v['combined'].error, v['first'].error)
        self.assertIs(v['successor'].error, v['first'].error)
        self.assertIn('first', v['successor'].error.message)
        self.assertEqual(v['a'], [0])

    def test_none_and_errors_print_in_bang_form(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.evaluate('print{none,error,error{"message"},[none,error],f"{none}|{error.message}"}')
        self.assertEqual(output.getvalue(), "none error error{'message'} [none, error] none|\n")

    def test_error_is_a_reserved_literal_and_retains_its_lexer_location(self):
        evaluator = compile_program('result=error{message="x"}; text=result.message', analyze=False)
        token = evaluator.roots[0].right_hand.root_expr.name.meta_data
        self.assertEqual((token.value, token.line, token.column_start), ('error', 1, 8))
        for code in ('error=1', 'none=1'):
            with self.subTest(code=code), self.assertRaises(Exception) as failure:
                compile_program(code)
            self.assertEqual(type(failure.exception).__name__, 'ParserError')


if __name__ == "__main__":
    unittest.main()
