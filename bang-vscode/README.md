# Bang for VS Code

Open a **.bang** file to get Bang syntax highlighting, block indentation, and suggestions for locals, functions, records, and builtins. Type inside a call to see its parameters, or after a dot to see fields the extension can infer. Builtin option names come from Bang's own builtin specifications.

## Install

1. In VS Code 1.85 or newer, open **Extensions → … → Install from VSIX…** and select the package.
2. Open a Bang project and a **.bang** file. Click **Run Current File** in the editor toolbar to run it in the terminal.

Editing features work immediately. Live checking and the included reference runner use **Python 3.10+**, with no packages to install. The extension checks a project's **.venv** and Python on **PATH**. If discovery needs help, set **Bang: Python Path** to your Python executable.

### Using the C++ VM

Set **Bang: Executable Path** to your **bang-vm** executable to run with the C++ VM. You can use an absolute path or a path relative to your Bang workspace. Live diagnostics still use the reference checker. Run tasks start in the workspace folder, or the file's directory for a standalone file.

| Action | How to use it |
| --- | --- |
| Check while typing | Open **Problems** for the first lexer, parser, or semantic error in the current buffer. |
| Check manually | Run **Bang: Check Current File** from the Command Palette. |
| Complete a name or option | Press **Ctrl+Space**, or start typing after a call's opening brace or comma. |
| Show parameters | Press **Ctrl+Shift+Space** inside a call. |
| Navigate | Use **F12** for Go to Definition, **Shift+F12** for references, and **Ctrl+Shift+O** for the file outline. |
| Rename | Use **F2** on a local binding, function, or constructor. Calls through runtime-computed values may require matching edits. |
| Format | Run **Format Document** to fix indentation and trailing whitespace. |

The checker analyzes the current buffer, including unsaved changes, without running it. Run Current File saves the file and starts it in the integrated terminal. Reference runtime errors also appear as clickable Problems. When you select the VM, its runtime diagnostics appear in the terminal. Symbol navigation and rename use single-file scope analysis, including directly resolved calls.

Try named arguments and an edit plan.

```bang
grid = [[0, 0], [0, 0]]

proposal = edit grid
    grid[0, 1] = 7
end

print{preview{proposal, before=true}}
print{preview{proposal}}
commit = apply{proposal}
print{commit.ok}
```

## Build from source

Put **bang-vscode/** beside **bang/** in the Bang repository. From the repository root, run the following.

```powershell
python .\bang-vscode\tools\package.py
```

It writes **bang-vscode/dist/bang-language-0.1.0.vsix**. The build copies the unchanged reference Python files into the package and generates the builtin catalogue and grammar from the checkout. After interpreter syntax or builtin changes, rebuild the package from that checkout.

To run the extension tests against a staged package, use Node.js 18 or newer.

```powershell
python .\bang-vscode\tools\package.py --stage .\bang-vscode\dist\extension
node --test .\bang-vscode\test\editor.test.js
```

To try the staged build in a separate VS Code window, run `code --extensionDevelopmentPath=".\bang-vscode\dist\extension"` from the repository root.
