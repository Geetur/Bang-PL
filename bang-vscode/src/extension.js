"use strict";

const path = require("node:path");
const vscode = require("vscode");
const language = require("./language");
const runtime = require("./runtime");
const snippets = Object.values(require("../snippets/bang.json"));

const selector = {language: "bang"};
const pythonTip = "Install the Bang VSIX for your platform or configure a Python 3.10+ fallback.";
const callableKinds = {function: vscode.SymbolKind.Function, record: vscode.SymbolKind.Struct};
const keywordHints = new Map([
    ["edit", "Stage changes to one or more targets. Use preview{plan} to inspect the result and apply{plan} to commit it."],
    ["data", "Declare a record with data Name [fields]. Construct it with Name{values}."],
    ["fn", "Declare a function with a positional array, a parameter list, or both. A one-expression return may follow the signature."],
]);
const semanticLegend = new vscode.SemanticTokensLegend(
    ["variable", "parameter", "function", "type", "property"],
    ["declaration", "defaultLibrary"],
);


function offsetRange(document, start, end) {
    return new vscode.Range(document.positionAt(start), document.positionAt(end));
}

function tokenRange(document, token) {
    return offsetRange(document, token.start, token.end);
}

function markdownCode(code, explanation) {
    const result = new vscode.MarkdownString();
    if (code) result.appendCodeblock(code, "bang");
    if (explanation) result.appendText(explanation);
    return result;
}

function callableHint(callable) {
    return markdownCode(language.signatures(callable).label, callable.description);
}

function symbolAt(model, offset) {
    const token = language.tokenAt(model, offset);
    if (token?.kind === "word") return token;
    const previous = offset > 0 ? language.tokenAt(model, offset - 1) : undefined;
    return previous?.kind === "word" && previous.end === offset ? previous : undefined;
}

function snippetCompletions(document, position, indentMode) {
    const prefix = document.lineAt(position.line).text.slice(0, position.character).trimStart();
    if (!/^[a-z-]*$/.test(prefix)) return [];
    const range = new vscode.Range(
        position.line, position.character - prefix.length, position.line, position.character,
    );
    return snippets.filter(snippet => snippet.prefix.startsWith(prefix)).map(snippet => {
        const item = new vscode.CompletionItem(snippet.prefix, vscode.CompletionItemKind.Snippet);
        const lines = indentMode && snippet.body.at(-1) === "end"
            ? snippet.body.slice(0, -1) : snippet.body;
        item.insertText = new vscode.SnippetString(lines.join("\n"));
        item.detail = snippet.description;
        item.range = range;
        return item;
    });
}

function completionAt(document, position, model) {
    const offset = document.offsetAt(position);
    if (model.ignored.some(item => item.start <= offset && (offset < item.end
        || (item.incomplete && offset === item.end)))) return [];
    const prefixToken = symbolAt(model, offset);
    const replace = prefixToken ? tokenRange(document, prefixToken) : new vscode.Range(position, position);
    const dot = prefixToken?.previous?.value === "." ? prefixToken.previous
        : model.tokens.findLast(token => token.end <= offset && token.kind !== "newline");
    const inMember = dot?.value === "." && dot.line === position.line
        && model.text.slice(dot.end, prefixToken?.start ?? offset).trim() === "";
    if (inMember) {
        return [...(language.memberFields(model, dot) ?? [])].map(([name, field]) => {
            const item = new vscode.CompletionItem(name, vscode.CompletionItemKind.Field);
            item.range = replace;
            item.detail = field.type ?? "Bang field";
            return item;
        });
    }

    const call = language.callAt(model, offset);
    const sourceToCaret = call ? model.text.slice(call.argumentStart, offset).trim() : "";
    const optionPrefix = /^[\p{L}\p{N}_]*$/u.test(sourceToCaret);
    const options = !call || !optionPrefix ? [] : language.optionCandidates(call).map(parameter => {
        const item = new vscode.CompletionItem(parameter.name, vscode.CompletionItemKind.Property);
        const after = model.text.slice(prefixToken?.end ?? offset);
        item.insertText = parameter.name + (/^[ \t]*=(?!=)/.test(after) ? "" : " = ");
        item.range = replace;
        item.detail = parameter.detail ?? (parameter.alias ? "Alias for " + parameter.alias : "Named argument");
        item.sortText = "0" + parameter.name;
        return item;
    });
    if (call?.named) {
        const name = call.callable.aliases?.get(call.named) ?? call.named;
        const parameter = call.callable.parameters.find(item => item.name === name);
        if (parameter?.detail === "Boolean option" && /[=]\s*[\p{L}\p{N}_]*$/u.test(sourceToCaret)) {
            for (const value of ["true", "false"]) {
                const item = new vscode.CompletionItem(value, vscode.CompletionItemKind.Constant);
                item.range = prefixToken?.start >= call.current[1].end
                    ? replace : new vscode.Range(position, position);
                item.sortText = "0" + value;
                options.push(item);
            }
        }
    }

    const visible = language.visibleBindings(model, offset);
    const bindings = [...visible].map(([name, binding]) => {
        const value = language.valueOf(binding, offset);
        const kind = value?.kind === "record" ? vscode.CompletionItemKind.Class
            : value?.parameters ? vscode.CompletionItemKind.Function : vscode.CompletionItemKind.Variable;
        const item = new vscode.CompletionItem(name, kind);
        item.range = replace;
        item.sortText = "1" + name;
        item.detail = value?.parameters ? language.signatures(value).label : "Bang " + binding.role;
        return item;
    });
    const builtins = [...language.builtinSignatures].filter(([name]) => !visible.has(name))
        .map(([name, fn]) => {
            const item = new vscode.CompletionItem(name, vscode.CompletionItemKind.Function);
            item.range = replace;
            item.sortText = "2" + name;
            item.detail = language.signatures(fn).label;
            item.documentation = callableHint(fn);
            return item;
        });
    const words = [...language.keywords].filter(name =>
        !language.builtinSignatures.has(name) && (!model.indentMode || name !== "end"))
        .map(name => {
            const item = new vscode.CompletionItem(name, vscode.CompletionItemKind.Keyword);
            item.range = replace;
            item.sortText = "3" + name;
            return item;
        });
    const templates = call || prefixToken?.parent ? [] : snippetCompletions(document, position, model.indentMode);
    return [...options, ...bindings, ...builtins, ...words, ...templates];
}

function signatureAt(model, offset) {
    const call = language.callAt(model, offset);
    if (!call) return undefined;
    const {callable, named, positional} = call;
    const {parts, label} = language.signatures(callable, positional);
    const signature = new vscode.SignatureInformation(label, callable.description);
    signature.parameters = parts.map(part => new vscode.ParameterInformation(part.label, part.detail));

    const labelName = callable.aliases?.get(named) ?? named;
    const positionals = parts.filter(part => part.positional);
    const active = named ? parts.find(part => part.name === labelName)
        : callable.args ? parts[0]
            : positionals[callable.variadic ? 0 : positional] ?? parts.find(part => part.named);
    const help = new vscode.SignatureHelp();
    help.signatures = [signature];
    help.activeSignature = 0;
    help.activeParameter = Math.max(0, parts.indexOf(active));
    return help;
}

function formatDocument(document, model, options) {
    if (model.indentMode && (!model.layoutValid || model.groups.some(group => !group.close))) return [];
    const indents = language.indentation(model, document.lineCount);
    const unit = options.insertSpaces ? " ".repeat(options.tabSize) : "\t";
    const edits = [];
    for (let row = 0; row < document.lineCount; row++) {
        const line = document.lineAt(row);
        const trimmed = line.text.replace(/^[ \t]+|[ \t]+$/g, "");
        const formatted = trimmed ? unit.repeat(indents[row]) + trimmed : "";
        if (formatted !== line.text) edits.push(vscode.TextEdit.replace(line.range, formatted));
    }
    return edits;
}

function documentSymbols(document, model) {
    const symbols = [];
    const ancestry = [];
    for (const symbol of model.symbols) {
        while (ancestry.length && ancestry.at(-1).end <= symbol.start) ancestry.pop();
        const {binding, start, end} = symbol;
        const detail = language.valueOf(binding, end);
        const label = detail?.parameters ? language.signatures(detail).label : "";
        const result = new vscode.DocumentSymbol(binding.name, label,
            callableKinds[binding.role] ?? vscode.SymbolKind.Variable, offsetRange(document, start, end),
            tokenRange(document, symbol.token));
        const parent = ancestry.at(-1);
        (parent ? parent.result.children : symbols).push(result);
        if (binding.role === "function") ancestry.push({end, result});
    }
    return symbols;
}

function semanticTokens(document, model) {
    const builder = new vscode.SemanticTokensBuilder(semanticLegend);
    for (const token of model.tokens) {
        if (token.kind !== "word") continue;
        const role = token.binding?.role;
        const value = language.tokenValue(token);
        let type;
        if (token.label || token.previous?.value === ".") type = 4;
        else if (role === "parameter") type = 1;
        else if (value?.kind === "record") type = 3;
        else if (value?.parameters) type = 2;
        else if (role) type = 0;
        if (type === undefined) continue;
        const mods = (token.declaration ? 1 : 0) + (value?.kind === "builtin" && !role ? 2 : 0);
        const position = document.positionAt(token.start);
        builder.push(position.line, position.character, token.end - token.start, type, mods);
    }
    return builder.build();
}

function optionFix(document, model, diagnostic) {
    if (diagnostic.source !== "Bang") return undefined;
    const match = /^([\p{L}_][\p{L}\p{N}_]*) has no option '([^']+)'/u.exec(diagnostic.message);
    if (!match) return undefined;
    const token = symbolAt(model, document.offsetAt(diagnostic.range.start));
    if (token?.value !== match[1]) return undefined;
    const group = model.groups.find(item => item.previous === token && item.value === "{");
    if (!group) return undefined;
    const call = language.callAt(model, group.end);
    if (!call) return undefined;
    const option = call.parts.map(part => part[1]?.value === "=" ? part[0] : undefined)
        .find(item => item?.value === match[2]);
    if (!option) return undefined;
    const replacements = [...call.callable.parameters.filter(parameter => parameter.named).map(parameter => parameter.name),
        ...(call.callable.aliases?.keys() ?? [])].filter(name => name.startsWith(option.value));
    if (replacements.length !== 1) return undefined;
    const action = new vscode.CodeAction("Change to " + replacements[0], vscode.CodeActionKind.QuickFix);
    action.diagnostics = [diagnostic];
    action.edit = new vscode.WorkspaceEdit();
    action.edit.replace(document.uri, tokenRange(document, option), replacements[0]);
    return action;
}

function diagnosticFor(document, entry) {
    const row = Math.max(0, Math.min(entry.line - 1, document.lineCount - 1));
    const chars = Array.from(document.lineAt(row).text);
    // Reference source coordinates count Unicode code points. VS Code uses UTF-16 offsets.
    const column = value => chars.slice(0, Math.max(0, value - 1)).join("").length;
    const start = column(entry.start);
    const end = column(Math.max(entry.end, entry.start + 1));
    const diagnostic = new vscode.Diagnostic(new vscode.Range(row, start, row, end),
        entry.message, vscode.DiagnosticSeverity.Error);
    diagnostic.source = "Bang";
    diagnostic.code = entry.kind;
    return diagnostic;
}

function activate(context) {
    const diagnostics = vscode.languages.createDiagnosticCollection("bang");
    const output = vscode.window.createOutputChannel("Bang");
    const status = vscode.languages.createLanguageStatusItem("bang.checker", selector);
    const cache = new Map();
    const checks = new Map();
    const pythonCache = new Map();
    const nativeCache = new Map();

    function modelFor(document) {
        const key = document.uri.toString();
        const cached = cache.get(key);
        if (cached?.version === document.version) return cached.model;
        const model = language.indexDocument(document.getText());
        cache.set(key, {version: document.version, model});
        return model;
    }

    function configuration(document) {
        return vscode.workspace.getConfiguration("bang", document.uri);
    }

    function workspaceFolder(document) {
        return vscode.workspace.getWorkspaceFolder(document.uri);
    }

    function folderFor(document) {
        return workspaceFolder(document)?.uri.fsPath ?? (document.isUntitled
            ? undefined : path.dirname(document.uri.fsPath));
    }

    function pythonFor(document) {
        const folder = folderFor(document);
        const trusted = vscode.workspace.isTrusted;
        const value = trusted ? configuration(document).get("pythonPath", "") : "";
        const key = JSON.stringify([trusted, value, folder]);
        if (!pythonCache.has(key)) {
            pythonCache.set(key, runtime.findPython(value, folder, trusted));
        }
        return pythonCache.get(key);
    }

    function vmFor(document) {
        const trusted = vscode.workspace.isTrusted;
        const configured = trusted ? configuration(document).get("executablePath", "") : "";
        return runtime.nativeExecutable(configured, folderFor(document));
    }

    function projectFor(document) {
        return document.isUntitled || !["file", "vscode-remote"].includes(document.uri.scheme) ? undefined
            : runtime.projectFor(document.uri.fsPath, workspaceFolder(document)?.uri.fsPath);
    }

    function nativeHelp(vm) {
        if (!nativeCache.has(vm)) nativeCache.set(vm, runtime.nativeHelp(vm));
        return nativeCache.get(vm);
    }

    function cancel(key) {
        const job = checks.get(key);
        if (!job) return;
        clearTimeout(job.timer);
        job.controller.abort();
        checks.delete(key);
    }

    function showChecker(text, detail, severity = vscode.LanguageStatusSeverity.Information, command) {
        status.name = "Bang checker";
        status.text = text;
        status.detail = detail;
        status.severity = severity;
        status.command = command;
    }

    async function check(document, request = false) {
        const key = document.uri.toString();
        cancel(key);
        const job = {controller: new AbortController(), version: document.version};
        checks.set(key, job);
        const current = () => checks.get(key) === job && document.version === job.version && !document.isClosed;
        try {
            const vm = vmFor(document);
            const help = await nativeHelp(vm);
            const native = help.includes("--diagnostics-json");
            if (!current()) return;
            const project = projectFor(document);
            const imports = modelFor(document).imports.length > 0;
            const supportsImports = help.includes("--import-root");
            let errors;
            if (native && (!imports || supportsImports)) {
                const file = document.isUntitled ? path.join(folderFor(document) ?? __dirname, "untitled.bang")
                    : document.uri.fsPath;
                const boundary = supportsImports && !vscode.workspace.isTrusted
                    ? folderFor(document) ?? path.dirname(file) : undefined;
                errors = await runtime.checkNative(vm, file, document.getText(), project,
                    job.controller.signal, boundary);
            } else {
                const python = project || imports ? undefined : await pythonFor(document);
                if (!current()) return;
                if (!python) {
                    const tip = imports ? "Source imports require the Bang 0.2.1 native VM."
                        : project ? "Bang projects require the Bang 0.2 native VM." : pythonTip;
                    showChecker("Bang checker unavailable", tip, vscode.LanguageStatusSeverity.Warning,
                        {command: "workbench.action.openSettings", title: "Configure Bang",
                            arguments: ["bang.executablePath"]});
                    if (request) vscode.window.showErrorMessage(tip);
                    return;
                }
                errors = await runtime.checkBuffer(python, document.getText(), job.controller.signal);
            }
            if (!current()) return;
            diagnostics.set(document.uri, errors.map(entry => {
                if (!entry.file || document.isUntitled || runtime.sameFile(entry.file, document.uri.fsPath)) {
                    return diagnosticFor(document, entry);
                }
                const location = entry.file + ":" + entry.line;
                return diagnosticFor(document, {...entry, line: 1, start: 1, end: 2,
                    message: location + " " + entry.message});
            }));
            showChecker("Bang", native ? "Native Bang checker ready" : "Bang reference checker ready");
            if (request && errors.length === 0) vscode.window.setStatusBarMessage("Bang check passed", 3000);
            if (request && errors.length) void vscode.commands.executeCommand("workbench.actions.view.problems");
        } catch (error) {
            if (!current()) return;
            output.appendLine("Bang checker: " + error.message);
            showChecker("Bang checker failed", "See the Bang output channel", vscode.LanguageStatusSeverity.Warning);
            if (request) vscode.window.showErrorMessage("Bang checker failed. See the Bang output channel.");
        } finally {
            if (checks.get(key) === job) checks.delete(key);
        }
    }

    function schedule(document) {
        if (document.languageId !== "bang" || document.isClosed) return;
        const key = document.uri.toString();
        cancel(key);
        diagnostics.delete(document.uri);
        if (!configuration(document).get("checkOnType", true)) return;
        checks.set(key, {
            controller: new AbortController(),
            timer: setTimeout(() => void check(document), 250),
        });
    }

    function activeBang() {
        const document = vscode.window.activeTextEditor?.document;
        if (document?.languageId === "bang") return document;
        vscode.window.showInformationMessage("Open a .bang file first.");
    }

    async function runFile(testProject = false) {
        let document = activeBang();
        if (!document) return;
        if (!vscode.workspace.isTrusted) {
            vscode.window.showInformationMessage("Trust this workspace to run Bang files.");
            return;
        }
        if ((document.isDirty || document.isUntitled) && !await document.save()) return;
        if (document.isUntitled) document = activeBang();
        if (!document || document.isUntitled) return;
        if (!["file", "vscode-remote"].includes(document.uri.scheme)) {
            vscode.window.showInformationMessage("Save the Bang file to disk to run it.");
            return;
        }

        const file = document.uri.fsPath;
        const folder = workspaceFolder(document);
        const project = projectFor(document);
        const cwd = project ? path.dirname(project) : folder?.uri.fsPath ?? path.dirname(file);
        if (testProject && !project) {
            vscode.window.showInformationMessage("Open a file declared in bang.json to test its project.");
            return;
        }
        const vm = vmFor(document);
        const help = await nativeHelp(vm);
        const modern = help.includes("--diagnostics-json");
        const imports = modelFor(document).imports.length > 0;
        if (imports && !help.includes("--import-root")) {
            vscode.window.showErrorMessage("Source imports require the Bang 0.2.1 native VM.");
            return;
        }
        if (project && !modern) {
            vscode.window.showErrorMessage("Bang projects require the Bang 0.2 native VM.");
            return;
        }
        if ((project || imports) && !await vscode.workspace.saveAll()) return;
        let command;
        if (vm) {
            const args = project ? ["--project", project] : [file];
            if (testProject) args.push("--test");
            if (modern) args.push("--editor-diagnostics");
            command = {executable: vm, args};
        } else {
            const python = await pythonFor(document);
            if (!python) {
                vscode.window.showErrorMessage(pythonTip);
                return;
            }
            command = runtime.runCommand(python, file);
        }
        const execution = new vscode.ProcessExecution(command.executable, command.args, {cwd});
        const name = testProject ? "Test project" : project ? "Run project" : "Run " + path.basename(file);
        const task = new vscode.Task({type: "bang", file}, folder ?? vscode.TaskScope.Global,
            name, "Bang", execution, modern || !vm ? ["$bang"] : []);
        task.presentationOptions = {
            reveal: vscode.TaskRevealKind.Always, panel: vscode.TaskPanelKind.Dedicated,
            focus: true, clear: true,
        };
        try {
            await vscode.tasks.executeTask(task);
        } catch (error) {
            vscode.window.showErrorMessage("Could not run Bang: " + error.message);
        }
    }

    context.subscriptions.push(diagnostics, output, status,
        vscode.languages.registerCompletionItemProvider(selector, {
            provideCompletionItems: (document, position) => completionAt(document, position, modelFor(document)),
        }, "{", ",", ".", "=", " "),
        vscode.languages.registerHoverProvider(selector, {
            provideHover(document, position) {
                const model = modelFor(document);
                const token = symbolAt(model, document.offsetAt(position));
                if (!token) return undefined;
                const value = token.declaration
                    ? language.valueOf(token.binding, Math.max(token.start, token.binding.available))
                    : language.tokenValue(token);
                const field = language.member(model, token);
                const info = value?.parameters ? callableHint(value)
                    : (token.binding || field) ? markdownCode(token.value,
                        field ? (field.type ?? "Bang field") : "Bang " + token.binding.role)
                        : markdownCode(undefined, token.parameter?.detail ?? keywordHints.get(token.value));
                if (!info.value) return undefined;
                return info && new vscode.Hover(info, tokenRange(document, token));
            },
        }),
        vscode.languages.registerSignatureHelpProvider(selector, {
            provideSignatureHelp: (document, position) => signatureAt(modelFor(document), document.offsetAt(position)),
        }, "{", ",", "="),
        vscode.languages.registerDefinitionProvider(selector, {
            provideDefinition(document, position) {
                const model = modelFor(document);
                const token = symbolAt(model, document.offsetAt(position));
                if (!token) return undefined;
                const declaration = token.binding?.token ?? language.member(model, token)?.token;
                return declaration && new vscode.Location(document.uri, tokenRange(document, declaration));
            },
        }),
        vscode.languages.registerReferenceProvider(selector, {
            provideReferences(document, position, request) {
                const token = symbolAt(modelFor(document), document.offsetAt(position));
                return token?.binding?.references
                    .filter(ref => request.includeDeclaration || !ref.declaration)
                    .map(ref => new vscode.Location(document.uri, tokenRange(document, ref)));
            },
        }),
        vscode.languages.registerRenameProvider(selector, {
            prepareRename(document, position) {
                const token = symbolAt(modelFor(document), document.offsetAt(position));
                if (!token?.binding || token.binding.implicitImport) return undefined;
                return {range: tokenRange(document, token), placeholder: token.value};
            },
            provideRenameEdits(document, position, name) {
                const model = modelFor(document);
                const binding = symbolAt(model, document.offsetAt(position))?.binding;
                if (!binding || binding.implicitImport || name === binding.name) return undefined;
                if (!/^[\p{L}_][\p{L}\p{N}_]*$/u.test(name) || language.keywords.has(name)) {
                    throw new Error("Enter a valid Bang identifier.");
                }
                if (language.builtinSignatures.has(name) || model.tokens.some(token => token.value === name
                    && token.kind === "word" && token.start >= binding.scope.start
                    && token.start <= binding.scope.end && token.previous?.value !== ".")) {
                    throw new Error("That name is already used in this scope.");
                }
                const edits = new vscode.WorkspaceEdit();
                for (const ref of binding.references) edits.replace(document.uri, tokenRange(document, ref), name);
                return edits;
            },
        }),
        vscode.languages.registerDocumentSymbolProvider(selector, {
            provideDocumentSymbols: document => documentSymbols(document, modelFor(document)),
        }),
        vscode.languages.registerDocumentLinkProvider(selector, {
            provideDocumentLinks(document) {
                if (!["file", "vscode-remote"].includes(document.uri.scheme)) return [];
                const links = [];
                for (const item of modelFor(document).imports) {
                    if (!item.path || path.isAbsolute(item.path) || path.extname(item.path) !== ".bang") continue;
                    const target = vscode.Uri.file(path.resolve(path.dirname(document.uri.fsPath), item.path));
                    const uri = document.uri.scheme === "file" ? target : document.uri.with({path: target.path});
                    const range = offsetRange(document, item.token.start + 1, item.token.end - 1);
                    links.push(new vscode.DocumentLink(range, uri));
                }
                return links;
            },
        }),
        vscode.languages.registerFoldingRangeProvider(selector, {
            provideFoldingRanges(document) {
                const model = modelFor(document);
                const ranges = new Map();
                function add(start, end) {
                    if (start < end) ranges.set(start, Math.max(end, ranges.get(start) ?? start));
                }
                for (const [start, end] of model.folds) add(start, end);
                for (const group of model.groups) {
                    if (group.close) add(group.line, group.close.line - 1);
                }
                return [...ranges].sort((a, b) => a[0] - b[0]).map(([start, end]) => new vscode.FoldingRange(start, end));
            },
        }),
        vscode.languages.registerDocumentFormattingEditProvider(selector, {
            provideDocumentFormattingEdits: (document, options) => formatDocument(document, modelFor(document), options),
        }),
        vscode.languages.registerDocumentSemanticTokensProvider(selector, {
            provideDocumentSemanticTokens: document => semanticTokens(document, modelFor(document)),
        }, semanticLegend),
        vscode.languages.registerCodeActionsProvider(selector, {
            provideCodeActions(document, _range, context) {
                const model = modelFor(document);
                return context.diagnostics.map(diagnostic => optionFix(document, model, diagnostic)).filter(Boolean);
            },
        }, {providedCodeActionKinds: [vscode.CodeActionKind.QuickFix]}),
        vscode.commands.registerCommand("bang.runFile", () => runFile()),
        vscode.commands.registerCommand("bang.testProject", () => runFile(true)),
        vscode.commands.registerCommand("bang.checkFile", () => {
            const document = activeBang();
            if (document) {
                pythonCache.clear();
                nativeCache.clear();
                return check(document, true);
            }
        }),
        vscode.workspace.onDidOpenTextDocument(schedule),
        vscode.workspace.onDidChangeTextDocument(event => {
            if (event.contentChanges.length) schedule(event.document);
        }),
        vscode.workspace.onDidSaveTextDocument(saved => {
            if (saved.languageId !== "bang") return;
            for (const document of vscode.workspace.textDocuments)
                if (document !== saved && document.languageId === "bang" && modelFor(document).imports.length)
                    schedule(document);
        }),
        vscode.workspace.onDidCloseTextDocument(document => {
            const key = document.uri.toString();
            cache.delete(key);
            cancel(key);
            diagnostics.delete(document.uri);
        }),
        vscode.workspace.onDidChangeConfiguration(event => {
            if (!event.affectsConfiguration("bang")) return;
            pythonCache.clear();
            nativeCache.clear();
            vscode.workspace.textDocuments.forEach(schedule);
        }),
        vscode.workspace.onDidGrantWorkspaceTrust(() => {
            pythonCache.clear();
            nativeCache.clear();
            vscode.workspace.textDocuments.forEach(schedule);
        }),
        {dispose() { for (const key of checks.keys()) cancel(key); }},
    );
    showChecker("Bang", "Bang language tools");
    vscode.workspace.textDocuments.forEach(schedule);
}

module.exports = {activate};
