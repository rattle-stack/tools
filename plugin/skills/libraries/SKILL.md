---
name: libraries
description: Find, add, upgrade and remove published Rattle libraries that already have contracts and proofs, in place of writing and proving them by hand. Use in a Rattle project (.rt or .antt files, or a MODULE.bazel that depends on rattle) when a task needs a byte reader, parser, framing, queue, text or numeric helper, or when a dependency changes.
---

# Rattle libraries from the RattleStack directory

Rattle's own skill covers the language and the proofs. Read `skills/rattle/SKILL.md`
in the Rattle checkout first. This skill covers one thing it leaves out, which is
using a library someone has already published and proved.

## Before you write a helper

1. Search. With the `rattlestack` MCP server connected, call `rattle_search` with a
   word such as `packet`, then `rattle_package` with the listing ID. Otherwise run
   `rattle-stack search WORD` and `rattle-stack show ID`. The whole directory is one
   plain-text page at https://rattle-stack.github.io/registry/llms.txt.
2. Read what the listing says was checked. A proof covers the written contracts
   and nothing else. Read the contracts you will rely on in the library's source.
3. If nothing fits, write your own and say that you looked.

If `rattle-stack` is missing, install it in a Python 3.11+ virtual environment with
`python3 -m pip install "rattle-init==0.12.0"`. It installs no compiler and runs no
package code.

## Add a library

In a project that has a `rattle.lock`:

```sh
rattle-stack add ID@VERSION
rattle-stack add ID@VERSION --apply
rattle-stack lock --check
```

The first command only previews the edit to `BUILD.bazel` and `rattle.lock` and
prints example imports. Show the preview to the project owner before `--apply`.

For a new project, `rattle-stack new NAME --with ID@VERSION` creates one.

In a Bazel project without a `rattle.lock`, add these lines to `.bazelrc`, keeping
the existing Rattle toolchain override:

```text
common --registry=https://rattle-stack.github.io/registry
common --registry=https://bcr.bazel.build
```

Then copy the `bazel_dep` line and the target for the library from
https://rattle-stack.github.io/registry/llms-full.txt.

## Change a version

```sh
rattle-stack upgrade ID@NEW_VERSION
rattle-stack upgrade ID@NEW_VERSION --apply --expect-plan DIGEST
```

The first command prints the plan and the digest to pass back. `rollback` works
the same way for an older version, and `remove ID` drops a direct selection. A
release can keep a function and change its contract, so compare the `requires` and
`ensures` clauses you depend on before you apply an upgrade.

Leave `rattle.lock`, `MODULE.bazel.lock` and `vendor/` to these commands.

## What counts as checked

- `rattle-check --locked` builds the project and checks its proofs. It needs x86-64
  Linux, the Rattle toolchain and `RATTLE_HOME`. Report its exit status.
- `rattle-stack check --dry-run` prints the build command and runs nothing.
- `rattle-stack lock --check` confirms the lock matches the build files. It says
  nothing about proofs.
- The MCP tools read a snapshot taken when the server started. They never build,
  and an empty list of diagnostics does not show that a proof passed.
