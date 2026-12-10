"use strict";

const path = require("node:path");
const catalog = require("./catalog.json");

const keywords = new Set(catalog.keywords);
const identifierPattern = /[\p{L}_][\p{L}\p{N}_]*/uy;
const numberPattern = /(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)/y;
const openers = new Map([["(", ")"], ["[", "]"], ["{", "}"]]);
const closers = new Set(openers.values());
const multiOperators = new Set(catalog.operators);
const assignments = new Set(["=", "+=", "-=", "*=", "/=", "%="]);
const errorFields = [
    "kind", "message", "line", "column", "end_column", "source", "diagnostic",
];
const knownFields = {
    Edit: {ok: null, error: "Error", count: null, before: null, after: null, changes: null},
    ApplyResult: {ok: null, error: "Error", receipt: "Receipt", conflicts: null},
    Receipt: {edit: "Edit", changes: null},
    Error: Object.fromEntries(errorFields.map(name => [name, null])),
};
const builtinReturns = {
    apply: "ApplyResult", undo: "ApplyResult", inverse: "Edit", compose: "Edit", error: "Error",
};
const builtinSignatures = new Map(Object.entries({
    ...catalog.builtins,
    error: {parameters: ["message"], required: [], options: [], aliases: [], booleans: [],
        callbacks: [], description: "Construct an error value with an optional string message."},
}).map(([name, spec]) => [
    name, {
        kind: "builtin",
        name,
        description: spec.description,
        variadic: spec.variadic,
        returns: Object.hasOwn(builtinReturns, name) ? builtinReturns[name] : undefined,
        aliases: new Map(spec.aliases),
        parameters: [...spec.parameters, ...spec.options].map(parameter => ({
            name: parameter,
            optional: !spec.required.includes(parameter),
            named: true,
            positional: spec.parameters.includes(parameter),
            detail: spec.booleans.includes(parameter) ? "Boolean option"
                : spec.callbacks.includes(parameter) ? "Callback function" : undefined,
        })),
    },
]));

function scan(text) {
    const tokens = [];
    const ignored = [];
    const groups = [];
    const stack = [];
    let pos = 0;
    let line = 0;
    let previous;
    const newline = () => text[pos] === "\n" || text[pos] === "\r";

    function emit(value, kind, start, end, field = false) {
        const parent = stack.at(-1);
        const token = {value, kind, start, end, line, parent, depth: stack.length,
            index: tokens.length, previous, field};
        tokens.push(token);
        if (kind !== "newline") previous = token;
        if (kind === "symbol" && openers.has(value)) {
            stack.push(token);
            groups.push(token);
        } else if (kind === "symbol" && parent && value === openers.get(parent.value)) {
            parent.close = token;
            stack.pop();
        }
        return token;
    }

    function string(formatted, depth) {
        const start = pos;
        pos += formatted ? 2 : 1;
        const first = emit(formatted ? 'f"' : '"', "string", start, pos);
        let literalStart = start;
        let inField = false;
        while (pos < text.length && !newline()) {
            if (text[pos] === '"') {
                pos++;
                break;
            }
            if (text[pos] === "\\") {
                pos++;
                if (pos < text.length && !newline()) pos++;
                continue;
            }
            const pair = text.slice(pos, pos + 2);
            if (formatted && (pair === "{{" || pair === "}}")) {
                pos += 2;
                continue;
            }
            if (formatted && text[pos] === "{" && depth < 64) {
                ignored.push({start: literalStart, end: pos});
                const brace = pos++;
                const field = emit("{", "symbol", brace, pos, true);
                inField = true;
                code(field, depth + 1);
                if (!field.close) {
                    // Recover on the next line even when the interpolation is unfinished.
                    stack.length = field.depth;
                    return;
                }
                literalStart = pos;
                continue;
            }
            pos++;
        }
        if (!inField) first.end = pos;
        else if (literalStart < pos) emit("", "string", literalStart, pos);
        ignored.push({start: literalStart, end: pos,
            incomplete: pos === text.length && text[pos - 1] !== '"'});
    }

    function code(field, depth) {
        while (pos < text.length) {
            const start = pos;
            const char = text[pos];
            if (newline()) {
                if (field) return;
                pos += text.slice(pos, pos + 2) === "\r\n" ? 2 : 1;
                emit("\n", "newline", start, pos);
                line++;
                continue;
            }
            if (char === " " || char === "\t") {
                pos++;
                continue;
            }
            if (char === "#") {
                while (pos < text.length && !newline()) pos++;
                ignored.push({start, end: pos, incomplete: true});
                if (field) return;
                continue;
            }
            if (char === '"' || (char === "f" && text[pos + 1] === '"')) {
                string(char === "f", depth);
                continue;
            }
            identifierPattern.lastIndex = pos;
            numberPattern.lastIndex = pos;
            const word = identifierPattern.exec(text);
            const number = word ? null : numberPattern.exec(text);
            if (word || number) {
                const value = (word || number)[0];
                pos += value.length;
                emit(value, word ? "word" : "number", start, pos);
                continue;
            }
            const pair = text.slice(pos, pos + 2);
            pos += multiOperators.has(pair) ? 2 : 1;
            emit(text.slice(start, pos), "symbol", start, pos);
            if (field?.close) return;
        }
    }

    code(undefined, 0);
    return {tokens, ignored, groups};
}

const isName = token => token?.kind === "word" && !keywords.has(token.value);

function splitStatements(tokens, length) {
    const statements = [];
    let items = [];
    for (const token of tokens) {
        if (!token.parent && (token.value === "\n" || token.value === ";")) {
            if (items.length) statements.push({items, end: token.start});
            items = [];
        } else if (token.kind !== "newline") {
            items.push(token);
        }
    }
    if (items.length) statements.push({items, end: length});
    return statements;
}

function direct(tokens, group) {
    return tokens.filter(token => token.parent === group && token !== group?.close);
}

function commaParts(tokens, group) {
    const parts = [[]];
    for (const token of tokens) {
        if (token.value === "," && token.parent === group) parts.push([]);
        else parts.at(-1).push(token);
    }
    return parts;
}

function scope(parent, start, end, kind) {
    return {parent, start, end, kind, bindings: new Map(), children: [],
        inFunction: kind === "function" || parent?.inFunction};
}

function lookup(startScope, name, offset, forward = false) {
    for (let current = startScope; current; current = current.parent) {
        const binding = current.bindings.get(name);
        if (binding && (binding.available <= offset || forward && binding.hoisted)) return binding;
    }
}

function declare(current, token, role, at, {local = false, detail, expression} = {}) {
    const old = local ? undefined : lookup(current, token.value, token.start);
    const owner = old && (old.scope.parent || !current.inFunction) ? old.scope : current;
    let binding = owner.bindings.get(token.value);
    if (!binding) {
        binding = {name: token.value, role, token, scope: owner, available: at,
            writes: [], references: [], hoisted: role === "function" || role === "record"};
        owner.bindings.set(token.value, binding);
    }
    token.binding = binding;
    token.declaration = binding.token === token;
    binding.references.push(token);
    if (detail || expression) binding.writes.push({at, detail, expression, scope: current});
    return binding;
}

function collectTarget(tokens, names) {
    if (tokens.length === 1 && isName(tokens[0])) names.push(tokens[0]);
    else if (tokens[0]?.value === "[" && tokens[0].close === tokens.at(-1)) {
        const group = tokens[0];
        for (const part of commaParts(tokens.slice(1, -1), group)) collectTarget(part, names);
    }
}

function makeFunction(name, items, index, text) {
    const keyword = items[index];
    const closeIndex = keyword.parent
        ? items.findIndex((token, i) => i > index && token === keyword.parent.close) : -1;
    const commaIndex = items.findIndex((token, i) =>
        i > index && token.parent === keyword.parent && token.value === ",");
    const last = Math.min(...[closeIndex, commaIndex, items.length].filter(i => i >= 0));
    let next = index + (name ? 2 : 1);
    const args = isName(items[next]) ? items[next++] : undefined;
    const group = items[next]?.value === "{" ? items[next] : undefined;
    const groupEnd = group ? items.indexOf(group.close, next + 1) : -1;
    const parameters = [];
    if (group) {
        group.interface = true;
        const end = groupEnd >= 0 ? groupEnd : last;
        for (const part of commaParts(items.slice(next + 1, end), group)) {
            if (!isName(part[0])) continue;
            const param = {name: part[0].value, token: part[0], named: true, positional: !args};
            if (part[1]?.value === "=") {
                param.optional = true;
                param.default = text.slice(part[1].end, part.at(-1).end).trim();
            }
            param.available = part.at(-1).end;
            parameters.push(param);
        }
        next = end + 1;
    }
    const body = items[next]?.value === "return" ? next + 1 : -1;
    return {kind: "function", name: name?.value || "(anonymous)", args, parameters, body, last};
}

function indexDocument(text) {
    const scanned = scan(text);
    const statements = splitStatements(scanned.tokens, text.length);
    const header = statements[0]?.items;
    let prefixes;
    if (header?.length === 2 && header[0].value === "use" &&
        ["indent", "end"].includes(header[1].value) &&
        statements[1]?.items[0].line !== header[0].line) {
        statements.shift();
        if (header[1].value === "indent")
            prefixes = text.split(/\r\n?|\n/).map(line => line.match(/^[ \t]*/)[0]);
    }
    const indentMode = prefixes !== undefined;
    let layoutValid = true;
    const root = scope(null, 0, text.length, "root");
    const blocks = [];
    const folds = [];
    const symbols = [];
    const imports = [];
    let current = root;

    function child(parent, start, end, kind) {
        const result = scope(parent, start, end, kind);
        parent.children.push(result);
        return result;
    }

    function open(kind, statement, bodyScope, symbol) {
        const start = statement.items[0].line;
        const headerEnd = statement.items.at(-1).line;
        blocks.push({kind, parent: current, body: bodyScope, start, headerEnd, symbol,
            prefix: prefixes?.[start], bodyPrefix: undefined, lastHeaderLine: headerEnd});
        current = bodyScope;
    }

    function close(endScope, line, symbolEnd = endScope) {
        const block = blocks.pop();
        block.body.end = Math.max(block.body.start, endScope);
        if (block.symbol) block.symbol.end = symbolEnd;
        if (block.headerEnd < line) folds.push([block.start, line - 1]);
        current = block.parent;
    }

    for (const statement of statements) {
        const {items, end} = statement;
        const first = items[0];
        const head = first.value;
        const top = direct(items, undefined);
        const arm = head === "elif" || head === "else";
        const prefix = prefixes?.[first.line];
        const boundary = first.start - (prefix?.length ?? 0);
        const aligns = block => arm && block?.kind === "if" &&
            (!indentMode || block.prefix === prefix);

        if (indentMode) {
            const pending = blocks.at(-1);
            if (pending && pending.bodyPrefix === undefined) {
                if (first.line > pending.lastHeaderLine &&
                    prefix.length > pending.prefix.length && prefix.startsWith(pending.prefix)) {
                    pending.bodyPrefix = prefix;
                } else layoutValid = false;
            }
            while (blocks.length) {
                const outer = blocks.at(-1);
                if (aligns(outer) ||
                    (outer.bodyPrefix !== undefined && prefix.startsWith(outer.bodyPrefix))) break;
                close(boundary - 1, first.line, boundary);
            }
            if (arm ? !aligns(blocks.at(-1)) : prefix !== (blocks.at(-1)?.bodyPrefix ?? ""))
                layoutValid = false;
            if (head === "end") layoutValid = false;
        }
        const block = blocks.at(-1);
        let after = blocks.length;
        statement.indent = after;

        if (!indentMode && head === "end" && top.length === 1 && block) {
            close(first.start, first.line, first.end);
            statement.indent = --after;
        } else if (aligns(block)) {
            block.body.end = indentMode ? Math.max(block.body.start, boundary - 1) : first.start;
            current = block.parent;
            statement.indent--;
        }

        for (const token of items) token.scope = current;

        if (!block && head === "import" && items[1]?.value === '"') {
            const string = items[1];
            const raw = text.slice(string.start, string.end);
            const explicit = items[2]?.value === "as" && isName(items[3]) ? items[3] : undefined;
            const complete = raw.length > 1 && raw.endsWith('"');
            let file;
            if (complete) {
                try { file = JSON.parse(raw); } catch { /* Native checking reports invalid escapes. */ }
            }
            imports.push({token: string, path: file});
            const name = explicit?.value ?? (file && path.basename(file, ".bang"));
            if (name && /^[\p{L}_][\p{L}\p{N}_]*$/u.test(name) && !keywords.has(name)) {
                const token = explicit ?? {...string, value: name, start: string.start + 1,
                    end: string.end - 1};
                const binding = declare(root, token, "module", 0);
                binding.implicitImport = !explicit;
                symbols.push({binding, token, start: first.start, end: items.at(-1).end});
            }
            statement.after = after;
            continue;
        }
        if (!block && head === "export" && isName(items[1])) {
            first.scope = undefined;
            statement.after = after;
            continue;
        }

        // Only a statement-leading fn declares a name. Elsewhere an identifier is the args array.
        let declaredFunction;
        if (head === "fn" && isName(items[1])) {
            const name = items[1];
            declaredFunction = makeFunction(name, items, 0, text);
            const short = declaredFunction.body >= 0;
            const bodyScope = child(current, name.end, short ? end : text.length, "function");
            bodyScope.callable = declaredFunction;
            const binding = declare(current, name, "function", name.end, {detail: declaredFunction});
            const symbol = {binding, token: name, start: first.start, end: items.at(-1).end};
            symbols.push(symbol);
            for (const token of items.slice(2)) token.scope = bodyScope;
            bindParameters(bodyScope, declaredFunction);
            if (!short) {
                open("fn", statement, bodyScope, symbol);
                after++;
            } else {
                inferReturn(declaredFunction, items.slice(declaredFunction.body));
            }
        }

        for (let i = declaredFunction ? 2 : 0; i < items.length; i++) {
            const token = items[i];
            if (token.value !== "fn") continue;
            const callable = makeFunction(undefined, items, i, text);
            const stop = items[callable.last]?.start ?? end;
            const bodyScope = child(token.scope, token.end, stop, "function");
            bodyScope.callable = callable;
            bindParameters(bodyScope, callable);
            for (const part of items.slice(i + 1, callable.last)) part.scope = bodyScope;
            token.callable = callable;
            if (callable.body >= 0) inferReturn(callable, items.slice(callable.body, callable.last));
        }

        if (head === "data" && isName(items[1])) {
            const group = items[2]?.value === "[" ? items[2] : undefined;
            const fields = group ? direct(items, group).filter(isName) : [];
            for (const token of fields) token.label = true;
            const detail = {
                kind: "record", name: items[1].value, fields,
                parameters: fields.map(token => ({name: token.value, positional: true, optional: true})),
            };
            detail.returns = detail;
            const binding = declare(current, items[1], "record", items[1].end, {detail});
            symbols.push({binding, token: items[1], start: first.start, end: items.at(-1).end});
        } else if (!declaredFunction && top.some(token => assignments.has(token.value))) {
            const operator = top.find(token => assignments.has(token.value));
            const names = [];
            const i = items.indexOf(operator);
            collectTarget(items.slice(0, i), names);
            const expression = operator.value === "=" && names.length === 1 ? items.slice(i + 1) : [];
            for (const token of names) {
                const binding = declare(current, token, "variable", end, {expression});
                if (token.declaration && !current.parent) {
                    symbols.push({binding, token, start: token.start, end: items.at(-1).end});
                }
            }
        }

        if (head === "if" || head === "while" || head === "for") {
            const body = child(current, end, text.length, head);
            if (head === "for") {
                const targetEnd = items[1]?.value === "[" ? items.indexOf(items[1].close) + 1 : 2;
                const names = [];
                collectTarget(items.slice(1, targetEnd), names);
                for (const token of names) declare(body, token, "variable", end, {expression: []});
            }
            open(head, statement, body);
            after++;
        } else if (aligns(block)) {
            block.body = child(block.parent, end, text.length, "if");
            current = block.body;
            block.bodyPrefix = undefined;
            block.lastHeaderLine = items.at(-1).line;
        } else if (head === "edit" || (head === "return" && items[1]?.value === "edit")
            || top.some((token, i) => assignments.has(token.value) && top[i + 1]?.value === "edit")) {
            if (head === "return" && current.callable) current.callable.returns = "Edit";
            const body = child(current, end, text.length, "edit");
            open("edit", statement, body);
            after++;
        }
        statement.after = after;
    }

    if (indentMode) {
        if (blocks.at(-1)?.bodyPrefix === undefined && blocks.length) layoutValid = false;
        while (blocks.length) close(text.length, prefixes.length);
    }

    for (const token of scanned.tokens) {
        if (token.kind !== "word" || token.binding || token.label || !token.scope) continue;
        if (token.previous?.value === ".") continue;
        if (token.parent?.value === "{" && /^\s*=(?!=)/.test(text.slice(token.end, token.end + 100))
            && (token.previous === token.parent || token.previous?.value === ",")) {
            token.label = true;
            continue;
        }
        if (!isName(token)) continue;
        const binding = lookup(token.scope, token.value, token.start, true);
        if (!binding) continue;
        token.binding = binding;
        binding.references.push(token);
    }

    for (const token of scanned.tokens) {
        if (!token.label || token.parent?.value !== "{" || token.parent.interface || token.parent.field) continue;
        const callable = tokenValue(token.parent.previous);
        const parameter = callable?.parameters?.find(item => item.name === token.value);
        token.parameter = parameter;
        if (!parameter?.binding) continue;
        token.binding = parameter.binding;
        parameter.binding.references.push(token);
    }
    return {...scanned, statements, root, folds, symbols, imports, text, indentMode, layoutValid};
}

function bindParameters(body, fn) {
    if (fn.args) declare(body, fn.args, "parameter", fn.args.end, {local: true});
    for (const parameter of fn.parameters) {
        parameter.binding = declare(body, parameter.token, "parameter", parameter.available, {local: true});
    }
}

function inferReturn(fn, body) {
    if (body[0]?.value === "edit") fn.returns = "Edit";
}

function scopeAt(root, offset) {
    // A child may share its parent's endpoint while the user types an incomplete block.
    let current = root;
    let next = current.children.findLast(item => item.start <= offset && offset <= item.end);
    while (next) {
        current = next;
        next = current.children.findLast(item => item.start <= offset && offset <= item.end);
    }
    return current;
}

function visibleBindings(model, offset) {
    const result = new Map();
    for (let current = scopeAt(model.root, offset); current; current = current.parent) {
        for (const [name, binding] of current.bindings) {
            if (!result.has(name) && (binding.available <= offset || binding.hoisted)) {
                result.set(name, binding);
            }
        }
    }
    return result;
}

function valueOf(binding, offset, seen = new Set()) {
    if (!binding || seen.has(binding) || seen.size >= 64) return undefined;
    seen.add(binding);
    const write = binding.writes.findLast(item => item.at <= offset)
        || (binding.hoisted ? binding.writes[0] : undefined);
    if (!write) return undefined;
    if (write.detail) return write.detail;
    const items = write.expression;
    const first = items?.[0];
    if (!first) return undefined;
    if (first.value === "edit") return {kind: "instance", type: "Edit"};
    if (first.callable) return first.callable;
    if (items.length === 1 && first.kind === "word") {
        return tokenValue(first, seen);
    }
    if (items[1]?.value === "{" && items[1].close === items.at(-1)) {
        const callable = tokenValue(first, seen);
        if (callable?.returns) return {kind: "instance", type: callable.returns};
    }
}

function tokenValue(token, seen) {
    if (!token) return undefined;
    if (token.binding) return valueOf(token.binding, token.start, seen);
    if (token.kind === "word" && !token.label && token.previous?.value !== ".") {
        return builtinSignatures.get(token.value);
    }
}

function fieldsOf(value) {
    if (value?.kind === "builtin" && value.name === "error") value = {kind: "instance", type: "Error"};
    if (value?.kind !== "instance") return undefined;
    if (value.type?.fields) return new Map(value.type.fields.map(token => [token.value, {token}]));
    if (!Object.hasOwn(knownFields, value.type)) return undefined;
    return new Map(Object.entries(knownFields[value.type]).map(([name, type]) => [name, {type}]));
}

function member(model, token) {
    if (token.previous?.value !== ".") return undefined;
    return memberFields(model, token.previous)?.get(token.value);
}

function memberFields(model, dot) {
    let receiver = dot.previous;
    const path = [];
    while (receiver?.previous?.value === ".") {
        path.push(receiver.value);
        receiver = receiver.previous.previous;
    }
    let fields = fieldsOf(tokenValue(receiver));
    while (fields && path.length) {
        fields = fieldsOf({kind: "instance", type: fields.get(path.pop())?.type});
    }
    return fields;
}

function tokenAt(model, offset, includeEnd = true) {
    // Token ranges are monotonic, including in interpolation.
    let low = 0;
    let high = model.tokens.length;
    while (low < high) {
        const mid = (low + high) >>> 1;
        if (model.tokens[mid].start <= offset) low = mid + 1;
        else high = mid;
    }
    const token = model.tokens[low - 1];
    return token && (token.end > offset || (includeEnd && token.end === offset)) ? token : undefined;
}

function callAt(model, offset) {
    const group = model.groups.findLast(token => token.value === "{" && !token.field
        && !token.interface && token.start < offset && offset <= (token.close?.start ?? model.text.length)
        && token.previous?.kind === "word");
    if (!group) return undefined;
    const callable = tokenValue(group.previous);
    if (!callable?.parameters) return undefined;
    const end = group.close?.index ?? model.tokens.length;
    const tokens = model.tokens.slice(group.index + 1, end).filter(token => token.kind !== "newline");
    const parts = commaParts(tokens, group);
    const before = tokens.filter(token => token.start < offset);
    const typed = commaParts(before, group);
    const current = typed.at(-1);
    const named = current[1]?.value === "=" ? current[0].value : undefined;
    const lastComma = before.findLast(token => token.parent === group && token.value === ",");
    const argumentStart = lastComma?.end ?? group.end;
    return {callable, parts, current, named, positional: typed.length - 1, argumentStart};
}

function optionCandidates(call) {
    const {callable, parts, current, positional} = call;
    const supplied = new Set(parts.filter(part => part[1]?.value === "=").map(part => {
        const name = part[0].value;
        return callable.aliases?.get(name) ?? name;
    }));
    const positionalCount = parts.slice(0, positional).filter(part => part[1]?.value !== "=").length;
    const alreadyBound = callable.name === "range" && positionalCount
        ? ["input", ...(positionalCount > 1 ? ["start"] : []), ...(positionalCount > 2 ? ["step"] : [])]
        : callable.parameters.filter(p => p.positional).slice(0, positionalCount).map(p => p.name);
    const parameters = callable.parameters.filter(p => p.named && !supplied.has(p.name)
        && !alreadyBound.includes(p.name));
    const aliases = [...(callable.aliases ?? [])].filter(([, name]) =>
        parameters.some(param => param.name === name)).map(([name, alias]) => ({name, alias}));
    return current.length > 1 ? [] : [...parameters, ...aliases];
}

function signatures(callable, positional = 0) {
    let parameters = callable.parameters;
    if (callable.kind === "builtin" && callable.name === "range" && positional > 0) {
        parameters = ["start", "input", "step", "inclusive"].map(name => parameters.find(p => p.name === name));
    }
    const parts = [
        ...(callable.args ? [{name: callable.args.value, label: "..." + callable.args.value}] : []),
        ...parameters.map(param => {
            let label = param.name;
            if (param.default !== undefined) label += " = " + param.default.replace(/\s*\r?\n[ \t]*/g, " ");
            else if (!param.positional && param.named) label += param.optional ? " = …?" : " = …";
            else if (param.optional) label += "?";
            if (callable.variadic && param.positional) label = "..." + label;
            return {...param, label};
        }),
    ];
    return {parts, label: callable.name + "{" + parts.map(param => param.label).join(", ") + "}"};
}

function indentation(model, lineCount) {
    const starts = new Map();
    const ends = new Map();
    const nesting = Array(lineCount).fill(0);
    const leadingClosers = Array(lineCount).fill(0);
    const first = new Set();
    let depth = 0;
    for (const token of model.tokens) {
        if (token.kind === "newline") {
            nesting[token.line + 1] = token.depth;
            continue;
        }
        if (first.has(token.line)) continue;
        if (token.kind === "symbol" && token.parent?.close === token && closers.has(token.value)) {
            leadingClosers[token.line]++;
        } else {
            first.add(token.line);
        }
    }
    for (const stmt of model.statements) {
        const line = stmt.items[0].line;
        if (!starts.has(line)) starts.set(line, stmt.indent);
        ends.set(stmt.items.at(-1).line, stmt.after);
    }
    return nesting.map((extra, line) => {
        depth = starts.get(line) ?? depth;
        const indents = model.indentMode && starts.has(line)
            ? depth : depth + Math.max(0, extra - leadingClosers[line]);
        depth = ends.get(line) ?? depth;
        return indents;
    });
}

module.exports = {
    builtinSignatures, callAt, indentation, indexDocument, isName, keywords, member, memberFields,
    optionCandidates, scan, signatures, tokenAt, tokenValue, valueOf, visibleBindings,
};
