# after this pass, all of the user code will be interpreted through python.
# the user code will be evaluated until a runtime
# error or until the end of the code
# all we are doing here is simulating until one of these things happen

# this file shares many simalarities with our semantic
# analyzer because in both we're essentially just
# tree-walking; in the semantic analyzer we are tree
# walking for types, and in this we are tree walking for runtime values
import operator
from copy import deepcopy
from math import isfinite
from types import GeneratorType
from weakref import WeakValueDictionary

from bang.builtin_specs import bind_builtin
from bang.calling import bind_arguments
from bang.diagnostics import (
    expression_location,
    field_error_message,
    field_location,
    index_error_message,
    index_location,
    operator_message,
    render_error,
    type_name,
)
from bang.lexing.lexer_tokens import (
    T_AND_ENUM_VAL,
    T_ASSIGN_ENUM_VAL,
    T_ASTERISK_ASSIGN_ENUM_VAL,
    T_ASTERISK_ENUM_VAL,
    T_BOOL_ENUM_VAL,
    T_BREAK_ENUM_VAL,
    T_COMMA_ENUM_VAL,
    T_CONTINUE_ENUM_VAL,
    T_DATA_ENUM_VAL,
    T_DOT_ENUM_VAL,
    T_DSLASH_ENUM_VAL,
    T_ELIF_ENUM_VAL,
    T_ELSE_ENUM_VAL,
    T_END_ENUM_VAL,
    T_EQ_ENUM_VAL,
    T_EXPO_ENUM_VAL,
    T_FLOAT_ENUM_VAL,
    T_FN_ENUM_VAL,
    T_FOR_ENUM_VAL,
    T_GT_ENUM_VAL,
    T_GTEQ_ENUM_VAL,
    T_IDENT_ENUM_VAL,
    T_IF_ENUM_VAL,
    T_IN_ENUM_VAL,
    T_INT_ENUM_VAL,
    T_LBRACE_ENUM_VAL,
    T_LBRACKET_ENUM_VAL,
    T_LEQ_ENUM_VAL,
    T_LPAREN_ENUM_VAL,
    T_LT_ENUM_VAL,
    T_MINUS_ASSIGN_ENUM_VAL,
    T_MINUS_ENUM_VAL,
    T_MODULO_ASSIGN_ENUM_VAL,
    T_MODULO_ENUM_VAL,
    T_NEGATE_ENUM_VAL,
    T_NEQ_ENUM_VAL,
    T_NONE_ENUM_VAL,
    T_OR_ENUM_VAL,
    T_PLUS_ASSIGN_ENUM_VAL,
    T_PLUS_ENUM_VAL,
    T_RBRACE_ENUM_VAL,
    T_RBRACKET_ENUM_VAL,
    T_RETURN_ENUM_VAL,
    T_RPAREN_ENUM_VAL,
    T_SEMICOLON_ENUM_VAL,
    T_SLASH_ASSIGN_ENUM_VAL,
    T_SLASH_ENUM_VAL,
    T_STRING_ENUM_VAL,
    T_UMINUS_ENUM_VAL,
    T_UPLUS_ENUM_VAL,
    T_WHILE_ENUM_VAL,
)
from bang.parsing.parser_nodes import (
    ARRAY_LITERAL_NODE_CLASS,
    ASSIGNMENT_NODE_CLASS,
    BIN_OP_NODE_CLASS,
    BLOCK_NODE_CLASS,
    BOOLEAN_LITERAL_NODE_CLASS,
    BREAK_NODE_CLASS,
    CALL_NODE_CLASS,
    CONTINUE_NODE_CLASS,
    DATA_CLASS_NODE_CLASS,
    EDIT_NODE_CLASS,
    ERROR_LITERAL_NODE_CLASS,
    EXPRESSION_NODE_CLASS,
    FIELD_ACCESS_NODE_CLASS,
    FLOAT_LITERAL_NODE_CLASS,
    FOR_NODE_CLASS,
    FUNCTION_NODE_CLASS,
    IDENTIFIER_NODE_CLASS,
    IF_NODE_CLASS,
    INDEX_NODE_CLASS,
    INTEGER_LITERAL_NODE_CLASS,
    INTERPOLATED_STRING_NODE_CLASS,
    NONE_LITERAL_NODE_CLASS,
    RETURN_NODE_CLASS,
    SLICE_NODE_CLASS,
    STRING_LITERAL_NODE_CLASS,
    UNARY_OP_NODE_CLASS,
    WHILE_NODE_CLASS,
)
from bang.runtime.builtins import build_builtins, runtime_kind
from bang.runtime.evaluator_nodes import (
    ERROR_VALUE,
    EDIT_ABSENT,
    EDIT_SHAPE,
    EDIT_WHOLE,
    RUN_TIME_BUILTIN,
    RUN_TIME_DATACLASS,
    RUN_TIME_FUNCTION,
    RUN_TIME_INSTANCE,
    EditAnchor,
    EditContext,
    EditGraph,
    EditRevision,
    EditScope,
    RuntimeEdit,
    RuntimeEditError,
    RuntimeEditReceipt,
    RuntimeEditResult,
    edit_kind,
    edit_label,
    edit_same,
    format_value,
)

_MISSING = object()
_NUMBER_OPERATORS = {
    T_PLUS_ENUM_VAL: operator.add,
    T_MINUS_ENUM_VAL: operator.sub,
    T_ASTERISK_ENUM_VAL: operator.mul,
    T_SLASH_ENUM_VAL: operator.truediv,
    T_DSLASH_ENUM_VAL: operator.floordiv,
    T_MODULO_ENUM_VAL: operator.mod,
    T_EXPO_ENUM_VAL: operator.pow,
    T_LT_ENUM_VAL: operator.lt,
    T_LEQ_ENUM_VAL: operator.le,
    T_GT_ENUM_VAL: operator.gt,
    T_GTEQ_ENUM_VAL: operator.ge,
    T_EQ_ENUM_VAL: operator.eq,
    T_NEQ_ENUM_VAL: operator.ne,
}
_NUMBER_TYPES = (int, float, bool)


def _run_steps(frame):
    frames = [frame]
    value = None
    error = None
    try:
        while frames:
            current = frames[-1]
            try:
                if error is None:
                    child = current.send(value)
                else:
                    pending = error
                    error = None
                    child = current.throw(pending)
                value = None
            except StopIteration as result:
                frames.pop()
                value = result.value
            except BaseException as failure:
                frames.pop()
                error = failure
            else:
                if isinstance(child, GeneratorType):
                    frames.append(child)
                else:
                    value = child
        if error is not None:
            raise error
        return value
    finally:
        # Closing suspended frames also runs scope cleanup on interruption.
        for current in reversed(frames):
            current.close()


class EvaluatorError(Exception):
    def __init__(self, text, msg, row, start, end):
        self.text = text
        self.msg = msg
        self.row = row
        self.start = start
        self.end = end

        super().__init__(self._format())

    def _get_real_error_line(self):
        lines = self.text.rstrip("\0").splitlines()
        # Row is 1-based in tokens, so -1 for index
        if 0 <= self.row - 1 < len(lines):
            return lines[self.row - 1]
        return ""

    def _format(self):
        return render_error("EvaluatorError", self.text, self.msg, self.row, self.start, self.end)

    def __str__(self) -> str:
        return self._format()

    __repr__ = __str__


# when we encounter a break, return, etc we
# need to propogate this across potentially every function
# we have; so instead of returning
# "break_signal" and adding custom
# logic to each one, which increases the complexity and
# decreases readability, we create
# private exceptions that allow us to control exactly where each signal
# propogates to


class _ReturnSignal(Exception):
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value  # carry the result


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


# from our semantic analysis, we don't have to really change anything.
# we are going to go to our leaf functions (the functions where any given dispatch could end)
# and we will return values instead of types. In the control flow statements, we will also add
# basic things that allow for simulation such as a for loop


class Evaluator:
    MAX_CALL_DEPTH = 1024
    MAX_EDIT_OBJECTS = 10000
    MAX_EDIT_ITEMS = 100000
    MAX_EDIT_WRITES = 10000
    MAX_EDIT_STEPS = 1000000

    T_PLUS_ENUM_VAL = T_PLUS_ENUM_VAL  # +
    T_MINUS_ENUM_VAL = T_MINUS_ENUM_VAL  # -
    T_ASTERISK_ENUM_VAL = T_ASTERISK_ENUM_VAL  # *
    T_SLASH_ENUM_VAL = T_SLASH_ENUM_VAL  # /
    T_MODULO_ENUM_VAL = T_MODULO_ENUM_VAL  # %
    T_MODULO_ASSIGN_ENUM_VAL = T_MODULO_ASSIGN_ENUM_VAL  # %=
    T_ASSIGN_ENUM_VAL = T_ASSIGN_ENUM_VAL  # =
    T_NEGATE_ENUM_VAL = T_NEGATE_ENUM_VAL  # !

    # these unary tokens will not be
    # created in the lexer, but will
    # we useful for elegantly remapping
    # expressions into their unambiguous
    # versions, with unary support
    T_UPLUS_ENUM_VAL = T_UPLUS_ENUM_VAL  # +1, +1.2
    T_UMINUS_ENUM_VAL = T_UMINUS_ENUM_VAL  # -1, -2.2

    # Grouping & Punctuation
    T_LPAREN_ENUM_VAL = T_LPAREN_ENUM_VAL  # (
    T_RPAREN_ENUM_VAL = T_RPAREN_ENUM_VAL  # )
    T_LBRACE_ENUM_VAL = T_LBRACE_ENUM_VAL  # {
    T_RBRACE_ENUM_VAL = T_RBRACE_ENUM_VAL  # }
    T_LBRACKET_ENUM_VAL = T_LBRACKET_ENUM_VAL  # [
    T_RBRACKET_ENUM_VAL = T_RBRACKET_ENUM_VAL  # ]
    T_COMMA_ENUM_VAL = T_COMMA_ENUM_VAL  # ,
    T_SEMICOLON_ENUM_VAL = T_SEMICOLON_ENUM_VAL  # ;
    T_DOT_ENUM_VAL = T_DOT_ENUM_VAL  # .

    # Double-character tokens
    T_PLUS_ASSIGN_ENUM_VAL = T_PLUS_ASSIGN_ENUM_VAL
    T_MINUS_ASSIGN_ENUM_VAL = T_MINUS_ASSIGN_ENUM_VAL
    T_ASTERISK_ASSIGN_ENUM_VAL = T_ASTERISK_ASSIGN_ENUM_VAL
    T_SLASH_ASSIGN_ENUM_VAL = T_SLASH_ASSIGN_ENUM_VAL

    T_EQ_ENUM_VAL = T_EQ_ENUM_VAL
    T_NEQ_ENUM_VAL = T_NEQ_ENUM_VAL
    T_LT_ENUM_VAL = T_LT_ENUM_VAL
    T_LEQ_ENUM_VAL = T_LEQ_ENUM_VAL
    T_GT_ENUM_VAL = T_GT_ENUM_VAL
    T_GTEQ_ENUM_VAL = T_GTEQ_ENUM_VAL
    T_DSLASH_ENUM_VAL = T_DSLASH_ENUM_VAL
    T_EXPO_ENUM_VAL = T_EXPO_ENUM_VAL
    T_AND_ENUM_VAL = T_AND_ENUM_VAL
    T_OR_ENUM_VAL = T_OR_ENUM_VAL

    # Literals
    T_NONE_ENUM_VAL = T_NONE_ENUM_VAL
    T_INT_ENUM_VAL = T_INT_ENUM_VAL
    T_FLOAT_ENUM_VAL = T_FLOAT_ENUM_VAL
    T_BOOL_ENUM_VAL = T_BOOL_ENUM_VAL
    T_STRING_ENUM_VAL = T_STRING_ENUM_VAL
    T_IDENT_ENUM_VAL = T_IDENT_ENUM_VAL

    # Keywords
    T_IF_ENUM_VAL = T_IF_ENUM_VAL
    T_ELIF_ENUM_VAL = T_ELIF_ENUM_VAL
    T_ELSE_ENUM_VAL = T_ELSE_ENUM_VAL
    T_FOR_ENUM_VAL = T_FOR_ENUM_VAL
    T_WHILE_ENUM_VAL = T_WHILE_ENUM_VAL
    T_BREAK_ENUM_VAL = T_BREAK_ENUM_VAL
    T_CONTINUE_ENUM_VAL = T_CONTINUE_ENUM_VAL
    T_RETURN_ENUM_VAL = T_RETURN_ENUM_VAL
    T_END_ENUM_VAL = T_END_ENUM_VAL
    T_FN_ENUM_VAL = T_FN_ENUM_VAL
    T_IN_ENUM_VAL = T_IN_ENUM_VAL
    T_DATA_ENUM_VAL = T_DATA_ENUM_VAL

    ARRAY_LITERAL_NODE_CLASS = ARRAY_LITERAL_NODE_CLASS
    ASSIGNMENT_NODE_CLASS = ASSIGNMENT_NODE_CLASS
    BIN_OP_NODE_CLASS = BIN_OP_NODE_CLASS
    BLOCK_NODE_CLASS = BLOCK_NODE_CLASS
    BOOLEAN_LITERAL_NODE_CLASS = BOOLEAN_LITERAL_NODE_CLASS
    BREAK_NODE_CLASS = BREAK_NODE_CLASS
    CALL_NODE_CLASS = CALL_NODE_CLASS
    CONTINUE_NODE_CLASS = CONTINUE_NODE_CLASS
    DATA_CLASS_NODE_CLASS = DATA_CLASS_NODE_CLASS
    EXPRESSION_NODE_CLASS = EXPRESSION_NODE_CLASS
    FIELD_ACCESS_NODE_CLASS = FIELD_ACCESS_NODE_CLASS
    FLOAT_LITERAL_NODE_CLASS = FLOAT_LITERAL_NODE_CLASS
    FOR_NODE_CLASS = FOR_NODE_CLASS
    FUNCTION_NODE_CLASS = FUNCTION_NODE_CLASS
    IDENTIFIER_NODE_CLASS = IDENTIFIER_NODE_CLASS
    IF_NODE_CLASS = IF_NODE_CLASS
    INDEX_NODE_CLASS = INDEX_NODE_CLASS
    INTEGER_LITERAL_NODE_CLASS = INTEGER_LITERAL_NODE_CLASS
    NONE_LITERAL_NODE_CLASS = NONE_LITERAL_NODE_CLASS
    RETURN_NODE_CLASS = RETURN_NODE_CLASS
    INTERPOLATED_STRING_NODE_CLASS = INTERPOLATED_STRING_NODE_CLASS
    SLICE_NODE_CLASS = SLICE_NODE_CLASS
    STRING_LITERAL_NODE_CLASS = STRING_LITERAL_NODE_CLASS
    UNARY_OP_NODE_CLASS = UNARY_OP_NODE_CLASS
    WHILE_NODE_CLASS = WHILE_NODE_CLASS

    RUN_TIME_DATACLASS = RUN_TIME_DATACLASS
    RUN_TIME_FUNCTION = RUN_TIME_FUNCTION
    RUN_TIME_INSTANCE = RUN_TIME_INSTANCE

    LITERALS = {
        INTEGER_LITERAL_NODE_CLASS: int,
        FLOAT_LITERAL_NODE_CLASS: float,
        STRING_LITERAL_NODE_CLASS: str,
        # Preserve numeric booleans while keeping absence a distinct value.
        BOOLEAN_LITERAL_NODE_CLASS: int,
        NONE_LITERAL_NODE_CLASS: lambda _: None,
        ERROR_LITERAL_NODE_CLASS: lambda _: ERROR_VALUE,
    }

    ARITH_OPS = {
        T_MODULO_ENUM_VAL,
        T_PLUS_ENUM_VAL,
        T_MINUS_ENUM_VAL,
        T_ASTERISK_ENUM_VAL,
        T_SLASH_ENUM_VAL,
        T_DSLASH_ENUM_VAL,
        T_EXPO_ENUM_VAL,
    }

    ARITH_ASSIGNMENTS = {
        T_MODULO_ASSIGN_ENUM_VAL,
        T_PLUS_ASSIGN_ENUM_VAL,
        T_MINUS_ASSIGN_ENUM_VAL,
        T_SLASH_ASSIGN_ENUM_VAL,
        T_ASTERISK_ASSIGN_ENUM_VAL,
    }

    ALLOWED_UNARY_OPS = {
        int,
    }

    ASSIGNMENT_TO_NORMAL_OPS = {
        T_MODULO_ASSIGN_ENUM_VAL: T_MODULO_ENUM_VAL,
        T_PLUS_ASSIGN_ENUM_VAL: T_PLUS_ENUM_VAL,
        T_MINUS_ASSIGN_ENUM_VAL: T_MINUS_ENUM_VAL,
        T_SLASH_ASSIGN_ENUM_VAL: T_SLASH_ENUM_VAL,
        T_ASTERISK_ASSIGN_ENUM_VAL: T_ASTERISK_ENUM_VAL,
    }

    def __init__(self, file, roots, *, allow_fs=True, max_call_depth=None):
        self.file = file
        self.roots = roots
        self._edit_context = None
        self._edit_handles = WeakValueDictionary()
        self._edit_revisions = WeakValueDictionary()
        self._edit_uid = 0
        self._edit_tracking = False
        self.allow_fs = bool(allow_fs)
        self.max_call_depth = self.MAX_CALL_DEPTH if max_call_depth is None else max_call_depth
        if type(self.max_call_depth) is not int or self.max_call_depth < 1:
            raise ValueError("max_call_depth must be a positive integer")

        # same thing as in the semantic pass
        # we will have a bunch of scopes
        self.scope_stack = [{}]

        self.built_in_functions = build_builtins(self)

        self.construct_to_eval = {
            self.ASSIGNMENT_NODE_CLASS: self._assignments_steps,
            self.IF_NODE_CLASS: self._if_steps,
            self.FOR_NODE_CLASS: self._for_steps,
            self.WHILE_NODE_CLASS: self._while_steps,
            self.BLOCK_NODE_CLASS: self._block_steps,
            self.BREAK_NODE_CLASS: self.eval_break,
            self.CONTINUE_NODE_CLASS: self.eval_continue,
            self.RETURN_NODE_CLASS: self._return_steps,
            self.EXPRESSION_NODE_CLASS: self._expression_steps,
            self.FUNCTION_NODE_CLASS: self.eval_function,
            self.CALL_NODE_CLASS: self._expression_steps,
            self.DATA_CLASS_NODE_CLASS: self.eval_dataclass,
            EDIT_NODE_CLASS: self._edit_steps,
        }

        self.built_in_function_objects = set([obj for obj in self.built_in_functions.values()])

        # Builtins are a read fallback, never a captured user assignment target.

        # we need to know the loop depth for the break/continue etc constructs
        # because if we see a break outside of a loop for example we can throw an error
        self.loop_depth = 0
        self.func_depth = 0

    def _program_steps(self):
        for construct in self.roots:
            try:
                yield self._construct_steps(construct)
            except RecursionError as error:
                metadata = getattr(construct, "meta_data", None)
                raise EvaluatorError(
                    self.file,
                    "maximum evaluation nesting exceeded",
                    metadata.line if metadata else 1,
                    metadata.column_start if metadata else 1,
                    metadata.column_end if metadata else 2,
                ) from error

    # could probably use this _construct_steps more
    # typically but its clearer to just call the specific expression
    # in some cases although this could change
    def _construct_steps(self, root):
        if self._edit_context is not None:
            self._edit_context.tick()
        handler = self.construct_to_eval.get(type(root))
        return (yield handler(root))

    def eval_dataclass(self, root):
        dataclass_name = root.name
        seen = set()
        dataclass_fields = [f for f in root.fields if not (f in seen or seen.add(f))]
        declaration = self.RUN_TIME_DATACLASS(fields=tuple(dataclass_fields), name=dataclass_name)
        self.initalize_var(dataclass_name, declaration, root.meta_data)

    def eval_function(self, root):
        self.initalize_var(root.name, self._make_function(root), root.meta_data)

    def _make_function(self, root, *, binding_name=None):
        # with this, were limiting the number of frames on the scope stack at function creation
        # but were not limiting the contents of those frames.
        # so, we're saying, if this function was declared on the
        # 7th scope, this function can only see the seven scopes
        # (no new scopes the function can see)
        # but we can add infinitely many new variables to those frozen
        # scopes (because we want the function to be able to, say, call itself)
        closure = self.scope_stack[:]

        function = self.RUN_TIME_FUNCTION(
            body=root.body,
            params_name=root.arg_list_name,
            closure=closure,
            parameters=root.parameters,
            name=root.name or binding_name,
            line=root.meta_data.line,
        )
        if self._edit_context is not None:
            self._edit_context.functions.add(id(function))
        return function

    def _block_steps(self, root):
        # A block just evals its children in the current scope

        for construct in root.block:
            yield self._construct_steps(construct)

    def _scoped_block_steps(self, block):
        self._push_scope()
        try:
            yield self._block_steps(block)
        finally:
            self.scope_stack.pop()

    def _if_steps(self, root):
        if self._truth((yield self._expression_steps(root.condition.root_expr))):
            yield self._scoped_block_steps(root.body)
            return
        for branch in root.elif_branch.block:
            if self._truth((yield self._expression_steps(branch.condition.root_expr))):
                yield self._scoped_block_steps(branch.body)
                return
        for branch in root.else_branch.block:
            yield self._scoped_block_steps(branch.body)
            return

    def _for_steps(self, root):
        bound = yield self._expression_steps(root.bound.root_expr)
        self._edit_observe(bound, deep=False)
        if isinstance(bound, int):
            iterator = iter(range(0, bound, -1 if bound < 0 else 1))
        else:
            try:
                iterator = iter(bound)
            except TypeError:
                raise EvaluatorError(
                    self.file,
                    "bound not iterable",
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                ) from None

        self.loop_depth += 1
        self._push_scope()
        try:
            while True:
                if self._edit_context is not None:
                    self._edit_context.tick()
                try:
                    value = next(iterator)
                except StopIteration:
                    break
                except RuntimeError as error:
                    raise EvaluatorError(
                        self.file,
                        "collection changed during iteration",
                        root.meta_data.line,
                        root.meta_data.column_start,
                        root.meta_data.column_end,
                    ) from error
                if type(root.variable) is self.IDENTIFIER_NODE_CLASS:
                    self.initalize_var(root.variable.value, value, root.variable.meta_data)
                else:
                    yield self._assignment_steps(
                        root.variable, self.T_ASSIGN_ENUM_VAL, root, lambda value=value: value
                    )
                try:
                    yield self._block_steps(root.body)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
        finally:
            self.scope_stack.pop()
            self.loop_depth -= 1

    def _while_steps(self, root):
        self.loop_depth += 1
        self._push_scope()
        try:
            while self._truth((yield self._expression_steps(root.condition.root_expr))):
                try:
                    yield self._block_steps(root.body)
                except _BreakSignal:
                    break
                except _ContinueSignal:
                    continue
        finally:
            self.loop_depth -= 1
            self.scope_stack.pop()

    def eval_break(self, root):
        if self.loop_depth == 0:
            raise EvaluatorError(
                self.file,
                "cannot break outside of loop scope",
                root.meta_data.line,
                root.meta_data.column_start,
                root.meta_data.column_end,
            )
        raise _BreakSignal()

    def eval_continue(self, root):
        if self.loop_depth == 0:
            raise EvaluatorError(
                self.file,
                "cannot continue outside of loop scope",
                root.meta_data.line,
                root.meta_data.column_start,
                root.meta_data.column_end,
            )
        raise _ContinueSignal()

    def _return_steps(self, root):
        if not self.func_depth:
            raise EvaluatorError(
                self.file,
                "cannot return outside of function scope",
                root.meta_data.line,
                root.meta_data.column_start,
                root.meta_data.column_end,
            )
        value = yield self._expression_steps(root.expression.root_expr)
        raise _ReturnSignal(value=value)

    # every time a var is assigned we throw it into our current scope
    # to let expressions which use the var in the future know that exists in the current scope
    # with each initalized var being associated with its respective type
    def initalize_var(self, left_hand, right_hand, metadata=None):
        for depth in range(len(self.scope_stack) - 1, -1, -1):
            scope = self.scope_stack[depth]
            if left_hand in scope:
                self._store_binding(scope, left_hand, right_hand, metadata)
                return
        # Otherwise define it in the current scope
        self._store_binding(self.scope_stack[-1], left_hand, right_hand, metadata)

    def search_for_var(self, name, potential_error):
        for scope in reversed(self.scope_stack):
            if name in scope:
                if scope[name] is _MISSING:
                    raise EvaluatorError(
                        self.file,
                        f"parameter '{name}' read before binding",
                        potential_error.line,
                        potential_error.column_start,
                        potential_error.column_end,
                    )
                if self._edit_context is not None:
                    self._edit_context.read(scope, name, "binding")
                return scope
            if self._edit_context is not None:
                self._edit_context.read(scope, name, "binding")
        if name in self.built_in_functions:
            return self.built_in_functions
        raise EvaluatorError(
            self.file,
            f"variable not initialized '{name}'",
            potential_error.line,
            potential_error.column_start,
            potential_error.column_end,
        )

    def _assignments_steps(self, root):
        # Ordinary variable stores need no container/selector machinery.
        if type(root.left_hand) is self.IDENTIFIER_NODE_CLASS:
            name = root.left_hand.value
            expression = root.right_hand.root_expr
            if root.op == self.T_ASSIGN_ENUM_VAL:
                value = (
                    self._make_function(expression, binding_name=name)
                    if type(expression) is self.FUNCTION_NODE_CLASS
                    else (yield self._expression_steps(expression))
                )
                self.initalize_var(name, value, root.left_hand.meta_data)
            else:
                scope = self.search_for_var(name, root.left_hand.meta_data)
                current = scope[name]
                target = self.scope_stack[-1] if scope is self.built_in_functions else scope
                value = yield self._expression_steps(expression)
                operation = self.BIN_OP_NODE_CLASS(
                    None, self.ASSIGNMENT_TO_NORMAL_OPS[root.op], root.meta_data, None
                )
                self._store_binding(
                    target, name, self._eval_binary_values(operation, current, value),
                    root.meta_data,
                )
            return

        def evaluate_rhs():
            expression = root.right_hand.root_expr
            if (
                root.op == self.T_ASSIGN_ENUM_VAL
                and type(root.left_hand) is self.IDENTIFIER_NODE_CLASS
                and type(expression) is self.FUNCTION_NODE_CLASS
            ):
                return self._make_function(expression, binding_name=root.left_hand.value)
            return (yield self._expression_steps(expression))

        yield self._assignment_steps(root.left_hand, root.op, root, evaluate_rhs)

    def _error(self, message, metadata):
        raise EvaluatorError(
            self.file, message, metadata.line, metadata.column_start, metadata.column_end
        )

    def _read_index(self, base, key, metadata, level=1):
        if isinstance(key, slice) and type(base) not in (list, str):
            self._error(
                f"slicing requires an array or string at level {level} (got {type_name(base)})",
                metadata,
            )
        try:
            value = base[key]
        except (IndexError, KeyError, TypeError, ValueError) as error:
            self._error(index_error_message(error, base, key, level), metadata)
        if self._edit_context is not None:
            self._edit_context.read(base, key)
        return value

    def _read_field(self, base, name, metadata):
        if type(base) is RuntimeEdit:
            try:
                return base.public_field(name)
            except KeyError:
                self._error(
                    "edit fields are ok, error, before, after, changes, and count", metadata
                )
        if type(base) is RuntimeEditError:
            if name in RuntimeEditError.__dataclass_fields__:
                return getattr(base, name)
            self._error(
                "edit error fields are kind, message, line, column, end_column, source, diagnostic",
                metadata,
            )
        if type(base) is RuntimeEditResult:
            values = {"ok": int(base.ok), "receipt": base.receipt, "error": base.error}
            if name == "conflicts":
                return base.conflict_values()
            if name in values:
                return values[name]
            self._error("edit result fields are ok, error, receipt, and conflicts", metadata)
        if type(base) is RuntimeEditReceipt:
            if name == "edit":
                return base.transition
            if name == "changes":
                return base.transition.change_values()
            self._error("edit receipt fields are edit and changes", metadata)
        if type(base) is not self.RUN_TIME_INSTANCE or name not in base.fields:
            self._error(field_error_message(base, name), metadata)
        if self._edit_context is not None:
            self._edit_context.read(base, name)
        return base.fields[name]

    def _assignment_steps(self, left_hand, op, location, evaluate_rhs):
        """Share assignment binding with loops while preserving RHS evaluation order."""
        compound = op != self.T_ASSIGN_ENUM_VAL

        def fail(message, metadata=None):
            self._error(message, metadata or location.meta_data)

        def resolve_target(left_hand, *, create=False):
            """Resolve a writable container/key pair, evaluating its parts once."""
            if type(left_hand) is self.IDENTIFIER_NODE_CLASS:
                name = left_hand.value
                for scope in reversed(self.scope_stack):
                    if name in scope:
                        return scope, name, left_hand.meta_data, 0, "binding"
                if create:
                    return self.scope_stack[-1], name, left_hand.meta_data, 0, "binding"
                if name in self.built_in_functions:
                    return (
                        self.scope_stack[-1],
                        name,
                        left_hand.meta_data,
                        0,
                        "builtin_binding",
                    )
                fail(f"variable not initialized '{name}'")

            if type(left_hand) is self.INDEX_NODE_CLASS:
                target = yield self._expression_steps(left_hand.base)
                for position, index in enumerate(left_hand.index[:-1]):
                    target = self._read_index(
                        target,
                        (yield self._expression_steps(index.root_expr)),
                        index_location(left_hand, position),
                        position + 1,
                    )
                key = yield self._expression_steps(left_hand.index[-1].root_expr)
                return (
                    target,
                    key,
                    index_location(left_hand, len(left_hand.index) - 1),
                    len(left_hand.index),
                    "index",
                )

            if type(left_hand) is self.FIELD_ACCESS_NODE_CLASS:
                target = yield self._expression_steps(left_hand.base)
                for index, name in enumerate(left_hand.field):
                    metadata = field_location(left_hand, index)
                    if index == len(left_hand.field) - 1:
                        if type(target) in (
                            RuntimeEdit, RuntimeEditResult, RuntimeEditReceipt, RuntimeEditError
                        ):
                            self._error(
                                "edit values, errors, results, and receipts are read-only", metadata
                            )
                        if type(target) is not self.RUN_TIME_INSTANCE or name not in target.fields:
                            self._error(field_error_message(target, name), metadata)
                        return target, name, metadata, 0, "field"
                    target = self._read_field(target, name, metadata)
            fail("invalid assignment target")

        def read_target(target, key, metadata, level, kind):
            if kind == "index":
                return self._read_index(target, key, metadata, level)
            if kind == "builtin_binding":
                return self.built_in_functions[key]
            if kind == "field":
                return self._read_field(target, key, metadata)
            if self._edit_context is not None:
                self._edit_context.read(target, key, "binding")
            return target[key]

        def write_target(target, key, metadata, level, kind, *, value):
            if isinstance(key, slice):
                if type(target) is str:
                    fail(
                        f"cannot assign to string slice at level {level}; strings are immutable",
                        metadata,
                    )
                if type(target) is not list or type(value) is not list:
                    fail(
                        "slice assignment requires an array target and array value "
                        f"at level {level} (got {type_name(target)} and {type_name(value)})",
                        metadata,
                    )
            try:
                if kind in ("binding", "builtin_binding"):
                    self._store_binding(target, key, value, metadata)
                else:
                    self._store_editable(target, key, value, metadata)
            except (IndexError, TypeError, KeyError, ValueError) as error:
                if kind == "index":
                    fail(
                        index_error_message(error, target, key, level, writing=True, value=value),
                        metadata,
                    )
                fail("invalid assignment target or index", metadata)

        def combine(current, value):
            operation = self.BIN_OP_NODE_CLASS(
                left=None,
                op=self.ASSIGNMENT_TO_NORMAL_OPS[op],
                right=None,
                meta_data=location.meta_data,
            )
            return self._eval_binary_values(operation, current, value)

        def assign(left_hand, value):
            if type(left_hand) is self.ARRAY_LITERAL_NODE_CLASS:
                if type(value) is not list:
                    fail("multi-variable assignment right hand must be type list")
                if len(left_hand.elements) > len(value):
                    fail("not enough values to unpack")
                for element, item in zip(left_hand.elements, value, strict=False):
                    yield assign(element.root_expr, item)
                return

            target = yield resolve_target(left_hand, create=not compound)
            if compound:
                value = combine(read_target(*target), value)
            write_target(*target, value=value)

        if compound and type(left_hand) is not self.ARRAY_LITERAL_NODE_CLASS:
            target = yield resolve_target(left_hand)
            current = read_target(*target)
            value = yield evaluate_rhs()
            write_target(*target, value=combine(current, value))
        else:
            value = yield evaluate_rhs()
            yield assign(left_hand, value)

    # this function handles all expression level contructs such as literals, binary ops,
    # unary ops, and function calls
    def _expression_steps(self, root):
        """Evaluate an expression with an explicit stack and left-to-right effects."""
        if self._edit_context is not None:
            self._edit_context.tick()
        typ = type(root)
        if typ in self.LITERALS:
            return self.LITERALS[typ](root.value)
        if typ is self.IDENTIFIER_NODE_CLASS:
            return self.search_for_var(root.value, root.meta_data)[root.value]
        tasks = [("eval", root)]
        values = []
        raw_types = (
            type(None),
            int,
            bool,
            str,
            float,
            list,
            set,
            frozenset,
            dict,
            self.RUN_TIME_FUNCTION,
            self.RUN_TIME_DATACLASS,
            self.RUN_TIME_INSTANCE,
            RUN_TIME_BUILTIN,
            RuntimeEdit,
            RuntimeEditError,
            RuntimeEditReceipt,
            RuntimeEditResult,
        )
        while tasks:
            if self._edit_context is not None:
                self._edit_context.tick()
            task = tasks.pop()
            tag, node = task[:2]
            if tag == "eval":
                typ = type(node)
                if typ is self.EXPRESSION_NODE_CLASS:
                    tasks.append(("eval", node.root_expr))
                elif typ in self.LITERALS:
                    values.append(self.LITERALS[typ](node.value))
                elif typ is self.IDENTIFIER_NODE_CLASS:
                    frame = self.search_for_var(node.value, node.meta_data)
                    values.append(frame[node.value])
                elif typ is self.FUNCTION_NODE_CLASS:
                    values.append(self._make_function(node))
                elif typ is self.SLICE_NODE_CLASS:
                    parts = (node.start, node.stop, node.step)
                    tasks.append(("slice", node, sum(part is not None for part in parts)))
                    tasks.extend(
                        ("eval", part.root_expr) for part in reversed(parts) if part is not None
                    )
                elif typ is self.INTERPOLATED_STRING_NODE_CLASS:
                    tasks.append(("interpolation", node, 0, []))
                elif typ is self.BIN_OP_NODE_CLASS:
                    tasks.extend((("binary_left", node), ("eval", node.left)))
                elif typ is self.UNARY_OP_NODE_CLASS:
                    tasks.extend((("unary", node), ("eval", node.operand)))
                elif typ is self.ARRAY_LITERAL_NODE_CLASS:
                    tasks.append(("array", node, len(node.elements)))
                    tasks.extend(("eval", item.root_expr) for item in reversed(node.elements))
                elif typ is self.INDEX_NODE_CLASS:
                    tasks.extend((("index", node, 0), ("eval", node.base)))
                elif typ is self.FIELD_ACCESS_NODE_CLASS:
                    tasks.extend((("field", node), ("eval", node.base)))
                elif typ is self.CALL_NODE_CLASS:
                    tasks.extend((("callee", node), ("eval", node.name)))
                elif typ in raw_types:
                    values.append(node)
                elif node is None:
                    values.append(0)
                else:
                    raise EvaluatorError(self.file, "invalid expression node", 1, 1, 2)
            elif tag == "binary_left":
                left = values.pop()
                truth = self._truth(left)
                if (
                    node.op == self.T_AND_ENUM_VAL
                    and not truth
                    or node.op == self.T_OR_ENUM_VAL
                    and truth
                ):
                    values.append(left)
                elif node.op in (self.T_AND_ENUM_VAL, self.T_OR_ENUM_VAL):
                    tasks.append(("eval", node.right))
                else:
                    tasks.extend((("binary_right", node, left), ("eval", node.right)))
            elif tag == "binary_right":
                values.append(self._eval_binary_values(node, task[2], values.pop()))
            elif tag == "unary":
                values.append(self._eval_unary_values(node, values.pop()))
            elif tag == "array":
                count = task[2]
                result = values[-count:] if count else []
                if count:
                    del values[-count:]
                values.append(result)
            elif tag == "index":
                base, position = values.pop(), task[2]
                if position == len(node.index):
                    values.append(base)
                else:
                    tasks.extend(
                        (
                            ("indexed", node, position, base),
                            ("eval", node.index[position].root_expr),
                        )
                    )
            elif tag == "indexed":
                value = self._read_index(
                    task[3], values.pop(), index_location(node, task[2]), task[2] + 1
                )
                values.append(value)
                tasks.append(("index", node, task[2] + 1))
            elif tag == "slice":
                count = task[2]
                supplied = values[-count:] if count else []
                if count:
                    del values[-count:]
                iterator = iter(supplied)
                parts = [
                    next(iterator) if part is not None else None
                    for part in (node.start, node.stop, node.step)
                ]
                for role, expression, value in zip(
                    ("start", "stop", "step"),
                    (node.start, node.stop, node.step),
                    parts,
                    strict=True,
                ):
                    if expression is not None and not isinstance(value, int):
                        self._error(
                            f"slice {role} must be an integer (got {type_name(value)})",
                            expression_location(expression, node.meta_data),
                        )
                if parts[2] == 0:
                    self._error(
                        "slice step cannot be zero", expression_location(node.step, node.meta_data)
                    )
                values.append(slice(*parts))
            elif tag == "interpolation":
                position, output = task[2:]
                if position == len(node.parts):
                    values.append("".join(output))
                else:
                    part = node.parts[position]
                    if isinstance(part, str):
                        output.append(part)
                        tasks.append(("interpolation", node, position + 1, output))
                    else:
                        tasks.extend(
                            (("interpolated", node, position, output), ("eval", part.root_expr))
                        )
            elif tag == "interpolated":
                position, output = task[2:]
                try:
                    value = values.pop()
                    self._edit_observe(value)
                    output.append(format_value(value))
                except (ValueError, OverflowError, RecursionError) as error:
                    metadata = node.parts[position].root_expr.meta_data
                    raise EvaluatorError(
                        self.file,
                        "value cannot be formatted as a string",
                        metadata.line,
                        metadata.column_start,
                        metadata.column_end,
                    ) from error
                tasks.append(("interpolation", node, position + 1, output))
            elif tag == "field":
                value = values.pop()
                for position, name in enumerate(node.field):
                    value = self._read_field(value, name, field_location(node, position))
                values.append(value)
            elif tag == "callee":
                callee = values.pop()
                tasks.append(("call", node, callee, len(node.args)))
                tasks.extend(("eval", item.root_expr) for item in reversed(node.args))
            elif tag == "call":
                count = task[3]
                args = values[-count:] if count else []
                if count:
                    del values[-count:]
                values.append(
                    (yield self._invoke_steps(task[2], args, node.meta_data, node.keyword_names))
                )
        return values.pop()

    def _invoke_steps(self, callee, args, metadata, keyword_names=()):
        if callee is ERROR_VALUE:
            try:
                supplied = bind_arguments((("message", True),), args, keyword_names)
            except ValueError as failure:
                self._error(str(failure), metadata)
            message = supplied.get("message", "")
            if type(message) is not str:
                self._error("error message must be a string", metadata)
            lines = self.file.removesuffix("\0").splitlines()
            source = lines[metadata.line - 1] if 0 < metadata.line <= len(lines) else ""
            return RuntimeEditError(
                "user", message, metadata.line, metadata.column_start, metadata.column_end,
                source, render_error("Error", self.file, message, metadata.line,
                                     metadata.column_start, metadata.column_end),
            )
        if type(callee) is self.RUN_TIME_FUNCTION:
            return (yield self._call_steps(callee, args, metadata, keyword_names))
        if type(callee) is RUN_TIME_BUILTIN and callee in self.built_in_function_objects:
            try:
                bound = bind_builtin(callee.name, args, keyword_names, kind_of=runtime_kind)
            except ValueError as error:
                self._error(str(error), metadata)
            try:
                if self._edit_context is not None and callee.name not in (
                    "preview", "changes", "inverse", "compose", "conflicts"
                ):
                    for value in args:
                        self._edit_observe(value)
                result = callee(bound, metadata)
                if isinstance(result, GeneratorType):
                    result = yield result
                result = self._checked_real_result(result)
            except (TypeError, ValueError, ArithmeticError, RecursionError) as error:
                self._error(f"invalid {callee.name} operation: {error}", metadata)
            return result
        if keyword_names:
            raise EvaluatorError(
                self.file,
                "named arguments require a function with declared parameters",
                metadata.line,
                metadata.column_start,
                metadata.column_end,
            )
        if type(callee) is self.RUN_TIME_DATACLASS:
            if len(args) > len(callee.fields):
                raise EvaluatorError(
                    self.file,
                    f"{callee.name} received too many constructor arguments "
                    f"(expected at most {len(callee.fields)}, got {len(args)})",
                    metadata.line,
                    metadata.column_start,
                    metadata.column_end,
                )
            fields = {
                name: args[index] if index < len(args) else None
                for index, name in enumerate(callee.fields)
            }
            return self.RUN_TIME_INSTANCE(of=callee, fields=fields)
        raise EvaluatorError(
            self.file,
            f"attempt to call a non-function (got {type_name(callee)})",
            metadata.line,
            metadata.column_start,
            metadata.column_end,
        )

    # -------------------------------------------
    # BINARY OPERATIONS START
    # -------------------------------------------

    def eval_bin_ops(self, root):
        return self.eval_expression(root)

    @staticmethod
    def _checked_real_result(result):
        if isinstance(result, complex) or (isinstance(result, float) and not isfinite(result)):
            raise ValueError("numeric result is outside the supported real-number range")
        return result

    def _eval_binary_values(self, root, left, right):
        try:
            if type(left) is RuntimeEditError or type(right) is RuntimeEditError:
                if root.op in (self.T_EQ_ENUM_VAL, self.T_NEQ_ENUM_VAL):
                    same = type(left) is RuntimeEditError and type(right) is RuntimeEditError
                    return same if root.op == self.T_EQ_ENUM_VAL else not same
                if root.op != self.T_IN_ENUM_VAL:
                    self._error(operator_message(root.op, left, right), root.meta_data)
            if type(left) is RuntimeEdit or type(right) is RuntimeEdit:
                return self._edit_operator(root, left, right)
            if self._edit_context is not None:
                self._edit_observe(left)
                self._edit_observe(right)
            if type(left) in _NUMBER_TYPES and type(right) in _NUMBER_TYPES:
                operation = _NUMBER_OPERATORS.get(root.op)
                if operation is not None:
                    if root.op in (T_SLASH_ENUM_VAL, T_DSLASH_ENUM_VAL) and right == 0:
                        self._error("division by zero", root.meta_data)
                    if root.op == T_MODULO_ENUM_VAL and right == 0:
                        self._error("modulo by zero", root.meta_data)
                    return self._checked_real_result(operation(left, right))
            return self._checked_real_result(self._apply_binary_values(root, left, right))
        except (TypeError, ValueError, ArithmeticError, RecursionError) as error:
            raise EvaluatorError(
                self.file,
                f"invalid operator operands or numeric result: {error}",
                root.meta_data.line,
                root.meta_data.column_start,
                root.meta_data.column_end,
            ) from error

    def _modulo_values(self, root, left, right):
        """Numeric modulo with recursive array broadcasting, without host recursion."""
        # Validate even unpaired elements in an empty broadcast, consistently
        # with checking. Repeated acyclic subarrays are fine; cycles are not.
        checks, active, complete = [(left, False), (right, False)], set(), set()
        while checks:
            value, finished = checks.pop()
            if type(value) is not list:
                if type(value) not in _NUMBER_TYPES:
                    self._error("modulo operands must be numbers or numeric arrays", root.meta_data)
                continue
            identity = id(value)
            if finished:
                active.remove(identity)
                complete.add(identity)
            elif identity in active:
                self._error("modulo arrays cannot contain cycles", root.meta_data)
            elif identity not in complete:
                active.add(identity)
                checks.append((value, True))
                checks.extend((item, False) for item in value)
        output = [None]
        tasks = [(left, right, output, 0)]
        while tasks:
            a, b, target, position = tasks.pop()
            ta, tb = type(a), type(b)
            if ta is not list and tb is not list:
                if b == 0:
                    self._error("modulo by zero", root.meta_data)
                target[position] = self._checked_real_result(operator.mod(a, b))
                continue
            if ta is list and tb is list:
                if len(a) == len(b):
                    pairs = list(zip(a, b))
                elif len(a) == 1:
                    pairs = [(a[0], item) for item in b]
                elif len(b) == 1:
                    pairs = [(item, b[0]) for item in a]
                else:
                    self._error(
                        "array modulo requires equal lengths or a singleton operand", root.meta_data
                    )
            else:
                pairs = [(item, b) for item in a] if ta is list else [(a, item) for item in b]
            result = [None] * len(pairs)
            target[position] = result
            for i in range(len(pairs) - 1, -1, -1):
                x, y = pairs[i]
                tasks.append((x, y, result, i))
        return output[0]

    def _apply_binary_values(self, root, left, right):
        if root.op == T_MODULO_ENUM_VAL:
            return self._modulo_values(root, left, right)
        T_PLUS_ENUM_VAL = self.T_PLUS_ENUM_VAL
        T_MINUS_ENUM_VAL = self.T_MINUS_ENUM_VAL
        T_ASTERISK_ENUM_VAL = self.T_ASTERISK_ENUM_VAL
        T_SLASH_ENUM_VAL = self.T_SLASH_ENUM_VAL
        T_DSLASH_ENUM_VAL = self.T_DSLASH_ENUM_VAL
        T_EXPO_ENUM_VAL = self.T_EXPO_ENUM_VAL
        T_EQ_ENUM_VAL = self.T_EQ_ENUM_VAL
        T_NEQ_ENUM_VAL = self.T_NEQ_ENUM_VAL
        T_LT_ENUM_VAL = self.T_LT_ENUM_VAL
        T_LEQ_ENUM_VAL = self.T_LEQ_ENUM_VAL
        T_GT_ENUM_VAL = self.T_GT_ENUM_VAL
        T_GTEQ_ENUM_VAL = self.T_GTEQ_ENUM_VAL
        T_AND_ENUM_VAL = self.T_AND_ENUM_VAL
        T_OR_ENUM_VAL = self.T_OR_ENUM_VAL
        T_IN_ENUM_VAL = self.T_IN_ENUM_VAL

        op = root.op
        if op in (T_EQ_ENUM_VAL, T_NEQ_ENUM_VAL):
            return left == right if op == T_EQ_ENUM_VAL else left != right
        # Booleans participate in all numeric overloads like 0 and 1.
        if type(left) is bool:
            left = int(left)
        if type(right) is bool:
            right = int(right)
        type_left = type(left)
        type_right = type(right)

        if type_left in (set, frozenset) and type_right in (set, frozenset):
            if op == T_IN_ENUM_VAL and type_left is set:
                self._error(
                    "set membership needs a hashable item; use frozen=true for a set member",
                    root.meta_data,
                )
            operations = {
                T_PLUS_ENUM_VAL: operator.or_,
                T_MINUS_ENUM_VAL: operator.sub,
                T_LT_ENUM_VAL: operator.lt,
                T_LEQ_ENUM_VAL: operator.le,
                T_GT_ENUM_VAL: operator.gt,
                T_GTEQ_ENUM_VAL: operator.ge,
                T_IN_ENUM_VAL: lambda a, b: a in b,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
            }
            if op not in operations:
                self._error(operator_message(op, left, right), root.meta_data)
            return operations[op](left, right)

        # -------------------------------------------
        # INT OPERATIONS START
        # -------------------------------------------

        def eval_int_bin_op(left, op_type_id, right):
            # every supported operation between two ints in bang

            supported_types = {
                T_PLUS_ENUM_VAL: operator.add,
                T_MINUS_ENUM_VAL: operator.sub,
                T_ASTERISK_ENUM_VAL: operator.mul,
                T_SLASH_ENUM_VAL: operator.truediv,
                T_DSLASH_ENUM_VAL: operator.floordiv,
                T_EXPO_ENUM_VAL: operator.pow,
                T_EQ_ENUM_VAL: operator.eq,
                T_NEQ_ENUM_VAL: operator.ne,
                T_LT_ENUM_VAL: operator.lt,
                T_LEQ_ENUM_VAL: operator.le,
                T_GT_ENUM_VAL: operator.gt,
                T_GTEQ_ENUM_VAL: operator.ge,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
            }

            if op_type_id in (T_SLASH_ENUM_VAL, T_DSLASH_ENUM_VAL) and right == 0:
                raise EvaluatorError(
                    self.file,
                    "division by zero",
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            if op_type_id not in supported_types:
                raise EvaluatorError(
                    self.file,
                    operator_message(op, left, right),
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            return supported_types[op](left, right)

        # -------------------------------------------
        # INT OPERATIONS END
        # -------------------------------------------

        # -------------------------------------------
        # STRING OPERATIONS START
        # -------------------------------------------

        def eval_str_bin_op(left, op, right):
            def str_sub(a, b):
                return a.replace(b, "")

            def str_div(a, b):
                if b == "":
                    return list(a)
                return a.split(b)

            supported_types = {
                T_PLUS_ENUM_VAL: operator.add,
                T_MINUS_ENUM_VAL: str_sub,
                T_SLASH_ENUM_VAL: str_div,
                T_LT_ENUM_VAL: operator.lt,
                T_LEQ_ENUM_VAL: operator.le,
                T_GT_ENUM_VAL: operator.gt,
                T_GTEQ_ENUM_VAL: operator.ge,
                T_EQ_ENUM_VAL: operator.eq,
                T_NEQ_ENUM_VAL: operator.ne,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
                T_IN_ENUM_VAL: lambda a, b: a in b,
            }

            if op not in supported_types:
                raise EvaluatorError(
                    self.file,
                    operator_message(op, left, right),
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            return supported_types[op](left, right)

        # -------------------------------------------
        # STRING OPERATIONS END
        # -------------------------------------------

        # -------------------------------------------
        # LIST OPERATIONS START
        # -------------------------------------------

        def eval_list_bin_op(left, op, right):
            def list_div_helper(a, b, div_type):
                if b == 0:
                    raise EvaluatorError(
                        self.file,
                        "attempted divison by zero",
                        root.meta_data.line,
                        root.meta_data.column_start,
                        root.meta_data.column_end,
                    )
                return self._checked_real_result(a / b if div_type == "true" else a // b)

            def list_sub(a, b):
                try:
                    to_remove = set(b)
                    return [x for x in a if x not in to_remove]
                except TypeError:
                    return [x for x in a if x not in b]

            def list_mul(a, b):
                if type(a) is list and type(b) is list:
                    if len(a) != len(b):
                        if 1 not in (len(a), len(b)):
                            raise EvaluatorError(
                                self.file,
                                "list element-wise multiplication is not "
                                "supported between lists of different lengths where"
                                "multiplicand length is not one",
                                root.meta_data.line,
                                root.meta_data.column_start,
                                root.meta_data.column_end,
                            )
                        multiplier = b[0] if len(b) == 1 else a[0]
                        base = a if len(a) != 1 else b
                        return [self._checked_real_result(x * multiplier) for x in base]
                    else:
                        return [
                            self._checked_real_result(i * j) for i, j in zip(a, b, strict=False)
                        ]
                else:
                    # this will be where operations such as [1] * 3
                    # go which we will need to change semantic pass to allow
                    pass

            def list_divide(a, b, kind):
                if len(a) == len(b):
                    return [list_div_helper(x, y, kind) for x, y in zip(a, b, strict=False)]
                if len(a) == 1:
                    return [list_div_helper(a[0], y, kind) for y in b]
                if len(b) == 1:
                    return [list_div_helper(x, b[0], kind) for x in a]
                raise EvaluatorError(
                    self.file,
                    "list division requires equal lengths or a singleton operand",
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            def list_div(a, b):
                return list_divide(a, b, "true")

            def list_floor_div(a, b):
                return list_divide(a, b, "floor")

            supported_types = {
                T_PLUS_ENUM_VAL: operator.add,
                T_MINUS_ENUM_VAL: list_sub,
                T_ASTERISK_ENUM_VAL: list_mul,
                T_SLASH_ENUM_VAL: list_div,
                T_DSLASH_ENUM_VAL: list_floor_div,
                T_LT_ENUM_VAL: operator.lt,
                T_LEQ_ENUM_VAL: operator.le,
                T_GT_ENUM_VAL: operator.gt,
                T_GTEQ_ENUM_VAL: operator.ge,
                T_EQ_ENUM_VAL: operator.eq,
                T_NEQ_ENUM_VAL: operator.ne,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
                T_IN_ENUM_VAL: lambda a, b: a in b,
            }

            if op not in supported_types:
                raise EvaluatorError(
                    self.file,
                    operator_message(op, left, right),
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            return supported_types[op](left, right)

        # -------------------------------------------
        # LIST OPERATIONS END
        # -------------------------------------------

        def eval_set_bin_op(left, op, right):
            def set_add(a, b):
                return a | b

            supported_types = {
                T_PLUS_ENUM_VAL: set_add,
                T_MINUS_ENUM_VAL: operator.sub,
                T_LT_ENUM_VAL: operator.lt,
                T_LEQ_ENUM_VAL: operator.le,
                T_GT_ENUM_VAL: operator.gt,
                T_GTEQ_ENUM_VAL: operator.ge,
                T_EQ_ENUM_VAL: operator.eq,
                T_NEQ_ENUM_VAL: operator.ne,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
            }

            if op not in supported_types:
                raise EvaluatorError(
                    self.file,
                    operator_message(op, left, right),
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            return supported_types[op](left, right)

        def eval_dict_bin_op(left, op, right):
            def dict_add(a, b):
                return a | b

            def dict_sub(a, b):
                return {k: v for k, v in a.items() if k not in b}

            supported_types = {
                T_PLUS_ENUM_VAL: dict_add,
                T_MINUS_ENUM_VAL: dict_sub,
                T_EQ_ENUM_VAL: operator.eq,
                T_NEQ_ENUM_VAL: operator.ne,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
            }

            if op not in supported_types:
                raise EvaluatorError(
                    self.file,
                    operator_message(op, left, right),
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            return supported_types[op](left, right)

        def eval_different_bin_op(left, op, right):
            def eval_different_in(a, b):
                try:
                    return a in b
                except TypeError:
                    raise EvaluatorError(
                        self.file,
                        operator_message(op, a, b),
                        root.meta_data.line,
                        root.meta_data.column_start,
                        root.meta_data.column_end,
                    ) from None

            supported_types = {
                (list, int, T_ASTERISK_ENUM_VAL): lambda a, b: [
                    deepcopy(i) for i in a for _ in range(b)
                ],
                (int, list, T_ASTERISK_ENUM_VAL): lambda a, b: [
                    deepcopy(i) for i in b for _ in range(a)
                ],
                (str, int, T_ASTERISK_ENUM_VAL): operator.mul,
                (int, str, T_ASTERISK_ENUM_VAL): operator.mul,
                T_EQ_ENUM_VAL: operator.eq,
                T_NEQ_ENUM_VAL: operator.ne,
                T_AND_ENUM_VAL: lambda a, b: a and b,
                T_OR_ENUM_VAL: lambda a, b: a or b,
                T_IN_ENUM_VAL: eval_different_in,
            }

            if op not in supported_types and (type(left), type(right), op) not in supported_types:
                raise EvaluatorError(
                    self.file,
                    operator_message(op, left, right),
                    root.meta_data.line,
                    root.meta_data.column_start,
                    root.meta_data.column_end,
                )

            return (
                supported_types[op](left, right)
                if op in supported_types
                else supported_types[(type(left), type(right), op)](left, right)
            )

        type_dispatch = {
            int: eval_int_bin_op,
            float: eval_int_bin_op,
            bool: eval_int_bin_op,
            str: eval_str_bin_op,
            list: eval_list_bin_op,
            set: eval_set_bin_op,
            dict: eval_dict_bin_op,
        }
        same_type = (int, float, bool)
        dispatcher = eval_different_bin_op
        if type_left is type_right or (type_left in same_type and type_right in same_type):
            dispatcher = type_dispatch.get(type_left, eval_different_bin_op)
        return dispatcher(left, op, right)

    # -------------------------------------------
    # BINARY OPERATIONS END
    # -------------------------------------------

    # -------------------------------------------
    # UNARY OPERATIONS START
    # -------------------------------------------

    def eval_unary_ops(self, root):
        return self._eval_unary_values(root, (yield self._expression_steps(root.operand)))

    def _eval_unary_values(self, root, operand):
        # since each unary operation is pretty clear on what it does
        # we will dispatch based on unary operator not type

        def eval_negate(operand):
            return not self._truth(operand)

        def eval_uminus(operand):
            if isinstance(operand, int | float):
                return -operand
            raise EvaluatorError(
                self.file,
                f"unary '-' requires a number (got {type_name(operand)})",
                root.meta_data.line,
                root.meta_data.column_start,
                root.meta_data.column_end,
            )

        def eval_uplus(operand):
            if isinstance(operand, int | float):
                return +operand
            raise EvaluatorError(
                self.file,
                f"unary '+' requires a number (got {type_name(operand)})",
                root.meta_data.line,
                root.meta_data.column_start,
                root.meta_data.column_end,
            )

        operator_dispatch = {
            T_NEGATE_ENUM_VAL: eval_negate,
            T_UMINUS_ENUM_VAL: eval_uminus,
            T_UPLUS_ENUM_VAL: eval_uplus,
        }
        op_id = root.op
        return operator_dispatch[op_id](operand)

    # -------------------------------------------
    # UNARY OPERATIONS END
    # -------------------------------------------

    def _call_steps(self, callee, args, meta_data, keyword_names=()):
        if self.func_depth >= self.max_call_depth:
            raise EvaluatorError(
                self.file,
                f"function call depth exceeds the limit of {self.max_call_depth}",
                meta_data.line,
                meta_data.column_start,
                meta_data.column_end,
            )
        parameters = callee.parameters
        direct = (
            parameters is not None
            and not keyword_names
            and callee.positional_only_fast
            and len(args) == len(parameters)
        )
        if parameters is None:
            if keyword_names:
                raise EvaluatorError(
                    self.file,
                    "variadic functions accept positional arguments only",
                    meta_data.line,
                    meta_data.column_start,
                    meta_data.column_end,
                )
            frame = {callee.params_name: args}
        elif direct:
            frame = dict(zip(callee.parameter_names, args, strict=True))
        else:
            try:
                supplied = bind_arguments(
                    callee.signature, args, keyword_names, variadic_name=callee.params_name
                )
            except ValueError as error:
                raise EvaluatorError(
                    self.file,
                    str(error),
                    meta_data.line,
                    meta_data.column_start,
                    meta_data.column_end,
                ) from error
            frame = {p.name: _MISSING for p in parameters}
            if callee.params_name is not None:
                frame[callee.params_name] = supplied[callee.params_name]
        saved_stack = self.scope_stack
        saved_loop_depth = self.loop_depth
        closure = callee.closure
        if self._edit_context is not None:
            closure = [self._edit_context.scope(scope) for scope in closure]
            frame = EditScope(frame)
            self._edit_context.locals[id(frame)] = frame
        self.scope_stack = list(closure) + [frame]
        self.loop_depth = 0
        self.func_depth += 1
        try:
            if parameters is not None and not direct:
                for parameter in parameters:
                    frame[parameter.name] = (
                        supplied[parameter.name]
                        if parameter.name in supplied
                        else (yield self._expression_steps(parameter.default.root_expr))
                    )
            try:
                yield self._block_steps(callee.body)
            except _ReturnSignal as sig:
                return sig.value
        finally:
            self.scope_stack = saved_stack
            self.loop_depth = saved_loop_depth
            self.func_depth -= 1
        return None

    # Public stage APIs drive the same resumable frames used for nested execution.
    def eval_program(self):
        return _run_steps(self._program_steps())

    def eval_construct(self, root):
        return _run_steps(self._construct_steps(root))

    def eval_expression(self, root):
        return _run_steps(self._expression_steps(root))

    def eval_block(self, root):
        return _run_steps(self._block_steps(root))

    def eval_if(self, root):
        return _run_steps(self._if_steps(root))

    def eval_for(self, root):
        return _run_steps(self._for_steps(root))

    def eval_while(self, root):
        return _run_steps(self._while_steps(root))

    def eval_return(self, root):
        return _run_steps(self._return_steps(root))

    def eval_assignments(self, root):
        return _run_steps(self._assignments_steps(root))

    def _eval_assignment(self, left_hand, op, location, evaluate_rhs):
        return _run_steps(self._assignment_steps(left_hand, op, location, evaluate_rhs))

    def _invoke_callable(self, callee, args, metadata, keyword_names=()):
        return _run_steps(self._invoke_steps(callee, args, metadata, keyword_names))

    def eval_call(self, callee, args, meta_data, keyword_names=()):
        return _run_steps(self._call_steps(callee, args, meta_data, keyword_names))

    def _push_scope(self):
        frame = {} if self._edit_context is None else EditScope()
        self.scope_stack.append(frame)
        if self._edit_context is not None:
            self._edit_context.locals[id(frame)] = frame
        return frame

    def _truth(self, value):
        if self._edit_context is not None and edit_kind(value) is not None:
            self._edit_context.read(value, EDIT_SHAPE)
        return bool(value)

    def _edit_observe(self, value, *, deep=True):
        if self._edit_context is not None:
            self._edit_context.observe(value, deep=deep)

    def _edit_anchor(self, value, kind=None):
        kind = kind or edit_kind(value)
        if kind is None:
            raise ValueError("edit target has no mutable location")
        key = id(value), kind
        anchor = self._edit_handles.get(key)
        if anchor is None:
            self._edit_uid += 1
            slots = tuple((0, index) for index in range(len(value))) if kind == "array" else ()
            anchor = EditAnchor(value, kind, self._edit_uid, slots=slots)
            self._edit_handles[key] = anchor
        self._edit_tracking = True
        return anchor

    def _edit_fingerprint(self, value):
        if value is EDIT_ABSENT:
            return ("absent",)
        if type(value) is EditRevision:
            return ("revision", value.number)
        if type(value) is tuple:
            return tuple(self._edit_fingerprint(item) for item in value)
        if type(value) is frozenset:
            return "frozen", frozenset(self._edit_fingerprint(item) for item in value)
        if type(value) in (int, float, bool, str, type(None)):
            return type(value).__name__, value
        if edit_kind(value) is not None:
            return "object", self._edit_anchor(value).uid
        return "identity", id(value)

    def _edit_revision(self, location=None, before=None, value=None):
        cache_key = None
        if location is not None:
            cache_key = (location[0].uid, self._edit_fingerprint(location[1]),
                         self._edit_fingerprint(before), self._edit_fingerprint(value))
            cached = self._edit_revisions.get(cache_key)
            if cached is not None:
                return cached
        self._edit_uid += 1
        revision = EditRevision(self._edit_uid)
        if cache_key is not None:
            self._edit_revisions[cache_key] = revision
        return revision

    def _edit_normal_write(self, obj, key, *, structural=False, role=None):
        if not self._edit_tracking:
            return
        kind = "scope" if role == "binding" else edit_kind(obj)
        anchor = self._edit_handles.get((id(obj), kind))
        if anchor is None:
            return
        revision = self._edit_revision()
        anchor.epoch += 1
        if structural:
            anchor.shape = revision
            anchor.versions = {}
            if kind == "array":
                anchor.slots = tuple((revision.number, index) for index in range(len(obj)))
        else:
            if kind == "array":
                position = key if key >= 0 else len(obj) + key
                resource = "item", anchor.slots[position]
            else:
                resource = ("binding" if role else "field" if kind == "record" else "key"), key
            anchor.versions[resource] = revision

    def _store_binding(self, frame, name, value, metadata=None):
        context = self._edit_context
        if context is not None:
            context.tick()
            context.permit(frame, name, "binding", metadata=metadata)
        frame[name] = value
        if context is not None:
            context.wrote(frame, name, role="binding", metadata=metadata)
        else:
            self._edit_normal_write(frame, name, role="binding")

    def _store_editable(self, target, key, value, metadata):
        context = self._edit_context
        if context is not None:
            context.permit(target, key, metadata=metadata)
        structural = isinstance(key, slice) or type(target) is dict and key not in target
        if type(target) is self.RUN_TIME_INSTANCE:
            target.fields[key] = value
        else:
            target[key] = value
        if context is not None:
            context.wrote(target, key, structural=structural, metadata=metadata)
        else:
            self._edit_normal_write(target, key, structural=structural)

    def _edit_allowed_targets(self, graph, roots, bindings):
        allowed, writable, visited = set(), set(bindings), set()
        by_id = {id(anchor.obj): anchor for anchor in graph.states}
        global_scope = self.scope_stack[0]
        if self._edit_context is not None:
            global_anchor = self._edit_context.reverse.get(id(global_scope))
            if global_anchor is not None:
                global_scope = global_anchor.obj
        pending = [graph.value(root) if isinstance(root, tuple) else root.obj for root in roots]
        while pending:
            value = pending.pop()
            if id(value) in visited:
                continue
            visited.add(id(value))
            if type(value) is self.RUN_TIME_FUNCTION:
                for frame in value.closure:
                    if frame is global_scope:
                        continue
                    anchor = by_id.get(id(frame))
                    if anchor is not None:
                        for name, item in graph.states[anchor]:
                            writable.add((anchor, ("binding", name)))
                            pending.append(item)
                continue
            anchor = by_id.get(id(value))
            if anchor is None or anchor.kind == "scope":
                continue
            if anchor.kind != "frozen":
                allowed.add(anchor)
            state = graph.states[anchor]
            if anchor.kind in ("record", "mapping"):
                for key, item in state:
                    pending.extend((key, item))
            else:
                pending.extend(state)
        return allowed, writable

    def _edit_steps(self, root):
        if self._edit_context is not None:
            self._error("nested edit staging is not allowed; use 'edit previous'", root.meta_data)
        try:
            change = yield self._stage_edit_steps(root)
        except EvaluatorError as error:
            # Store data only. Retaining the exception/traceback would retain the
            # abandoned staging graph and resumable execution frames as well.
            captured = RuntimeEditError(
                "runtime", error.msg, error.row, error.start, error.end or error.start,
                error._get_real_error_line(), str(error),
            )
            change = RuntimeEdit(
                self, EditGraph({}, {}), EditGraph({}, {}), frozenset(), frozenset(), {}, (),
                frozenset(), frozenset(), {}, captured,
            )
        if root.return_result:
            if not self.func_depth:
                self._error("'return edit' is only valid inside a function", root.meta_data)
            raise _ReturnSignal(change)
        if root.left_hand is not None:
            yield self._assignment_steps(root.left_hand, root.op, root, lambda: change)
        return change

    def _stage_edit_steps(self, root):
        try:
            graph = EditGraph.capture(self, self.scope_stack)
            context = EditContext(self, graph, (), (), root.meta_data)
        except (ValueError, TypeError, RecursionError) as error:
            self._error(f"cannot stage edit: {error}", root.meta_data)
        saved_scopes, saved_loop = self.scope_stack, self.loop_depth
        self.scope_stack = [context.scope(scope) for scope in saved_scopes]
        self._edit_context, self.loop_depth = context, 0
        self._push_scope()
        try:
            roots, bindings, values = [], set(), []
            for expression in root.roots:
                node = expression.root_expr
                value = yield self._expression_steps(node)
                values.append(value)
                if type(node) is self.IDENTIFIER_NODE_CLASS:
                    frame = self.search_for_var(node.value, node.meta_data)
                    anchor = context.reverse.get(id(frame))
                    if anchor is not None:
                        location = anchor, ("binding", node.value)
                        bindings.add(location)
                        roots.append(location)
                        continue
                anchor = context.reverse.get(id(value))
                if anchor is not None and anchor.kind != "scope":
                    roots.append(anchor)
                elif type(value) is not RuntimeEdit:
                    self._error(
                        "edit target must refer to an existing object or user binding", root.meta_data
                    )
            previous = values[0] if len(values) == 1 and type(values[0]) is RuntimeEdit else None
            if any(type(value) is RuntimeEdit for value in values) and previous is None:
                self._error("a predecessor edit must be the only edit target", root.meta_data)
            if previous is not None:
                self._require_edit(previous, root.meta_data)
                if previous.error is not None:
                    return previous
                selector_reads = {key for key in context.reads
                                  if type(graph.value(key)) is not RuntimeEdit}
                for anchor, state in previous.after.states.items():
                    if anchor.kind != "scope" or anchor not in graph.states:
                        graph.states[anchor] = state
                        graph.stamps[anchor] = previous.after.stamps[anchor]
                for location in previous.writes:
                    anchor, key = location
                    if anchor.kind != "scope":
                        continue
                    fields = dict(graph.states[anchor])
                    fields[key[1]] = previous.after.value(location)
                    epoch, shape, versions, slots = graph.stamps[anchor]
                    versions = dict(versions)
                    versions[key] = previous.after.version(location)
                    graph.states[anchor] = tuple(fields.items())
                    graph.stamps[anchor] = epoch, shape, versions, slots
                roots, bindings = list(previous.roots), set(previous.bindings)
                graph = EditGraph(graph.states, graph.stamps)
                context = EditContext(self, graph, (), (), root.meta_data)
                context.reads.update(selector_reads)
                # A successor transition starts after all predecessor writes,
                # including writes its own body does not otherwise inspect.
                context.reads.update(previous.writes)
                self.scope_stack = [context.scope(scope) for scope in saved_scopes]
                self._edit_context = context
                self._push_scope()
            allowed, writable = self._edit_allowed_targets(graph, roots, bindings)
            context.allowed, context.bindings = set(allowed), set(writable)
            context.reads.update(bindings)
            yield self._block_steps(root.body)
            change = self._finish_edit(context, tuple(roots))
        except (_ReturnSignal, _BreakSignal, _ContinueSignal):
            self._error("control flow cannot leave an edit block", root.meta_data)
        except (ValueError, TypeError, RecursionError) as error:
            self._error(f"cannot stage edit: {error}", root.meta_data)
        finally:
            self.scope_stack, self.loop_depth = saved_scopes, saved_loop
            self._edit_context = None
        return change

    def _edit_sort_key(self, location):
        return location[0].uid, repr(self._edit_fingerprint(location[1]))

    def _finish_edit(self, context, roots):
        """Freeze a private staging graph and reserve any newly created values."""
        memo = {id(value): anchor.obj for anchor, value in context.copies.items()}
        memo.update({id(anchor.obj): anchor.obj for anchor in context.graph.states})
        pending, frozen, created = [], [], []

        def reserve(value):
            if id(value) in memo:
                return memo[id(value)]
            typ = type(value)
            if typ is self.RUN_TIME_FUNCTION and id(value) in context.functions:
                result = self.RUN_TIME_FUNCTION(
                    value.body, value.params_name, [], value.parameters, value.name, value.line
                )
                memo[id(value)] = result
                pending.append((value, result, "function"))
                created.append((result, None))
                return result
            local_scope = context.locals.get(id(value), EDIT_ABSENT) is value
            kind = "mapping" if local_scope else edit_kind(value)
            if kind is None:
                return value
            if kind == "frozen":
                frozen.append(value)
                for item in value:
                    reserve(item)
                return value  # Resolved after its immutable dependencies are ready.
            result = [] if kind == "array" else {} if kind == "mapping" else (
                set() if kind == "set" else self.RUN_TIME_INSTANCE(value.of, {})
            )
            memo[id(value)] = result
            pending.append((value, result, kind))
            created.append((result, "scope" if local_scope else kind))
            return result

        # Discover reachable fresh nodes first, then fill them after all shells exist.
        for anchor, shadow in context.copies.items():
            state = shadow.fields if anchor.kind == "record" else shadow
            values = state.items() if anchor.kind in ("record", "mapping", "scope") else state
            for item in values:
                if anchor.kind in ("record", "mapping", "scope"):
                    reserve(item[0])
                    reserve(item[1])
                else:
                    reserve(item)
        index = 0
        while index < len(pending):
            source, _, kind = pending[index]
            index += 1
            if len(pending) > self.MAX_EDIT_OBJECTS:
                raise ValueError("edit creates too many objects")
            if kind == "function":
                for frame in source.closure:
                    reserve(frame)
            elif kind in ("record", "mapping"):
                fields = source.fields if kind == "record" else source
                for key, value in fields.items():
                    reserve(key)
                    reserve(value)
            else:
                for value in source:
                    reserve(value)
        unique_frozen = {id(value): value for value in frozen}
        while unique_frozen:
            progress = False
            for identity, value in list(unique_frozen.items()):
                if any(id(item) in unique_frozen for item in value):
                    continue
                result = frozenset(memo.get(id(item), item) for item in value)
                memo[identity] = result
                created.append((result, "frozen"))
                del unique_frozen[identity]
                progress = True
            if not progress:
                raise ValueError("invalid cycle through immutable sets")

        def actual(value):
            return memo.get(id(value), value)

        for source, target, kind in pending:
            if kind == "function":
                target.closure[:] = [actual(frame) for frame in source.closure]
            elif kind == "array":
                target.extend(actual(value) for value in source)
            elif kind in ("mapping", "record"):
                fields = source.fields if kind == "record" else source
                destination = target.fields if kind == "record" else target
                destination.update((actual(key), actual(value)) for key, value in fields.items())
            else:
                target.update(actual(value) for value in source)

        states, stamps = dict(context.graph.states), dict(context.graph.stamps)
        for anchor, shadow in context.copies.items():
            if anchor.kind in ("scope", "mapping", "record"):
                fields = shadow.fields if anchor.kind == "record" else shadow
                states[anchor] = tuple(
                    (actual(key), actual(value)) for key, value in fields.items()
                )
            else:
                states[anchor] = tuple(actual(value) for value in shadow)
        extra = EditGraph.capture(self, extra=created)
        new_anchors = set(extra.states) - set(states)
        before_states, before_stamps = dict(context.graph.states), dict(context.graph.stamps)
        for anchor in new_anchors:
            states[anchor] = before_states[anchor] = extra.states[anchor]
            stamps[anchor] = before_stamps[anchor] = extra.stamps[anchor]
        before = EditGraph(before_states, before_stamps)
        candidate = EditGraph(states, stamps)
        if (len(states) > self.MAX_EDIT_OBJECTS
                or sum(map(len, states.values())) > self.MAX_EDIT_ITEMS):
            raise ValueError("edit snapshot exceeds the object/item limit")

        def canonical(location):
            anchor, key = location
            if key[0] == "key":
                key = "key", actual(key[1])
            return anchor, key

        writes = frozenset(canonical(location) for location in context.writes)
        reads = {canonical(location) for location in context.reads}
        # Mutable payloads are guarded too: a later mutation cannot silently alter a proposal.
        reads.update(candidate.payload_guards(writes))
        reads.update((anchor, EDIT_WHOLE) for anchor in new_anchors)
        dependencies = {canonical(key): frozenset(canonical(item) for item in values)
                        for key, values in context.dependencies.items()}
        locations = {canonical(key): value for key, value in context.locations.items()}
        after = self._edit_project(before, {key: candidate.value(key) for key in writes})
        before, after = self._prune_edit_graphs(before, after, roots, frozenset(reads) | writes)
        return RuntimeEdit(self, before, after, frozenset(reads), writes, dependencies, roots,
                           frozenset(context.allowed), frozenset(context.bindings), locations)

    def _prune_edit_graphs(self, before, after, roots, required):
        """Retain observed cells and target graphs, not unrelated old globals/history."""
        scope_names = {}
        full_scopes = set()
        for anchor, key in required:
            if anchor.kind == "scope":
                if key == EDIT_WHOLE:
                    full_scopes.add(anchor)
                elif key[0] == "binding":
                    scope_names.setdefault(anchor, set()).add(key[1])
        for root in roots:
            if isinstance(root, tuple) and root[0].kind == "scope":
                scope_names.setdefault(root[0], set()).add(root[1][1])
        anchors = {key[0] for key in required}
        anchors.update(root[0] if isinstance(root, tuple) else root for root in roots)
        all_states = dict(before.states) | after.states
        by_id = {id(anchor.obj): anchor for anchor in all_states}
        pending, visited = list(anchors), set()
        while pending:
            anchor = pending.pop()
            if anchor in visited:
                continue
            visited.add(anchor)
            for graph in (before, after):
                if anchor not in graph.states:
                    continue
                state = graph.states[anchor]
                if anchor.kind == "scope" and anchor not in full_scopes:
                    state = tuple((name, value) for name, value in state
                                  if name in scope_names.get(anchor, ()))
                values = [item for pair in state for item in pair] if anchor.kind in (
                    "scope", "mapping", "record"
                ) else state
                for value in values:
                    child = by_id.get(id(value))
                    if child is not None and child not in visited:
                        pending.append(child)
        result = []
        for graph in (before, after):
            states = {anchor: state for anchor, state in graph.states.items() if anchor in visited}
            for anchor in states:
                if anchor.kind == "scope" and anchor not in full_scopes:
                    states[anchor] = tuple((name, value) for name, value in states[anchor]
                                           if name in scope_names.get(anchor, ()))
            result.append(EditGraph(states, {anchor: graph.stamps[anchor] for anchor in states}))
        return tuple(result)

    def _edit_project(self, base, values, sources=None):
        """Build a frozen result and logical revisions without changing live objects."""
        states, stamps = dict(base.states), dict(base.stamps)
        groups = {}
        for location in values:
            groups.setdefault(location[0], []).append(location)
        for anchor, locations in groups.items():
            epoch, shape, versions, slots = stamps[anchor]
            versions = dict(versions)
            whole = anchor, EDIT_WHOLE
            if whole in values:
                state = values[whole]
                source = None if sources is None else sources.get(whole)
                if source is not None:
                    _, shape, versions, slots = source.stamps[anchor]
                    versions = dict(versions)
                else:
                    shape = self._edit_revision(whole, base.version(whole), state)
                    versions = {}
                    if anchor.kind == "array":
                        slots = tuple((shape.number, index) for index in range(len(state)))
            else:
                state = list(states[anchor]) if anchor.kind == "array" else dict(states[anchor])
                positions = {slot: index for index, slot in enumerate(slots)}
                for location in sorted(locations, key=self._edit_sort_key):
                    key, value = location[1], values[location]
                    if anchor.kind == "array":
                        if key[1] not in positions:
                            raise ValueError("edit refers to an obsolete array element")
                        state[positions[key[1]]] = value
                    elif value is EDIT_ABSENT:
                        state.pop(key[1], None)
                    else:
                        state[key[1]] = value
                    source = None if sources is None else sources.get(location)
                    versions[key] = (
                        source.version(location) if source is not None else
                        self._edit_revision(location, base.version(location), value)
                    )
                state = tuple(state) if anchor.kind == "array" else tuple(state.items())
            states[anchor] = state
            stamps[anchor] = epoch + 1, shape, versions, slots
        return EditGraph(states, stamps)

    def _require_edit(self, value, metadata):
        if type(value) is RuntimeEditReceipt:
            value = value.transition
        if type(value) is not RuntimeEdit or value.owner is not self:
            self._error("expected an edit from this runtime", metadata)
        return value

    def _edit_issue(self, kind, location, expected, actual, message, positions=None):
        line, column = (positions or {}).get(location, (1, 1))

        def display(value):
            if value is EDIT_ABSENT:
                return "<absent>"
            if type(value) is tuple:
                value = list(value)
            try:
                return format_value(value)[:500]
            except (ValueError, RecursionError, OverflowError):
                return "<value>"

        return (kind, location[0].uid, edit_label(location), display(expected), display(actual),
                message, line, column)

    def _edit_stale(self, change):
        if change.error is not None:
            return change.failure_issues()
        issues = []
        anchors = {key[0] for key in change.reads | change.writes}
        live = EditGraph({anchor: anchor.state() for anchor in anchors},
                         {anchor: anchor.stamps() for anchor in anchors})
        for location in sorted(change.reads | change.writes, key=self._edit_sort_key):
            version, value = live.version(location), live.value(location)
            if (version != change.before.version(location)
                    or not edit_same(value, change.before.value(location))):
                issues.append(self._edit_issue(
                    "stale", location, change.before.value(location), value,
                    "target or read dependency changed since staging", change.locations,
                ))
                if len(issues) >= 64:
                    break
        return tuple(issues)

    @staticmethod
    def _edit_overlaps(left, right):
        if left[0] is not right[0]:
            return False
        return left[1] == right[1] or EDIT_WHOLE in (left[1], right[1])

    def _edit_subset(self, left, right):
        if left.error is not None or right.error is not None:
            return left == right
        if not left.writes <= right.writes or not set(left.roots) <= set(right.roots):
            return False
        if not (left.reads | left.writes) <= (right.reads | right.writes):
            return False
        for origin, (reads, writes) in left.origins.items():
            included = right.origins.get(origin)
            if included is None or not reads <= included[0] or not writes <= included[1]:
                return False
        for key in left.reads | left.writes:
            if left.before.version(key) != right.before.version(key):
                return False
            if not edit_same(left.before.value(key), right.before.value(key)):
                return False
        return all(edit_same(left.after.value(key), right.after.value(key))
                   and left.after.version(key) == right.after.version(key)
                   and left.dependencies.get(key, frozenset())
                   <= right.dependencies.get(key, frozenset())
                   for key in left.writes)

    @staticmethod
    def _edit_index(locations):
        result = {}
        for anchor, key in locations:
            result.setdefault(anchor, {})[key] = (anchor, key)
        return result

    @staticmethod
    def _edit_matching(location, index):
        anchor, key = location
        entries = index.get(anchor, {})
        if key == EDIT_WHOLE:
            return entries.values()
        return tuple(entries[item] for item in (key, EDIT_WHOLE) if item in entries)

    def _edit_plan_conflicts(self, left, right, *, sequential=False):
        if left.error is not None:
            return left.failure_issues()
        if right.error is not None:
            return right.failure_issues()
        issues, seen = [], set()
        left_keys, right_keys = left.reads | left.writes, right.reads | right.writes
        left_written = {key[0] for key in left.writes}

        def add(kind, key, expected, actual, message):
            if len(issues) < 64 and (kind, key) not in seen:
                seen.add((kind, key))
                issues.append(self._edit_issue(
                    kind, key, expected, actual, message, right.locations
                ))

        expected_graph = left.after if sequential else left.before
        shared = {key[0] for key in left_keys} & {key[0] for key in right_keys}
        for anchor in shared:
            if anchor.kind != "scope":
                key = anchor, EDIT_WHOLE
                if expected_graph.version(key) != right.before.version(key):
                    add("base_mismatch", key, expected_graph.value(key), right.before.value(key),
                        "edits were captured from incompatible object revisions")
        for key in right_keys:
            if key[0] not in expected_graph.states:
                continue
            relevant = sequential and key[0] in left_written or key in left_keys
            if relevant and (
                expected_graph.version(key) != right.before.version(key)
                or not edit_same(expected_graph.value(key), right.before.value(key))
            ):
                add("base_mismatch", key, expected_graph.value(key), right.before.value(key),
                    "successor must be staged from the predecessor result" if sequential else
                    "edits captured different starting facts")
        if sequential:
            return tuple(issues[:64])
        shared_origins = {origin for origin in left.origins.keys() & right.origins.keys()
                          if left.origins[origin] == right.origins[origin]}

        def contributors(plan, position):
            result = {}
            for origin, footprints in plan.origins.items():
                for key in footprints[position]:
                    result.setdefault(key, set()).add(origin)
            return result

        identical = {key for key in left.writes & right.writes
                     if edit_same(left.after.value(key), right.after.value(key))
                     and left.after.version(key) == right.after.version(key)}
        right_writes = self._edit_index(right.writes)
        for a in left.writes:
            for b in self._edit_matching(a, right_writes):
                if not (a == b and a in identical):
                    add("write_write", a, left.after.value(a), right.after.value(b),
                        "edits propose competing writes")
                    if len(issues) >= 64:
                        return tuple(issues)
        for first, second in ((left, right), (right, left)):
            second_reads = self._edit_index(second.reads)
            writers = contributors(first, 1)
            readers = contributors(second, 0)
            for write in first.writes:
                for read in self._edit_matching(write, second_reads):
                    # Reusing a previously checked subplan is idempotent. A new
                    # operation must not consume a fact another operation writes,
                    # even when their final replacement values happen to agree.
                    participants = writers[write] | readers[read]
                    if len(participants) == 1 or participants <= shared_origins:
                        continue
                    add("read_write", write, first.after.value(write), second.before.value(read),
                        "one edit changes a fact used by the other")
                    if len(issues) >= 64:
                        return tuple(issues)
        return tuple(issues[:64])

    def _edit_external_reads(self, location, produced, graph):
        """Retain the part of an observation not supplied by a predecessor."""
        if not self._edit_matching(location, produced):
            return frozenset((location,))
        anchor, key = location
        if key != EDIT_WHOLE or EDIT_WHOLE in produced.get(anchor, {}):
            return frozenset()
        # A point write does not supply the rest of a whole-object observation.
        # Keep its structure plus every untouched slot/field/binding as guards.
        state = graph.states[anchor]
        keys = (
            (("item", slot) for slot in graph.stamps[anchor][3])
            if anchor.kind == "array" else
            (("binding" if anchor.kind == "scope" else
              "field" if anchor.kind == "record" else "key", name) for name, _ in state)
        )
        remaining = {(anchor, EDIT_SHAPE)}
        remaining.update((anchor, item) for item in keys
                         if not self._edit_matching((anchor, item), produced))
        return frozenset(remaining)

    def _edit_base_union(self, left, right, *, sequential=False):
        states, stamps = dict(left.before.states), dict(left.before.stamps)
        left_required = left.reads | left.writes
        for anchor, state in right.before.states.items():
            if anchor not in states:
                states[anchor], stamps[anchor] = state, right.before.stamps[anchor]
            elif anchor.kind == "scope":
                values = dict(states[anchor])
                epoch, shape, versions, slots = stamps[anchor]
                versions = dict(versions)
                for name, value in state:
                    location = anchor, ("binding", name)
                    if name not in values or location not in left_required:
                        if not sequential or location not in left.writes:
                            values[name] = value
                            if location[1] in right.before.stamps[anchor][2]:
                                versions[location[1]] = right.before.stamps[anchor][2][location[1]]
                states[anchor] = tuple(values.items())
                stamps[anchor] = epoch, shape, versions, slots
        for source in (left.after, right.after):
            for anchor in source.states:
                if anchor not in states:
                    states[anchor], stamps[anchor] = source.states[anchor], source.stamps[anchor]
        if (len(states) > self.MAX_EDIT_OBJECTS
                or sum(map(len, states.values())) > self.MAX_EDIT_ITEMS):
            raise ValueError("combined edit exceeds the object/item limit")
        return EditGraph(states, stamps)

    def _combine_edits(self, left, right, metadata, *, sequential=False):
        left, right = self._require_edit(left, metadata), self._require_edit(right, metadata)
        if left.error is not None:
            return left
        if right.error is not None:
            return right
        if not sequential and left == right:
            return left
        issues = self._edit_plan_conflicts(left, right, sequential=sequential)
        if issues:
            self._error(
                f"edit conflict ({issues[0][0]}): {issues[0][5]}; use conflicts{{...}} for details",
                metadata,
            )
        before = self._edit_base_union(left, right, sequential=sequential)
        values = {key: left.after.value(key) for key in left.writes}
        sources = {key: left.after for key in left.writes}
        dependencies = {key: set(value) for key, value in left.dependencies.items()}
        for key in sorted(right.writes, key=self._edit_sort_key):
            anchor, resource = key
            whole = anchor, EDIT_WHOLE
            if sequential and (whole in values or resource == EDIT_WHOLE):
                removed = [item for item in values if item[0] is anchor]
                deps = set().union(*(dependencies.get(item, set()) for item in removed))
                for item in removed:
                    values.pop(item, None)
                    sources.pop(item, None)
                    dependencies.pop(item, None)
                values[whole] = right.after.states[anchor]
                sources[whole] = right.after
                deps.update(right.dependencies.get(key, ()))
                dependencies[whole] = deps
            else:
                values[key] = right.after.value(key)
                sources[key] = right.after
                dependencies.setdefault(key, set()).update(right.dependencies.get(key, ()))
        reads = set(left.reads)
        if len(values) > self.MAX_EDIT_WRITES:
            raise ValueError("combined edit exceeds its change limit")
        left_writes = self._edit_index(left.writes)
        external = {}
        for key in right.reads:
            external[key] = (
                self._edit_external_reads(key, left_writes, left.after)
                if sequential else frozenset((key,))
            )
            reads.update(external[key])
        if len(reads) > self.MAX_EDIT_ITEMS:
            raise ValueError("combined edit exceeds the read-dependency limit")

        origins = {origin: (set(observed), set(written))
                   for origin, (observed, written) in left.origins.items()}
        for origin, (observed, written) in right.origins.items():
            target_reads, target_writes = origins.setdefault(origin, (set(), set()))
            for key in observed:
                target_reads.update(external[key])
            target_writes.update(written)
        origins = {
            origin: (frozenset(observed), frozenset(
                key if key in values else (key[0], EDIT_WHOLE)
                for key in written if key in values or (key[0], EDIT_WHOLE) in values
            )) for origin, (observed, written) in origins.items()
        }
        if sum(1 + len(r) + len(w) for r, w in origins.values()) > self.MAX_EDIT_ITEMS:
            raise ValueError("combined edit exceeds the provenance limit")
        # Close recorded derivation dependencies before allowing later subtraction.
        dependency_index = self._edit_index(dependencies)
        dependency_items = sum(map(len, dependencies.values()))
        for key, deps in dependencies.items():
            pending = list(deps)
            while pending:
                for other in self._edit_matching(pending.pop(), dependency_index):
                    if other == key:
                        continue
                    extra = dependencies[other] - deps
                    dependency_items += len(extra)
                    if dependency_items > self.MAX_EDIT_ITEMS:
                        raise ValueError("combined edit exceeds the read-dependency limit")
                    deps.update(extra)
                    pending.extend(extra)
        if dependency_items > self.MAX_EDIT_ITEMS:
            raise ValueError("combined edit exceeds the read-dependency limit")
        roots = tuple(sorted(set(left.roots) | set(right.roots), key=lambda root: (
            root[0].uid, repr(root[1])) if isinstance(root, tuple) else (root.uid, "")))
        after = self._edit_project(before, values, sources)
        return RuntimeEdit(self, before, after, frozenset(reads), frozenset(values),
                           {key: frozenset(value) for key, value in dependencies.items()}, roots,
                           left.allowed | right.allowed, left.bindings | right.bindings,
                           left.locations | right.locations, origins=origins)

    def _subtract_edits(self, left, right, metadata):
        if left.error is not None:
            return left
        if right.error is not None:
            return right
        if not self._edit_subset(right, left):
            self._error("edit subtraction requires an included edit", metadata)
        remaining = left.writes - right.writes
        for key in remaining:
            if any(self._edit_overlaps(dependency, removed)
                   for dependency in left.dependencies.get(key, ()) for removed in right.writes):
                self._error("edit subtraction would remove a required dependency", metadata)
        values = {key: left.after.value(key) for key in remaining}
        after = self._edit_project(left.before, values, {key: left.after for key in remaining})
        return RuntimeEdit(self, left.before, after, left.reads, remaining,
                           {key: left.dependencies.get(key, frozenset()) for key in remaining},
                           left.roots, left.allowed, left.bindings, left.locations,
                           origins={origin: (reads, writes & remaining)
                                    for origin, (reads, writes) in left.origins.items()})

    def _inverse_edit(self, value, metadata):
        change = self._require_edit(value, metadata)
        if change.error is not None:
            return change
        values = {key: change.before.value(key) for key in change.writes}
        after = self._edit_project(change.after, values)
        reads = set(change.writes)
        # Validate mutable payloads and any structural assumptions during reversal.
        for key in change.reads:
            if key[1] in (EDIT_WHOLE, EDIT_SHAPE):
                reads.add(key)
        dependencies, items = {}, 0
        for key in change.writes:
            guards = (
                {key} | change.before.payload_guards((key,)) | change.after.payload_guards((key,))
            )
            if key[0].kind in ("array", "mapping"):
                guards.add((key[0], EDIT_SHAPE))
            items += len(guards)
            if items > self.MAX_EDIT_ITEMS:
                raise ValueError("inverse edit exceeds the read-dependency limit")
            reads.update(guards)
            dependencies[key] = frozenset(guards)
        return RuntimeEdit(self, change.after, after, frozenset(reads), change.writes,
                           dependencies, change.roots,
                           change.allowed, change.bindings, change.locations)

    def _edit_operator(self, root, left, right):
        both = type(left) is RuntimeEdit and type(right) is RuntimeEdit
        if root.op in (self.T_EQ_ENUM_VAL, self.T_NEQ_ENUM_VAL):
            same = left == right if both else False
            return same if root.op == self.T_EQ_ENUM_VAL else not same
        if not both or left.owner is not self or right.owner is not self:
            self._error("edit operators require two edits from this runtime", root.meta_data)
        if root.op == self.T_PLUS_ENUM_VAL:
            return self._combine_edits(left, right, root.meta_data)
        if root.op == self.T_MINUS_ENUM_VAL:
            return self._subtract_edits(left, right, root.meta_data)
        if root.op in (self.T_LEQ_ENUM_VAL, self.T_LT_ENUM_VAL):
            return self._edit_subset(left, right) and (
                root.op == self.T_LEQ_ENUM_VAL or left != right
            )
        if root.op in (self.T_GTEQ_ENUM_VAL, self.T_GT_ENUM_VAL):
            return self._edit_subset(right, left) and (
                root.op == self.T_GTEQ_ENUM_VAL or left != right
            )
        self._error("unsupported edit operator", root.meta_data)

    @staticmethod
    def _commit_edit_object(anchor, state):
        if anchor.kind == "record":
            anchor.obj.fields = state
        elif anchor.kind == "array":
            anchor.obj[:] = state
        elif anchor.kind in ("mapping", "scope"):
            anchor.obj.clear()
            anchor.obj.update(state)
        elif anchor.kind == "set":
            anchor.obj.clear()
            anchor.obj.update(state)
        else:
            raise ValueError("immutable edit target")

    def _apply_edit(self, value, metadata):
        if self._edit_context is not None:
            self._error("apply and undo are not allowed while staging an edit", metadata)
        change = self._require_edit(value, metadata)
        if change.error is not None:
            return RuntimeEditResult(False, error=change.error)
        issues = self._edit_stale(change)
        if issues:
            return RuntimeEditResult(False, issues=issues)
        changed = {key[0] for key in change.writes}
        # Refresh mutable data snapshots while retaining the captured lexical view.
        live = EditGraph.capture(self, extra=[(a.obj, a.kind) for a in change.before.states
                                              if a.kind != "scope"])
        states, stamps = dict(change.before.states), dict(change.before.stamps)
        states.update(live.states)
        stamps.update(live.stamps)
        for anchor in changed:
            states[anchor], stamps[anchor] = anchor.state(), anchor.stamps()
        before = EditGraph(states, stamps)
        values = {key: change.after.value(key) for key in change.writes}
        after = self._edit_project(before, values, {key: change.after for key in values})
        transition = RuntimeEdit(self, before, after, change.reads, change.writes,
                                 change.dependencies, change.roots, change.allowed,
                                 change.bindings, change.locations, origins=change.origins)
        result = RuntimeEditResult(True, RuntimeEditReceipt(transition))
        prepared = []
        for anchor in sorted(changed, key=lambda item: item.uid):
            if anchor.kind in ("record", "mapping", "scope"):
                old, new = dict(anchor.state()), dict(after.states[anchor])
            elif anchor.kind == "array":
                old, new = list(anchor.obj), list(after.states[anchor])
            else:
                old, new = set(anchor.obj), set(after.states[anchor])
            prepared.append((anchor, old, new, anchor.stamps()))
        applied = []
        try:
            for anchor, old, new, old_stamps in prepared:
                applied.append((anchor, old, old_stamps))
                self._commit_edit_object(anchor, new)
            for anchor in changed:
                anchor.epoch, anchor.shape, anchor.versions, anchor.slots = after.stamps[anchor]
        except BaseException:
            for anchor, old, old_stamps in reversed(applied):
                self._commit_edit_object(anchor, old)
                anchor.epoch, anchor.shape, anchor.versions, anchor.slots = old_stamps
            raise
        return result
