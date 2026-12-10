"use strict";

const assert = require("node:assert/strict");
const {spawnSync} = require("node:child_process");
const fs = require("node:fs");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");
const {test} = require("node:test");

const stage = process.env.BANG_VSCODE_STAGE || path.join(__dirname, "../dist/extension");
const runtime = require(path.join(stage, "src/runtime"));
const providers = new Map();
const commands = new Map();
const problems = new Map();
const seenTasks = [];
const errors = [];
const events = new Map();
const handler = name => callback => {
    events.set(name, callback);
    return {dispose() { events.delete(name); }};
};

class Position {
    constructor(line, character) { Object.assign(this, {line, character}); }
}
class Range {
    constructor(start, end, endLine, endColumn) {
        if (endLine !== undefined) {
            this.start = new Position(start, end);
            this.end = new Position(endLine, endColumn);
        } else {
            Object.assign(this, {start, end});
        }
    }
}
class Edit {
    constructor() { this.edits = []; }
    replace(uri, range, value) { this.edits.push({uri, range, value}); }
}
const vscode = {
    Uri: {file: fsPath => ({fsPath, path: fsPath, scheme: "file"})},
    DocumentLink: class { constructor(range, target) { Object.assign(this, {range, target}); } },
    Range, WorkspaceEdit: Edit,
    Diagnostic: class { constructor(range, message, severity) { Object.assign(this, {range, message, severity}); } },
    CompletionItem: class { constructor(label, kind) { Object.assign(this, {label, kind}); } },
    SnippetString: class { constructor(value) { this.value = value; } },
    DocumentSymbol: class {
        constructor(name, detail, kind, range, selectionRange) {
            Object.assign(this, {name, detail, kind, range, selectionRange, children: []});
        }
    },
    MarkdownString: class {
        constructor() { this.value = ""; }
        appendCodeblock(value) { this.value += value + "\n"; }
        appendText(value) { this.value += value; }
    },
    Hover: class { constructor(contents, range) { Object.assign(this, {contents, range}); } },
    SignatureHelp: class {},
    SignatureInformation: class { constructor(label, documentation) { Object.assign(this, {label, documentation}); } },
    ParameterInformation: class { constructor(label, documentation) { Object.assign(this, {label, documentation}); } },
    Location: class { constructor(uri, range) { Object.assign(this, {uri, range}); } },
    FoldingRange: class { constructor(start, end) { Object.assign(this, {start, end}); } },
    SemanticTokensLegend: class { constructor(types, mods) { Object.assign(this, {types, mods}); } },
    SemanticTokensBuilder: class {
        constructor() { this.data = []; }
        push(...token) { this.data.push(token); }
        build() { return this.data; }
    },
    CodeAction: class { constructor(title, kind) { Object.assign(this, {title, kind}); } },
    Task: class {
        constructor(definition, scope, name, source, execution, problemMatchers) {
            Object.assign(this, {definition, scope, name, source, execution, problemMatchers});
        }
    },
    ProcessExecution: class { constructor(command, args, options) { Object.assign(this, {command, args, options}); } },
    TextEdit: {replace: (range, newText) => ({range, newText})},
    SymbolKind: {Function: 0, Struct: 1, Variable: 2},
    CompletionItemKind: {Function: 0, Variable: 1, Field: 2, Property: 3, Constant: 4, Class: 5, Keyword: 6, Snippet: 7},
    CodeActionKind: {QuickFix: "quickfix"},
    DiagnosticSeverity: {Error: 0},
    LanguageStatusSeverity: {Information: 0, Warning: 1},
    TaskScope: {Global: 1},
    TaskRevealKind: {Always: 1},
    TaskPanelKind: {Dedicated: 1},
    window: {
        createOutputChannel: () => ({appendLine: message => errors.push(message), dispose() {}}),
        showErrorMessage: message => errors.push(message),
        showInformationMessage: message => errors.push(message),
        setStatusBarMessage() {},
    },
    commands: {
        registerCommand(name, callback) { commands.set(name, callback); return {dispose() {}}; },
        executeCommand() {},
    },
    tasks: {executeTask: async task => { seenTasks.push(task); }},
    workspace: {
        textDocuments: [], isTrusted: true, config: {},
        getConfiguration() { return {get: (key, fallback) => this.config[key] ?? fallback}; },
        getWorkspaceFolder: () => undefined,
        saveAll: async () => true,
        onDidOpenTextDocument: handler("open"), onDidCloseTextDocument: handler("close"),
        onDidSaveTextDocument: handler("save"),
        onDidChangeTextDocument: handler("change"), onDidChangeConfiguration: handler("config"),
        onDidGrantWorkspaceTrust: handler("trust"),
    },
    languages: new Proxy({
        createDiagnosticCollection: () => ({
            set: (uri, values) => problems.set(uri.toString(), values),
            delete: uri => problems.delete(uri.toString()), dispose() {},
        }),
        createLanguageStatusItem: () => ({dispose() {}}),
    }, {
        get(target, key) {
            if (!key.startsWith("register")) return target[key];
            return (_selector, provider) => { providers.set(key.slice(8), provider); return {dispose() {}}; };
        },
    }),
};

const original = Module._load;
Module._load = function(request, ...args) {
    return request === "vscode" ? vscode : original.call(this, request, ...args);
};
const context = {subscriptions: []};
try { require(path.join(stage, "src/extension")).activate(context); }
finally { Module._load = original; }

let nextDocument = 0;
function document(text, file = path.join(os.tmpdir(), "editor-" + nextDocument++ + ".bang")) {
    const lines = text.split(/\r?\n/);
    const starts = [0, ...[...text.matchAll(/\n/g)].map(match => match.index + 1)];
    const uri = {scheme: "file", fsPath: file, toString: () => file};
    const doc = {
        uri, languageId: "bang", version: 1, lineCount: lines.length,
        getText: () => text,
        offsetAt: position => starts[position.line] + position.character,
        positionAt: offset => {
            const row = starts.findLastIndex(start => start <= offset);
            return new Position(row, offset - starts[row]);
        },
        lineAt: row => ({text: lines[row], range: new Range(row, 0, row, lines[row].length)}),
        save: async () => { doc.isDirty = false; return true; },
        after: needle => {
            const offset = text.indexOf(needle);
            assert.ok(offset >= 0, "missing " + needle);
            return doc.positionAt(offset + needle.length);
        },
    };
    return doc;
}

function completions(doc, after) {
    return providers.get("CompletionItemProvider").provideCompletionItems(doc, doc.after(after));
}

test("provides named options, signatures, user fields, and hover on incomplete code", () => {
    const doc = document([
        "data Pair [left, right]",
        "fn double {value, factor = 2} return value * factor",
        "pair = Pair{1, 2}",
        "grid = [0]",
        "plan = edit grid",
        "    grid[0] = double{4, factor=3}",
        "end",
        "print{pair.le}",
        "print{preview{plan, be}}",
        'print{f"{{ok}} {plan.error.mes}"}',
    ].join("\n"));
    const scripting = document('print{split{"a,b", se}}\nheap_push{queue, "item", pri}');
    assert.ok(completions(scripting, 'split{"a,b", se').some(item => item.label === "sep"));
    assert.ok(completions(scripting, 'heap_push{queue, "item", pri').some(item => item.label === "priority"));
    const syntaxSnippet = (text, word) => completions(document(text), word).find(item =>
        item.label === word && item.kind === vscode.CompletionItemKind.Snippet).insertText.value;
    assert.match(syntaxSnippet("fn", "fn"), /\nend$/);
    assert.doesNotMatch(syntaxSnippet("use indent\nfn", "fn"), /\nend$/);
    assert.ok(completions(doc, "pair.le").some(item => item.label === "left"));
    assert.ok(completions(doc, "plan.error.mes").some(item => item.label === "message"));
    const option = completions(doc, "preview{plan, be").find(item => item.label === "before");
    assert.equal(option.insertText, "before = ");
    const signature = providers.get("SignatureHelpProvider").provideSignatureHelp(doc, doc.after("factor="));
    assert.match(signature.signatures[0].label, /double\{value, factor = 2\}/);
    assert.equal(signature.activeParameter, 1);
    const hover = providers.get("HoverProvider").provideHover(doc, doc.after("previe"));
    assert.match(hover.contents.value, /detached preview/);
    assert.deepEqual(completions(doc, '{{ok'), []);
    assert.ok(providers.get("DocumentSemanticTokensProvider").provideDocumentSemanticTokens(doc).length > 20);
});

test("navigates and renames documented scope bindings and their direct named calls", () => {
    const doc = document([
        "fn make {initial}",
        "    n = initial",
        "    fn next args",
        "        n += 1",
        '        return f"{n}"',
        "    end",
        "    return next",
        "end",
        'c = make{initial=4}',
        "n = 99",
        "print{n, c{}}",
    ].join("\n"));
    const defs = providers.get("DefinitionProvider");
    const renames = providers.get("RenameProvider");
    assert.deepEqual(defs.provideDefinition(doc, doc.after('f"{n')).range.start, new Position(1, 4));
    assert.equal(defs.provideDefinition(doc, doc.after("make{initia")).range.start.line, 0);
    const edits = renames.provideRenameEdits(doc, doc.after("        n"), "counter");
    assert.deepEqual(edits.edits.map(edit => edit.range.start.line), [1, 3, 4]);
    assert.deepEqual(renames.provideRenameEdits(doc, doc.after("make{initia"), "start")
        .edits.map(edit => edit.range.start.line), [0, 1, 8]);
    assert.throws(() => renames.provideRenameEdits(doc, doc.after("        n"), "print"), /already used/);
    const outline = providers.get("DocumentSymbolProvider").provideDocumentSymbols(doc);
    assert.equal(outline[0].children[0].name, "next");
});

test("formats both block styles and multiline expressions without changing scope", () => {
    const lines = [
        "fn tweak {x} return x",
        "x = [",
        "[0, 1],",
        "[2, 3],",
        "]",
        "proposal = edit x",
        "if x[0,0] == 0",
        'print{f"{tweak{x[0, 1]}}", end=""}',
        "elif items{",
        'dict{"a",1},',
        "}",
        "x[0,0] = 6",
        "else",
        "x[0,0] = 8",
        "end",
        "end",
    ];
    const doc = document(lines.join("\r\n"));
    const provider = providers.get("DocumentFormattingEditProvider");
    const options = {insertSpaces: true, tabSize: 4};
    for (const edit of provider.provideDocumentFormattingEdits(doc, options)) {
        assert.equal(edit.newText.trim(), lines[edit.range.start.line].trim());
        lines[edit.range.start.line] = edit.newText;
    }
    assert.deepEqual(lines.map(line => line.match(/^ */)[0].length),
        [0, 0, 4, 4, 0, 0, 4, 8, 4, 8, 4, 8, 4, 8, 4, 0]);
    assert.deepEqual(provider.provideDocumentFormattingEdits(document(lines.join("\n")), options), []);
    assert.ok(providers.get("FoldingRangeProvider").provideFoldingRanges(doc).some(range => range.start === 5));

    const indented = [
        "use indent",
        "fn choose {x}",
        "\tprivate_value = [",
        "1,",
        "2,",
        "]",
        "\tif x > 0",
        "\t\treturn private_value[0]",
        "\telse",
        "\t\treturn private_value[1]",
        "print{choose{1}}",
        "print{private_value}",
    ];
    const layoutDoc = document(indented.join("\r\n"));
    const defs = providers.get("DefinitionProvider");
    assert.equal(defs.provideDefinition(layoutDoc, layoutDoc.after("return private_value")).range.start.line, 2);
    assert.equal(defs.provideDefinition(layoutDoc, layoutDoc.after("print{private_value")), undefined);
    const folds = providers.get("FoldingRangeProvider").provideFoldingRanges(layoutDoc);
    assert.ok(folds.some(range => range.start === 1 && range.end === 9));
    for (const edit of provider.provideDocumentFormattingEdits(layoutDoc, options)) {
        assert.equal(edit.newText.trim(), indented[edit.range.start.line].trim());
        indented[edit.range.start.line] = edit.newText;
    }
    assert.deepEqual(indented.map(line => line.match(/^ */)[0].length),
        [0, 0, 4, 8, 8, 4, 4, 8, 4, 8, 0, 0]);
    assert.deepEqual(provider.provideDocumentFormattingEdits(document(indented.join("\n")), options), []);
    assert.deepEqual(provider.provideDocumentFormattingEdits(
        document('use indent\nif true\nprint{"missing indentation"}'), options), []);
    const inline = document('use indent\nif true\n  print{\n"λ"}; print{2}');
    const inlineEdits = provider.provideDocumentFormattingEdits(inline, options);
    assert.deepEqual(inlineEdits.map(edit => [edit.range.start.line, edit.newText]),
        [[2, "    print{"]]);
});

test("reports reference diagnostics on an unsaved buffer with UTF-16 columns and quick fixes", async () => {
    const text = 'print{f"😀 {unknown}"}';
    const doc = document(text);
    vscode.window.activeTextEditor = {document: doc};
    await commands.get("bang.checkFile")();
    const [diagnostic] = problems.get(doc.uri.toString());
    assert.equal(diagnostic.code, "SemanticError");
    assert.equal(diagnostic.range.start.character, text.indexOf("unknown"));

    const wrong = document(["x = [0]", "p = edit x", "x[0] = 1", "end", "preview{p, befor=true}"].join("\r\n"));
    vscode.window.activeTextEditor = {document: wrong};
    await commands.get("bang.checkFile")();
    const [option] = problems.get(wrong.uri.toString());
    assert.match(option.message, /has no option 'befor'/);
    const fixes = providers.get("CodeActionsProvider").provideCodeActions(wrong, option.range, {diagnostics: [option]});
    assert.equal(fixes[0].edit.edits[0].value, "before");
    events.get("close")(wrong);
    assert.equal(problems.has(wrong.uri.toString()), false);
    const closing = document("use indent\nif true\n    print{1}\nend");
    vscode.window.activeTextEditor = {document: closing};
    await commands.get("bang.checkFile")();
    const [explicitEnd] = problems.get(closing.uri.toString());
    assert.equal(explicitEnd.range.start.line, 3);
    assert.match(explicitEnd.message, /unexpected 'end'/);
});

test("checking is side-effect free and Run uses the configured interpreter or VM", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bang project "));
    try {
        const python = await runtime.findPython("", dir, true);
        assert.ok(python, "Python 3.10+ required to test integration");
        const file = path.join(dir, "with a space.bang");
        const sideEffect = path.join(dir, "output.txt");
        const source = 'write{"hello", ' + JSON.stringify(sideEffect) + "}\n";
        fs.writeFileSync(file, source);
        assert.deepEqual(await runtime.checkBuffer(python, source), []);
        assert.equal(fs.existsSync(sideEffect), false);
        assert.equal((await runtime.checkBuffer(python, 'print{"\\x41"}'))[0].kind, "LexerError");
        assert.equal((await runtime.checkBuffer(python, 'if true\nprint{"unfinished"}'))[0].kind, "ParserError");

        const doc = document(source, file);
        doc.isDirty = true;
        vscode.window.activeTextEditor = {document: doc};
        await commands.get("bang.runFile")();
        assert.equal(doc.isDirty, false);
        const task = seenTasks.at(-1);
        assert.equal(task.execution.options.cwd, dir);
        assert.deepEqual(task.problemMatchers, ["$bang"]);
        assert.equal(task.execution.args.at(-1), file);
        const child = spawnSync(task.execution.command, task.execution.args, {encoding: "utf8", cwd: dir});
        assert.equal(child.status, 0, child.stderr);
        assert.equal(fs.readFileSync(sideEffect, "utf8"), "hello");

        fs.writeFileSync(file, 'assert{false, message="triggered"}');
        const failure = spawnSync(task.execution.command, task.execution.args, {encoding: "utf8", cwd: dir});
        assert.equal(failure.status, 4, failure.stderr);
        const manifest = require(path.join(stage, "package.json"));
        const matcher = manifest.contributes.problemMatchers[0].pattern.regexp;
        const match = new RegExp(matcher, "m").exec(failure.stderr);
        assert.ok(match, failure.stderr);
        assert.equal(fs.realpathSync.native(match[1]), fs.realpathSync.native(file));
        assert.match(match[4], /triggered/);

        vscode.workspace.config.executablePath = path.join("build", "bang-vm");
        await commands.get("bang.runFile")();
        const native = seenTasks.at(-1);
        assert.equal(native.execution.command, path.join(dir, "build", "bang-vm"));
        assert.deepEqual(native.execution.args, [file]);

        vscode.workspace.isTrusted = false;
        await commands.get("bang.runFile")();
        assert.equal(seenTasks.at(-1), native);
        assert.match(errors.at(-1), /Trust this workspace/);
    } finally {
        vscode.workspace.isTrusted = true;
        vscode.workspace.config = {};
        fs.rmSync(dir, {recursive: true, force: true});
    }
});

test("uses the native VM for unsaved project diagnostics and test tasks", {
    skip: !process.env.BANG_TEST_VM,
}, async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "bang native project "));
    try {
        const physical = path.join(root, "project");
        const dir = path.join(root, "project alias");
        fs.mkdirSync(physical);
        fs.symlinkSync(physical, dir, process.platform === "win32" ? "junction" : "dir");
        const file = path.join(dir, "main.bang");
        fs.writeFileSync(file, "print{math.value}");
        fs.writeFileSync(path.join(dir, "math.bang"), "value = 42");
        fs.writeFileSync(path.join(dir, "test.bang"), "assert{math.value == 42}");
        const project = path.join(dir, "bang.json");
        fs.writeFileSync(project, JSON.stringify({
            version: 1,
            entry: "main.bang",
            modules: {math: {file: "math.bang", exports: ["value"]}},
            uses: ["math"],
            tests: ["test.bang"],
        }));
        const vm = process.env.BANG_TEST_VM;
        const doc = document('print{f"😀 {unknown}"}', file);
        vscode.workspace.config = {executablePath: vm, pythonPath: path.join(dir, "absent")};
        vscode.window.activeTextEditor = {document: doc};
        await commands.get("bang.checkFile")();
        const diagnostics = problems.get(doc.uri.toString());
        assert.equal(diagnostics[0].code, "SemanticError");
        assert.equal(diagnostics[0].range.start.character, doc.getText().indexOf("unknown"));
        const unsaved = path.join(dir, "new", "buffer.bang");
        assert.ok(runtime.sameFile(unsaved, path.join(physical, "new", "buffer.bang")));
        assert.equal(runtime.sameFile(unsaved, path.join(physical, "new", "other.bang")), false);
        await commands.get("bang.testProject")();
        const task = seenTasks.at(-1);
        assert.equal(task.execution.command, vm);
        assert.deepEqual(task.execution.args, ["--project", project, "--test", "--editor-diagnostics"]);
        const processResult = spawnSync(task.execution.command, task.execution.args, {encoding: "utf8"});
        assert.equal(processResult.status, 0, processResult.stderr);
        assert.ok(processResult.stdout.includes("1/1 test files passed"));
    } finally {
        vscode.workspace.config = {};
        fs.rmSync(root, {recursive: true, force: true});
    }
});

test("links and runs source imports in a folder without a manifest", {
    skip: !process.env.BANG_TEST_VM,
}, async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bang source imports "));
    try {
        const entry = path.join(dir, "main.bang");
        const dependency = path.join(dir, "utils.bang");
        const source = 'use indent\nimport "utils.bang" as math\nif true\n    print{math.twice{21}}\n';
        fs.writeFileSync(entry, source);
        fs.writeFileSync(dependency, "fn twice {x} return x * 2");
        const vm = process.env.BANG_TEST_VM;
        const doc = document(source, entry);
        vscode.workspace.config = {executablePath: vm, pythonPath: path.join(dir, "absent")};
        vscode.window.activeTextEditor = {document: doc};
        const [link] = providers.get("DocumentLinkProvider").provideDocumentLinks(doc);
        assert.equal(link.target.fsPath, dependency);
        await commands.get("bang.checkFile")();
        assert.deepEqual(problems.get(doc.uri.toString()), []);
        await commands.get("bang.runFile")();
        const task = seenTasks.at(-1);
        assert.deepEqual(task.execution.args, [entry, "--editor-diagnostics"]);
        const result = spawnSync(task.execution.command, task.execution.args, {encoding: "utf8"});
        assert.equal(result.status, 0, result.stderr);
        assert.equal(result.stdout.trim(), "42");

        fs.writeFileSync(dependency, "use indent\nfn twice {x}\n    return x * 2\nend");
        await commands.get("bang.checkFile")();
        const diagnostics = problems.get(doc.uri.toString());
        assert.equal(diagnostics[0].code, "ParserError");
        assert.ok(diagnostics[0].message.includes("utils.bang:4"));
        assert.match(diagnostics[0].message, /unexpected 'end'/);
    } finally {
        vscode.workspace.config = {};
        fs.rmSync(dir, {recursive: true, force: true});
    }
});

test.after(() => {
    for (const item of context.subscriptions) item.dispose();
});
