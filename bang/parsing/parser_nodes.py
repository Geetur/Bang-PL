from dataclasses import dataclass, field
from typing import Any

from bang.lexing.lexer import Lexeme

# data types


# it is probably worth switching around the
# type declarations for these data classes to reduce
# ambiguity but its intutive enough and python
# really dosent enforce it so i will ignore for now
@dataclass(slots=True)
class IntegerLiteralNode:
    value: Any
    meta_data: Lexeme

    def __repr__(self) -> str:
        return f"IntegerLiteral({self.value})"


@dataclass(slots=True)
class FloatLiteralNode:
    value: Any
    meta_data: Lexeme

    def __repr__(self) -> str:
        return f"FloatLiteral({self.value})"


@dataclass(slots=True)
class StringLiteralNode:
    value: Any
    # the meta_data here could change but I've opted to just store the meta_data
    # to the left quote for error checking purposes because I can't think
    # of any errors where it would be necessary to highlight the entire string
    meta_data: Lexeme

    def __repr__(self) -> str:
        return f"StringLiteral({self.value!r})"


@dataclass(slots=True)
class IdentifierNode:
    value: Any
    meta_data: Lexeme

    def __repr__(self) -> str:
        return f"IdentifierNode({self.value!r})"


@dataclass(slots=True)
class BooleanLiteralNode:
    value: Any
    meta_data: Lexeme

    def __repr__(self) -> str:
        return f"BooleanLiteral({self.value})"


@dataclass(slots=True)
class NoneLiteralNode:
    value: Any
    meta_data: Lexeme

    def __repr__(self):
        return f"{self.value}"


@dataclass(slots=True)
class ErrorLiteralNode:
    value: Any
    meta_data: Lexeme


@dataclass(slots=True)
class ExpressionNode:
    root_expr: Any
    meta_data: Lexeme | None = None

    def __repr__(self):
        return f"root_expr: {self.root_expr}"


@dataclass(slots=True)
class InterpolatedStringNode:
    parts: tuple[str | ExpressionNode, ...]
    meta_data: Lexeme


@dataclass(slots=True)
class SliceNode:
    start: ExpressionNode | None
    stop: ExpressionNode | None
    step: ExpressionNode | None
    meta_data: Lexeme


@dataclass(slots=True)
class BinOpNode:
    left: Any
    op: int
    meta_data: Lexeme
    right: Any

    def __repr__(self):
        return f""" BinOpNode(\n
            left: {self.left}\n
            op: {self.op}\n
            right: {self.right}\n
        ) """


@dataclass(slots=True)
class UnaryOPNode:
    op: int
    meta_data: Lexeme
    operand: Any

    def __repr__(self):
        return f"UnaryOp({self.op}, {self.operand})"


@dataclass(slots=True)
class ArrayLiteralNode:
    elements: list[ExpressionNode]
    meta_data: Lexeme

    def __repr__(self):
        return f"ArrayLiteral({self.elements!r})"


@dataclass(slots=True)
class IndexNode:
    base: Any  # the expression evaluating to an array
    index: list[ExpressionNode]  # the expression for the index
    meta_data: Lexeme

    def __repr__(self):
        return f""" IndexNode (\n
                 base: ({self.base!r},\n 
                 index: {self.index!r})\n
                 )"""


@dataclass(slots=True)
class AssignmentNode:
    left_hand: IdentifierNode
    op: int
    meta_data: Lexeme
    right_hand: ExpressionNode

    def __repr__(self):
        return f"""AssignmentNode(\n 
                   left_hand: {self.left_hand},\n
                   op: {self.op},\n
                   right_hand: {self.right_hand}\n
                    ) """


# collection of anything (expressions, loops, ifs)
@dataclass(slots=True)
class BlockNode:
    block: list[Any] = field(default_factory=list)

    def __repr__(self):
        return f"Block: {[i for i in self.block]}"


@dataclass(slots=True)
class EditNode:
    roots: list[ExpressionNode]
    meta_data: Lexeme
    left_hand: Any = None
    op: int | None = None
    return_result: bool = False
    body: BlockNode = field(default_factory=BlockNode)


# ifs
@dataclass(slots=True)
class IFNode:
    condition: ExpressionNode
    meta_data: Lexeme
    body: BlockNode = field(default_factory=BlockNode)
    elif_branch: BlockNode = field(default_factory=BlockNode)
    else_branch: BlockNode = field(default_factory=BlockNode)

    def __repr__(self) -> str:
        return f"""
            IfNode(\n"
              condition={self.condition!r},\n
              then_branch={self.body!r},\n
              elif_branch={self.elif_branch}
              else_branch={self.else_branch!r}\n
           )"""


@dataclass(slots=True)
class ElifNode:
    condition: ExpressionNode
    meta_data: Lexeme
    body: BlockNode = field(default_factory=BlockNode)

    def __repr__(self) -> str:
        return f"""
            ElifNode(\n
            condition={self.condition!r},\n
            then_branch={self.body!r},\n
            )"""


# loops
@dataclass(slots=True)
class ForNode:
    variable: IdentifierNode | ArrayLiteralNode
    bound: ExpressionNode
    meta_data: Lexeme
    body: BlockNode = field(default_factory=BlockNode)

    def __repr__(self) -> str:
        return f"""
            ForNode(\n
            variable={self.variable!r},\n
            bound={self.bound!r},\n
             body={self.body!r}\n
            """


@dataclass(slots=True)
class WhileNode:
    condition: ExpressionNode
    meta_data: Lexeme
    body: BlockNode = field(default_factory=BlockNode)

    def __repr__(self) -> str:
        return f"""
            WhileNode(\n
            condition={self.condition!r},\n
            body={self.body!r}\n
            """


# single token control flow constructs


@dataclass(slots=True)
class ElseNode:
    meta_data: Lexeme
    body: BlockNode = field(default_factory=BlockNode)

    def __repr__(self):
        return f"""ElseNode(\n
                  body= {self.body}\n
                 )
        """


@dataclass(slots=True)
class BreakNode:
    meta_data: Lexeme

    def __repr__(self):
        return "break"


@dataclass(slots=True)
class EndNode:
    meta_data: Lexeme

    def __repr__(self):
        return "end"


@dataclass(slots=True)
class ContinueNode:
    meta_data: Lexeme

    def __repr__(self):
        return "continue"


@dataclass(slots=True)
class ReturnNode:
    meta_data: Lexeme

    expression: ExpressionNode

    def __repr__(self):
        return f"return {self.expression}"


@dataclass(slots=True)
class ParameterNode:
    name: str
    default: ExpressionNode | None
    meta_data: Lexeme


@dataclass(slots=True)
class FunctionNode:
    name: str | None
    meta_data: Lexeme
    arg_list_name: str | None
    return_expr: ReturnNode | None = None
    body: BlockNode = field(default_factory=BlockNode)
    parameters: tuple[ParameterNode, ...] | None = None

    def __repr__(self) -> str:
        return f"""
            FunctionNode(\n
            name={self.name!r},\n
            arg_list={self.arg_list_name!r}\n
            parameters={self.parameters!r}\n
            body={self.body!r}\n
            return={self.return_expr!r},\n
            """


@dataclass(slots=True)
class CallNode:
    name: IdentifierNode
    args: list[Any]
    meta_data: Lexeme
    keyword_names: tuple[str | None, ...] = ()

    def __repr__(self) -> str:
        return f"""
            CallNode(\n
            name={self.name!r},\n
            arg_list={self.args!r}\n
            keywords={self.keyword_names!r}\n
            """


@dataclass(slots=True)
class DataClassNode:
    name: str
    fields: list[str]
    meta_data: Lexeme


@dataclass(slots=True)
class FieldAccessNode:
    base: Any
    field: list[str]
    meta_data: Lexeme
    field_meta_data: list[Lexeme] = field(default_factory=list)


ARRAY_LITERAL_NODE_CLASS = ArrayLiteralNode
ASSIGNMENT_NODE_CLASS = AssignmentNode
BIN_OP_NODE_CLASS = BinOpNode
BOOLEAN_LITERAL_NODE_CLASS = BooleanLiteralNode
BREAK_NODE_CLASS = BreakNode
CALL_NODE_CLASS = CallNode
CONTINUE_NODE_CLASS = ContinueNode
DATA_CLASS_NODE_CLASS = DataClassNode
ELIF_NODE_CLASS = ElifNode
ELSE_NODE_CLASS = ElseNode
BLOCK_NODE_CLASS = BlockNode
EXPRESSION_NODE_CLASS = ExpressionNode
FIELD_ACCESS_NODE_CLASS = FieldAccessNode
FLOAT_LITERAL_NODE_CLASS = FloatLiteralNode
FOR_NODE_CLASS = ForNode
FUNCTION_NODE_CLASS = FunctionNode
IDENTIFIER_NODE_CLASS = IdentifierNode
IF_NODE_CLASS = IFNode
INDEX_NODE_CLASS = IndexNode
INTEGER_LITERAL_NODE_CLASS = IntegerLiteralNode
INTERPOLATED_STRING_NODE_CLASS = InterpolatedStringNode
NONE_LITERAL_NODE_CLASS = NoneLiteralNode
ERROR_LITERAL_NODE_CLASS = ErrorLiteralNode
RETURN_NODE_CLASS = ReturnNode
STRING_LITERAL_NODE_CLASS = StringLiteralNode
SLICE_NODE_CLASS = SliceNode
END_NODE_CLASS = EndNode
UNARY_OP_NODE_CLASS = UnaryOPNode
WHILE_NODE_CLASS = WhileNode
EDIT_NODE_CLASS = EditNode
