# Rattle Check

`rattle-check` builds one Bazel target in a trusted Rattle project. It ships
with [Rattle Init](README.md). Add [Rattle Goals](../goals/) for summaries of
open goals and AnTT errors. The build works without that reader.

## Try a generated library

```sh
rattle-init packets
cd packets
rattle-check --dry-run
```

The preview shows the command without starting Bazel, evaluating build
files or requiring the toolchain. If `RATTLE_HOME` is unset, the preview
leaves `$RATTLE_HOME/rattle` as a placeholder.

To build, use a trusted checkout on x86-64 Linux with AVX2 and a
[built Rattle toolchain](README.md#check-the-example-on-linux).
Put `bazel` on `PATH` and set `RATTLE_HOME` to the absolute directory
containing `rattle/MODULE.bazel` and the executable `rattle/build/rattle`.

```sh
rattle-check
```

The wrapper uses the generator’s Bazel flags, including
`--ignore_all_rc_files`, three jobs and the local Rattle module override.
It launches Bazel directly. Bazel can execute project code, fetch
dependencies and write build outputs. Only build projects you trust.

To see how an open goal is reported, change the generated `identity`
function’s body from `value` to `0`, keeping its contract unchanged. Run
`rattle-check` again. Expect a failed build and the goal
`returns-clause-preserved`. Restore `value` and check the build again.
A setup failure by itself tells you nothing about that postcondition.

## Select a target

Run from the root containing `MODULE.bazel`. The default infers the name
from the generator’s literal module declaration and checks for the same
single public library in `BUILD.bazel`. After changing that layout, or
in a multi-target project, give the exact local label.

```sh
rattle-check --target //:packets
rattle-check --target //bytes:stack_bytes --dry-run
```

The second example previews the bytes library from a
[Core checkout](https://github.com/rattle-stack/core). Explicit labels
use simple package and target names made of ASCII letters, digits,
underscores, dots, plus signs and hyphens. Each component starts with a
letter, digit or underscore. Repository aliases and patterns such as
`//...`, `:all` and `:*` are excluded. Bazel checks that the label exists.

## Check locked dependencies

In a generated project, `rattle.lock` records the RattleStack dependency
configuration. When this file is present, even an ordinary `rattle-check`
validates all selected modules and any vendored files before running
Bazel. A stale lock, a dangling link or an unfinished package edit stops
the build. See [how to resume an edit](PACKAGES.md#selection-and-recovery). Projects
without `rattle.lock` keep the usual build behavior. An explicit
`--target` changes the target to build. The exact root `MODULE.bazel`
and `BUILD.bazel` checks still apply when a project has a generated lock.

For a new project with a valid `rattle.lock`, run `rattle-check` once so
Bazel can create its own `MODULE.bazel.lock`. Review both lock files before
using these commands in CI.

```sh
rattle-check --locked --dry-run
rattle-check --locked --json
```

Both commands require a valid RattleStack configuration and an existing
regular `MODULE.bazel.lock` with no symbolic or hard links. The preview
performs these local checks and prints the command. Only the build asks
Bazel to check dependency resolution against its lock using
[`--lockfile_mode=error`](https://bazel.build/external/lockfile).
Locked mode never creates a missing lock file. Bazel can still fetch
dependencies, so a locked build can need network access.

To build from archives you already hold, pass `--distdir DIR` with a
folder prepared by [`rattle-stack bundle`](BUNDLE.md). Add
`--no-download` to make a missing source archive fail the build. Both
options also appear in the `--dry-run` preview.

After a locked build the wrapper compares both files byte for byte with
their pre-build digests. A changed, missing or linked lock makes the
check fail, even if Bazel returned zero. Review the change before
accepting a new resolution. The wrapper leaves both files in place.

Local lock failures return status 2 with `status` set to `setup_error`
and `bazel_exit_code` set to null in JSON. Once Bazel starts, its exit
code and log remain available even if dependency resolution fails.

## Capture a build in CI

```sh
rattle-check --json >check.json 2>build.log
```

Use fresh output paths. The command writes one JSON object to stdout
and streams the original merged Bazel output to stderr. The process
keeps Bazel’s exit code, including failures the reader cannot classify.
A successful build covers the requested target and its configured
checks. An arbitrary target can skip proofs, and building a library
does not run its consumers’ tests.

The `rattle-check/1` object includes the following fields.

| Field | Meaning |
| --- | --- |
| `status` | `passed` or `failed` for a finished build, `dry_run` for a preview, `setup_error` for bad arguments, local lock errors, missing tools or launch errors |
| `target`, `command` | Selected label and the argument list. An unresolved target is null and an unavailable command is an empty list. |
| `exit_code` | Process exit status. A preview returns 0. Setup errors and lock changes after a successful Bazel invocation return 2. A child killed by a signal returns 128 plus the signal number. |
| `bazel_exit_code` | Original child return code, negative for a signal or null when no build ran |
| `error` | Setup error message or null |
| `parser` | `rattle-goals` after successful parsing, otherwise null |
| `goals`, `proof_errors` | Arrays of [Rattle Goals records](../goals/README.md#python-api) and [AnTT error records](../goals/README.md#inspect-antt-errors) |
| `diagnostic_error` | Message if an installed reader failed, otherwise null |

When the reader is unavailable, both arrays are empty. An empty summary
can also mean that the compiler stopped early or printed an unfamiliar
diagnostic. Keep the exit status and raw log for every build.
