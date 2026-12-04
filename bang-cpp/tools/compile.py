"""Compile Bang using the unmodified reference frontend; never evaluate user code."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import struct
import sys

sys.dont_write_bytecode = True
REFERENCE_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REFERENCE_ROOT))

from opcodes import OPS  # noqa: E402
from bang.lexing.lexer import Lexer, LexerError  # noqa: E402
from bang.parsing.expression_parser import ExpressionParser, ParserError  # noqa: E402
from bang.parsing.control_flow_parser import ControlFlowParser  # noqa: E402
from bang.parsing import parser_nodes as n  # noqa: E402
from bang.lexing import lexer_tokens as t  # noqa: E402
from bang.semantic.semantic_analysis import SemanticAnalysis, SemanticError  # noqa: E402
from bang.diagnostics import index_location, field_location  # noqa: E402
from bang.builtin_specs import SPECS  # noqa: E402


SYMBOLS = {value: symbol for symbol, value in t.SYMBOLS.items()}
SYMBOLS[t.T_UPLUS_ENUM_VAL] = '+u'
SYMBOLS[t.T_UMINUS_ENUM_VAL] = '-u'


class Compiler:
    def __init__(self, source, roots):
        self.module = {'format': 1, 'source': source.rstrip('\0'), 'names': [],
                       'constants': [], 'spans': [[1, 1, 2]], 'functions': [],
                       'calls': [], 'schemas': [], 'stages': [], 'slices': [],
                       'builtins': {k: dataclasses.asdict(v) for k, v in SPECS.items()}}
        self.names = {}
        self.constants = {}
        self.spans = {(1, 1, 2): 0}
        self.code = []
        self.scope_depth = 0
        self.loops = []
        self.make_unit(roots, name='<program>')

    def name(self, value):
        if value not in self.names:
            self.names[value] = len(self.module['names'])
            self.module['names'].append(value)
        return self.names[value]

    def const(self, value, kind=None):
        kind = kind or ('none' if value is None else
                        'int' if isinstance(value, (bool, int)) else
                        'float' if isinstance(value, float) else 'string')
        value = str(int(value)) if kind == 'int' else value
        key = kind, value
        if key not in self.constants:
            self.constants[key] = len(self.module['constants'])
            self.module['constants'].append([kind, value])
        return self.constants[key]

    def span(self, node):
        meta = getattr(node, 'meta_data', node)
        if meta is None:
            meta = getattr(getattr(node, 'root_expr', None), 'meta_data', None)
        key = (getattr(meta, 'line', 1), getattr(meta, 'column_start', 1),
               getattr(meta, 'column_end', 2))
        if key not in self.spans:
            self.spans[key] = len(self.module['spans'])
            self.module['spans'].append(list(key))
        return self.spans[key]

    def emit(self, opcode, operand=0, node=None):
        self.code.append([OPS[opcode], operand, self.span(node)])
        return len(self.code)-1

    def patch(self, index, value=None):
        self.code[index][1] = len(self.code) if value is None else value

    def make_unit(self, roots, *, node=None, name=None):
        index = len(self.module['functions'])
        params = None if node is None or node.parameters is None else [
            [self.name(p.name), p.default is not None] for p in node.parameters]
        unit = {'name': name if name is not None else node.name,
                'line': getattr(getattr(node, 'meta_data', None), 'line', 1),
                'params': params,
                'variadic': -1 if node is None or node.arg_list_name is None else self.name(node.arg_list_name),
                'code': []}
        self.module['functions'].append(unit)
        saved = self.code, self.scope_depth, self.loops
        self.code, self.scope_depth, self.loops = unit['code'], 0, []
        if node and node.parameters and any(p.default is not None for p in node.parameters):
            for p in node.parameters:
                self.emit('HAS_ARGUMENT', self.name(p.name), p)
                if p.default is not None:
                    jump = self.emit('SHORT_OR', node=p)
                    self.expr(p.default)
                    self.emit('INIT_PARAMETER', self.name(p.name), p)
                    self.patch(jump)
                self.emit('POP', node=p)
        for root in roots:
            self.statement(root)
        self.emit('CONST', self.const(None), node)
        self.emit('HALT' if index == 0 else 'RETURN', node=node)
        self.code, self.scope_depth, self.loops = saved
        return index

    def expr(self, node, *, binding_name=None, _entry=True, _wrapper=False, _direct=False):
        if isinstance(node, n.ExpressionNode):
            node = node.root_expr
        typ = type(node)
        leaf = typ in (n.IntegerLiteralNode, n.FloatLiteralNode, n.StringLiteralNode,
                       n.BooleanLiteralNode, n.NoneLiteralNode, n.ErrorLiteralNode, n.IdentifierNode)
        if not _direct:
            self.emit('TICK', 3 if _wrapper else (1 if not _entry or leaf else 2), node)
        if typ in (n.IntegerLiteralNode, n.FloatLiteralNode, n.StringLiteralNode, n.BooleanLiteralNode, n.NoneLiteralNode):
            value = None if typ is n.NoneLiteralNode else node.value
            if typ is n.BooleanLiteralNode:
                value = int(value)
            self.emit('CONST', self.const(value), node)
        elif typ is n.ErrorLiteralNode:
            self.emit('CONST', self.const('', 'error'), node)
        elif typ is n.IdentifierNode:
            self.emit('LOAD', self.name(node.value), node)
        elif typ is n.FunctionNode:
            i = self.make_unit(node.body.block, node=node, name=node.name or binding_name)
            self.emit('FUNCTION', i, node)
        elif typ is n.BinOpNode:
            self.expr(node.left, _entry=False)
            symbol = SYMBOLS[node.op]
            self.emit('TICK', 1, node)
            if symbol in ('&&', '||'):
                jump = self.emit('SHORT_AND' if symbol == '&&' else 'SHORT_OR', node=node)
                self.expr(node.right, _entry=False)
                self.patch(jump)
            else:
                self.emit('OBSERVE_TRUTH', node=node)
                self.expr(node.right, _entry=False)
                self.emit('TICK', 1, node)
                self.emit('BINARY', self.name(symbol), node)
        elif typ is n.UnaryOPNode:
            self.expr(node.operand, _entry=False)
            self.emit('TICK', 1, node)
            self.emit('UNARY', self.name(SYMBOLS[node.op]), node)
        elif typ is n.ArrayLiteralNode:
            for item in node.elements:
                self.expr(item, _entry=False)
            self.emit('TICK', 1, node)
            self.emit('ARRAY', len(node.elements), node)
        elif typ is n.SliceNode:
            mask = 0
            locations = []
            for i, part in enumerate((node.start, node.stop, node.step)):
                locations.append(self.span(part) if part is not None else self.span(node))
                if part is not None:
                    mask |= 1 << i
                    self.expr(part, _entry=False)
            self.emit('TICK', 1, node)
            descriptor = len(self.module['slices'])
            self.module['slices'].append([mask, *locations])
            self.emit('SLICE', descriptor, node)
        elif typ is n.IndexNode:
            self.expr(node.base, _entry=False)
            for i, selector in enumerate(node.index):
                self.emit('TICK', 1, node)
                self.expr(selector, _entry=False)
                self.emit('TICK', 1, node)
                self.emit('INDEX', i+1, index_location(node, i))
            self.emit('TICK', 1, node)
        elif typ is n.FieldAccessNode:
            self.expr(node.base, _entry=False)
            self.emit('TICK', 1, node)
            for i, field in enumerate(node.field):
                self.emit('FIELD', self.name(field), field_location(node, i))
        elif typ is n.CallNode:
            self.expr(node.name, _entry=False)
            self.emit('TICK', 1, node)
            for arg in node.args:
                self.expr(arg, _entry=False)
            self.emit('TICK', 1, node)
            desc = len(self.module['calls'])
            self.module['calls'].append([len(node.args), [
                -1 if key is None else self.name(key) for key in node.keyword_names]])
            self.emit('CALL', desc, node)
        elif typ is n.InterpolatedStringNode:
            self.emit('CONST', self.const(''), node)
            for part in node.parts:
                self.emit('TICK', 1, node)
                if isinstance(part, str):
                    self.emit('CONST', self.const(part), node)
                else:
                    self.expr(part, _entry=False)
                    self.emit('TICK', 1, node)
                    self.emit('FORMAT', node=part)
                self.emit('CONCAT', node=node)
            self.emit('TICK', 1, node)
        elif typ is n.EditNode:
            self.stage(node)
        else:
            raise ValueError(f'unsupported compiler expression {typ.__name__}')

    def place(self, target):
        if isinstance(target, n.ExpressionNode):
            target = target.root_expr
        if isinstance(target, n.IdentifierNode):
            self.emit('PLACE_NAME', self.name(target.value), target)
        elif isinstance(target, n.IndexNode):
            self.expr(target.base)
            for i, selector in enumerate(target.index):
                self.expr(selector)
                self.emit('PLACE_INDEX' if i == len(target.index)-1 else 'INDEX', i+1, index_location(target, i))
        elif isinstance(target, n.FieldAccessNode):
            self.expr(target.base)
            for i, field in enumerate(target.field):
                self.emit('PLACE_FIELD' if i == len(target.field)-1 else 'FIELD', self.name(field), field_location(target, i))
        else:
            raise ValueError(f'invalid assignment target {type(target).__name__}')

    def store(self, target, op='=', location=None):
        if isinstance(target, n.ExpressionNode):
            target = target.root_expr
        location = location or target
        if isinstance(target, n.ArrayLiteralNode):
            # Access successive RHS items at write time: preceding stores may mutate it.
            self.emit('UNPACK', len(target.elements), location or target)
            for i, item in enumerate(target.elements):
                self.emit('DUP', node=target)
                self.emit('CONST', self.const(i), target)
                self.emit('INDEX', 1, target)
                self.store(item, op, location)
            self.emit('POP', node=target)
        elif isinstance(target, n.IdentifierNode) and op == '=':
            self.emit('STORE', self.name(target.value), target)
        else:
            self.place(target)
            if op != '=':
                self.emit('READ_PLACE', 1, target)
                self.emit('BINARY', self.name(op[:-1]), location or target)
            self.emit('WRITE_PLACE', node=target)

    def assignment(self, target, op, rhs, location):
        symbol = SYMBOLS[op]
        if symbol != '=' and not isinstance(target, n.ArrayLiteralNode):
            self.place(target)
            self.emit('READ_PLACE', node=target)
            self.expr(rhs)
            self.emit('BINARY', self.name(symbol[:-1]), location)
            self.emit('WRITE_PLACE', node=location)
        else:
            value = rhs.root_expr if isinstance(rhs, n.ExpressionNode) else rhs
            if isinstance(value, n.EditNode):
                self.stage(value)
            else:
                self.expr(rhs, binding_name=target.value if isinstance(target, n.IdentifierNode) else None,
                          _direct=isinstance(target, n.IdentifierNode) and isinstance(value, n.FunctionNode))
            self.store(target, symbol, location)

    def stage(self, node):
        desc = len(self.module['stages'])
        spec = {'end': 0, 'roots': len(node.roots)}
        self.module['stages'].append(spec)
        self.emit('STAGE_BEGIN', desc, node)
        for root in node.roots:
            bare = root.root_expr
            if isinstance(bare, n.IdentifierNode):
                self.emit('STAGE_ROOT', self.name(bare.value)+1, bare)
            else:
                self.expr(root)
                self.emit('STAGE_ROOT', 0, bare)
        self.emit('STAGE_GRANT', node=node)
        saved_loops, self.loops = self.loops, []
        self.scope_depth += 1
        for item in node.body.block:
            self.statement(item)
        self.scope_depth -= 1
        self.loops = saved_loops
        self.emit('STAGE_END', node=node)
        spec['end'] = len(self.code)

    def statement(self, node):
        typ = type(node)
        self.emit('TRACE', self.name(typ.__name__), node)
        self.emit('TICK', 1, node)
        if typ is n.BlockNode:
            for item in node.block:
                self.statement(item)
        elif typ is n.AssignmentNode:
            self.assignment(node.left_hand, node.op, node.right_hand, node)
        elif typ is n.FunctionNode:
            self.expr(node, _direct=True)
            self.emit('STORE', self.name(node.name), node)
        elif typ is n.DataClassNode:
            i = len(self.module['schemas'])
            self.module['schemas'].append([node.name, list(dict.fromkeys(node.fields))])
            self.emit('SCHEMA', i, node)
            self.emit('STORE', self.name(node.name), node)
        elif typ is n.IFNode:
            ends = []
            branches = [(node.condition, node.body)] + [(b.condition,b.body) for b in node.elif_branch.block]
            for condition, block in branches:
                self.expr(condition)
                skip = self.emit('FALSE_JUMP', node=node)
                self.emit('ENTER', node=node)
                self.scope_depth += 1
                for item in block.block:
                    self.statement(item)
                self.scope_depth -= 1
                self.emit('LEAVE', node=node)
                ends.append(self.emit('JUMP', node=node))
                self.patch(skip)
            for branch in node.else_branch.block:
                self.emit('ENTER', node=node)
                self.scope_depth += 1
                for item in branch.body.block:
                    self.statement(item)
                self.scope_depth -= 1
                self.emit('LEAVE', node=node)
            for jump in ends:
                self.patch(jump)
        elif typ in (n.ForNode, n.WhileNode):
            if typ is n.ForNode:
                self.expr(node.bound)
                self.emit('ITER_BEGIN', node=node)
            self.emit('ENTER', node=node)
            self.scope_depth += 1
            start = len(self.code)
            if typ is n.ForNode:
                done = self.emit('ITER_NEXT', node=node)
                self.store(node.variable)
            else:
                self.expr(node.condition)
                done = self.emit('FALSE_JUMP', node=node)
            loop = {'start':start, 'depth':self.scope_depth, 'breaks':[]}
            self.loops.append(loop)
            for item in node.body.block:
                self.statement(item)
            self.loops.pop()
            self.emit('JUMP', start, node)
            self.patch(done)
            for jump in loop['breaks']:
                self.patch(jump)
            self.emit('LEAVE', node=node)
            self.scope_depth -= 1
            if typ is n.ForNode:
                self.emit('ITER_END', node=node)
        elif typ in (n.BreakNode, n.ContinueNode):
            if not self.loops:
                self.emit('ESCAPE', 0 if typ is n.BreakNode else 1, node)
                return
            loop = self.loops[-1]
            for _ in range(self.scope_depth-loop['depth']):
                self.emit('LEAVE', node=node)
            if typ is n.BreakNode:
                loop['breaks'].append(self.emit('JUMP', node=node))
            else:
                self.emit('JUMP', loop['start'], node)
        elif typ is n.ReturnNode:
            self.emit('RETURN_CHECK', node=node)
            self.expr(node.expression)
            self.emit('RETURN', node=node)
        elif typ is n.EditNode:
            self.stage(node)
            if node.left_hand is not None:
                self.store(node.left_hand, SYMBOLS[node.op], node)
            else:
                if node.return_result:
                    self.emit('RETURN_CHECK', 1, node)
                self.emit('RETURN' if node.return_result else 'POP', node=node)
        else:
            self.expr(node, _wrapper=isinstance(node, n.ExpressionNode))
            self.emit('POP', node=node)


def frontend(path, *, check=True, show_tokens=False, show_ast=False):
    lex = Lexer(str(path))
    tokens = lex.tokenizer()
    parser = ExpressionParser(tokens, lex.text)
    parser.split()
    if show_tokens:
        print(parser.post_split)
    parser.loading_into_algos()
    roots = ControlFlowParser(lex.text, parser.post_SYA).blockenize()
    if show_ast:
        print(roots)
    if check:
        SemanticAnalysis(lex.text, roots).walk_program()
    return lex.text, roots


def compile_file(path, output, **kwargs):
    source, roots = frontend(path, **kwargs)
    module = Compiler(source, roots).module
    data = json.dumps(module, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + '.tmp')
    temporary.write_bytes(b'BANGBC01' + struct.pack('<Q', len(data)) + data)
    os.replace(temporary, output)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    parser.add_argument('--no-check', action='store_true', help='compatibility tests only')
    args = parser.parse_args()
    try:
        compile_file(args.source, args.output, check=not args.no_check)
    except (OSError, LexerError) as error:
        print(error, file=sys.stderr)
        return 1
    except ParserError as error:
        print(error, file=sys.stderr)
        return 2
    except SemanticError as error:
        print(error, file=sys.stderr)
        return 3
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

