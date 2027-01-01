# Build a locked project without downloads

`rattle-stack bundle` collects the source archives that a generated
project pins in `rattle.lock`. Carry the result to another machine and
build there without fetching those packages again. The command reads
local files only. It does not download, run Bazel or edit your project.

A [registry snapshot](REGISTRY.md) gives a disconnected machine the
package descriptions. A bundle gives it the package sources for one
project.

## Try it

Start in a directory with room for a new project and a Python 3.11+
environment with `rattle-init` installed.

```sh
rattle-init receiver --with binary
mkdir downloads
rattle-stack bundle --project receiver --archives downloads
```

The last command exits 2 and names the missing file, its module, its
version and the release URL from the lock. Download that one file into
`downloads/` with your usual reviewed process, then check again and
write the bundle to a new folder.

```sh
rattle-stack bundle --project receiver --archives downloads
rattle-stack bundle --project receiver --archives downloads --out receiver-offline
```

Without `--out` the command only checks. With `--out` it refuses an
existing path and creates this layout.

```text
receiver-offline/
  bundle.json                      project, lock digest and one record per package
  distdir/rattlestack-core-0.15.0.zip
  licenses/rattlestack_core-0.15.0/LICENSE
  licenses/rattlestack_core-0.15.0/NOTICE
```

`distdir/` holds only the pinned archives, each under the file name at
the end of its URL. `bundle.json` is written last. A folder without it
is an interrupted copy.

## What is checked

- The project passes the same checks as `rattle-stack lock --check`.
  The lock, the generated `MODULE.bazel` and `BUILD.bazel`, and every
  file of a vendored package must agree.
- Each archive must match the SHA-256 in the lock. A missing or changed
  file is reported with its module and version, and nothing is written.
  Other files in the archive folder are ignored.
- A ZIP is opened in memory and never extracted. It must be a source
  module with the locked name and version, and each selected library
  needs its build file, source and proof. Other archive formats are
  pinned by digest only. The manifest marks them `"inspected": false`
  and their license files are not listed.
- Two packages whose URLs end in the same file name cannot share one
  folder. The command stops and names both.
- A vendored package stays in the project under `vendor/`. The bundle
  records its path and file count and copies its `LICENSE` and `NOTICE`
  files next to those found in the archives.

`--json` prints the manifest plus `status`, `problems` and `out`. The
status is `checked`, `written` or `incomplete`. Exit 0 means every pin
was satisfied. Exit 2 means a missing or changed archive, or an error.

## Build from the bundle

Copy the project and the bundle to the build machine. From the project
root on a trusted x86-64 Linux host with the toolchain, run

```sh
rattle-stack check --locked --distdir ../receiver-offline/distdir --no-download
```

`--distdir` makes Bazel look in that folder first. Bazel accepts a file
there only if its name and checksum match the pin. `--no-download` adds
Bazel's `--repository_disable_download`, so a source archive that is in
neither the folder nor Bazel's cache fails the build with a message that
names it. Add `--dry-run` to see the exact command.

The bundle covers the packages in `rattle.lock`. The build machine
still needs these prepared ahead of time.

- Bazel and the Rattle toolchain, as described in [Rattle Check](CHECK.md).
- Bazel's own downloads for the toolchain's dependencies, already in
  its repository cache. One connected build of any Rattle project on
  that machine, or a copied repository cache, provides them.
- A `MODULE.bazel.lock` from a connected build of this project.
  `--no-download` does not stop Bazel from looking up registry metadata.
  With the lock in place Bazel finds that metadata in its cache.

The native CI job builds a project with a Core archive and a vendored
reader this way. It uses a second, separate Bazel cache that never held
the Core archive, points Bazel at a closed proxy so that no download can
succeed, and requires the build without the bundle to fail first.

## Limits

A passing bundle shows that the bytes match the lock. It says nothing
about who published them or whether the code is correct. Review a
package before you pin it, and run the proof build on a host you trust.
The command does not fetch archives for you and does not package Bazel,
the compiler or their dependencies.
