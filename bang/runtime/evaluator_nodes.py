from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakValueDictionary

from bang.parsing.parser_nodes import BlockNode, ParameterNode


@dataclass(slots=True, eq=False)
class runtime_function:
    body: BlockNode
    params_name: str | None
    closure: list
    parameters: tuple[ParameterNode, ...] | None = None
    name: str | None = None
    line: int = 1
    signature: tuple = field(init=False, repr=False)
    parameter_names: tuple = field(init=False, repr=False)
    positional_only_fast: bool = field(init=False, repr=False)

    def __post_init__(self):
        self.signature = tuple(
            (parameter.name, parameter.default is not None) for parameter in self.parameters or ()
        )
        self.parameter_names = tuple(name for name, _ in self.signature)
        self.positional_only_fast = self.params_name is None and all(
            not has_default for _, has_default in self.signature
        )

    def __deepcopy__(self, memo):
        return self

    def __repr__(self) -> str:
        return format_value(self)


@dataclass(slots=True, eq=False)
class runtime_builtin:
    name: str
    implementation: Callable[..., object]

    def __call__(self, args, metadata):
        return self.implementation(args, metadata)

    def __deepcopy__(self, memo):
        return self

    def __repr__(self) -> str:
        return format_value(self)


@dataclass(slots=True, eq=False)
class runtime_dataclass:
    fields: tuple[str, ...]
    name: str = "<data>"

    def __deepcopy__(self, memo):
        return self

    def __repr__(self) -> str:
        return format_value(self)


@dataclass(slots=True, eq=False)
class runtime_instance:
    of: runtime_dataclass
    fields: dict  # field_name -> value

    def __repr__(self) -> str:
        return format_value(self)


def format_value(value):
    """Format Bang values without exposing Python objects or recursing on cycles.

    Top-level strings are output verbatim; strings inside data are quoted.
    The active path distinguishes cycles from ordinary shared references.
    """
    output = []
    active = set()
    tasks = [("value", value, False)]
    while tasks:
        action, current, quoted = tasks.pop()
        if action == "text":
            output.append(current)
            continue
        if action == "leave":
            active.remove(current)
            continue
        typ = type(current)
        if typ is str:
            output.append(repr(current) if quoted else current)
        elif typ is bool:
            output.append("1" if current else "0")
        elif typ in (int, float):
            output.append(str(current))
        elif current is None:
            output.append("none")
        elif typ is runtime_function:
            output.append(
                f"<fn {current.name}>"
                if current.name is not None
                else f"<anonymous fn at line {current.line}>"
            )
        elif typ is runtime_builtin:
            output.append(f"<builtin {current.name}>")
        elif typ is runtime_dataclass:
            output.append(f"<data {current.name} [{', '.join(current.fields)}]>")
        elif typ is RuntimeEdit:
            if current.error is not None:
                output.append("<failed edit: ")
                tasks.extend((("text", ">", False), ("value", current.error, False)))
            else:
                output.append(f"<edit: {len(current.writes)} changes>")
            if current.error is None and not quoted and current.writes:
                tasks.append(("value", current.change_values(), True))
        elif typ is RuntimeEditError:
            if current is ERROR_VALUE:
                output.append("error")
            else:
                output.append(f"error{{{current.message!r}}}")
        elif typ is RuntimeEditReceipt:
            output.append(f"<edit receipt: {len(current.transition.writes)} changes>")
        elif typ is RuntimeEditResult:
            if current.error is not None:
                output.append("<edit application failed: ")
                tasks.extend((("text", ">", False), ("value", current.error, False)))
            else:
                output.append(
                    "<edit applied>" if current.ok else f"<edit conflict: {len(current.issues)}>"
                )
        elif typ in (list, dict, set, frozenset, runtime_instance):
            identity = id(current)
            if typ is list:
                opening, closing, cycle = "[", "]", "[...]"
            elif typ is frozenset:
                opening, closing, cycle = "frozen{", "}", "frozen{...}"
            elif typ is runtime_instance:
                opening, closing = current.of.name + "{", "}"
                cycle = opening + "...}"
            elif typ is set and not current:
                output.append("set()")
                continue
            else:
                opening, closing, cycle = "{", "}", "{...}"
            if identity in active:
                output.append(cycle)
                continue
            active.add(identity)
            output.append(opening)
            contents = []
            if typ in (dict, runtime_instance):
                fields = current.fields if typ is runtime_instance else current
                for position, (key, item) in enumerate(fields.items()):
                    if position:
                        contents.append(("text", ", ", False))
                    if typ is runtime_instance:
                        contents.append(("text", key + "=", False))
                    else:
                        contents.extend((("value", key, True), ("text", ": ", False)))
                    contents.append(("value", item, True))
            else:
                for position, item in enumerate(current):
                    if position:
                        contents.append(("text", ", ", False))
                    contents.append(("value", item, True))
            tasks.extend((("leave", identity, False), ("text", closing, False)))
            tasks.extend(reversed(contents))
        else:
            output.append(f"<{typ.__name__}>")
    return "".join(output)


RUN_TIME_INSTANCE = runtime_instance
RUN_TIME_DATACLASS = runtime_dataclass
RUN_TIME_FUNCTION = runtime_function
RUN_TIME_BUILTIN = runtime_builtin


# Edit values keep immutable snapshots and opaque handles to their original targets.
# The evaluator's handle registry is weak; live edits/receipts retain needed objects.
EDIT_ABSENT = object()
EDIT_WHOLE = ("whole",)
EDIT_SHAPE = ("shape",)


def edit_kind(value):
    return {list: "array", dict: "mapping", set: "set", frozenset: "frozen",
            runtime_instance: "record"}.get(type(value))


def edit_same(left, right):
    """Compare captured states without traversing live mutable object graphs."""
    pending = [(left, right)]
    while pending:
        a, b = pending.pop()
        if a is b:
            continue
        if type(a) is tuple and type(b) is tuple:
            if len(a) != len(b):
                return False
            pending.extend(zip(a, b, strict=True))
        elif type(a) is type(b) and type(a) in (int, float, bool, str, frozenset):
            if a != b:
                return False
        else:
            return False
    return True


@dataclass(eq=False)
class EditAnchor:
    obj: Any
    kind: str
    uid: int
    epoch: int = 0
    shape: int = 0
    versions: dict = field(default_factory=dict)
    slots: tuple = ()
    next_slot: int = 0

    def state(self):
        if self.kind == "record":
            return tuple(self.obj.fields.items())
        if self.kind in ("mapping", "scope"):
            return tuple(self.obj.items())
        return tuple(self.obj)

    def stamps(self):
        return self.epoch, self.shape, dict(self.versions), self.slots


@dataclass(frozen=True, eq=False)
class EditRevision:
    number: int


@dataclass(eq=False)
class EditGraph:
    states: dict
    stamps: dict
    _lookups: dict = field(default_factory=dict, init=False, repr=False)
    _identities: dict = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def capture(cls, evaluator, scopes=(), extra=()):
        states, stamps, visited_functions = {}, {}, set()
        pending = [(scope, "scope") for scope in scopes]
        pending.extend((value, kind) for value, kind in extra)
        items = 0
        while pending:
            value, kind = pending.pop()
            if type(value) is runtime_function:
                if id(value) not in visited_functions:
                    visited_functions.add(id(value))
                    pending.extend((scope, "scope") for scope in value.closure)
                continue
            kind = kind or edit_kind(value)
            if kind is None:
                continue
            anchor = evaluator._edit_anchor(value, kind)
            if anchor in states:
                continue
            state = anchor.state()
            states[anchor], stamps[anchor] = state, anchor.stamps()
            items += len(state)
            if len(states) > evaluator.MAX_EDIT_OBJECTS or items > evaluator.MAX_EDIT_ITEMS:
                raise ValueError("edit snapshot exceeds the object/item limit")
            if kind in ("record", "mapping", "scope"):
                for key, item in state:
                    pending.extend(((key, None), (item, None)))
            else:
                pending.extend((item, None) for item in state)
        return cls(states, stamps)

    def version(self, location):
        anchor, key = location
        epoch, shape, versions, _ = self.stamps[anchor]
        if key == EDIT_WHOLE:
            return shape, frozenset(versions.items())
        if key == EDIT_SHAPE:
            return shape
        return versions.get(key, 0)

    def value(self, location):
        anchor, key = location
        state = self.states[anchor]
        if key == EDIT_WHOLE:
            return state
        if key == EDIT_SHAPE:
            if anchor.kind == "array":
                return self.stamps[anchor][3]
            if anchor.kind in ("record", "mapping", "scope"):
                return tuple(k for k, _ in state)
            return state
        if key[0] == "item":
            if anchor not in self._lookups:
                self._lookups[anchor] = {
                    slot: index for index, slot in enumerate(self.stamps[anchor][3])
                }
            position = self._lookups[anchor].get(key[1], len(state))
            return state[position] if position < len(state) else EDIT_ABSENT
        if anchor not in self._lookups:
            self._lookups[anchor] = dict(state)
        return self._lookups[anchor].get(key[1], EDIT_ABSENT)

    def clone(self, existing=None):
        """Copy a frozen graph iteratively, preserving cycles and shared references."""
        copies = dict(existing or {})
        fresh = set(self.states) - set(copies)
        by_id = {id(anchor.obj): anchor for anchor in self.states}
        frozen = []
        for anchor in self.states:
            if anchor not in fresh:
                continue
            kind = anchor.kind
            if kind == "array":
                copies[anchor] = []
            elif kind in ("mapping", "scope"):
                copies[anchor] = {}
            elif kind == "record":
                copies[anchor] = runtime_instance(anchor.obj.of, {})
            elif kind == "set":
                copies[anchor] = set()
            else:
                frozen.append(anchor)

        def resolve(value):
            anchor = by_id.get(id(value))
            return copies[anchor] if anchor is not None else value

        while frozen:
            remaining = []
            for anchor in frozen:
                if any(by_id.get(id(value)) in frozen for value in self.states[anchor]):
                    remaining.append(anchor)
                else:
                    copies[anchor] = frozenset(resolve(value) for value in self.states[anchor])
            if len(remaining) == len(frozen):
                raise ValueError("invalid cycle through immutable sets")
            frozen = remaining
        for anchor, state in self.states.items():
            if anchor not in fresh:
                continue
            obj = copies[anchor]
            if anchor.kind == "array":
                obj.extend(resolve(value) for value in state)
            elif anchor.kind in ("mapping", "scope", "record"):
                target = obj.fields if anchor.kind == "record" else obj
                target.update((resolve(key), resolve(value)) for key, value in state)
            elif anchor.kind == "set":
                obj.update(resolve(value) for value in state)
        return copies, resolve

    def preview(self, roots):
        _, resolve = self.clone()
        values = [
            resolve(self.value(root) if isinstance(root, tuple) else root.obj) for root in roots
        ]
        return values[0] if len(values) == 1 else values

    def payload_guards(self, locations):
        """Mutable values published/restored by writes must retain their snapshots."""
        pending = []
        for anchor, key in locations:
            value = self.value((anchor, key))
            if key != EDIT_WHOLE:
                pending.append(value)
            elif anchor.kind in ("mapping", "record", "scope"):
                pending.extend(item for pair in value for item in pair)
            else:
                pending.extend(value)
        if not self._identities:
            self._identities = {id(anchor.obj): anchor for anchor in self.states}
        by_id = self._identities
        seen, guards = set(), set()
        while pending:
            value = pending.pop()
            if id(value) in seen:
                continue
            seen.add(id(value))
            anchor = by_id.get(id(value))
            if anchor is None:
                continue
            guards.add((anchor, EDIT_WHOLE))
            state = self.states[anchor]
            if anchor.kind in ("record", "mapping", "scope"):
                pending.extend(item for pair in state for item in pair)
            else:
                pending.extend(state)
        return guards


_CHANGE_TYPE = runtime_dataclass(
    ("target", "kind", "key", "before", "after", "before_exists", "after_exists", "line", "column"),
    "EditChange",
)
_CONFLICT_TYPE = runtime_dataclass(
    ("kind", "target", "key", "expected", "actual", "message", "line", "column"), "EditConflict"
)


def edit_label(location):
    anchor, key = location
    if key == EDIT_WHOLE:
        return "contents"
    if key == EDIT_SHAPE:
        return "structure"
    if key[0] == "item":
        return f"[{key[1][1]}]"
    return format_value(key[1])


@dataclass(frozen=True, eq=False)
class RuntimeEditError:
    kind: str
    message: str
    line: int
    column: int
    end_column: int
    source: str
    diagnostic: str

    def __eq__(self, other):
        # Public equality is a failure-category check. Snapshot guards and
        # sticky-edit identity checks deliberately retain identity semantics.
        return type(other) is RuntimeEditError

    def __hash__(self):
        return hash(RuntimeEditError)

    def __deepcopy__(self, memo):
        return self


ERROR_VALUE = RuntimeEditError("error", "", 0, 0, 0, "", "")


@dataclass(frozen=True, eq=False)
class RuntimeEdit:
    owner: Any
    before: EditGraph
    after: EditGraph
    reads: frozenset
    writes: frozenset
    dependencies: dict
    roots: tuple
    allowed: frozenset
    bindings: frozenset
    locations: dict
    error: RuntimeEditError | None = None
    origins: dict | None = field(default=None, repr=False)

    __hash__ = None

    def __post_init__(self):
        if self.origins is None:
            # Equal results do not identify independently staged operations.
            # Keep only immutable footprints, never a predecessor plan/history.
            object.__setattr__(self, "origins", {} if self.error is not None else {
                object(): (self.reads, self.writes)
            })

    def __deepcopy__(self, memo):
        return self

    def __len__(self):
        return len(self.writes)

    def __bool__(self):
        return self.error is None

    def __eq__(self, other):
        if type(other) is not RuntimeEdit or self.owner is not other.owner:
            return False
        if self.error is not None or other.error is not None:
            return self.error is other.error
        if self.origins != other.origins:
            return False
        if ((self.writes, self.reads, frozenset(self.roots))
                != (other.writes, other.reads, frozenset(other.roots))):
            return False
        for location in self.reads | self.writes:
            if self.before.version(location) != other.before.version(location):
                return False
            if not edit_same(self.before.value(location), other.before.value(location)):
                return False
        return self.dependencies == other.dependencies and all(
            edit_same(self.after.value(key), other.after.value(key))
            and self.after.version(key) == other.after.version(key) for key in self.writes
        )

    def change_values(self):
        _, before = self.before.clone()
        _, after = self.after.clone()
        result = []
        for location in sorted(self.writes, key=lambda item: (item[0].uid, edit_label(item))):
            anchor, key = location
            old, new = self.before.value(location), self.after.value(location)
            line, column = self.locations.get(location, (1, 1))

            def visible(value, resolve):
                if value is EDIT_ABSENT:
                    return None
                if key == EDIT_WHOLE:
                    if anchor.kind in ("mapping", "scope", "record"):
                        return {resolve(k): resolve(v) for k, v in value}
                    return [resolve(item) for item in value]
                return resolve(value)

            fields = (anchor.uid, key[0], edit_label(location), visible(old, before),
                      visible(new, after), int(old is not EDIT_ABSENT), int(new is not EDIT_ABSENT),
                      line, column)
            result.append(runtime_instance(
                _CHANGE_TYPE, dict(zip(_CHANGE_TYPE.fields, fields, strict=True))
            ))
        return result

    def public_field(self, name):
        if name == "ok":
            return int(self.error is None)
        if name == "error":
            return self.error
        if name == "before":
            return self.error if self.error is not None else self.before.preview(self.roots)
        if name == "after":
            return self.error if self.error is not None else self.after.preview(self.roots)
        if name == "changes":
            return self.change_values()
        if name == "count":
            return len(self.writes)
        raise KeyError(name)

    def failure_issues(self):
        error = self.error
        return (("staging_error", 0, "stage", "valid edit", error.message, error.message,
                 error.line, error.column),) if error is not None else ()


@dataclass(frozen=True, eq=False)
class RuntimeEditReceipt:
    transition: RuntimeEdit

    def __deepcopy__(self, memo):
        return self


@dataclass(frozen=True, eq=False)
class RuntimeEditResult:
    ok: bool
    receipt: RuntimeEditReceipt | None = None
    issues: tuple = ()
    error: RuntimeEditError | None = None

    def __deepcopy__(self, memo):
        return self

    def __bool__(self):
        return self.ok

    def conflict_values(self):
        return [
            runtime_instance(_CONFLICT_TYPE, dict(zip(_CONFLICT_TYPE.fields, issue, strict=True)))
            for issue in self.issues
        ]


class EditScope(dict):
    """Weak-referenceable staging frame; ordinary dictionaries are not weakrefable."""

    __slots__ = ("__weakref__",)


class EditContext:
    def __init__(self, owner, graph, allowed, bindings, metadata):
        self.owner, self.graph, self.metadata = owner, graph, metadata
        self.allowed, self.bindings = set(allowed), set(bindings)
        self.copies, self.resolve = graph.clone()
        self.reverse = {id(value): anchor for anchor, value in self.copies.items()}
        # A bare id set outlives dead frames, whose addresses can be recycled
        # for list/map payloads. Track actual live frames without retaining
        # every temporary call frame and its arguments until staging ends.
        self.locals = WeakValueDictionary()
        self.functions = set()
        self.reads, self.writes = set(), set()
        self.dependencies, self.locations = {}, {}
        self.dependency_items = 0
        self.steps = 0

    def tick(self):
        self.steps += 1
        if self.steps > self.owner.MAX_EDIT_STEPS:
            self.owner._error("edit staging exceeds its instruction limit", self.metadata)

    def scope(self, frame):
        if self.locals.get(id(frame)) is frame or id(frame) in self.reverse:
            return frame
        anchor = self.owner._edit_anchor(frame, "scope")
        if anchor not in self.copies:
            extra = EditGraph.capture(self.owner, extra=((frame, "scope"),))
            for other in extra.states:
                if other not in self.graph.states:
                    self.graph.states[other] = extra.states[other]
                    self.graph.stamps[other] = extra.stamps[other]
            self.copies, self.resolve = self.graph.clone(self.copies)
            self.reverse = {id(value): item for item, value in self.copies.items()}
        return self.copies[anchor]

    def key(self, obj, key, role=None):
        anchor = self.reverse.get(id(obj))
        if anchor is None:
            return None
        if role == "binding":
            return anchor, ("binding", key)
        if anchor.kind == "record":
            return anchor, ("field", key)
        if anchor.kind == "array":
            if isinstance(key, slice) or (anchor, EDIT_WHOLE) in self.writes:
                return anchor, EDIT_WHOLE
            index = key if key >= 0 else len(obj) + key
            slots = self.graph.stamps[anchor][3]
            if not 0 <= index < len(slots):
                return anchor, EDIT_WHOLE
            return anchor, ("item", slots[index])
        if anchor.kind == "mapping":
            original = self.original_key(key)
            for stored, _ in self.graph.states[anchor]:
                if stored is original or stored == original:
                    original = stored
                    break
            return anchor, ("key", original)
        return anchor, EDIT_WHOLE

    def original_key(self, value):
        anchor = self.reverse.get(id(value))
        if anchor is not None:
            return anchor.obj
        if type(value) is frozenset:
            return frozenset(self.original_key(item) for item in value)
        return value

    def read(self, obj, key=EDIT_WHOLE, role=None):
        anchor = self.reverse.get(id(obj))
        if anchor is None:
            return
        if key in (EDIT_WHOLE, EDIT_SHAPE):
            location = anchor, key
        else:
            location = self.key(obj, key, role)
        if location is not None:
            self.reads.add(location)
            if anchor.kind in ("array", "mapping") and location[1] != EDIT_WHOLE:
                self.reads.add((anchor, EDIT_SHAPE))

    def observe(self, value, *, deep=True):
        pending, seen = [value], set()
        while pending:
            item = pending.pop()
            if id(item) in seen:
                continue
            seen.add(id(item))
            anchor = self.reverse.get(id(item))
            kind = edit_kind(item)
            if anchor is not None and anchor.kind != "scope":
                self.reads.add((anchor, EDIT_WHOLE))
            if not deep:
                continue
            if kind == "record":
                pending.extend(item.fields.values())
            elif kind == "mapping":
                pending.extend(item.keys())
                pending.extend(item.values())
            elif kind is not None:
                pending.extend(item)

    def permit(self, obj, key, role=None, metadata=None):
        location = self.key(obj, key, role)
        if location is None:
            return
        anchor, _ = location
        allowed = location in self.bindings if anchor.kind == "scope" else anchor in self.allowed
        if not allowed:
            self.owner._error("edit cannot write an undeclared target or captured binding",
                              metadata or self.metadata)

    def wrote(self, obj, key, *, role=None, structural=False, metadata=None):
        location = self.key(obj, key, role)
        if location is None:
            return
        anchor, _ = location
        if structural:
            location = anchor, EDIT_WHOLE
        if location[1] == EDIT_WHOLE:
            for item in tuple(self.dependencies):
                if item[0] is anchor:
                    self.dependency_items -= len(self.dependencies.pop(item))
            self.writes = {item for item in self.writes if item[0] is not anchor}
        elif (anchor, EDIT_WHOLE) in self.writes:
            location = anchor, EDIT_WHOLE
        self.writes.add(location)
        self.dependency_items += len(self.reads) - len(self.dependencies.get(location, ()))
        if self.dependency_items > self.owner.MAX_EDIT_ITEMS:
            self.owner._error("edit exceeds its read-dependency limit", self.metadata)
        self.dependencies[location] = frozenset(self.reads)
        token = metadata or self.metadata
        self.locations[location] = token.line, token.column_start
        if anchor.kind in ("array", "mapping"):
            self.reads.add((anchor, EDIT_SHAPE))
        if len(self.writes) > self.owner.MAX_EDIT_WRITES:
            self.owner._error("edit exceeds its change limit", self.metadata)
