# Bang for VS Code

Open a **.bang** file to get Bang syntax highlighting, block indentation, and suggestions for locals, functions, records, and builtins. Type inside a call to see its parameters, or after a dot to see fields the extension can infer. Builtin option names come from Bang's own builtin specifications.

## Install

1. In VS Code 1.85 or newer, open **Extensions → … → Install from VSIX…** and select the package.
2. Open a Bang project and a **.bang** file. Click **Run Current File** in the editor toolbar to run it in the terminal.

The platform VSIX includes the native VM for execution and live diagnostics. Open the grid-project folder from the preview kit to try a multi-file project. **Run Current File** starts the project entry when you open a source file declared in **bang.json**. **Bang: Test Project** runs the declared tests.

Source imports use the native VM. Add **import "utils.bang"** to a file and open it in VS Code. The path is clickable, and Run loads its dependencies. An alias is optional, as in **import "utils.bang" as tools**.

Set **Bang: Executable Path** to use a different VM. The universal edition also provides the reference interpreter for single-file programs through **Bang: Python Path**.

| Action | How to use it |
| --- | --- |
| Check while typing | Open **Problems** for the first lexer, parser, or semantic error in the current buffer. |
| Check manually | Run **Bang: Check Current File** from the Command Palette. |
| Complete a name or option | Press **Ctrl+Space**, or start typing after a call's opening brace or comma. |
| Show parameters | Press **Ctrl+Shift+Space** inside a call. |
| Navigate | Use **F12** for Go to Definition, **Shift+F12** for references, and **Ctrl+Shift+O** for the file outline. |
| Rename | Use **F2** on a local binding, function, or constructor. Calls through runtime-computed values may require matching edits. |
| Format | Run **Format Document** to fix indentation and trailing whitespace. |

The checker analyzes the active unsaved buffer. For project files it reads dependencies from disk. Run and Test save files and use the integrated terminal. Runtime errors appear as clickable Problems. Symbol navigation and rename use single-file scope analysis, including directly resolved calls.

Use `use indent` on the first code line to close blocks by indentation. Formatting, block snippets, folding ranges, and symbol scopes follow the file's block style.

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

It writes **bang-vscode/dist/bang-language-0.3.1.vsix**. The build copies the reference Python files into the package and generates the builtin catalogue and grammar from the checkout. After interpreter syntax or builtin changes, rebuild the package from that checkout.

To run the extension tests against a staged package, use Node.js 18 or newer.

```powershell
python .\bang-vscode\tools\package.py --stage .\bang-vscode\dist\extension
node --test .\bang-vscode\test\editor.test.js
```

To try the staged build in a separate VS Code window, run `code --extensionDevelopmentPath=".\bang-vscode\dist\extension"` from the repository root.

For a platform package, pass **--native PATH** and **--target PLATFORM** to the packager. See **bang-project/README.md** for build and release instructions.
