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


def array_difference(left, right):
    """Remove one left occurrence per right occurrence; retain item identities."""
    unused, result = list(right), []
    for value in left:
        try:
            position = unused.index(value)
        except ValueError:
            result.append(value)
        else:
            unused.pop(position)
    return result


def array_scalar_values(values, scalar, operation):
    """Map a numeric scalar operation over nested arrays without host recursion."""
    if type(scalar) not in (int, float, bool):
        raise TypeError("array arithmetic requires a numeric scalar")
    result, active = [], {id(values)}
    frames = [(iter(values), result, id(values))]
    while frames:
        iterator, target, identity = frames[-1]
        try:
            value = next(iterator)
        except StopIteration:
            frames.pop()
            active.remove(identity)
            continue
        if type(value) is list:
            if id(value) in active:
                raise ValueError("array arithmetic cannot contain cycles")
            nested = []
            target.append(nested)
            active.add(id(value))
            frames.append((iter(value), nested, id(value)))
        elif type(value) in (int, float, bool):
            target.append(operation(value, scalar))
        else:
            raise TypeError("array arithmetic requires numeric elements")
    return result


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


class EditOperations:
    """Edit-plan algebra, validation, and atomic commit shared by the evaluator."""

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
            self._trace("apply.failed", metadata, change.error.message)
            return RuntimeEditResult(False, error=change.error)
        issues = self._edit_stale(change)
        if issues:
            self._trace("apply.conflict", metadata, str(len(issues)) + " conflicts")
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
        self._trace("apply.ok", metadata, str(len(change.writes)) + " writes")
        return result
