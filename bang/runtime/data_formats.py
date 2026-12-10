"""JSON values and delimited rows for the scripting builtins."""

import csv
import io
import json
import math

from bang.runtime.evaluator_nodes import format_value

JSON_DEPTH = 256
JSON_DIGITS = 4300
JSON_INDENT = 16
_JSON_INT_LIMIT = 10 ** JSON_DIGITS


def _json_members(entries):
    result = {}
    for key, value in entries:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def _json_integer(text):
    if len(text.removeprefix("-")) > JSON_DIGITS:
        raise ValueError("integer exceeds the digit limit")
    return int(text)


def _json_constant(_text):
    raise ValueError("non-finite number")


def _check_utf8(string):
    try:
        string.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("JSON strings must be valid UTF-8") from error


def _check_json(value, active, depth):
    if depth > JSON_DEPTH:
        raise ValueError("JSON nesting is too deep")
    kind = type(value)
    if kind in (list, dict):
        identity = id(value)
        if identity in active:
            raise ValueError("cyclic data cannot be encoded as JSON")
        active.add(identity)
        if kind is dict:
            for key in value:
                if type(key) is not str:
                    raise ValueError("JSON object keys must be strings")
                _check_utf8(key)
            entries = value.values()
        else:
            entries = value
        for entry in entries:
            _check_json(entry, active, depth + 1)
        active.remove(identity)
    elif kind is str:
        _check_utf8(value)
    elif kind is float:
        if not math.isfinite(value):
            raise ValueError("JSON numbers must be finite")
    elif kind is int:
        if abs(value) >= _JSON_INT_LIMIT:
            raise ValueError("integer exceeds the digit limit")
    elif kind is not bool and value is not None:
        raise ValueError("value cannot be encoded as JSON")


def parse_json(text):
    result = json.loads(
        text,
        object_pairs_hook=_json_members,
        parse_int=_json_integer,
        parse_constant=_json_constant,
    )
    _check_json(result, set(), 0)
    return result


def stringify_json(value, indent):
    _check_json(value, set(), 0)
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        indent=indent or None,
        separators=(",", ": " if indent else ":"),
    )


def parse_csv(text, separator):
    rows, row, field = [], [], []
    state = "start"
    cursor = 0
    while cursor < len(text):
        char = text[cursor]
        cursor += 1
        if state == "quoted":
            if char != '"':
                field.append(char)
            elif cursor < len(text) and text[cursor] == '"':
                field.append(char)
                cursor += 1
            else:
                state = "closed"
        elif char == separator:
            row.append("".join(field))
            field.clear()
            state = "start"
        elif char in "\r\n":
            if state != "start" or row:
                row.append("".join(field))
            rows.append(row)
            row, field = [], []
            state = "start"
            if char == "\r" and cursor < len(text) and text[cursor] == "\n":
                cursor += 1
        elif state == "closed":
            raise ValueError("unexpected character after closing quote")
        elif char == '"' and state == "start":
            state = "quoted"
        else:
            field.append(char)
            state = "bare"
    if state == "quoted":
        raise ValueError("unterminated quoted field")
    if state != "start" or row:
        row.append("".join(field))
        rows.append(row)
    return rows


def stringify_csv(rows, separator):
    if type(rows) is not list or any(type(row) is not list for row in rows):
        raise ValueError("stringify_csv expects an array of rows")
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=separator, lineterminator="\r\n")
    for row in rows:
        if any(cell is not None and type(cell) not in (str, int, bool, float) for cell in row):
            raise ValueError("stringify_csv cells must be strings, numbers, or none")
        writer.writerow("" if cell is None else format_value(cell) for cell in row)
    return output.getvalue()
