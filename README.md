<a href="https://github.com/rattle-stack"><img src=".github/brand/banner.png" width="100%" alt="RattleStack Tools · Create, inspect and share Rattle libraries"></a>

[**Package registry**](https://rattle-stack.github.io/registry/) · [Publish a library](init/PUBLISH.md) · [Fix my setup](init/DOCTOR.md) · [Contribute](CONTRIBUTING.md)

# RattleStack Tools

[![Build, test and package](https://github.com/rattle-stack/tools/actions/workflows/test.yml/badge.svg)](https://github.com/rattle-stack/tools/actions/workflows/test.yml)

Start a [Rattle](https://github.com/anthropics/rattle) project, try a real library and see which guarantees change when you update. The package manager and model checks run on Python 3.11+. Native proof builds use a separate Linux toolchain.

## Catch a double reward in four turns

In a fresh virtual environment, run

```sh
python3 -m pip install "rattle-init[preview]==0.21.0"
rattle-stack demo
```

```text
Move        Room          Original    Fixed
left        bridge               0        0
right       vault                0        0
claim       claimed              1        1
claim       claimed              2        1
```

One chest pays twice. The demo compares two recordings with the same four rules, checks all 16 state and event pairs, and finds the shortest failing replay. Run `rattle-stack demo --out vault` to get the [playable example](init/examples/reward_game/) and the hand-authored model. The CLI never executes the sample while comparing the data.

[Map an existing project](init/EXPLORE.md) · [Check a state machine](init/MACHINE.md) · [Preview an upgrade](init/PREVIEW.md) · [Install the VS Code extension](vscode/)

## Connect an AI coding assistant

The optional [MCP server](init/MCP.md) exposes ten read-only tools over stdio. Share a reviewed project lock, selected files or package releases. The assistant can ask why a dependency is present, compare old and new contracts or replay a failed model check.

```sh
python3 -m pip install "rattle-init[mcp]==0.21.0"
rattle-stack demo --out vault
rattle-stack mcp --root vault --input machine.json --input broken.json --input fixed.json --describe
```

Review the scope before connecting your client. [See the Codex and VS Code examples](init/MCP.md#connect-a-client). The server uses an in-memory snapshot. It cannot run a build, launch an agent or change your files.

In Claude Code, the plugin adds the same server for the open project and a skill that tells the agent to look for a published library before writing its own. It needs [uv](https://docs.astral.sh/uv/) on your PATH.

```text
/plugin install rattlestack --marketplace rattle-stack/tools
```

New projects from `rattle-stack new` and `setup` also carry an `AGENTS.md` with the same advice, so an agent without the plugin still finds the directory. Any agent can read the full list at [llms.txt](https://rattle-stack.github.io/registry/llms.txt).

The server is listed on [Glama](https://glama.ai/mcp/servers/rattle-stack/tools), where you can browse its ten tools and see its quality score, and try it online with [MCP Inspector](https://glama.ai/mcp/inspector). It is also in the official MCP Registry as `io.github.rattle-stack/rattlestack`.

[![rattlestack MCP server – quality and maintenance score on Glama](https://glama.ai/mcp/servers/rattle-stack/tools/badges/score.svg)](https://glama.ai/mcp/servers/rattle-stack/tools)

## Check for timing leaks

A proof says what a function returns, not how long it takes, and the time can give a key away. [`timing_leaks.py`](timing/) runs your compiled program with several secrets and reports the first jump or memory address that depends on them, with the function and the instruction. It also reports divisions. It is a test, not a proof.

## Start a project offline

```sh
rattle-stack setup packets --with frames --with queue
cd packets
rattle-stack why bytes
rattle-stack lock --check
rattle-stack check --dry-run
```

The starter includes working functions, a runnable example, a lockfile, VS Code tasks, a pinned Linux development container and a manual GitHub Actions check. [Setup](init/SETUP.md) never uploads files or starts a build. For a real proof, review the project and use a compatible Linux machine.

## How it fits together

The [Core libraries](https://github.com/rattle-stack/core) and generated examples are Rattle source (`.rt`) with AnTT proof modules (`.antt`). The Python client reads catalogs and locks, checks source archives and prepares builds. The JavaScript editor extension analyzes open documents. A passing check of a generated Rattle model covers its stated rules. Independent observations connect it to your application.

## Try the package manager

In a Python 3.11+ virtual environment, find a library, inspect its origin and create a project.

```sh
python3 -m pip install "rattle-init==0.21.0"
rattle-stack doctor
rattle-stack search packet
rattle-stack new headers --with core-binary@0.24.0
cd headers
rattle-stack why bytes
rattle-stack add sample-wire@1.0.0 --dry-run
```

You should see `binary -> bytes`. The last command previews a second package with a 24-bit reader. Review it, then replace `--dry-run` with `--apply` to write the change. Use `rattle-stack audit` to check both pins. This workflow never compiles or runs downloaded code. A real build uses the [separate Linux toolchain](init/CHECK.md).

If you have multiple Rattle tools installed, use `rattle-stack check --dry-run` to select this project's build preview unambiguously. The [community toolchain](https://github.com/rattle-tools/setup-rattle#the-rattle-run--rattle-build--rattle-check-commands-020-and-later) also ships a command named `rattle-check`.

## Choose a tool

| I want to… | Use | First command or shortcut |
| --- | --- | --- |
| Find packages by name or author | [Registry](init/REGISTRY.md) | `rattle-stack search ascii` |
| See what works on this machine | [Doctor](init/DOCTOR.md) | `rattle-stack doctor` |
| Find out why a dependency is present | [Dependency paths](init/REGISTRY.md) | `rattle-stack why bytes` |
| Check for a withdrawn or changed release | [Audit](init/REGISTRY.md) | `rattle-stack audit` |
| Compare two packages offline | [Upgrade preview](init/PREVIEW.md) | `rattle-stack preview --demo` |
| Prepare a registry submission | [Publishing](init/PUBLISH.md) | `rattle-stack prepare --help` |
| Change a pin or return to a prior release | [Upgrades and rollback](init/UPGRADE.md) | `rattle-stack upgrade --help` |
| Drop a direct selection and keep shared dependencies | [Remove](init/REMOVE.md) | `rattle-stack remove bytes --dry-run` |
| Build a locked project without downloading its packages | [Offline bundle](init/BUNDLE.md) | `rattle-stack bundle --archives downloads` |
| Generate a project with an executable example | [Setup](init/SETUP.md) | `rattle-stack setup packets` |
| Find state changes worth checking | [Explore](init/EXPLORE.md) | `rattle-stack explore .` |
| Check a recorded state machine | [Model](init/MACHINE.md) | `rattle-stack model --help` |
| Give a client read-only project tools | [MCP server](init/MCP.md) | `rattle-stack mcp --root . --describe` |
| Start a library with a proof and build target | [Rattle Init](init/) | `rattle-init packets --vscode` |
| Add a [Core library](https://github.com/rattle-stack/core/releases/tag/v0.24.0) to a generated project | [Rattle Add](init/README.md#select-libraries) | `rattle-add binary --dry-run` |
| Share a Rattle library with other developers | [Rattle Pack](init/PACKAGES.md) | `rattle-pack rattle-package.json --list` |
| Verify the package selection and inspect the graph | [Rattle Lock](init/README.md#lock-dependencies) | `rattle-lock --check --json` |
| Check one target and capture its proof diagnostics | [Rattle Check](init/CHECK.md) | `rattle-check --json` |
| Compare what two library versions promise | [Rattle Contracts](contracts/) | `rattle-contracts diff before.rt after.rt` |
| See contract changes on each pull request | [GitHub Action](https://github.com/rattle-stack/contract-diff) | `uses: rattle-stack/contract-diff@v1.0.0` |
| Read compiler failures and spot new ones | [Rattle Goals](goals/) | `rattle-goals --baseline old.log new.log` |
| Edit Rattle and AnTT in VS Code | [Rattle and AnTT](vscode/) | Type `rtfn` in a `.rt` file or `atproofs` in a `.antt` file |

[Contract Diff](https://github.com/rattle-stack/contract-diff) now has its own releases. It identifies line locations, changes to public functions and totality guarantees, and incomplete reviews. Its [workflow example](https://github.com/rattle-stack/contract-diff#add-it-to-a-pull-request) uses read-only access. Pin `rattle-stack/contract-diff@489edd6cb63dd9bdb066de7b0a0843500caa150d` for the exact v1.0.0 code. Existing pins to [the original Action](action.yml) still work.

## Install

```sh
python3 -m pip install rattle-contracts rattle-goals "rattle-init==0.21.0"
```

On PyPI: [rattle-contracts](https://pypi.org/project/rattle-contracts/), [rattle-goals](https://pypi.org/project/rattle-goals/), [rattle-init](https://pypi.org/project/rattle-init/). Python 3.11+. The optional preview uses the companion Contracts reader.

For Docker, the [Tools container](container/) bundles the Python commands in a non-root image for Linux AMD64 and ARM64. It includes the build preview. Verification uses a separately installed compiler.

## Start a packet reader

```sh
rattle-init packets --with binary --vscode
cd packets
rattle-contracts list --whole-file --public src/lib.rt
rattle-add spans --dry-run
rattle-add spans
rattle-add --check
rattle-check --dry-run
```

These commands work offline after installation. `rattle-init` includes `rattle-add`, `rattle-pack`, `rattle-lock` and `rattle-check`. The starter reads a big-endian length from a byte slice. Adding spans updates the build dependencies and prints an import while keeping your source intact.

Use `rattle-init --list` to see all 77 libraries. The root Bazel module pins a [Core source archive](https://github.com/rattle-stack/core/releases/tag/v0.24.0) and its checksum. Bazel builds only the selected targets and their dependencies. For a customized build, `rattle-add --print binary` shows the setup without editing files.

On [Linux with the compiler](init/README.md#check-the-example-on-linux), run `rattle-check` in the trusted project to build it. `rattle-check --json` sends structured results to stdout and Bazel logs to stderr. The [command reference](init/CHECK.md) explains the exit status and optional proof summaries.

## Share a package

Try the two independent libraries in [Sample Data](init/examples/sample_data/). Run these commands from this repository after installing the Python tools.

```sh
rattle-pack init/examples/sample_data/rattle-package.json --list
rattle-pack init/examples/sample_data/rattle-package.json --out sample-release
rattle-add --catalog sample-release/catalog.json --list
rattle-init sender --catalog sample-release/catalog.json --with wire
rattle-lock --project sender --catalog sample-release/catalog.json
```

The project carries the verified local package. Only the requested packet reader enters the build. The [package guide](init/PACKAGES.md) explains how to publish a versioned HTTPS catalog. To start without cloning this repo, try the [downloadable sample](init/README.md#try-an-external-package).

Commit the project’s `rattle.lock` and the `MODULE.bazel.lock` created by the first Bazel build. `rattle-check --locked` requires both and asks Bazel to reject changes to its resolution. [Learn how the checks work](init/CHECK.md#check-locked-dependencies).

## Try a real review in one minute

```sh
git clone https://github.com/rattle-stack/tools.git rattlestack-tools
cd rattlestack-tools
python3 init/rattle_init.py demo --vscode
python3 contracts/rattle_contracts.py list demo/src/lib.rt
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

CI installs the wheels in a fresh environment, tests both syntax grammars with TextMate, and checks the packaged extension's contents. The Linux job installs the wheels, checks which Core libraries enter the build and verifies generated projects against the public archive. Separate third-party consumers must build with only the requested target. Locked builds must preserve both lockfiles. Deliberately broken examples must fail on the expected postconditions. For agent evaluation with pinned contracts, see [RattleBench](https://github.com/rattle-stack/rattlebench).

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
