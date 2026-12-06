# Native implementation

The archive `Bang-PL-main (17).zip` supplied the initial compatibility
baseline. The `reference_manifest.json` records its 46 files. The
differential tools test the current checkout and record manifest differences
in the report.

| Layer | Implementation |
| --- | --- |
| Frontend | Unicode lexer, statement splitter, expression parser, block parser, static fact checker |
| Compiler | Bytecode emitter with source spans, call sites, edit regions, and work accounting |
| Execution | Eight-byte decoded instructions, 16-byte tagged values, reusable frames, indexed binding slots, and guarded register instructions |
| Numeric values | Checked inline integers, multiprecision fallback, finite floats, distinct none |
| Objects | Tracing collection, shallow and cyclic graph support, indexed dictionaries and sets |
| Edits | Isolated snapshots, logical revisions, graph dependencies, staged effects, checked commit and rollback |
| Verification | The unchanged reference suites, graph observation, source and bytecode entry points |

## Execution tiers

The bytecode verifier runs before lowering. The stack VM owns language
semantics, source offsets, and exception reporting. Arithmetic instructions
carry a decoded operator. A compact integer interpreter handles eligible
one-parameter functions. It checks the live recursive binding and uses a
contiguous operand stack with frame cursors. A changed binding, overflow, or
depth guard sends the call through the general interpreter. Straight-line
array kernels move operator selection outside the element loop and can fuse
two scalar operations into one pass. Checked integer operations preserve
promotion and first-error order by retrying through the original opcodes.

`region_lower.cpp` lowers bounded loops and small functions to explicit
register operands. `region_run.cpp` resolves names to live binding cells at
entry and executes the register stream. This avoids searching the scope chain
and moving operands through the value stack on each iteration. Reads and
writes through captured bindings use the same cells as the stack VM. Pure
callbacks can also reuse that binding map across a `map`, `filter`, or
`reduce` invocation. The builtin task roots its input, output, and accumulator.

In a straight-line leaf function, a first use that assigns a name can
introduce a private slot in the register frame. The binding step still
resolves existing captures. Global names are shadowed by those private
slots when the assignment runs. On a guard exit the VM restores the
locals from completed stores and resumes at the failing expression.
Callback batching verifies that binding writes target private slots.

### Register tier contracts

| Boundary | Contract |
| --- | --- |
| Entry | Select an eligible region from the verified control flow. Resolve each binding once per invocation. Guard writes to tracked scopes and the call-depth limit. |
| Operations | Use checked integer math and type and bounds guards. The hot path commits a write only after its checks succeed. Existing captured cells and typed array elements carry committed writes. |
| Fallback | Each operation records the baseline instruction at the start of its replayable expression. Recreate omitted empty scopes and resume at that instruction. |
| Calls | Materialize a callee's frame at its fallback instruction with the current parameters and initialized private locals. Resume the caller at the following store when the callee returns. |
| GC | Poll at bounded intervals. A collection that would need live registers goes through a baseline frame. Batched pure callbacks can collect between items using their rooted builtin task. |
| Edits and tracing | Use the original VM path to preserve revision tracking, trace events, and staged work accounting. Forced collection also uses that path. |

A future machine-code backend can use the register operations and fallback
instruction indices as its starting representation. The next extension at
that boundary is a state map for any live register that cannot be recovered
by replay, together with root locations at native safepoints. The existing
stack VM is the continuation for dynamic calls, exceptions, and guards.

## Edit revisions

The source compiler retains the tree walker's edit work costs. The loader
moves those costs out of the normal instruction stream while preserving
effect and branch boundaries. Edit operations still see the original
independent snapshots, read dependencies, and limits. The commit path
prepares replacements before swapping values and revisions. An interruption
during the swaps restores both.

The bytecode loader validates the module tables, control-flow joins, stack
depths, and edit regions. `--no-fs` disables Bang's file builtins while
leaving stdin available. Run trusted programs with the filesystem access
appropriate to their use.

The verification directory records execution and source-to-exit timing.
