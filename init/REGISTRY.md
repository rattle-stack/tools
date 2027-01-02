# Using the RattleStack registry

[Browse packages](https://rattle-stack.github.io/registry/) · [Package an existing library](PACKAGES.md) · [List your release](PUBLISH.md)

A Rattle project can use several libraries without adding everything an author publishes. For example, a packet parser might want the 16-bit reader from Core and a 24-bit reader from another module. Both versions can be pinned at the same time.

## Find and inspect a package

Use a Python 3.11+ virtual environment. The registry runs on GitHub Pages. It contains reviewable metadata and links to releases hosted by the original authors.

```sh
python3 -m pip install "rattle-init==0.21.0"
rattle-stack search packet
rattle-stack show core-binary
rattle-stack show sample-wire@1.0.0 --json
```

A listing has a stable ID such as `sample-wire`. When the short name is unique, `wire` works too. Use the full ID to resolve an ambiguity. An exact `@X.Y.Z` is useful in setup scripts. A selector without a version uses the newest available release of that export. Tools have their own installation instructions on their pages.

## Use two packages in one project

Start from a new directory name. Read the upstream code and the proposed changes before applying a dependency.

```sh
rattle-stack new headers --with core-binary@0.24.0
cd headers
rattle-stack add sample-wire@1.0.0 --dry-run
rattle-stack add sample-wire@1.0.0 --apply
rattle-stack why bytes
rattle-stack why sample_data:wire
rattle-stack audit
rattle-stack lock --check
rattle-stack check --dry-run
```

The first explanation shows `binary -> bytes`. The second shows `wire` as a direct dependency. The installed build graph should contain these three libraries. The sample module's separate text reader stays out of it. The two packages in this example are both maintained by RattleStack.

`add` previews changes by default. It refuses to silently replace a conflicting pin. A successful edit preserves application code and proof files. When adding a second module it migrates the generated lock to the multi-module format. The [package guide](PACKAGES.md) covers local vendored sources and recovery after interrupted edits.

## What each check tells you

Use `rattle-stack new my_app` for a dependency-free starter that works offline. The `check`, `lock` and `pack` subcommands always run the RattleStack tools installed with this package. They also work when a different toolchain has placed its own `rattle-check` earlier on your PATH. Existing `rattle-check`, `rattle-lock` and `rattle-pack` entry points are still available.

| Command | Scope |
| --- | --- |
| `rattle-stack search --kind KIND --tag TAG [WORDS]` | Narrows a search to one kind (`library`, `example` or `tool`) and to listings that carry exactly this tag. Repeat `--tag` to require several. |
| `rattle-stack why NAME` | Reads the local project and prints a shortest path from each direct library that needs NAME. Works offline. |
| `rattle-stack graph` | Prints the project's locked dependency graph as Graphviz DOT, for example `rattle-stack graph \| dot -Tsvg > graph.svg`. Works offline. Graphviz is needed only to draw it. |
| `rattle-stack audit` | Compares the recorded releases and dependency declarations with the current index. Reports withdrawals, changed pins and newer listings. |
| `rattle-lock --check` | Checks generated files and local vendored contents. No network access. |
| `rattle-check --dry-run` | Shows the build command. No compiler is invoked. |
| `rattle-check` | Runs the actual build on a trusted machine with Rattle and Bazel installed. |

An audit reports `matched`, `changed`, `withdrawn`, `unlisted` or `vendored`. An unlisted package requires a separate source review. A vendored package has its local files checked, without claiming equivalence to a public release. A change or withdrawal returns 1. Bad inputs, unreadable data and network failures return 2. An available update never rewrites a lock. Use `--json` to collect structured results.

## Work offline

After unpacking a reviewed registry snapshot, pass its local index before the subcommand. Keep the adjacent `modules/` tree.

```sh
rattle-stack --index /path/to/index.json search digit
rattle-stack --index /path/to/index.json show sample-text
```

This covers discovery and project setup. A build may still need the Rattle toolchain, upstream ZIPs and Bazel dependencies. Commit `rattle.lock` and, after the first real build, `MODULE.bazel.lock`. Use [locked checks](CHECK.md) in CI.

## Complete commands in Bash

In a checkout with this version installed, enable completion for this shell:

```bash
eval "$(rattle-stack completion bash)"
```

This also works in the Bash 3.2 that macOS ships. The generator writes the script
to stdout, not to your shell profile. File names still complete as before. Tab
completes commands and flags offline. For example, try `rattle-stack upgrade --`.
To complete published package IDs, type `rattle-stack --index /path/to/index.json show core-`
and press Tab. Only an explicitly supplied local snapshot is read; a missing
snapshot suppresses package suggestions but not flags.

Inside a generated project, `rattle-stack why ` offers direct and transitive
libraries from the checked lock. If two modules export `text`, use the
offered `module:text` names. `remove` offers only direct selections. Use
`--project "path with spaces"` before the selector to choose another project.
With both a checked project and a local index, `upgrade` and `rollback`
complete eligible versioned IDs for direct packages.

## Know what to trust

The client fetches catalog metadata from the fixed registry origin over HTTPS. Catalog hashes bind the index to its release files. Each archive points to the original GitHub repository. Bazel checks the pinned archive digest when fetching it. Review the package, its license and build rules before a build. A checksum identifies bytes and cannot certify a publisher, make a proof complete or sandbox code. Rattle is a research preview.
