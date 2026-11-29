# Bang – A Minimalistic Array-Centric Scripting Language

> **Built for prototyping. No ceremony.**

**Bang** is a small scripting language built around expressive array operations, flexible function calls, and a readable Python interpreter. Edits are values: describe a change, inspect it, combine it, and apply it with checked undo. Bang also supports destructuring, first-class functions, persistent closures, and records, with separate stages for **lexing → expression parsing → control-flow parsing → semantic analysis → evaluation**.

This repository contains the language's from-scratch reference implementation, examples, and correctness tests. Each stage is accessible on its own, making Bang a practical codebase for exploring how an interpreter works and extending it with new behavior.

![Bang programming language](Bang.png)

---

## Table of Contents

1. [Motivation](#motivation)
2. [Key Language Features](#key-language-features)
3. [Architecture Overview](#architecture-overview)
4. [File / Module Guide](#file--module-guide)
5. [Getting Started](#getting-started)
6. [Running Bang Code](#running-bang-code)
7. [Examples!](#examples)
8. [None and Error Values](#none-and-error-values)
9. [Edits](#edits)
10. [Stabilized Behavior](#stabilized-behavior)
11. [Function Arguments](#function-arguments)
12. [Running the Test-Suite](#running-the-test-suite)
13. [Extending the Language](#extending-the-language)
14. [Project Roadmap](#project-roadmap)
15. [Contributing](#contributing)
16. [License](#license)

---

## Motivation

Bang explores how much useful behavior can fit into a small, approachable language. Arrays are central: you can combine them, operate on corresponding elements, destructure results, and pass a variable number of arguments as an array.

The interpreter is also part of the project. Parsing, checking, and execution live in separate modules, so you can follow a program from source text to runtime values and understand where each language rule is implemented.

## Key Language Features

* **Array-centric operators:** concatenate with `+`, remove matching elements with `-`, and perform element-wise `*`, `/`, and `//`, including singleton broadcasting. `[1,2] * 2` repeats each element and produces `[1,1,2,2]`.
* **First-class edits:** `change = edit target ... end` stages an isolated change. Runtime failures become immutable error values on the edit. Preview valid edits, merge compatible changes, compose successors, apply atomically, and undo with a receipt that checks for intervening changes.
* **Indexing, slicing, and destructuring:** `grid[row,column]` or `grid[row][column]`, `values[1:5]`, `values[::-1]`, `[a,b] = pair`, and `for [name,score] results`.
* **Readable multiline expressions:** calls, arrays, indexes, and grouped expressions continue across newlines inside balanced delimiters. Trailing commas are accepted.
* **Interpolated strings:** `f"{name} scored {score} points"`, literal brace escaping, and checked string escapes such as `\n`, `\"`, and `\\`.
* **Familiar expressions and control flow:** arithmetic, comparisons, membership with `in`, short-circuit `&&` and `||`, unary `!`, and `if`, `elif`, `else`, `for`, `while`, `break`, and `continue`.
* **Flexible function interfaces:** a variadic argument array, that array combined with named options, or a fixed list of declared parameters. Defaults evaluate per call.
* **First-class functions and persistent closures:** named block functions, `fn square {x} return x*x`, anonymous `fn {x} return x*x`, and captured state that persists across calls.
* **Records, sets, and dictionaries:** define record types with `data`, access fields with `.`, and construct sets and dictionaries with `set{...}` and `dict{...}`.
* **A compact builtin library:** output and input with `print`/`input`, conversion with `int`, eager `map`/`filter`/`reduce`, and `len`, `sum`, `min`, `max`, `sort`, `range`, `set`, and `dict`.
* **Checks at both stages:** semantic analysis validates bindings, known type information, and control-flow placement; runtime checks handle values that remain dynamic.

## Architecture Overview

A `.bang` file passes through five stages:

```mermaid
flowchart LR
    L["Lexer"] -->|Tokens| E["Expression parser"]
    E -->|Statement ASTs| C["Control-flow parser"]
    C -->|Nested AST| S["Semantic checker"]
    S -->|Checked program| R["Evaluator"]
```

The expression parser uses shunting-yard parsing to resolve precedence and build expression trees. The control-flow parser organizes statements into blocks. Semantic analysis checks what can be established before execution, and the evaluator executes the resulting program with runtime validation.

## File / Module Guide

| Path | Responsibility |
|------|----------------|
| `bang/lexing/lexer.py` | Reads UTF-8 source and produces tokens with source locations. |
| `bang/lexing/lexer_tokens.py` | Defines token types, keywords, and symbols. |
| `bang/parsing/expression_parser.py` | Parses expressions, assignments, function declarations, and calls. |
| `bang/parsing/control_flow_parser.py` | Organizes statements into nested control-flow and function blocks. |
| `bang/parsing/parser_nodes.py` | Defines the AST nodes shared by later stages. |
| `bang/calling.py` | Shares argument-binding rules between the checker and evaluator. |
| `bang/builtin_specs.py` | Defines builtin inputs, options, aliases, and shared binding. |
| `bang/runtime/builtins.py` | Implements builtin behavior and callback traversal. |
| `bang/semantic/builtin_analysis.py` | Checks builtin calls and invalidates facts affected by callbacks. |
| `bang/diagnostics.py` | Renders source locations and describes invalid values and operations. |
| `bang/semantic/semantic_analysis.py` | Checks bindings, available type facts, and control-flow placement. |
| `bang/semantic/semantic_nodes.py` | Defines the checker's type and value facts. |
| `bang/runtime/evaluator.py` | Executes programs and implements builtins and operator behavior. |
| `bang/runtime/evaluator_nodes.py` | Represents runtime values and formats readable output, including cycles. |
| `bang/cli.py` | Implements the `bang` command and diagnostic exit handling. |
| `bang/tests/test_regressions.py` | Checks behavior across stages, including output, errors, and scope cleanup. |

## Getting Started

**Python 3.10 or newer** is required. The interpreter uses the Python standard library; development tools are optional extras.

```bash
# 1. Clone the repository
git clone https://github.com/Geetur/Bang-PL.git
cd Bang-PL

# 2. Create a virtual environment
python -m venv .venv
```

Activate the environment on **Linux/macOS**:

```bash
source .venv/bin/activate
```

Or on **Windows PowerShell**:

```powershell
.venv\Scripts\Activate.ps1
```

Install Bang in editable mode:

```bash
python -m pip install -e .
```

For development, install the test and lint tools and enable the Git hooks:

```bash
python -m pip install -e ".[dev]"
pre-commit install
```

Editable installation makes source changes available without reinstalling the package.

## Running Bang Code

Run a source file with the installed command:

```bash
bang examples/input2.bang
```

You can also run Bang directly from the repository root:

```bash
python -m bang examples/input2.bang
```

To inspect the tokens or AST before execution:

```bash
bang examples/input2.bang --tokens
bang examples/input2.bang --ast
```

To disable filesystem access from a program, run:

```bash
bang examples/input2.bang --no-fs
bang examples/input2.bang --max-call-depth 4096
```

`--no-fs` blocks path-based `read` and all `write` calls, including calls through
aliases and callbacks. Loading the source file and reading stdin remain allowed.
This is a filesystem permission switch; it does not impose CPU or memory limits.
Function calls use an explicit execution stack, with a default limit of 1,024
nested calls. `--max-call-depth N` changes that limit without changing Python's
recursion setting. Expression and source-block nesting limits remain 64.

Calls use **curly braces** (`print{"Hello"}`); parentheses group expressions. Statements are separated by newlines or semicolons, and `#` starts a comment. Use `print{...}` to display a returned value.

## Examples!

### 1. Hello, Bang!

Input:

```bang
print{"Hello, Bang!"}
```

Output:

```text
Hello, Bang!
```

### 2. Finding pairs that sum to a target

A set tracks values already visited, so each matching pair is found during one pass through the array.

Input:

```bang
fn two_sum args
    [target, values] = args
    [pairs, seen] = [[], set{}]

    for value values
        complement = target - value
        if complement in seen
            pairs += [[complement, value]]
        end
        seen += set{[value]}
    end

    return pairs
end

print{two_sum{8, [1,2,3,4,5,6,7]}}
```

Output:

```text
[[3, 5], [2, 6], [1, 7]]
```

### 3. Printing n Fibonacci numbers

Input:

```bang
fn fib args
    n = args[0]
    values = []
    [a, b] = [0, 1]

    if n <= 0
        return values
    end

    for i n
        values += [a]
        [a, b] = [b, a + b]
    end

    return values
end

print{fib{9}}
```

Output:

```text
[0, 1, 1, 2, 3, 5, 8, 13, 21]
```

### 4. Building a linked list

Records hold a value and a reference to the next node. A temporary head node keeps the construction loop simple; omitted fields default to `none`.

Input:

```bang
data Node [val, next]

fn from_array args
    dummy = Node{}
    tail = dummy

    for value args[0]
        tail.next = Node{value}
        tail = tail.next
    end

    return dummy.next
end

head = from_array{[1,2,3,4,5,6,7]}
print{head.val}
```

Output:

```text
1
```

### 5. Recursive factorial

Declared parameters let the accumulator default to one on the initial call.

Input:

```bang
fn fact {n, acc = 1}
    if n <= 1
        return acc
    end
    return fact{n - 1, acc * n}
end

print{fact{6}}
```

Output:

```text
720
```

### 6. Storing and returning callable values

Constructors and functions can be returned, stored, indexed, and called through the resulting value.

Input:

```bang
fn dictionary_builder args
    return dict
end

print{dictionary_builder{}{1,2}}

constructors = dict{"mapping", dict}
build_mapping = constructors["mapping"]
print{build_mapping{1,2,4,5}}

fn nested_functions args
    return [[[len]]]
end

print{nested_functions{}[0][0][0]{"123456hi"}}
```

Output:

```text
{1: 2}
{1: 2, 4: 5}
8
```

### 7. Indexing, slices, and multiline expressions

Comma indexing descends through nested collections, one level per index. Both forms
work for reads, assignment, and compound assignment:

```bang
grid = [
    [1, 2, 3],
    [4, 5, 6],
]
print{grid[1, 2], grid[1][2]} # 6 6
grid[0, 1] += 10
print{grid[0]}               # [1, 12, 3]

values = [0, 1, 2, 3, 4, 5]
print{values[1:5]}   # [1, 2, 3, 4]
print{values[::-1]}  # [5, 4, 3, 2, 1, 0]
print{values[::2]}   # [0, 2, 4]
```

Slice stops are exclusive. Negative indexes count from the end, bounds beyond the
collection are clamped, and a zero step is an error. Strings support the same slice
reads. Array slices make a shallow copy. Array slice assignment can resize a
contiguous selection; stepped replacement must supply exactly the selected length.

Keep slices in separate brackets: `grid[1][::-1]`. Mixed selectors such as
`grid[:,1]` are rejected; comma indexing does not implicitly select columns.
`grid[1,]` means `grid[1]`, consistent with trailing commas in calls and arrays.

Newlines inside balanced `{}`, `[]`, and `()` continue the current expression.
Commas still separate values; semicolons separate statements only outside groups.
Destructuring works directly in loops:

```bang
results = [["Ada", 42], ["Lin", 37]]
for [name, score] results
    print{f"{name} scored {score} points"}
end
```

### 8. Strings, interpolation, and readable output

```bang
name = "Ada"
score = 42
print{f"{name} scored {score} points"}
print{f"{{score}} = {score}"} # {score} = 42
print{"{score}"}             # {score}; ordinary strings keep literal braces
print{"first\nsecond"}       # two output lines
print{"a quote: \"; a backslash: \\"}
```

Interpolation fields contain Bang expressions and evaluate once, left to right.
Each result is formatted before the next field runs. Use `{{` and `}}` for literal
braces in an interpolated string. Formatting directives such as `:02` and `!r` are
not supported. Strings occupy one source line; use `\n` to include a newline value.

Supported escapes are `\n`, `\r`, `\t`, `\b`, `\f`, `\v`, `\"`, `\'`, and `\\`.
Unknown escapes are errors, including `\x41` and `\u0041`; write UTF-8 characters
directly. Escape a literal backslash: `"\\x41"` contains the literal text `\x41`.

Functions print as `<fn square>` or `<anonymous fn at line 12>`, builtins as
`<builtin len>`, and records as `Point{x=1, y=2}`. Containers use the same formatting
for nested values, with quoted strings and `...` to mark cycles.

### 9. Builtins: input plus named options

Pass the input first, or name it explicitly. Both forms have the same behavior:

```bang
values = [3, 1, 3, 2]
print{sum{values, initial=10}, sum{input=values, initial=10}} # 19 19
print{set{values, frozen=true}}                             # frozen{1, 2, 3}
print{sort{input=values, reverse=true}}                     # [3, 3, 2, 1]
print{map{values, transform=fn {x} return x*x}}              # [9, 1, 9, 4]
print{filter{input=values, predicate=fn {x} return x>1}}      # [3, 3, 2]
print{reduce{values, combine=fn {a,b} return a+b, initial=0}} # 9
```

Named options modify behavior without becoming input data or assigning caller
variables. Unknown options, duplicate inputs, and conflicting aliases are errors.
Options follow positional arguments. Boolean options accept `true`/`false` or
numeric `1`/`0`; omit an optional callback to disable it.

| Builtin | Input and options |
|---|---|
| `print` | One input or several values; `sep`, `end`, `flush`, `spread`. |
| `len` | Iterable input; `where` counts items matching a predicate. |
| `int` | Number or integer string; `base=10`, with `0` for prefix inference or `2`–`36`. |
| `input` | Optional prompt; `prompt` is an alias, `strip=true` trims the line, and `eof=value` supplies an EOF result. |
| `sum` | One iterable; `initial` and an optional per-item `transform`. |
| `set` | One iterable, or no input for an empty set; `frozen` and `transform`. |
| `dict` | Mapping, pair arrays, flat pairs, or positional key/value arguments; `values` zips keys with values, and `strict=true` rejects duplicate keys. |
| `min` / `max` | Iterable or positional values; `key` ranks items and `default` handles empty input. |
| `sort` | Iterable or positional values; `key`, `reverse`, and `in_place`. |
| `range` | Stop value or the existing start/stop/step forms; `start`, `step`, `inclusive`. `stop` aliases `input`. |
| `map` | Iterable plus `transform`; `indexed=true` calls it with `item,index`. |
| `filter` | Iterable plus `predicate`; `indexed` and `invert`. |
| `reduce` | Iterable plus `combine`; `initial` and `indexed=true` for `accumulator,item,index`. |
| `enumerate` | One iterable; `start=0`. Returns an array of `[index,value]` rows. |
| `zip` | One array of iterables; `strict=true` requires equal lengths. `strict=false` truncates to the shortest. |
| `any` / `all` | One iterable; optional `predicate`. Short-circuits callback execution. |
| `items` | One dictionary; returns an array of `[key,value]` pairs in insertion order. |
| `get` | Dictionary plus `key`; `default=none` applies only to missing keys. |
| `array` | One iterable, or no input for an empty array. Copies the outer collection. |
| `str` | One value; returns its readable Bang representation. |
| `float` | One number or ASCII numeric string; produces a finite floating-point value. |
| `join` | One iterable of strings; `sep=""`. Values are not implicitly converted. |
| `assert` | One condition; optional string `message`. A false condition raises a Bang diagnostic. |
| `counts` | One iterable; optional `key` callback. Returns occurrence counts by hashable key. |
| `group_by` | One iterable plus a required `key` callback. Groups original items into arrays. |
| `read` | Omit input to read stdin through EOF, or supply a UTF-8 file path. `lines=true` returns lines. |
| `write` | Text input plus required `path`; `append=false`. Returns the number of UTF-8 bytes written. |
| `apply` | One edit; returns a result with `ok`, `error`, `receipt`, and `conflicts`. |
| `undo` | One successful application receipt; returns another checked result. |
| `preview` / `changes` | One edit or receipt; detached target preview or change records. `preview` accepts `before=true`. |
| `inverse` | One edit or receipt; returns its guarded reverse transition. |
| `compose` | Two edits (`input`, `other`); combines an ordered predecessor and successor. |
| `conflicts` | One edit checks current state; two edits check compatibility. `sequential=true` checks composition. |

`sum` and `set` require an iterable when an input is supplied. Write
`sum{[1,2,3]}` and `set{[1,2,3]}`. Scalar and variadic inputs such as `sum{1,2,3}`
are rejected; `sum{[]}` is zero, and `set{}` remains the empty-set constructor.
Strings iterate over characters, dictionaries over keys, and arrays/sets/frozen
sets over their elements. To make a set containing one string or record, put it
in an array first.

```bang
print{int{"ff", base=16}, int{input="0xff", base=0}} # 255 255
print{dict{input=[["Ada",42],["Lin",37]], strict=true}}
print{dict{input=["a","b"], values=[1,2]}}
print{[1,2,3], spread=true, sep=" | ", end="!\n"}    # 1 | 2 | 3!
```

Printing an array normally keeps its brackets; `spread=true` prints its items
instead. Sorting returns a new array by default. `in_place=true` requires one
array and updates that array and its aliases after sorting succeeds. Key
functions run once per item; equal keys retain input order.

Frozen sets are immutable containers and can be dictionary keys or members of
other sets. Their readable display is `frozen{...}`; construct them with
`set{input=values, frozen=true}`. This freezes the container, not mutable records
held inside it. Set union/difference preserve the left operand's mutable or
frozen kind.

Callback-driven builtins snapshot the input's outer contents, preserve nested
references, and traverse in iteration order. A callback failure skips later
items. Callback effects persist normally and are not rolled back. Dictionaries
iterate in insertion order; sets have no promised iteration order.

Input-first functional calls are preferred. The old callback-first forms remain
valid when unambiguous: `map{callback, values}`, `filter{callback, values}`, and
`reduce{callback, values, initial}`. Callbacks use ordinary Bang binding. For a
reduction, `combine` takes two arguments; use `fn {a,b} return a+b` rather than
the now single-input `sum` builtin. An empty reduction needs an explicit initial
value, which is returned unchanged.

```bang
names = ["Ada", "Lin"]
scores = [42, 37]
for [name, score] zip{[names, scores]}
    print{f"{name}: {score}"}
end
print{enumerate{names, start=1}}
print{any{scores, predicate=fn {score} return score>40}}
print{all{scores, predicate=fn {score} return score>=0}}
print{counts{"abaca"}, group_by{["a", "bb", "c"], key=len}}
print{join{map{scores, transform=str}, sep=", "}}
assert{get{dict{"score", 42}, key="score", default=0} == 42}
```

`enumerate`, `zip`, `items`, and `array` return ordinary eager arrays. Their nested
values remain shared references. `any` and `all` snapshot the input's outer
contents, then stop invoking the predicate once the result is known. Empty input
gives `any{[]} == 0` and `all{[]} == 1`. Callback results for `counts` and
`group_by` must be hashable; keys keep their first-occurrence order.

Use `read{"input.txt"}` to read whole UTF-8 text, or
`read{input="input.txt", lines=true}` for lines without their endings.
`write{"hello\n", path="output.txt"}` creates or overwrites a UTF-8 file;
`append=true` appends and also creates a missing file. Paths are relative to the
process working directory unless absolute. Parent directories are not created.
File errors are Bang diagnostics. `write` returns a byte count, so writing `"é"`
returns 2. Whole-text reads preserve line endings; line mode recognizes LF, CRLF,
and CR, retains blank lines, and discards a final line-ending-only empty element.
An empty file produces an empty line array.

`str` shares the print/interpolation formatter, including numeric booleans and distinct `none`/error
output and cycle handling. `float` accepts decimal and exponent notation, rejects
underscores/non-ASCII digits/non-finite results, and limits strings to 4,300
digits. `assert` returns `none` when successful. Its message and `get`'s default
are ordinary eagerly evaluated arguments, even when unused.

```bang
name = input{prompt="Name: ", strip=true}
score = int{input{"Score: "}}
print{f"{name} scored {score} points"}
```

`input` removes the final newline. EOF is a diagnostic unless `eof=value` is
supplied; stream failures remain errors. The EOF value is an ordinary eagerly
evaluated argument and is returned unchanged. Blank lines still return `""`.

For portable redirected input, use `read{}` for the remaining stdin text or
`read{lines=true}` for its lines. No platform-specific path is needed. Stdin
uses the current text stream's encoding and newline handling. Bang does not
close or reconfigure that stream, so `input{}` and `read{}` can be mixed. UTF-8
file reads continue to preserve exact line endings.

To process one line at a time, including blank lines:

```bang
rows = []
while true
    line = input{eof=none}
    if line == none
        break
    end
    rows += [line]
end
print{rows}
```

`int` truncates numeric inputs toward zero and accepts signed ASCII integer strings
with surrounding whitespace. Decimal points and underscores in strings are
rejected. The limit is 4,300 digits in any base.

## Edits

An edit lets you try a change before committing it. The block runs against an
isolated snapshot; the original values stay available until `apply` succeeds.
Every edit has `ok` and `error` fields. A successful edit is truthy, including
an empty successful edit. A failed edit is falsy.

```bang
data Item [price, quantity]
item = Item{10, 2}

change = edit item
    item.quantity += 1
end

print{item.quantity}                 # 2
print{change.before, change.after}   # Item snapshots with quantities 2 and 3
result = apply{change}
if result
    print{item.quantity}             # 3
    restored = undo{result.receipt}
    assert{restored.ok}
end
print{item.quantity}                 # 2
```

The first runtime error stops staging immediately. Earlier staged writes are
discarded, later statements are skipped, and execution continues after `end`:

```bang
values = [1]
attempt = edit values
    values[0] = 7
    values[0] = 10 / 0
    values[0] = 99
end

assert{!attempt.ok}
print{attempt.error.message}         # division by zero
print{values}                       # [1]
result = apply{attempt}
assert{!result.ok && result.error == attempt.error}
```

The error retains its message, source line, and location. Edit/error fields are
read-only. Merging, subtracting, composing, inverting, or staging a successor
from a failed edit preserves its error; a later successful change cannot erase
it. For two failed operands, the left operand's error is retained. Recovery
happens in the surrounding program, which can inspect the error and construct
a fresh attempt. Syntax errors remain compilation errors, and Ctrl+C interrupts
execution normally.

`edit a, b` declares multiple targets. An identifier includes its binding and
the data reachable from its value; a field/index expression selects an existing
object. Aliases and cycles are preserved. Helper functions see staged values,
and a function target includes its private captured state. Writes outside the
declared targets are rejected. Printing, input, filesystem I/O, applying edits,
and nesting edit blocks are rejected during staging, including through helpers.

Independent edits can be combined using ordinary expressions:

```bang
data Point [x, y]
point = Point{0, 0}
horizontal = edit point
    point.x = 4
end
vertical = edit point
    point.y = 7
end

assert{!conflicts{horizontal, vertical}}
both = horizontal + vertical
assert{horizontal <= both}
print{preview{both}}                 # Point{x=4, y=7}
print{preview{both - horizontal}}    # Point{x=0, y=7}
assert{apply{both}.ok}
```

`+` merges compatible plans and deduplicates identical writes. `-` removes an
included plan when doing so preserves the remaining changes' dependencies.
`==` compares plans; `<=` checks inclusion. Competing writes and changes to facts
another edit read are conflicts. `conflicts{a,b}` returns diagnostic records;
attempting to combine incompatible plans raises a Bang diagnostic.

Use `edit previous` to build on an unapplied result, then `compose` to combine
the ordered steps:

```bang
values = [1]
first = edit values
    values[0] += 2
end
second = edit first
    values[0] *= 3
end
combined = compose{first, second}
assert{apply{combined}.ok}
print{values}                       # [9]
```

`second` is the successor step alone. It can also apply after `first` has
successfully applied. It requires the predecessor's writes to be present.

Applying validates all recorded reads and writes before committing. A stale
edit returns `ok=0`, `receipt=none`, and conflict records without changing its
targets. Even changing a tracked value away and back invalidates the old edit.
`undo{receipt}` checks that reversal is still valid; its successful receipt can
itself be undone to redo. Keep the receipt from the latest operation.

For a valid edit, `preview{change}` / `change.after`, `change.before`, and
`changes{change}` return detached data snapshots. A failed edit has no retained
writes; its previews return the error value, and `changes` returns an empty
array. `change.count` and `len{change}` count writes. Edit values, errors,
results, and receipts are read-only. Functions retain their callable identity
in previews, as they do in ordinary Bang copies.

The reference interpreter tracks individual fields, existing dictionary keys,
and array positions. Slices, resizing, in-place sorting, and dictionary key
insertion are conservative structural changes. Collection builtins may record
whole-graph reads, so some otherwise reasonable combinations are rejected.
See [the semantics](LANGUAGE_SEMANTICS.md#edits) for the exact contract, result
fields, limits, and scope rules.

## Stabilized Behavior

[LANGUAGE_SEMANTICS.md](LANGUAGE_SEMANTICS.md) documents operator rules, evaluation order, closures, records, and diagnostic limits.

A few rules are useful to know up front:

* Booleans participate numerically: `true == 1` and `false == 0`. Every boolean prints as `1` or `0`, including predicates, nested data, and interpolation. `none` is a separate absence value and prints as `none`.
* Array multiplication by an integer repeats each element; multiplication by a singleton array broadcasts an element-wise operation.
* Captured assignments persist across function calls. Arrays and records retain their normal reference behavior when passed to functions.
* Source files use UTF-8. The checker uses the facts it can establish; dynamic values remain subject to runtime checks.

Builtin defaults live outside user scopes. Assigning a builtin name inside a
function, loop, or branch creates a local user binding when no user binding of
that name already exists. Ordinary captured user bindings still update normally,
including a user-defined global that shadows a builtin.

```bang
fn example args
    len = 42
    return len
end
print{example{}, len{[1, 2, 3]}} # 42 3; the builtin remains available
```

## Function Arguments

**Variadic argument array.** Use this form to receive all positional arguments in one array. The array parameter can have any valid identifier name.

```bang
fn collect args
    return args
end

print{collect{1, 2, 3}} # [1, 2, 3]
```

**Argument array with named options.** Positional values stay in the array, while declared options bind separately by name.

```bang
fn total args {absolute = false}
    value = sum{args}
    if absolute && value < 0
        value = -value
    end
    return value
end

print{total{1, -3}}                  # -2
print{total{1, -3, absolute = true}} # 2
```

Options do not consume positional values. Their defaults can reference the argument array, such as `count = len{args}`.

## Running the Test-Suite

Install the development extras, then run:

```bash
python -m pytest -q
```

The default selection runs the lexer, parser, semantic, evaluator, and regression correctness suites:

* `bang/lexing/tests_lexer/test_lexer_correctness.py`
* `bang/parsing/tests_parser/test_expr_parser_correctness.py`
* `bang/semantic/tests_semantic/test_semantic_correctness.py`
* `bang/runtime/tests_evaluator/test_evaluator_correctness.py`
* `bang/tests/test_regressions.py`

The existing regression suite also runs every `examples/*.bang` file and every
Bang code block in this README through the CLI, using fixed standard input and
execution timeouts. Documented output blocks are checked where provided.
`examples/input.bang` is an intentional string-plus-number error demo: the test
requires its specific semantic diagnostic and exit status; other examples must
succeed.

Profiling scripts are excluded from the default run because they use optional profiling tools. The parser and regression suites also run with the standard library:

```bash
python -m unittest bang.parsing.tests_parser.test_expr_parser_correctness bang.tests.test_regressions
```

## Extending the Language

* **Add a builtin:** declare its interface in `bang/builtin_specs.py`, implement its behavior in `bang/runtime/builtins.py`, and update facts/checks in `bang/semantic/builtin_analysis.py`.
* **Extend the syntax:** update `bang/docs/grammar_v2.ebnf`, the relevant lexer/parser logic, and the AST nodes as needed.
* **Keep checking and execution consistent:** update semantic rules and runtime validation together. Shared argument-binding rules live in `bang/calling.py`.
* **Add focused coverage:** extend the existing correctness or regression suites with examples of the intended behavior and invalid inputs.

Each stage can be inspected independently, while the regression suite checks that the stages agree on observable behavior.

## Project Roadmap

* Expand the standard library with useful builtins and consistent named options.
* Explore a C++ or other native implementation of the evaluator.
* Add a REPL with auto-completion.

## Contributing

PRs and issue reports are welcome. For a bug report, include a minimal `.bang` program, the expected result, and the actual output or diagnostic.

Before opening a pull request, run the same checks used by CI:

```bash
ruff check .
ruff format --check .
python -m pytest -q
```

The repository already configures Ruff's lint-fix and formatting hooks. Activate
them once in your local clone with `python -m pre_commit install`; run
`python -m pre_commit run --all-files` to check existing files immediately.

* Fork the repository.
* Create a branch: `git checkout -b feat/my-cool-thing`.
* Make your changes and add focused cases to the existing suites.
* Commit and push your branch.
* Open a PR with a short description of the change and how it was checked.

## License

MIT © 2026 Jeter Pontes. See [LICENSE](LICENSE) for the full license.
