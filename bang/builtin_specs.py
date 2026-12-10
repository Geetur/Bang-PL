"""Builtin interfaces shared by checking and execution. No values are evaluated here."""

from dataclasses import asdict, dataclass
from typing import Any

MISSING = object()


@dataclass(frozen=True, slots=True)
class BuiltinSpec:
    parameters: tuple[str, ...] = ("input",)
    required: tuple[str, ...] = ("input",)
    options: tuple[str, ...] = ()
    booleans: tuple[str, ...] = ()
    callbacks: tuple[str, ...] = ()
    aliases: tuple[tuple[str, str], ...] = ()
    variadic: bool = False
    result: str = ""
    outside_edits: bool = False


SPECS = {
    "print": BuiltinSpec(
        required=(),
        options=("sep", "end", "flush", "spread"),
        booleans=("flush", "spread"),
        variadic=True,
        outside_edits=True,
    ),
    "len": BuiltinSpec(options=("where",), callbacks=("where",)),
    "int": BuiltinSpec(options=("base",)),
    "input": BuiltinSpec(
        required=(),
        options=("strip", "eof"),
        booleans=("strip",),
        aliases=(("prompt", "input"),),
        outside_edits=True,
    ),
    "sum": BuiltinSpec(options=("initial", "transform"), callbacks=("transform",)),
    "set": BuiltinSpec(
        required=(),
        options=("frozen", "transform"),
        booleans=("frozen",),
        callbacks=("transform",),
    ),
    "dict": BuiltinSpec(
        required=(),
        options=("values", "strict"),
        booleans=("strict",),
        variadic=True,
    ),
    "min": BuiltinSpec(options=("key", "default"), callbacks=("key",), variadic=True),
    "max": BuiltinSpec(options=("key", "default"), callbacks=("key",), variadic=True),
    "sort": BuiltinSpec(
        options=("key", "reverse", "in_place"),
        booleans=("reverse", "in_place"),
        callbacks=("key",),
        variadic=True,
    ),
    "range": BuiltinSpec(
        required=(),
        options=("start", "step", "inclusive"),
        booleans=("inclusive",),
        aliases=(("stop", "input"),),
    ),
    "map": BuiltinSpec(
        parameters=("input", "transform"),
        required=("input", "transform"),
        options=("indexed",),
        booleans=("indexed",),
        callbacks=("transform",),
    ),
    "filter": BuiltinSpec(
        parameters=("input", "predicate"),
        required=("input", "predicate"),
        options=("indexed", "invert"),
        booleans=("indexed", "invert"),
        callbacks=("predicate",),
    ),
    "reduce": BuiltinSpec(
        parameters=("input", "combine", "initial"),
        required=("input", "combine"),
        options=("indexed",),
        booleans=("indexed",),
        callbacks=("combine",),
    ),
    "enumerate": BuiltinSpec(options=("start",)),
    "zip": BuiltinSpec(options=("strict",), booleans=("strict",)),
    "any": BuiltinSpec(options=("predicate",), callbacks=("predicate",)),
    "all": BuiltinSpec(options=("predicate",), callbacks=("predicate",)),
    "items": BuiltinSpec(),
    "get": BuiltinSpec(
        parameters=("input", "key", "default"),
        required=("input", "key"),
    ),
    "array": BuiltinSpec(required=()),
    "str": BuiltinSpec(),
    "float": BuiltinSpec(),
    "abs": BuiltinSpec(),
    "append": BuiltinSpec(parameters=("input", "value"), required=("input", "value")),
    "extend": BuiltinSpec(parameters=("input", "values"), required=("input", "values")),
    "pop": BuiltinSpec(parameters=("input", "index"), required=("input",)),
    "join": BuiltinSpec(options=("sep",)),
    "assert": BuiltinSpec(options=("message",)),
    "counts": BuiltinSpec(options=("key",), callbacks=("key",)),
    "group_by": BuiltinSpec(
        parameters=("input", "key"),
        required=("input", "key"),
        callbacks=("key",),
    ),
    "read": BuiltinSpec(required=(), options=("lines",), booleans=("lines",), outside_edits=True),
    "write": BuiltinSpec(
        parameters=("input", "path"),
        required=("input", "path"),
        options=("append",),
        booleans=("append",),
        outside_edits=True,
    ),
    "apply": BuiltinSpec(outside_edits=True),
    "undo": BuiltinSpec(outside_edits=True),
    "preview": BuiltinSpec(options=("before",), booleans=("before",)),
    "changes": BuiltinSpec(),
    "inverse": BuiltinSpec(),
    "compose": BuiltinSpec(parameters=("input", "other"), required=("input", "other")),
    "conflicts": BuiltinSpec(
        parameters=("input", "other"),
        required=("input",),
        options=("sequential",),
        booleans=("sequential",),
    ),
}

STANDARD_BUILTINS = {
    "keys": BuiltinSpec(result="array"),
    "values": BuiltinSpec(result="array"),
    "reverse": BuiltinSpec(),
    "unique": BuiltinSpec(result="array"),
    "flatten": BuiltinSpec(options=("depth",), result="array"),
    "first": BuiltinSpec(options=("default",)),
    "last": BuiltinSpec(options=("default",)),
    "prod": BuiltinSpec(options=("initial",), result="number"),
    "round": BuiltinSpec(options=("digits",), result="number"),
    "floor": BuiltinSpec(result="number"),
    "ceil": BuiltinSpec(result="number"),
    "sqrt": BuiltinSpec(result="number"),
    "pi": BuiltinSpec(parameters=(), required=(), result="number"),
    "gcd": BuiltinSpec(parameters=("input", "other"), required=("input", "other"), result="number"),
    "strip": BuiltinSpec(options=("chars",), result="string"),
    "replace": BuiltinSpec(
        parameters=("input", "old", "new"),
        required=("input", "old", "new"),
        options=("count",),
        result="string",
    ),
    "lower": BuiltinSpec(result="string"),
    "upper": BuiltinSpec(result="string"),
    "startswith": BuiltinSpec(
        parameters=("input", "prefix"), required=("input", "prefix"), result="boolean"
    ),
    "endswith": BuiltinSpec(
        parameters=("input", "suffix"), required=("input", "suffix"), result="boolean"
    ),
    "find": BuiltinSpec(
        parameters=("input", "needle"),
        required=("input", "needle"),
        options=("start", "stop"),
        result="number",
    ),
    "split": BuiltinSpec(options=("sep", "maxsplit"), result="array"),
    "parse_json": BuiltinSpec(),
    "stringify_json": BuiltinSpec(options=("indent",), result="string"),
    "parse_csv": BuiltinSpec(options=("sep",), result="array"),
    "stringify_csv": BuiltinSpec(options=("sep",), result="string"),
    "args": BuiltinSpec(parameters=(), required=(), result="array"),
    "env": BuiltinSpec(options=("default",), outside_edits=True),
    "exit": BuiltinSpec(parameters=("code",), required=(), result="none", outside_edits=True),
    "clock": BuiltinSpec(parameters=(), required=(), result="number", outside_edits=True),
    "random": BuiltinSpec(
        parameters=(), required=(), options=("seed",), result="number", outside_edits=True
    ),
    "heap": BuiltinSpec(required=(), options=("max",), booleans=("max",)),
    "heap_push": BuiltinSpec(
        parameters=("input", "value"),
        required=("input", "value"),
        options=("priority",),
        outside_edits=True,
    ),
    "heap_peek": BuiltinSpec(options=("default",), outside_edits=True),
    "heap_pop": BuiltinSpec(options=("default",), outside_edits=True),
    "deque": BuiltinSpec(required=()),
    "deque_push": BuiltinSpec(
        parameters=("input", "value"),
        required=("input", "value"),
        options=("front",),
        booleans=("front",),
        outside_edits=True,
    ),
    "deque_peek": BuiltinSpec(
        options=("front", "default"), booleans=("front",), outside_edits=True
    ),
    "deque_pop": BuiltinSpec(options=("front", "default"), booleans=("front",), outside_edits=True),
}
SPECS.update(STANDARD_BUILTINS)


def builtin_binding_schema():
    """Keep runtime policy and return type metadata out of the bytecode ABI."""
    return {
        name: {
            key: value
            for key, value in asdict(spec).items()
            if key not in ("result", "outside_edits")
        }
        for name, spec in SPECS.items()
    }


@dataclass(slots=True)
class BoundBuiltin:
    values: dict[str, Any]
    items: tuple[Any, ...] = ()
    uncertain_order: bool = False


def bind_builtin(name, arguments, keyword_names=(), *, kind_of=None):
    spec = SPECS[name]
    aliases = dict(spec.aliases)
    allowed = set(spec.parameters) | set(spec.options)
    supplied = {}
    positional = []
    named_seen = False
    labels = keyword_names or (None,) * len(arguments)
    for label, value in zip(labels, arguments, strict=True):
        if label is None:
            if named_seen:
                raise ValueError("positional arguments must precede named arguments")
            positional.append(value)
            continue
        named_seen = True
        original = label
        label = aliases.get(label, label)
        if label not in allowed:
            options = ", ".join(spec.parameters + spec.options)
            raise ValueError(f"{name} has no option '{original}'; allowed parameters: {options}")
        if label in supplied:
            raise ValueError(f"{name} received multiple values for '{label}'")
        supplied[label] = value

    uncertain = False
    if name in ("map", "filter", "reduce") and len(positional) >= 2 and "input" not in supplied:
        first = kind_of(positional[0]) if kind_of else "unknown"
        second = kind_of(positional[1]) if kind_of else "unknown"
        if first == "callable" and second == "iterable":
            positional[:2] = positional[1], positional[0]
        elif first in ("callable", "unknown") and second in ("iterable", "unknown"):
            uncertain = True

    if spec.variadic:
        if positional and "input" in supplied:
            raise ValueError(f"{name} received multiple values for 'input'")
        items = (
            tuple(positional)
            if positional
            else ((supplied["input"],) if "input" in supplied else ())
        )
        if len(positional) == 1:
            supplied["input"] = positional[0]
    else:
        parameters = spec.parameters
        if name == "range" and len(positional) > 1:
            parameters = ("start", "input", "step")
        if len(positional) > len(parameters):
            if name in ("sum", "set"):
                raise ValueError(f"{name} expects one iterable input; put the values in an array")
            raise ValueError(
                f"{name} received too many positional arguments "
                f"(expected at most {len(parameters)}, got {len(positional)})"
            )
        for parameter, value in zip(parameters, positional, strict=False):
            if parameter in supplied:
                raise ValueError(f"{name} received multiple values for '{parameter}'")
            supplied[parameter] = value
        items = ()

    for parameter in spec.required:
        present = parameter in supplied or (parameter == "input" and spec.variadic and bool(items))
        if not present:
            raise ValueError(f"{name} is missing required argument '{parameter}'")
    return BoundBuiltin(supplied, items, uncertain)
