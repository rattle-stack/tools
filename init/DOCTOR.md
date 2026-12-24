# Check your setup with RattleStack Doctor

Run this from any directory after installing Rattle Init with Python 3.11
or newer.

```sh
rattle-stack doctor
```

On macOS, Windows and Linux you can create a project, inspect a local
catalog, check a package lock and preview a build. If you see **Native
builds need setup**, try these offline commands in a directory with no
existing `demo` folder.

```sh
rattle-init --list
rattle-init demo --with binary
cd demo
rattle-stack doctor --project .
rattle-lock --check
rattle-check --dry-run
```

Only the second command creates files. The preview prints the Bazel
command. A native build requires a separate Rattle toolchain.

## Inspect one project

Doctor reads project files only when you pass `--project DIR`. Run the
suggested project commands from that directory.

* For a generated project, Doctor uses the same `rattle.lock` validator
  as [Rattle Check](CHECK.md#check-locked-dependencies). It checks the
  generated Bazel declarations, locked dependencies and vendored sources.
  It also looks for `src/lib.rt` and `proofs/Lib.antt`. It does not grade
  your application code.
* For a custom module without `rattle.lock`, Doctor reports the missing
  managed lock and suggests an explicit target. For example, in a Core
  checkout try `rattle-check --target //bytes:stack_bytes --dry-run`.
  Bazel must resolve the actual target.
* Use `--locked` to require both a valid `rattle.lock` and a nonempty
  regular `MODULE.bazel.lock` without symbolic or hard links. This works
  on an offline machine. Only [Bazel](https://bazel.build/external/lockfile)
  checks the dependency resolution inside its own lock.

If a lock check fails, run `rattle-lock --check` locally for the specific
file or dependency. Review an unfinished package edit before retrying the
original command. For a new trusted project, run `rattle-check` on the
build host once and review the resulting Bazel lock before requiring it.

## Check a Linux build host

```sh
rattle-stack doctor --require-build
```

The [Rattle build guide](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/README.md#getting-started)
describes the supported environment. Check the following on the machine
or container where the build will run.

| Finding | Next step |
| --- | --- |
| Unsupported platform or missing AVX2 | Use x86-64 Linux with AVX2 exposed to the build process. If CPU flags are unreadable, verify the host configuration. |
| Missing `bazel` | Put the tested Bazel 9.3.1 or Bazelisk installed as `bazel` on `PATH`. |
| Missing `gcc` | Make GCC available on the Linux build host. |
| Missing or incomplete `RATTLE_HOME` | Set it to the absolute directory containing `rattle/MODULE.bazel` and the executable `rattle/build/rattle`. |

Doctor [locates commands](https://docs.python.org/3/library/shutil.html#shutil.which)
without executing them. Use a trusted host to check tool versions.
Allow 16 GiB of memory and about 10 GB of disk for the built toolchain.

Doctor estimates effective memory using the smaller of physical RAM and any
readable finite Linux memory cgroup limit. The temporary filesystem row
reports free space for the first existing directory selected by
`TMPDIR`, `TEMP`, `TMP` or the usual Unix defaults. It reads filesystem
metadata without creating a probe file. Both rows use GiB in text and
provide a `bytes` value (or `null`) in JSON. An unknown estimate leaves
readiness unchanged. These estimates cannot establish whether a build
will fit, and the temporary filesystem can differ from the Bazel cache
or toolchain installation filesystem.
A source bootstrap has additional requirements. Bazel may fetch dependencies
and execute project build rules. Review the project first.

## Use it in CI

In a generated project with both reviewed locks, require the native checks
before starting a real [locked build](CHECK.md#check-locked-dependencies).

```sh
rattle-stack doctor --project . --locked --require-build --json && rattle-check --locked
```

| Exit | Meaning |
| --- | --- |
| `0` | Requested checks passed. Missing native tools are informational unless you request `--require-build`. |
| `1` | A requested check needs attention. This can be a missing prerequisite, invalid project or missing required lock. |
| `2` | Invalid usage, such as `--locked` without `--project`. |

With `--json`, a completed diagnosis returns one `rattle-stack-doctor/1`
object. Read `status` and `exit_code` for the requested checks. The
`offline_ready` and `native_prerequisites` flags describe the host.
`project` is null unless selected. Each row in `checks` has an `id`,
`status` and `message`. The `next_commands` array contains suggestions.

Doctor never looks up the registry, downloads packages or runs a build.
It reports no machine name, local paths, project name, package names,
raw environment values or lockfile contents. A passing diagnosis cannot
establish that a build or proof will succeed.
