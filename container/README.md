# RattleStack Tools container

Run the project and package commands without installing Python on the host. The image targets Linux on AMD64 and ARM64. It starts in `/work` as UID and GID 65532.

```sh
image=ghcr.io/rattle-stack/tools:0.11.0
docker run --rm --network none "$image" rattle-init --list
```

The default command is `rattle-init --list`. The first run may pull the image. [Docker’s isolated network mode](https://docs.docker.com/engine/network/drivers/none/) applies to the running container.

The numbered image tag pins a release. Use the published manifest digest in a reproducible build. The `latest` tag follows stable releases. Publication checks the previous version before moving it and preserves its numbered tag.

| Python distribution | Commands |
| --- | --- |
| [rattle-init 0.11.0](../init/) | `rattle-stack`, `rattle-init`, `rattle-add`, `rattle-pack`, `rattle-lock`, `rattle-check` |
| [rattle-goals 0.3.1](../goals/) | `rattle-goals` |
| [rattle-contracts 0.4.0](../contracts/) | `rattle-contracts` |

**Proof checking requires a separate Linux toolchain.** The container supports `rattle-check --dry-run`. For an actual build, install Bazel and the Rattle compiler as described in the [setup guide](../init/README.md#check-the-example-on-linux).

## Try the game without mounting a directory

```sh
docker run --rm --read-only --network none "$image" rattle-stack demo
docker run --rm --read-only --network none "$image" rattle-stack preview --demo
```

The game command compares recorded moves with four explicit rules. The preview compares two versions of a contract offline. The base image has the three Python packages. The [optional MCP SDK](../init/MCP.md) and external coding agents are separate installations.

## Explore the registry

The RattleStack image runs as a non-root user. The first two commands work offline after the image has been pulled. The third reads public package metadata over HTTPS. None of them mounts your home directory.

```sh
docker run --rm --network none "$image" rattle-stack doctor
docker run --rm --network none "$image" rattle-init --list
docker run --rm --read-only "$image" rattle-stack search packet
```

For a disconnected machine, use the [registry snapshot](https://rattle-stack.github.io/registry/registry-snapshot.zip). Unpack it, keep the `registry/` directory intact, and run this command from its parent directory.

```sh
docker run --rm --read-only --network none \
  --mount "type=bind,source=$PWD/registry,target=/registry,readonly" \
  "$image" rattle-stack --index /registry/index.json show core-binary
```

## Work in a local directory

In a POSIX shell, keep the `image` variable above and start in a directory you want to share. This function mounts only the current directory for writes and passes your numeric user and group IDs to the container. Use an ordinary user account. Keep unrelated files and credentials outside the mount.

```sh
run_rattlestack_tools() {
  docker run --rm --network none --read-only \
    --user "$(id -u):$(id -g)" \
    --mount "type=bind,source=$PWD,target=/work" \
    "$image" "$@"
}

run_rattlestack_tools rattle-init packets --with binary
cd packets
run_rattlestack_tools rattle-stack why bytes
run_rattlestack_tools rattle-add --check
run_rattlestack_tools rattle-lock --check
run_rattlestack_tools rattle-contracts list --whole-file --public src/lib.rt
run_rattlestack_tools rattle-check --dry-run
```

The generated project stays on the host. To inspect an existing compiler log without mounting its directory, pass the log on standard input.

```sh
docker run --rm -i --network none --read-only "$image" rattle-goals --json < build.log
```

To try [local packaging](../init/PACKAGES.md), change to a fresh copy of the [sample module](../init/examples/sample_data/) in the same shell. The following commands create a ZIP and catalog in `dist/` and a consumer with pinned source files in `reader/vendor/`.

```sh
run_rattlestack_tools rattle-pack rattle-package.json --out dist
run_rattlestack_tools rattle-init reader --catalog dist/catalog.json --with wire
run_rattlestack_tools rattle-lock --project reader --catalog dist/catalog.json --check
```

## Build locally

From this directory, stage the exact release files in [wheel-sources.txt](wheel-sources.txt). This avoids stale package listings immediately after a release. The offline build checks all three versions and hashes against [requirements.txt](requirements.txt) again. Use Python 3.11 or newer for this download, or supply the verified wheels directly in `wheels/`.

```sh
python3 -m pip download --no-deps --only-binary=:all: --require-hashes \
  --no-index --dest wheels -r wheel-sources.txt
docker buildx build --network=none --load --tag rattlestack-tools:local .
docker run --rm --network none rattlestack-tools:local
```

The [Dockerfile](Dockerfile) pins the [official Python 3.15 slim image](https://hub.docker.com/_/python) by its multi-platform index digest. Docker may fetch the base before the build steps run. The [build context allowlist](.dockerignore) admits the three wheel names, the requirements file and the smoke test. BuildKit [mounts those inputs temporarily](https://docs.docker.com/reference/dockerfile/#run---mount). Both build steps run offline. Pip [checks the wheel hashes](https://pip.pypa.io/en/stable/topics/secure-installs/) and [the test](smoke.py) exercises all eight commands against a temporary project.

For both architectures, add `--platform linux/amd64,linux/arm64` to the build on a [multi-platform builder](https://docs.docker.com/build/building/multi-platform/). The builder must run each target architecture natively or through emulation. Loading both variants locally requires a compatible image store.
