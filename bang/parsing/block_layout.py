"""Translate indentation at logical statement boundaries into block endings."""

from dataclasses import dataclass, replace

from bang.lexing.lexer_tokens import T_END_ENUM_VAL, T_IDENT_ENUM_VAL, Lexeme
from bang.parsing.parser_nodes import (
    EDIT_NODE_CLASS,
    ELIF_NODE_CLASS,
    ELSE_NODE_CLASS,
    END_NODE_CLASS,
    FOR_NODE_CLASS,
    FUNCTION_NODE_CLASS,
    IF_NODE_CLASS,
    WHILE_NODE_CLASS,
)

_BLOCK_NAMES = {
    IF_NODE_CLASS: "if",
    FOR_NODE_CLASS: "for",
    WHILE_NODE_CLASS: "while",
    FUNCTION_NODE_CLASS: "fn",
    EDIT_NODE_CLASS: "edit",
}
_BRANCHES = (ELIF_NODE_CLASS, ELSE_NODE_CLASS)


def block_style_directive(tokens):
    if len(tokens) < 2 or tokens[0].type_enum_id != T_IDENT_ENUM_VAL or tokens[0].value != "use":
        return None
    mode = tokens[1]
    if mode.type_enum_id == T_END_ENUM_VAL:
        return "end"
    if mode.type_enum_id == T_IDENT_ENUM_VAL and mode.value == "indent":
        return "indent"
    return None


def indentation_prefix(source_line):
    trimmed = source_line.lstrip(" \t")
    return source_line[: len(source_line) - len(trimmed)]


@dataclass(slots=True)
class _Block:
    kind: type
    prefix: str
    header: Lexeme
    last_header_line: int
    body_prefix: str | None = None

    def expects_body(self, fail, location):
        name = (
            self.header.value
            if self.header.value in ("elif", "else")
            else _BLOCK_NAMES[self.kind]
        )
        fail(f"expected an indented body after '{name}'", location)


def lower_indentation(source, statements, nodes, starts, fail):
    if not statements:
        return nodes

    physical_lines = source.split("\n")
    result, blocks = [], []

    def close(location):
        blocks.pop()
        result.append(END_NODE_CLASS(replace(location, type_enum_id=T_END_ENUM_VAL, value="end")))

    for index, statement in enumerate(statements):
        first, last = statement[0], statement[-1]
        start = starts[index]
        stop = starts[index + 1] if index + 1 < len(starts) else len(nodes)
        kind = type(nodes[start]) if start < stop else None
        branch = kind in _BRANCHES
        prefix = indentation_prefix(physical_lines[first.line - 1])

        if blocks and blocks[-1].body_prefix is None:
            frame = blocks[-1]
            if first.line <= frame.last_header_line or not (
                len(prefix) > len(frame.prefix) and prefix.startswith(frame.prefix)
            ):
                frame.expects_body(fail, first)
            frame.body_prefix = prefix

        dedented = False
        while blocks:
            frame = blocks[-1]
            if (branch and frame.kind is IF_NODE_CLASS and prefix == frame.prefix) or (
                prefix.startswith(frame.body_prefix)
            ):
                break
            close(first)
            dedented = True

        if branch:
            if not blocks or blocks[-1].kind is not IF_NODE_CLASS or prefix != blocks[-1].prefix:
                fail(f"'{first.value}' must align with its 'if' in a 'use indent' file", first)
            frame = blocks[-1]
            frame.header, frame.last_header_line, frame.body_prefix = first, last.line, None
        else:
            expected = blocks[-1].body_prefix if blocks else ""
            if prefix != expected:
                message = (
                    "dedent does not match an enclosing indentation level"
                    if dedented
                    else "unexpected indentation"
                )
                fail(message, first)
            if kind in _BLOCK_NAMES and stop == start + 1:
                blocks.append(_Block(kind, prefix, first, last.line))

        result.extend(nodes[start:stop])

    if blocks and blocks[-1].body_prefix is None:
        frame = blocks[-1]
        frame.expects_body(fail, frame.header)
    while blocks:
        close(statements[-1][-1])
    return result
