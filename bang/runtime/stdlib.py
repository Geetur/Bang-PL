"""Collection, text, data, process, and queue builtins."""

import heapq
import math
import os
import time
from collections import deque
from dataclasses import dataclass

from bang.builtin_specs import MISSING
from bang.diagnostics import type_name
from bang.runtime import data_formats

_NUMBERS = (int, bool, float)
_INTEGERS = (int, bool)
_MASK64 = (1 << 64) - 1


class ProgramExit(Exception):
    """An explicit exit from Bang, handled by the caller running the program."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(slots=True, eq=False)
class HeapEntry:
    priority: object
    order: int
    value: object
    descending: bool

    def __lt__(self, other):
        if self.priority == other.priority:
            return self.order < other.order
        if self.descending:
            return self.priority > other.priority
        return self.priority < other.priority


class Heap:
    __slots__ = ("entries", "descending", "next_order")

    def __init__(self, descending):
        self.entries = []
        self.descending = descending
        self.next_order = 0

    def __deepcopy__(self, memo):
        return self


class Deque:
    __slots__ = ("items",)

    def __init__(self, values):
        self.items = deque(values)

    def __deepcopy__(self, memo):
        return self


class StandardBuiltins:
    def text_argument(self, name, values, key, metadata, default=MISSING):
        value = values.get(key, default)
        if type(value) is not str:
            self.fail(f"{name} parameter '{key}' must be a string", metadata)
        return value

    def integer_argument(self, name, values, key, metadata, default=MISSING):
        value = values.get(key, default)
        if type(value) not in _INTEGERS:
            self.fail(f"{name} parameter '{key}' must be an integer", metadata)
        return value

    def number_argument(self, name, value, metadata):
        if type(value) not in _NUMBERS:
            self.fail(f"{name} expects a number (got {type_name(value)})", metadata)
        return value

    def do_keys(self, bound, metadata):
        return list(self.mapping("keys", bound.values["input"], metadata))

    def do_values(self, bound, metadata):
        return list(self.mapping("values", bound.values["input"], metadata).values())

    def do_reverse(self, bound, metadata):
        value = bound.values["input"]
        if type(value) is str:
            return value[::-1]
        return self.iterable("reverse", value, metadata)[::-1]

    def do_unique(self, bound, metadata):
        result, seen, unhashable = [], set(), []
        for value in self.iterable("unique", bound.values["input"], metadata):
            try:
                if value in seen or value in unhashable:
                    continue
                seen.add(value)
            except TypeError:
                if value in result:
                    continue
                unhashable.append(value)
            result.append(value)
        return result

    def do_flatten(self, bound, metadata):
        value = self._array_target("flatten", bound, metadata)
        depth = self.integer_argument("flatten", bound.values, "depth", metadata, 1)
        if depth < 0:
            self.fail("flatten depth must be nonnegative", metadata)
        result = []
        active = {id(value)}
        stack = [(id(value), iter(value), depth)]
        while stack:
            identity, entries, remaining = stack[-1]
            item = next(entries, MISSING)
            if item is MISSING:
                active.remove(identity)
                stack.pop()
            elif remaining and type(item) is list:
                if id(item) in active:
                    self.fail("flatten cannot expand a cyclic array", metadata)
                active.add(id(item))
                stack.append((id(item), iter(item), remaining - 1))
            else:
                result.append(item)
        return result

    def endpoint(self, name, bound, metadata):
        value = bound.values["input"]
        if type(value) not in (list, str):
            value = self.iterable(name, value, metadata)
        if not value:
            return bound.values.get("default")
        return value[0 if name == "first" else -1]

    def do_first(self, bound, metadata):
        return self.endpoint("first", bound, metadata)

    def do_last(self, bound, metadata):
        return self.endpoint("last", bound, metadata)

    def do_prod(self, bound, metadata):
        values = self.iterable("prod", bound.values["input"], metadata)
        result = bound.values.get("initial", 1)
        if type(result) not in _NUMBERS:
            self.fail("prod initial value must be a number", metadata)
        for item in values:
            if type(item) not in _NUMBERS:
                self.fail("prod items must be numbers", metadata)
            try:
                result = self.evaluator._checked_real_result(result * item)
            except (ValueError, OverflowError):
                self.fail("prod result must be finite", metadata)
        return result

    def do_round(self, bound, metadata):
        number = self.number_argument("round", bound.values["input"], metadata)
        if "digits" not in bound.values:
            return round(number)
        digits = self.integer_argument("round", bound.values, "digits", metadata)
        if type(number) in _INTEGERS and digits < -number.bit_length():
            return 0
        try:
            return round(number, digits)
        except OverflowError:
            self.fail("round result must be finite", metadata)

    def do_floor(self, bound, metadata):
        return math.floor(self.number_argument("floor", bound.values["input"], metadata))

    def do_ceil(self, bound, metadata):
        return math.ceil(self.number_argument("ceil", bound.values["input"], metadata))

    def do_sqrt(self, bound, metadata):
        value = self.number_argument("sqrt", bound.values["input"], metadata)
        if value < 0:
            self.fail("sqrt expects a nonnegative number", metadata)
        try:
            return math.sqrt(value)
        except OverflowError:
            self.fail("sqrt input is too large for a float", metadata)

    def do_pi(self, bound, metadata):
        return math.pi

    def do_gcd(self, bound, metadata):
        return math.gcd(
            self.integer_argument("gcd", bound.values, "input", metadata),
            self.integer_argument("gcd", bound.values, "other", metadata),
        )

    def do_strip(self, bound, metadata):
        value = self.text_argument("strip", bound.values, "input", metadata)
        chars = (
            self.text_argument("strip", bound.values, "chars", metadata)
            if "chars" in bound.values
            else None
        )
        return value.strip(chars)

    def do_replace(self, bound, metadata):
        value = self.text_argument("replace", bound.values, "input", metadata)
        old = self.text_argument("replace", bound.values, "old", metadata)
        new = self.text_argument("replace", bound.values, "new", metadata)
        count = self.integer_argument("replace", bound.values, "count", metadata, -1)
        return value.replace(old, new, min(len(value) + 1, max(-1, count)))

    def do_lower(self, bound, metadata):
        return self.text_argument("lower", bound.values, "input", metadata).lower()

    def do_upper(self, bound, metadata):
        return self.text_argument("upper", bound.values, "input", metadata).upper()

    def do_startswith(self, bound, metadata):
        value = self.text_argument("startswith", bound.values, "input", metadata)
        prefix = self.text_argument("startswith", bound.values, "prefix", metadata)
        return value.startswith(prefix)

    def do_endswith(self, bound, metadata):
        value = self.text_argument("endswith", bound.values, "input", metadata)
        suffix = self.text_argument("endswith", bound.values, "suffix", metadata)
        return value.endswith(suffix)

    def do_find(self, bound, metadata):
        value = self.text_argument("find", bound.values, "input", metadata)
        needle = self.text_argument("find", bound.values, "needle", metadata)
        start = self.integer_argument("find", bound.values, "start", metadata, 0)
        stop = self.integer_argument("find", bound.values, "stop", metadata, len(value))
        return value.find(needle, start, stop)

    def do_split(self, bound, metadata):
        value = self.text_argument("split", bound.values, "input", metadata)
        sep = (
            self.text_argument("split", bound.values, "sep", metadata)
            if "sep" in bound.values
            else None
        )
        if sep == "":
            self.fail("split separator must not be empty", metadata)
        count = self.integer_argument("split", bound.values, "maxsplit", metadata, -1)
        return value.split(sep, min(len(value), max(-1, count)))

    def do_parse_json(self, bound, metadata):
        value = self.text_argument("parse_json", bound.values, "input", metadata)
        try:
            return data_formats.parse_json(value)
        except (ValueError, RecursionError):
            self.fail("parse_json expects valid JSON with unique keys and finite numbers", metadata)

    def do_stringify_json(self, bound, metadata):
        indent = self.integer_argument("stringify_json", bound.values, "indent", metadata, 0)
        if not 0 <= indent <= data_formats.JSON_INDENT:
            self.fail("stringify_json indent must be from 0 through 16", metadata)
        try:
            return data_formats.stringify_json(bound.values["input"], indent)
        except ValueError as error:
            self.fail(f"stringify_json: {error}", metadata)

    def csv_separator(self, name, values, metadata):
        separator = self.text_argument(name, values, "sep", metadata, ",")
        if len(separator) != 1 or separator in '"\r\n\0':
            self.fail(
                f"{name} sep must be one character other than a quote, line ending, or NUL",
                metadata,
            )
        return separator

    def do_parse_csv(self, bound, metadata):
        value = self.text_argument("parse_csv", bound.values, "input", metadata)
        sep = self.csv_separator("parse_csv", bound.values, metadata)
        try:
            return data_formats.parse_csv(value, sep)
        except ValueError as error:
            self.fail(f"parse_csv: {error}", metadata)

    def do_stringify_csv(self, bound, metadata):
        sep = self.csv_separator("stringify_csv", bound.values, metadata)
        try:
            return data_formats.stringify_csv(bound.values["input"], sep)
        except ValueError as error:
            self.fail(str(error), metadata)

    def do_args(self, bound, metadata):
        try:
            for arg in self.evaluator.program_args:
                arg.encode("utf-8")
        except UnicodeEncodeError:
            self.fail("args contains text that is not valid UTF-8", metadata)
        return list(self.evaluator.program_args)

    def do_env(self, bound, metadata):
        name = self.text_argument("env", bound.values, "input", metadata)
        if not name or "\0" in name or "=" in name:
            self.fail("env expects a nonempty name without '=' or NUL", metadata)
        if not self.evaluator.allow_env:
            self.fail("environment access is disabled (enable --allow-env)", metadata)
        value = os.environ.get(name)
        if value is None:
            return bound.values.get("default")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            self.fail("env value is not valid UTF-8", metadata)
        return value

    def do_exit(self, bound, metadata):
        code = self.integer_argument("exit", bound.values, "code", metadata, 0)
        if not 0 <= code <= 255:
            self.fail("exit code must be from 0 through 255", metadata)
        raise ProgramExit(int(code))

    def do_clock(self, bound, metadata):
        if not self.evaluator.allow_clock:
            self.fail("clock access is disabled (enable --allow-clock)", metadata)
        return time.time()

    def do_random(self, bound, metadata):
        if "seed" in bound.values:
            seed = self.integer_argument("random", bound.values, "seed", metadata)
            self.random_state = seed & _MASK64
        self.random_state = (self.random_state + 0x9E3779B97F4A7C15) & _MASK64
        bits = self.random_state
        bits = ((bits ^ (bits >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
        bits = ((bits ^ (bits >> 27)) * 0x94D049BB133111EB) & _MASK64
        return ((bits ^ (bits >> 31)) >> 11) / (1 << 53)

    def queue_handle(self, name, value, kind, metadata):
        if type(value) is not kind:
            self.fail(
                f"{name} expects a {kind.__name__.lower()} input (got {type_name(value)})",
                metadata,
            )
        return value

    def heap_entry(self, target, value, priority, metadata):
        if type(priority) not in _NUMBERS + (str,):
            self.fail("heap priorities must be numbers or strings", metadata)
        if target.entries and (type(priority) is str) != (type(target.entries[0].priority) is str):
            self.fail("heap priorities must all be numeric or all be strings", metadata)
        entry = HeapEntry(priority, target.next_order, value, target.descending)
        target.next_order += 1
        return entry

    def do_heap(self, bound, metadata):
        target = Heap(bool(bound.values.get("max", False)))
        for value in self.iterable("heap", bound.values.get("input", []), metadata):
            target.entries.append(self.heap_entry(target, value, value, metadata))
        heapq.heapify(target.entries)
        return target

    def do_heap_push(self, bound, metadata):
        target = self.queue_handle("heap_push", bound.values["input"], Heap, metadata)
        value = bound.values["value"]
        entry = self.heap_entry(target, value, bound.values.get("priority", value), metadata)
        heapq.heappush(target.entries, entry)
        return target

    def do_heap_peek(self, bound, metadata):
        target = self.queue_handle("heap_peek", bound.values["input"], Heap, metadata)
        return target.entries[0].value if target.entries else bound.values.get("default")

    def do_heap_pop(self, bound, metadata):
        target = self.queue_handle("heap_pop", bound.values["input"], Heap, metadata)
        if not target.entries:
            return bound.values.get("default")
        return heapq.heappop(target.entries).value

    def do_deque(self, bound, metadata):
        return Deque(self.iterable("deque", bound.values.get("input", []), metadata))

    def do_deque_push(self, bound, metadata):
        target = self.queue_handle("deque_push", bound.values["input"], Deque, metadata)
        if bound.values.get("front", False):
            target.items.appendleft(bound.values["value"])
        else:
            target.items.append(bound.values["value"])
        return target

    def do_deque_peek(self, bound, metadata):
        target = self.queue_handle("deque_peek", bound.values["input"], Deque, metadata)
        if not target.items:
            return bound.values.get("default")
        return target.items[0 if bound.values.get("front", True) else -1]

    def do_deque_pop(self, bound, metadata):
        target = self.queue_handle("deque_pop", bound.values["input"], Deque, metadata)
        if not target.items:
            return bound.values.get("default")
        return target.items.popleft() if bound.values.get("front", True) else target.items.pop()
