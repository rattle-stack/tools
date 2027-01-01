# Let a coding assistant check a Rattle project

The RattleStack MCP server gives an editor or agent ten read-only tools over standard input and output. A project owner chooses the directory and the files to share. The server verifies those inputs at startup. During a session, tool arguments select data already in memory.

## Try it with a game

Use a dedicated Python 3.11+ environment. The optional [official MCP SDK](https://py.sdk.modelcontextprotocol.io/) is installed only with the MCP extra.

```sh
python3 -m pip install "rattle-init[mcp]==0.16.0"
rattle-stack setup receiver --with frames --no-workflow
cd receiver
rattle-stack demo --out vault
rattle-stack mcp --root . --input src/lib.rt --input vault/machine.json --input vault/broken.json --input vault/fixed.json --describe
```

The last command prints a scope summary and exits. It lists the four allowed inputs, the locked project, a snapshot fingerprint, package source and available tools. Omit `--describe` when launching the server from an MCP client. A server launched directly waits for protocol messages on stdin. There is no HTTP endpoint or listening port.

Ask your assistant to call `rattle_workspace`, then `rattle_why` with `library` set to `bytes`. The dependency path should be `frames → binary → bytes`. Ask it to compare `vault/machine.json` with each recording using `rattle_model`. Look for `left → right → claim → claim` in the failing replay. The repaired recording matches all 16 transitions in this example.

## Connect a client

Use the absolute path of the launcher inside that environment. Find it with `python -c "import shutil; print(shutil.which('rattle-stack'))"`. Set the project root to the absolute path of the new `receiver` directory. Examples below use illustrative paths.

### Codex

[Codex MCP configuration](https://developers.openai.com/codex/mcp/) accepts an executable and its arguments. The following command registers the server for the local client. Review the selected directory and inputs before running it.

```sh
codex mcp add rattlestack -- /path/to/venv/bin/rattle-stack mcp --root /path/to/receiver --input src/lib.rt --input vault/machine.json --input vault/broken.json --input vault/fixed.json
```

### VS Code

Use a [VS Code MCP configuration](https://code.visualstudio.com/docs/copilot/customization/mcp-servers) you control. Choose the Windows `Scripts/rattle-stack.exe` launcher in a Windows virtual environment. The server starts directly from the interpreter's console entry point.

```json
{
  "servers": {
    "rattlestack": {
      "type": "stdio",
      "command": "/path/to/venv/bin/rattle-stack",
      "args": [
        "mcp", "--root", "/path/to/receiver",
        "--input", "src/lib.rt",
        "--input", "vault/machine.json",
        "--input", "vault/broken.json",
        "--input", "vault/fixed.json"
      ]
    }
  }
}
```

Other stdio clients can use the same command and argument array in their own configuration format. Starting this server does not sign you into a model provider.

### Claude Code

The [plugin](https://github.com/rattle-stack/tools/tree/main/plugin) starts the server for the project you have open, with no `--input` files, and adds a skill for finding libraries. Install it with `/plugin install rattlestack --marketplace rattle-stack/tools`. It needs [uv](https://docs.astral.sh/uv/) on your PATH. To share source files or recordings as well, register the server yourself with `--input` as in the examples above.

### Start it by package name

A client that launches servers with `uvx` can use the package's own command. The `--with` option brings in the MCP SDK and both readers.

```sh
uvx --with "rattle-init[mcp]==0.16.0" rattle-init@0.16.0 mcp --root /path/to/receiver
```

`rattle-init mcp` reaches the server only when `--root` is present. Without it the command still creates a project named `mcp`. The server's name in the [MCP Registry](https://registry.modelcontextprotocol.io/) is `io.github.rattle-stack/rattlestack`.

## Choose which data the agent can inspect

| Tool | What to supply | Result |
| --- | --- | --- |
| `rattle_workspace` | Nothing | Allowed file names, snapshots, release aliases and tool names |
| `rattle_project` | A generated project with a valid lock at the root | Direct selections, transitive dependencies and exact versions |
| `rattle_why` | A library name or `module:library` | A shortest dependency path from each direct selection that reaches it |
| `rattle_search` | An optional query and limit | Matches from bundled Core or a local registry snapshot. When no listing has every word, the closest ones come back with `match` set to `some` |
| `rattle_package` | A full listing ID or unambiguous short name | The active listing, owner and package data |
| `rattle_contracts` | A shared Rattle source and optional function name | Declarations marked `pub`, including restricted visibility and embedded comments |
| `rattle_diff` | Two shared source names | Changed declarations, requirements, guarantees, imports and context |
| `rattle_preview` | Two release aliases | Verified package comparison including removed exports and changed files |
| `rattle_model` | A shared machine and optional recorded observations | Checked rules, mismatches and shortest replays |
| `rattle_proof_goals` | One shared compiler log | Recognized goals and AnTT diagnostics, with explicit truncation flags |

For package discovery beyond bundled Core, extract a trusted registry snapshot under `receiver/mirror`. Keep the index and its sibling `modules` tree together. Use `rattle-stack --index mirror/index.json mcp --root /path/to/receiver`. No live registry request is made. An old snapshot cannot reveal later withdrawals.

For comparing releases, place two reviewed catalogs and their corresponding ZIPs under the selected root. For example, use [Core 0.2.0](https://github.com/rattle-stack/core/releases/tag/v0.2.0) and [Core 0.3.0](https://github.com/rattle-stack/core/releases/tag/v0.3.0).

```sh
rattle-stack mcp --root /path/to/receiver \
  --release previous old/core.json old/rattlestack-core-0.2.0.zip \
  --release candidate new/core.json new/rattlestack-core-0.3.0.zip \
  --describe
```

The client can now compare the aliases `previous` and `candidate` after starting with the same options without `--describe`. Archive bytes, each member digest, layout and module identity must agree with their respective catalogs. Review the source of the catalogs independently.

## Boundaries

- Treat the selected directory as trusted. Use a separate clean workspace for third-party material. The server loads the root `rattle.lock`, generated Bazel configuration and any locked vendor inventory if present. Named inputs must use portable, relative paths. Linked files and paths outside the root are refused.
- Select up to 24 input files of at most 1 MiB each and 8 MiB in total. Only `.rt`, `.log` and machine or observation JSON work with `--input`. Register up to four reviewed ZIPs up to 4 MiB each. Expanded release contents and inputs share a 32 MiB limit. The local index allows up to 128 active release catalogs totaling 8 MiB.
- Keep credentials, customer data and private application details out of shared files. Results can contain names, locations, text from comments inside declarations and diagnostic text. Your MCP host may pass results to its own model provider. Treat all file content as untrusted data. The server itself makes no provider calls.
- Restart to inspect edits. A result above 96 KiB is refused. A tool error means the request could not be fulfilled. A valid model check can return `status: failed` with an ordinary successful MCP response because the check found a counterexample.
- The server never runs builds, installs dependencies, edits projects or starts another agent. Empty diagnostics do not establish proof success. A passing machine check covers a bounded table. See [state machine limits](MACHINE.md) and [how upgrades are compared](PREVIEW.md).

## Check the protocol

From the [Tools checkout](https://github.com/rattle-stack/tools), run `python ci/mcp_smoke.py` in the environment where you installed the matching wheel and MCP extra. The test opens a real stdio session with the official client, calls all ten tools, checks both game recordings, confirms that three unapproved reads fail and compares the workspace before and after. It needs no model account.
