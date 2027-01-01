# Rattle and AnTT for VS Code

Edit [Rattle](https://github.com/anthropics/rattle) programs in `.rt` files and AnTT proofs in `.antt` files. Rattle files get completions, local navigation, structural diagnostics and indentation formatting. Version 0.3.0 adds [importing a saved build log](#import-saved-proof-goals), which jumps from an open proof goal to its clause. Both languages keep syntax highlighting, snippets, bracket pairing, comment commands and the `$rattle` task matcher.

The independent RattleStack extension works offline. Its JavaScript runs in the desktop VS Code extension host and reads open Rattle documents and the diagnostic setting. The explicit saved-log import command also reads a chosen local log and matching files in a chosen local source folder. It has no runtime dependencies. It never follows source imports, contacts a server, evaluates your project or runs a compiler. The language features also work in an untrusted workspace.

## Try the editor

Open `lib.rt` and try **Trigger Suggest** in this example.

```rattle
#[total]
pub fn first(value: u16) -> (u16, bool)
    ensures kept { result.0 ≡ value }
    ensures valid { result.1 ≡ true }
{
    (value, true)
}
```

- Inside `ensures`, type `res` to find `result`. Type `result.` to see the tuple fields `0` and `1`. A shared reference offers `now`. A mutable reference offers `old`, plus `new` in a postcondition.
- In a contract, type `eq`, `le`, `implies` or `and` and accept the corresponding `≡`, `≤`, `→` or `×`. In code, try `u32::` for its integer limits.
- Add a second function and start typing `fir` in its body. The suggestion shows the local declaration. **Go to Definition** on a call jumps to the declaration in this file. Use **Go to Symbol in Editor** for the outline. Hover over `ensures` to read its meaning.
- Put the closing brace on the wrong indentation level, then run **Format Document**. Select **Rattle and AnTT** if prompted. The formatter uses the editor’s tab and space settings.

Completions use names in the current file, including common parameters, local bindings and imports. Navigation is a best effort for unqualified names. It does not resolve modules, infer types or expand macros. AnTT retains its own declarative grammar and snippets.

## What editor checks cover

Replace the condition in `ensures kept` with an empty pair of braces. The Problems panel should show an empty-clause warning. Restore it, then remove the last brace to see an unmatched delimiter. Unfinished strings and block comments also produce diagnostics. These messages are labeled **RattleStack (structure only)**. A clean editor cannot establish type correctness or a proof verdict. Run a trusted Rattle build for that.

To turn off just the live diagnostics, disable `rattle.structuralDiagnostics` in Settings. Build messages from `$rattle` remain separate. Editor checks pause on unusually large or deeply nested input.

**Format Document** changes leading indentation only. It preserves line endings, blank lines, comment text, literal contents and token spelling. It leaves macro and ghost block contents alone. Files with structural diagnostics are left unchanged. Review the diff for unusual syntax and hand-aligned continuations.

In [Core math](https://github.com/rattle-stack/core/tree/main/math), the grammar recognizes `f32` and `f64` in type arguments and paths such as `f32::from_bits`. It highlights each literal (`0.5`, `1.0f32`, `2.5e-4f64`) as one number and keeps tuple fields such as `result.0` separate. Both `#[total]` and the crate-level `#![total]` are recognized.

## Install locally

Use desktop VS Code 1.85 or later. Download [Rattle and AnTT 0.3.1](https://github.com/rattle-stack/tools/releases/download/rattle-init-v0.14.0/rattle-antt.vsix), choose **Extensions → … → Install from VSIX…** and select it.

To build a local copy with Node.js 22+ and npm, run these commands from the `vscode` directory of the Tools checkout.

```sh
npx --yes --ignore-scripts --package=@vscode/vsce@4.1.1 vsce package --no-dependencies --out rattle-antt.vsix
code --install-extension ./rattle-antt.vsix
```

The first command fetches the VS Code packaging tool. It does not publish anything. If the `code` command is unavailable, use the Extensions menu to install the file.

## Try it in a new file

Save a blank file as `lib.rt`. Type `rtfn`, invoke **Trigger Suggest** and choose the total function snippet. Tab through the name, parameter and type. Editing the parameter updates its occurrences in the postcondition and body. If suggestions are disabled, use **Snippets: Insert Snippet** from the Command Palette.

```rattle
#[total]
pub fn identity(value: u16) -> u16
    ensures preserved { result ≡ value }
{
    value
}
```

In an empty `proofs/Lib.antt`, insert `atproofs` to set up the default automatic tactic. For an existing module, use the smaller proof snippets in place. Double-clicking a generated name such as `identity-returns-clause-preserved` selects the whole name.

| In Rattle | Inserts |
| --- | --- |
| `rtfn` | Total identity function with a named guarantee |
| `rtreq`, `rtens` | Precondition or postcondition |
| `rtcase` | Named guarantee with a conditional premise |
| `rtif` | Two-branch expression |
| `rteq`, `rtle`, `rtimp` | `≡`, `≤`, `→` |

| In AnTT | Inserts |
| --- | --- |
| `atproofs` | Proof module and automatic tactic declaration |
| `atgoal` | Import and definition for a generated goal |
| `atrecord`, `athole` | Return proof record or named hole |
| `atcases` | Case split on an `inl` or `inr` branch |
| `atlam`, `atmap`, `atarr` | `λ`, `↦`, `→` |
| `atnat`, `ateq`, `atlevel`, `atinst` | `ℕ`, `≡`, `𝓁`, `⦃ ⦄` |

For `atgoal`, use the crate name and generated goal identifier printed by the compiler. Omit the final `-goal` when filling the second tab stop. For `atcases`, import `inl` and `inr` from `std.Logic` and supply the branch path from the proof context. A placeholder or a suggested tactic may leave obligations open.

## Jump to errors from a build

In a trusted Bazel workspace with a working Rattle toolchain, add `"problemMatcher": "$rattle"` to your existing build task. For example, open the [Core](https://github.com/rattle-stack/core) checkout at its root and use the following `.vscode/tasks.json`. Set `RATTLE_HOME` in the environment VS Code inherits to the directory containing `rattle/MODULE.bazel`.

```json
{
  "version": "2.0.0",
  "tasks": [
    {
      "label": "Check Rattle bytes",
      "type": "process",
      "command": "bazel",
      "args": [
        "build",
        "--override_module=rattle=${env:RATTLE_HOME}/rattle",
        "--color=no",
        "--noshow_progress",
        "//bytes:stack_bytes"
      ],
      "group": "build",
      "problemMatcher": "$rattle"
    }
  ]
}
```

Run **Tasks: Run Build Task** and open **Problems**. Select a diagnostic to jump to its reported line and column. Use a target from your workspace if you are outside Core.

The matcher expects an unprefixed `error:` or `warning:` message immediately followed by `--> path:line:column` for a `.rt` or `.antt` file. Use uncolored output. Relative paths should resolve from the open workspace folder. Generated paths may point into a separate build directory. For unresolved goals the compiler location points to the **function declaration**. Read the terminal or use [Rattle Goals](https://github.com/rattle-stack/tools/tree/main/goals) for each individual goal line and its reported values. Always check the build exit status.

### Import saved proof goals

Run **Rattle: Import Saved Build Log** from the Command Palette. Select a
local unprefixed compiler log and then the local folder from which its source
paths resolve. In the full Tools checkout, select
`goals/fixtures/distance.log` and use `goals/fixtures` as the source folder.
The Problems panel jumps to the `case2` label of `distance` in
`distance-bad/src/lib.rt` rather than its declaration.

Imported entries are separate warnings labeled **RattleStack (saved build
log, unverified)**. Even a unique source match is unverified: the log has no
source digest. Each warning retains the reported location and a reference to
the original log line. If a file is missing, outside the chosen folder, or
the function or label is ambiguous, select the warning to jump to the
saved log instead. Files are matched by exact path, never by basename.

The command reads saved files only, never starts a build, and does not follow
symlinks outside the chosen source folder. Import again after editing the
sources or choosing a new log; **Rattle: Clear Imported Build Log** removes
only this collection. A canceled import leaves previous results in place.
Logs are limited to 2 MiB and 1,000 goals. Source analysis uses the same
editor limits plus a 128-file and 16 MiB aggregate read budget; skipped
matches stay on the log. Live structural diagnostics and the task matcher
remain independent.

## Development

```sh
npm ci --ignore-scripts
npm test
```

The tests use TextMate and Oniguruma for the grammars. They exercise the language services and load the actual entrypoint against a mock VS Code API. They also check snippets, editing rules and the problem matcher. In the full Tools checkout they read two compiler logs in `../goals/fixtures`.

From this folder, run `python3 -B test/test_vsix.py` to exercise the package checker, then `python3 -B ../ci/check_extension.py rattle-antt.vsix` on the package built above. It compares the manifest, runtime files, syntax assets, notices and documentation with this checkout. The VSIX excludes tests and development dependencies.

## License

Apache License 2.0. See [LICENSE](https://github.com/rattle-stack/tools/blob/main/vscode/LICENSE) and [NOTICE](https://github.com/rattle-stack/tools/blob/main/vscode/NOTICE) for proof template attribution.
