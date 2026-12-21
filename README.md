<a href="https://github.com/rattle-stack"><img src=".github/brand/rattlestack.png" width="88" height="88" alt="RattleStack"></a>

# RattleStack Tools

[![Build, test and package](https://github.com/rattle-stack/tools/actions/workflows/test.yml/badge.svg)](https://github.com/rattle-stack/tools/actions/workflows/test.yml)

Start a [Rattle](https://github.com/anthropics/rattle) library, review a contract change and find the proof obligation that broke. All three Python tools run offline with Python 3.11+ and the standard library. The VS Code extension works independently.

| I want to… | Use | First command or shortcut |
| --- | --- | --- |
| Start a library with a proof and build target | [Rattle Init](init/) | `rattle-init packets --vscode` |
| Compare what two library versions promise | [Rattle Contracts](contracts/) | `rattle-contracts diff before.rt after.rt` |
| See contract changes on each pull request | [GitHub Action](contracts/README.md#show-contract-changes-on-pull-requests) | `uses: rattle-stack/tools@main` |
| Read compiler failures and spot new ones | [Rattle Goals](goals/) | `rattle-goals --baseline old.log new.log` |
| Edit Rattle and AnTT in VS Code | [Rattle and AnTT](vscode/) | Type `rtfn` in a `.rt` file or `atproofs` in a `.antt` file |

## Try a real review in one minute

```sh
git clone https://github.com/rattle-stack/tools.git rattlestack-tools
cd rattlestack-tools
python3 init/rattle_init.py packets --vscode
python3 contracts/rattle_contracts.py list packets/src/lib.rt
python3 goals/rattle_goals.py goals/fixtures/distance.log
```

The generator refuses to replace an existing folder. The last command reads a captured compiler diagnostic for a deliberately broken distance function.

```text
distance-bad/src/lib.rt:6  distance  returns-clause-case2
  ⟦b ≤ a → b + result ≡ a⟧
  prover reported a=1, b=0
```

Now try a library change where the implementation stays the same.

```sh
python3 contracts/rattle_contracts.py diff contracts/examples/before.rt contracts/examples/after.rt
```

```diff
-    4  requires room { used + extra ≤ 16 }
-    5  ensures exact { result ≡ used + extra }
+    4  requires room { used + extra ≤ 15 }
+    5  ensures lower { used + extra ≤ result }
+    6  ensures upper {
+    7      result ≤ used + extra + 1
+    8  }
```

A caller asking for 16 slots no longer meets the precondition. A caller asking for six could receive seven under the new guarantee, even though today's function still returns six. The diff exits 1 for a change and 2 for an error. It compares declarations syntactically. A compiler check is still necessary. Add `--whole-file` to read ordinary crates with methods, generics and modules.

The [math library](https://github.com/rattle-stack/core/tree/main/math) uses `f32`, `f64`, `MaybeNan` and AnTT imports. If you have adjacent Tools and Core checkouts, try the following from Tools.

```sh
python3 contracts/rattle_contracts.py list ../core/math/src/lib.rt --public
python3 contracts/rattle_contracts.py show ../core/math/src/lib.rt rsqrt_f32
```

The second command includes the file’s ghost imports so you can see the meanings the signature depends on. Imported definitions still need separate review.

## Install just what you use

Install one folder or combine the three in a virtual environment. From this checkout on macOS or Linux:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ./init ./contracts ./goals
rattle-init example --dry-run
rattle-contracts show contracts/examples/after.rt reserve
rattle-goals --proof-errors goals/fixtures/earliest.log
```

To install from a build, open a successful [main workflow run](https://github.com/rattle-stack/tools/actions/workflows/test.yml?query=branch%3Amain) while signed in to GitHub. Download and extract **rattle-python-tools** for wheels or **rattle-and-antt-vscode** for the extension. In VS Code choose **Extensions → … → Install from VSIX…**. The [editor guide](vscode/) covers building from source and connecting the `$rattle` problem matcher.

## What is verified

Project generation, contract inspection, highlighting and log parsing need no compiler. Running the generated library needs the Rattle toolchain. See [the setup instructions](init/README.md) and [a working Core consumer](https://github.com/rattle-stack/core/tree/main/examples/standalone). A missing diagnostic alone cannot establish verification.

CI installs the wheels in a fresh environment, tests both syntax grammars with TextMate, and checks the packaged extension's contents. The Linux job builds a generated library, then requires the intended proof failure on a separate broken example. For agent evaluation with pinned contracts, see [RattleBench](https://github.com/rattle-stack/rattlebench).

## Development

```sh
python3 -m unittest discover -s init -v
python3 -m unittest discover -s contracts -v
python3 -m unittest discover -s goals -v
npm --prefix vscode ci --ignore-scripts
npm --prefix vscode test
```

The editor tests need Node.js 22+ and npm. Each folder documents its supported syntax and limits.

## License

Independent community tools licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE) for diagnostic sources, [the template notice](init/NOTICE) and [the editor notice](vscode/NOTICE). Rattle and AnTT are separate projects from Anthropic.
