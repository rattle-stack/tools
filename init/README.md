# Rattle Init

Create a [Rattle](https://github.com/anthropics/rattle) library, package it
for other developers and check a locked build. Use
[Core libraries](https://github.com/rattle-stack/core/tree/v0.3.0) and
independently versioned packages in the same project.

## Start here

```sh
python3 -m pip install "rattle-init[preview]==0.6.0"
rattle-stack demo
rattle-stack setup telemetry --with frames --with queue
```

Use different new directories for each walkthrough. Run
`rattle-stack demo --out vault` to play the two versions of the game
and inspect all the evidence yourself.

[One-command setup](https://github.com/rattle-stack/tools/blob/main/init/SETUP.md) · [Project exploration](https://github.com/rattle-stack/tools/blob/main/init/EXPLORE.md) · [State machines](https://github.com/rattle-stack/tools/blob/main/init/MACHINE.md) · [Upgrades and rollback](https://github.com/rattle-stack/tools/blob/main/init/UPGRADE.md)

For a read-only connection to a coding assistant, install `rattle-init[mcp]`
and follow the [MCP guide](https://github.com/rattle-stack/tools/blob/main/init/MCP.md).
This optional extra installs the official MCP SDK and both companion readers.

[Compare two releases before you upgrade](https://github.com/rattle-stack/tools/blob/main/init/PREVIEW.md).
Install `rattle-init[preview]` and run `rattle-stack preview --demo` to see
how a caller can lose a guarantee even when the implementation stays identical.

| Command | What it does |
| --- | --- |
| `rattle-stack` | Searches the registry, shows a release and previews or applies a package selection |
| `rattle-init` | Creates a new project with a working example, contracts and the automatic AnTT tactic |
| `rattle-add` | Adds Core or catalog targets to a generated project or prints snippets for a custom one |
| `rattle-pack` | Packages listed source files into a reproducible ZIP and a catalog for other developers |
| `rattle-lock` | Checks project pins and vendored files and shows the selected dependency tree |
| `rattle-check` | Runs a real Bazel build and reports the result, with optional JSON diagnostics |

## Find a library

[Browse the registry](https://rattle-stack.github.io/registry/) · [CLI guide](https://github.com/rattle-stack/tools/blob/main/init/REGISTRY.md) · [Publish a package](https://github.com/rattle-stack/tools/blob/main/init/PUBLISH.md) · [Diagnose setup](https://github.com/rattle-stack/tools/blob/main/init/DOCTOR.md)

```sh
python3 -m pip install "rattle-init==0.6.0"
rattle-stack doctor
rattle-stack search packet
rattle-stack show core-binary
rattle-stack new headers --with core-binary@0.3.0
cd headers
rattle-stack why bytes
rattle-stack add sample-wire@1.0.0 --dry-run
```

Check the publisher and proposed changes, then use `--apply` in place of
`--dry-run`. Run `rattle-stack audit` to compare locked releases with
the registry. It reports withdrawals and changed pins without updating
your project. Use the direct commands below to work without registry access.

## Create a library

Use Python 3.11+ in a virtual environment. The commands below run without
a compiler and need no network access after installation.

```sh
python3 -m pip install "rattle-init==0.6.0"
rattle-init --list
rattle-init packets --with binary --vscode
cd packets
rattle-add --check
rattle-check --dry-run
```

Open `src/lib.rt`. The generated `packet_length` reads a big-endian word
from a byte slice. Its postconditions specify the result for a complete
header and require that a short read preserve the cursor. A zero word is
valid when the success flag is true.

For a project without Core dependencies, run `rattle-init demo`. It creates
a total `identity` function with one named postcondition. Use `--dry-run`
to preview the file list before creating a folder.

## Try an external package

The [sample module](https://github.com/rattle-stack/tools/tree/main/init/examples/sample_data)
exports a three-byte packet reader and an ASCII digit reader. This example
selects only the packet reader. In a fresh directory, download the
[catalog](https://github.com/rattle-stack/tools/releases/download/rattle-init-v0.3.0/catalog.json)
and check its SHA-256.

```sh
curl -fL https://github.com/rattle-stack/tools/releases/download/rattle-init-v0.3.0/catalog.json -o sample.json
echo "8b6090a8629961cabe054a9cb784d7d298bf4f2bec90fe96d2e0fab800125c7b  sample.json" | shasum -a 256 -c -
rattle-add --catalog sample.json --list
rattle-add --catalog sample.json --print wire
rattle-init sender --catalog sample.json --with wire
rattle-lock --project sender --catalog sample.json
```

The generated project depends on `@sample_data//codec/wire:packet_reader`.
It keeps a simple identity function until you supply the application code.
To try the example from CI, use this as `sender/src/lib.rt`.

```rust
use packet_reader::read_u24_be;

#[total]
pub fn frame_size(high: u8, middle: u8, low: u8) -> u32
    ensures size { result ≡ high * 65536 + middle * 256 + low + 3 }
{
    read_u24_be(high, middle, low) + 3
}
```

For a three-byte length of `00 01 02`, the payload is 258 bytes and
the full frame is 261. On a trusted Linux toolchain, run `rattle-check`
in `sender/` to verify the postcondition.

Catalog inspection runs offline. The first build of an HTTPS package
downloads the pinned archive. A project generated from an adjacent
local ZIP instead carries a verified copy of the package in `vendor/`.
The [package guide](https://github.com/rattle-stack/tools/blob/main/init/PACKAGES.md)
covers creating your own catalog, local distribution and custom build files.

## Use two packages together

Start a new client with the 16-bit Core reader and add the 24-bit reader
from the reviewed `sample.json` above.

```sh
rattle-init receiver --with binary
rattle-add --project receiver --catalog sample.json --dry-run wire
rattle-add --project receiver --catalog sample.json --apply wire
rattle-lock --project receiver
```

The preview shows the proposed files and dependency changes. Applying it
preserves the Core pin, application source and proofs. The new build has
two direct dependencies. Core's `binary` also needs `bytes`.

```text
//:receiver
  rattlestack_core 0.3.0
    binary  @rattlestack_core//binary:stack_binary
      bytes  @rattlestack_core//bytes:stack_bytes
  sample_data 1.0.0
    wire  @sample_data//codec/wire:packet_reader
```

To exercise both APIs, put the `packet_reader` import from the example
above alongside the existing import in `receiver/src/lib.rt` and append
the `frame_size` function. The [mixed-package walkthrough](https://github.com/rattle-stack/tools/blob/main/init/PACKAGES.md#add-a-second-module)
uses an adjacent ZIP, so the client can travel without its original catalog.

## Lock dependencies

`rattle-lock` prints direct and transitive targets. `rattle-lock --check`
checks the generated Bazel declarations and the contents of any vendored
package without launching Bazel. Repeat `rattle-lock --catalog FILE` with
each module's catalog to compare its pin and reachable exports. The lock stays valid
when a newer package version appears elsewhere.

Commit `rattle.lock`, the generated Bazel files and any `vendor/` sources
and `.gitattributes`. After the first real build, commit Bazel's own
`MODULE.bazel.lock`. To require both locks in CI, run
`rattle-check --locked --json`. Bazel can still download pinned content.
See the [locked build reference](https://github.com/rattle-stack/tools/blob/main/init/CHECK.md#check-locked-dependencies).

## Select libraries

Repeat `--with` at creation time to include multiple examples. For instance,
`rattle-init geometry --with linear --with math` creates two examples.

| Library | What the example does | Also builds |
| --- | --- | --- |
| [ascii](https://github.com/rattle-stack/core/tree/v0.3.0/ascii) | Append a digit while checking for overflow | — |
| [binary](https://github.com/rattle-stack/core/tree/v0.3.0/binary) | Read a packet length from a byte slice | bytes |
| [bytes](https://github.com/rattle-stack/core/tree/v0.3.0/bytes) | Combine two bytes into a port number | — |
| [linear](https://github.com/rattle-stack/core/tree/v0.3.0/linear) | Normalize a 2D direction with a zero fallback | math |
| [math](https://github.com/rattle-stack/core/tree/v0.3.0/math) | Calculate the reciprocal square root of a squared length | — |
| [spans](https://github.com/rattle-stack/core/tree/v0.3.0/spans) | Reserve a four-byte header if it fits | — |
| [frames](https://github.com/rattle-stack/core/tree/v0.3.0/frames) | Distinguish a split packet from an oversized or truncated message | binary, bytes |
| [matrix](https://github.com/rattle-stack/core/tree/v0.3.0/matrix) | Create a 2×2 transform from two axes | linear, math |
| [queue](https://github.com/rattle-stack/core/tree/v0.3.0/queue) | Remove the oldest byte without losing the queue on failure | — |
| [rle](https://github.com/rattle-stack/core/tree/v0.3.0/rle) | Expand a run one byte at a time | — |
| [text](https://github.com/rattle-stack/core/tree/v0.3.0/text) | Stop at the first comma inside a field | — |

From inside `packets/`, preview and add another target.

```sh
rattle-add spans --dry-run
rattle-add spans
rattle-add --check --json
```

`rattle-add` updates the root `MODULE.bazel`, `BUILD.bazel` and `rattle.lock` when
changes are needed. It prints imports for you to add to your source.
Repeated selections are harmless. The original source, proofs and README
are left alone. From outside the project, use `rattle-add --project packets spans`.

The first selected target pins the
[Core 0.3.0 source ZIP](https://github.com/rattle-stack/core/releases/tag/v0.3.0)
and its SHA-256 digest in the root module. Bazel downloads the archive
on first use and builds the targets you selected plus their dependencies.
Commit the generated module files and Bazel lock file with your project.
`--check` inspects the local configuration only. `--list --json` reports the
bundled catalog, including versions, labels, dependencies and the checksum.
Use `--version` with any command to check the installed CLI
version. A project that fails `rattle-add --check --json` yields an
`error` field and exit status 2.

### Existing or customized projects

```sh
rattle-add --print binary spans
```

Copy the module pin once into your root module, add the labels to your
library’s `deps` and use the imports you need. Automatic updates require
the generator’s exact build files and a compatible pin. They refuse
customized layouts, different pins and linked files. Inspect the diff
if a write was interrupted, then repeat the command to finish it.

## Check the example on Linux

Use a **trusted** project. Bazel can execute build rules, fetch dependencies
and write outputs. The compiler is a separate installation. Use x86-64
Linux with AVX2, GCC, Bazel 9.3.1, at least 16 GiB of RAM and a built
toolchain, such as the one in the
[Core development container](https://github.com/rattle-stack/core/tree/v0.3.0/.devcontainer).
The proof template follows
[Rattle revision 3237c1496](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56).

Set `RATTLE_HOME` to the absolute directory containing `rattle/MODULE.bazel`
and the executable `rattle/build/rattle`. Run from the project root.

```sh
rattle-check
```

For a custom build, use an explicit label such as
`rattle-check --target //bytes:stack_bytes` in a Core checkout.
The generated README includes the equivalent Bazel command.

### Inspect a proof failure

In a fresh `rattle-init demo` project, change the body of `identity` from
`value` to `0` while keeping its contract. From `demo/` run the following.

```sh
python3 -m pip install rattle-goals rattle-contracts
rattle-contracts list --whole-file --public src/lib.rt
rattle-check --json
```

Expect a failed build and the named goal `returns-clause-preserved`.
Restore `value` and check again. A toolchain error cannot demonstrate
a failed proof. The optional [Rattle Goals](https://pypi.org/project/rattle-goals/)
reader adds diagnostic summaries. [Rattle Contracts](https://pypi.org/project/rattle-contracts/)
lists declarations without invoking the compiler.

JSON goes to stdout and Bazel output to stderr. Use the process exit
status for CI. An empty diagnostic list alone cannot establish success.
See the [command and JSON reference](https://github.com/rattle-stack/tools/blob/main/init/CHECK.md).

## Generated files and safety

The directory, Bazel module and library share one name. Pick lowercase
ASCII letters, digits and underscores, beginning with a letter and ending
with a letter or digit. Paths, reserved words and names that collide
with Core targets are rejected.

| File | Purpose |
| --- | --- |
| `MODULE.bazel` | Declare Rattle and any Core archive pin |
| `BUILD.bazel` | Expose a public library and its direct dependencies |
| `rattle.lock` | Record the precise package pin and reachable targets |
| `vendor/` and `.gitattributes` | Preserve the checked sources of a local ZIP only |
| `src/lib.rt` | Define the examples and their contracts |
| `proofs/Lib.antt` | Select the automatic AnTT tactic |
| `README.md` | Explain how to check the example |
| `.gitignore` | Ignore Bazel output links |
| `AGENTS.md` and `CLAUDE.md` | Tell a coding agent to search the directory before writing a library, and how to check its work |
| `.vscode/tasks.json` | Optional VS Code build task |

Creation and previews refuse existing files, directories and symlinks.
Exit status 0 means generation or preview succeeded. Invalid arguments and
filesystem errors return 2. Partial projects stay in place for inspection.

## Add a VS Code build task

Use `--vscode` at creation time and install the
[Rattle and AnTT extension](https://github.com/rattle-stack/tools/tree/main/vscode).
Open the project in VS Code with `RATTLE_HOME` in its environment.
Run **Tasks: Run Build Task** to invoke Bazel. The `$rattle` matcher
shows locations in **Problems**. The terminal has the build verdict.

## Development and license

From a [Tools checkout](https://github.com/rattle-stack/tools), run
`python3 -m pip install ./init` and `python3 -m unittest discover -s init -v`.
The generator also runs as `python3 init/rattle_init.py demo` with only
the standard library.

[Apache License 2.0](https://github.com/rattle-stack/tools/blob/main/init/LICENSE).
See [NOTICE](https://github.com/rattle-stack/tools/blob/main/init/NOTICE)
for the source of the proof declaration and build layout. Each generated
README credits the guide.

<!-- mcp-name: io.github.rattle-stack/rattlestack -->
