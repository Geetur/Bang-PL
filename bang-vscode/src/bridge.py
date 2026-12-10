"""Run or check Bang using the vendored reference implementation."""

import json
import sys
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("Bang for VS Code requires Python 3.10 or newer.")

if sys.argv[1:] == ["probe"]:
    print(json.dumps(sys.executable))
    sys.exit(0)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor"))

from bang.lexing.lexer import Lexer, LexerError
from bang.parsing.control_flow_parser import ControlFlowParser
from bang.parsing.expression_parser import ExpressionParser, ParserError
from bang.runtime.evaluator import Evaluator, EvaluatorError
from bang.runtime.stdlib import ProgramExit
from bang.semantic.semantic_analysis import SemanticAnalysis, SemanticError


class BufferLexer(Lexer):
    def __init__(self, source):
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        if self.SENTINEL in source:
            raise LexerError(
                "NUL characters are not allowed in source", source, source.index(self.SENTINEL)
            )
        self.text = source + self.SENTINEL
        self.tokens = []


def check(lexer):
    expressions = ExpressionParser(lexer.tokenizer(), lexer.text)
    expressions.split()
    expressions.loading_into_algos()
    roots = ControlFlowParser(lexer.text, expressions.post_SYA).blockenize()
    SemanticAnalysis(lexer.text, roots).walk_program()
    return roots


def diagnostic(error):
    if isinstance(error, LexerError):
        line, start, end = error.line_num, error.col, error.col + 1
    else:
        line, start, end = error.row, error.start, error.end
    return {
        "kind": type(error).__name__,
        "message": str(error.msg),
        "line": line,
        "start": start,
        "end": end,
    }


def utf16_column(source, line, column):
    lines = source.split("\n")
    if 1 <= line <= len(lines):
        return len(lines[line - 1][: max(0, column - 1)].encode("utf-16-le")) // 2 + 1
    return 1


def main():
    if sys.argv[1:] == ["check"]:
        try:
            lexer = BufferLexer(sys.stdin.buffer.read().decode("utf-8"))
            check(lexer)
        except (LexerError, ParserError, SemanticError) as error:
            print(json.dumps([diagnostic(error)]))
        else:
            print("[]")
        return 0

    if len(sys.argv) == 3 and sys.argv[1] == "run":
        path = Path(sys.argv[2]).resolve()
        try:
            lexer = Lexer(path)
            roots = check(lexer)
            Evaluator(lexer.text, roots).eval_program()
        except ProgramExit as stop:
            return stop.code
        except (LexerError, ParserError, SemanticError, EvaluatorError) as error:
            failure = diagnostic(error)
            column = utf16_column(error.text, failure["line"], failure["start"])
            message = " ".join(failure["message"].splitlines())
            print(f'{path}:{failure["line"]}:{column}: BANG ERROR {message}', file=sys.stderr)
            print(error, file=sys.stderr)
            return {LexerError: 1, ParserError: 2, SemanticError: 3, EvaluatorError: 4}[type(error)]
        except OSError as error:
            print(f"[FileError] {error}", file=sys.stderr)
            return 1
        return 0

    sys.exit("Usage: bridge.py probe | check | run FILE")


if __name__ == "__main__":
    sys.exit(main())
