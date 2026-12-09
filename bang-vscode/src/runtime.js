"use strict";

const {execFile} = require("node:child_process");
const {existsSync, readFileSync, realpathSync} = require("node:fs");
const {homedir} = require("node:os");
const path = require("node:path");

const bridge = path.join(__dirname, "bridge.py");
const bundled = path.join(__dirname, "..", "runtime",
    process.platform === "win32" ? "bang-vm.exe" : "bang-vm");
const pythonFlags = ["-I", "-B", "-X", "utf8"];
const processOptions = {
    cwd: __dirname,
    encoding: "utf8",
    maxBuffer: 1024 * 1024,
    timeout: 8000,
    windowsHide: true,
};

function locateExecutable(value, folder) {
    let executable = value.trim();
    if (folder) executable = executable.replaceAll("${workspaceFolder}", () => folder);
    if (/^~[\\/]/.test(executable)) executable = path.join(homedir(), executable.slice(2));
    if (!path.isAbsolute(executable) && /[\\/]/.test(executable)) {
        executable = path.resolve(folder ?? __dirname, executable);
    }
    return executable;
}

function execute(command, args, options, input, expectedErrors = []) {
    return new Promise((resolve, reject) => {
        const child = execFile(command, args, {...processOptions, ...options}, (error, output) => {
            if (error && !expectedErrors.includes(error.code)) reject(error);
            else resolve(output);
        });
        child.stdin.on("error", () => {}); // The child may exit while a cancelled buffer is being sent.
        child.stdin.end(input);
    });
}

async function findPython(configured, folder, trusted) {
    const windows = process.platform === "win32";
    const venv = folder && path.join(folder, ".venv",
        ...(windows ? ["Scripts", "python.exe"] : ["bin", "python"]));
    const candidates = [];
    if (trusted && configured.trim()) {
        candidates.push([locateExecutable(configured, folder)]);
    } else {
        if (trusted && venv && existsSync(venv)) candidates.push([venv]);
        if (windows) candidates.push(["py", "-3"]);
        candidates.push(["python3"], ["python"]);
    }
    for (const [candidate, ...launchArgs] of candidates) {
        try {
            const output = await execute(candidate, [...launchArgs, ...pythonFlags, bridge, "probe"],
                {timeout: 2500});
            const executable = JSON.parse(output);
            if (typeof executable === "string" && path.isAbsolute(executable)) return executable;
        } catch {
            // Continue through the user's installed Python interpreters.
        }
    }
}

function checkBuffer(python, source, signal) {
    return execute(python, [...pythonFlags, bridge, "check"], {signal}, source).then(JSON.parse);
}

function runCommand(python, file) {
    return {executable: python, args: [...pythonFlags, bridge, "run", file]};
}

function nativeExecutable(configured, folder) {
    return locateExecutable(configured, folder) || (existsSync(bundled) ? bundled : "");
}

async function nativeHelp(executable) {
    if (!executable) return "";
    try {
        return await execute(executable, ["--help"], {timeout: 2500});
    } catch {
        return "";
    }
}

async function supportsNativeCheck(executable) {
    return (await nativeHelp(executable)).includes("--diagnostics-json");
}

function resolvePathAlias(absolute) {
    // Resolve aliases in the parent directory even for files that have never been saved.
    let ancestor = absolute;
    for (;;) {
        try {
            return path.resolve(realpathSync.native(ancestor), path.relative(ancestor, absolute));
        } catch (error) {
            const parent = path.dirname(ancestor);
            if (error.code !== "ENOENT" || parent === ancestor) return absolute;
            ancestor = parent;
        }
    }
}

function sameFile(first, second) {
    const normalize = value => process.platform === "win32" ? value.toLowerCase() : value;
    const firstPath = path.resolve(first);
    const secondPath = path.resolve(second);
    return normalize(firstPath) === normalize(secondPath)
        || normalize(resolvePathAlias(firstPath)) === normalize(resolvePathAlias(secondPath));
}

function projectFor(file, workspace) {
    if (!path.isAbsolute(file)) return;
    for (let dir = path.dirname(file); ; dir = path.dirname(dir)) {
        const manifest = path.join(dir, "bang.json");
        if (existsSync(manifest)) {
            try {
                const project = JSON.parse(readFileSync(manifest, "utf8"));
                const files = [project.entry, ...(project.tests ?? []),
                    ...Object.values(project.modules ?? {}).map(module => module.file)];
                if (files.some(name => typeof name === "string" && sameFile(path.resolve(dir, name), file))) {
                    return manifest;
                }
            } catch {
                // The native compiler will report the manifest error.
                return manifest;
            }
        }
        if (path.dirname(dir) === dir || (workspace && sameFile(dir, workspace))) return;
    }
}

function checkNative(executable, file, source, project, signal, importRoot) {
    const args = ["--check", "--stdin", "--diagnostics-json", file];
    if (project) args.push("--project", project);
    else if (importRoot) args.push("--import-root", importRoot);
    return execute(executable, args, {signal}, source, [1, 2, 3]).then(JSON.parse);
}

module.exports = {
    checkBuffer, checkNative, findPython, locateExecutable, nativeExecutable, nativeHelp,
    projectFor, runCommand, sameFile, supportsNativeCheck,
};
