"use strict";

const {execFile} = require("node:child_process");
const {existsSync} = require("node:fs");
const {homedir} = require("node:os");
const path = require("node:path");

const bridge = path.join(__dirname, "bridge.py");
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

function execute(command, args, options, input) {
    return new Promise((resolve, reject) => {
        const child = execFile(command, args, {...processOptions, ...options}, (error, output) => {
            if (error) reject(error);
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

module.exports = {checkBuffer, findPython, locateExecutable, runCommand};
