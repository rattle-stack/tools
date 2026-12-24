# Remove a direct library

`rattle-stack remove` edits the dependency list of a generated project. It
previews the change by default and works offline. It reads the project lock,
checks any vendored sources and follows the dependencies recorded in that lock.
It does not fetch a catalog, run Bazel or edit your program.

## Keep a shared dependency

Start in a directory with room for a new project. The first command creates
a caller that uses `binary`. The second adds a direct dependency on `bytes`
without adding any calls.

```sh
rattle-init receiver --with binary
rattle-add --project receiver --apply bytes
rattle-stack why bytes --project receiver
rattle-stack remove bytes --project receiver --dry-run
```

The preview removes `@rattlestack_core//bytes:stack_bytes` from the root
library's direct dependencies. Core's `binary` still needs `bytes`, so the
lock keeps both exports at the same version and digest. Check the diff and
the crate name to look for in your own imports. The tool does not search
your source code.

Replace `YOUR_REVIEWED_DIGEST` with the plan digest printed by that preview.

```sh
rattle-stack remove bytes --project receiver --apply --expect-plan YOUR_REVIEWED_DIGEST
rattle-stack why bytes --project receiver
rattle-stack lock --project receiver --check
```

`why` now shows `binary -> bytes`. Repeating the removal refuses to drop
the indirect dependency and prints the path that still needs it. A name
missing from the lock is also an error. If several modules export the same
name, use the full selection, such as `rattlestack_core:bytes`. Inside the
project, omit `--project receiver`.

## What stays in your project

- Only generated `BUILD.bazel`, `MODULE.bazel` and `rattle.lock` can change.
  Removing the last selection from a module drops its pin. The lock returns
  to the single-module format when one remains, and to an empty lock when
  the last direct selection goes away.
- Sources, proofs, editor tasks, `.gitattributes`, `MODULE.bazel.lock` and all
  vendor files stay in place. Before building, review imports and qualified
  calls to the removed crate, including any in starter code. Run a
  [trusted build](CHECK.md) to refresh Bazel's own lock and inspect its diff.
- A [local package](PACKAGES.md) keeps its entire source tree, including
  licenses and notices. Once its last direct selection is gone, the project
  lock no longer checks that tree. To reattach the package, supply the
  original catalog and adjacent ZIP to `rattle-add` again. For example,
  preview with `rattle-add --project receiver --catalog sample-release/catalog.json --dry-run wire`.
  Repeat with `--apply` after review. Reuse requires every retained file to
  match the verified inventory. A changed tree is left alone.

## Review and recovery

`--expect-plan` binds the qualified selection and both project locks,
including unrelated pins. Without it, `--apply` uses the project as it
stands. A customized generated file prevents the edit. If interrupted,
inspect the project and repeat the same removal with the original digest.
The recovery receipt blocks other edits and checks until the matching
operation finishes. If the new lock is already in place, the retry only
validates the result and retires the receipt.

Use `--json` for the direct selections across the project, the selected
module's remaining graph and paths, the diff and `plan_sha256`. During
recovery, `changed_files` lists remaining dependency file writes. If
`already_committed` is true, unavailable details of the prior package are
`null`. Exit 0 means the requested preview or edit succeeded. Exit 2 means
the operation was refused or could not finish.
