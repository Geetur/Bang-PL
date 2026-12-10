# bang/cli.py
from __future__ import annotations

import argparse
import sys

from .lexing.lexer import Lexer, LexerError
from .parsing.control_flow_parser import ControlFlowParser
from .parsing.expression_parser import ExpressionParser, ParserError
from .runtime.evaluator import Evaluator, EvaluatorError
from .runtime.stdlib import ProgramExit
from .semantic.semantic_analysis import SemanticAnalysis, SemanticError


def run_file(
    path: str,
    *,
    show_tokens=False,
    show_ast=False,
    trace=False,
    no_fs=False,
    max_call_depth=None,
    program_args=(),
    allow_env=False,
    allow_clock=False,
) -> int:
    try:
        lex = Lexer(path)
        tokens = lex.tokenizer()

        ex = ExpressionParser(tokens, lex.text)
        ex.split()
        if show_tokens:
            print(ex.post_split)
        ex.loading_into_algos()

        cf = ControlFlowParser(lex.text, ex.post_SYA)
        roots = cf.blockenize()
        if show_ast:
            try:
                print(roots)
            except RecursionError:
                print("AST is too deep to display.", file=sys.stderr)

        SemanticAnalysis(lex.text, roots).walk_program()

        Evaluator(
            lex.text,
            roots,
            allow_fs=not no_fs,
            max_call_depth=max_call_depth,
            trace=trace,
            program_args=program_args,
            allow_env=allow_env,
            allow_clock=allow_clock,
        ).eval_program()
        return 0
    except ProgramExit as stop:
        return stop.code
    except OSError as e:
        print(f"[FileError] {e}", file=sys.stderr)
        return 1
    except LexerError as e:
        print(e, file=sys.stderr)
        return 1
    except ParserError as e:
        print(e, file=sys.stderr)
        return 2
    except SemanticError as e:
        print(e, file=sys.stderr)
        return 3
    except EvaluatorError as e:
        print(e, file=sys.stderr)
        return 4


def positive_integer(value):
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bang", description="Bang language runner")
    p.add_argument("file", help="Path to a .bang file")
    p.add_argument("program_args", nargs="*", help="Script arguments, preferably after --")
    p.add_argument("--tokens", action="store_true", help="Print tokens before running")
    p.add_argument("--ast", action="store_true", help="Print parsed block AST before running")
    p.add_argument(
        "--trace", action="store_true", help="Trace statements, calls, and edits to stderr"
    )
    p.add_argument(
        "--no-fs", action="store_true", help="Disable program file reads/writes; allow stdin"
    )
    p.add_argument("--allow-env", action="store_true", help="Allow reading environment variables")
    p.add_argument("--allow-clock", action="store_true", help="Allow reading the wall clock")
    p.add_argument(
        "--max-call-depth",
        type=positive_integer,
        metavar="N",
        help=f"Maximum nested Bang calls (default: {Evaluator.MAX_CALL_DEPTH})",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    code = run_file(
        args.file,
        show_tokens=args.tokens,
        show_ast=args.ast,
        trace=args.trace,
        no_fs=args.no_fs,
        max_call_depth=args.max_call_depth,
        program_args=args.program_args,
        allow_env=args.allow_env,
        allow_clock=args.allow_clock,
    )
    sys.exit(code)
