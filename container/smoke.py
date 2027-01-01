"""Run each installed launcher against a small project in the build's tmpfs."""

from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def run(*args, cwd, stdin=""):
    return subprocess.run(args, cwd=cwd, input=stdin, text=True, stdout=subprocess.PIPE, check=True).stdout


def main():
    if os.getuid() == 0 or os.getgid() == 0 or Path.cwd() != Path("/work"):
        raise RuntimeError("Expected a non-root user and /work as the working directory.")
    if shutil.which("bazel") or shutil.which("rattle"):
        raise RuntimeError("Unexpected build tool in the CLI image.")
    for name, expected in (("rattle-init", "0.18.0"), ("rattle-goals", "0.3.1"), ("rattle-contracts", "0.4.0")):
        if version(name) != expected:
            raise RuntimeError(f"Expected {name} {expected}.")

    root = Path(tempfile.mkdtemp(dir="/tmp"))
    replay = json.loads(run("rattle-stack", "demo", "--out", "vault", "--json", cwd=root))
    if replay["witness"] != ["left", "right", "claim", "claim"]:
        raise RuntimeError("Unexpected game replay")
    run("rattle-stack", "model", "vault/machine.json", "--observed", "vault/fixed.json", cwd=root)
    run("rattle-stack", "preview", "--demo", "--json", cwd=root)
    run("rattle-stack", "setup", "frame_queue", "--with", "frames", "--with", "queue", cwd=root)
    paths = json.loads(run("rattle-stack", "why", "bytes", "--json", cwd=root / "frame_queue"))
    if paths["paths"] != [["frames", "binary", "bytes"]]:
        raise RuntimeError("Unexpected transitive frame dependencies")
    run("rattle-init", "packet", cwd=root)
    (root / "MODULE.bazel").write_text('module(name = "sample", version = "1.0.0")\nbazel_dep(name = "rattle")\n')
    (root / "LICENSE").write_text("Local build fixture.\n")
    manifest = {
        "schema": "rattle-package/1", "module": "sample", "version": "1.0.0",
        "libraries": {"wire": {"label": "@sample//packet:packet", "crate": "packet", "uses": []}},
        "files": ["MODULE.bazel", "LICENSE", "packet/BUILD.bazel", "packet/src/lib.rt", "packet/proofs/Lib.antt"],
    }
    (root / "manifest.json").write_text(json.dumps(manifest))
    run("rattle-pack", "manifest.json", "--out", "dist", cwd=root)
    catalog = "dist/catalog.json"
    run("rattle-add", "--catalog", catalog, "--print", "wire", cwd=root)
    run("rattle-init", "consumer", "--catalog", catalog, "--with", "wire", cwd=root)
    lock = json.loads(run("rattle-lock", "--project", "consumer", "--catalog", catalog, "--json", cwd=root))
    if lock["direct"] != ["wire"] or lock["vendored_files"] != len(manifest["files"]):
        raise RuntimeError(f"Unexpected lock result {lock!r}")

    project = root / "consumer"
    preview = json.loads(run("rattle-check", "--dry-run", "--json", cwd=project))
    contracts = json.loads(run("rattle-contracts", "list", "--public", "--json", "src/lib.rt", cwd=project))
    goals = json.loads(run("rattle-goals", "--json", cwd=project))
    if preview["target"] != "//:consumer" or contracts["count"] != 1 or goals["count"] != 0:
        raise RuntimeError("Unexpected build preview, contract list or diagnostics.")
    run("rattle-stack", "new", "empty", cwd=root)
    run("rattle-stack", "doctor", "--project", "empty", "--json", cwd=root)
    run("rattle-stack", "lock", "--check", cwd=root / "empty")
    run("rattle-init", "combined", "--with", "ascii", cwd=root)
    run("rattle-add", "--project", "combined", "--catalog", catalog, "--apply", "wire", cwd=root)
    result = json.loads(run("rattle-stack", "lock", "--check", "--json", cwd=root / "combined"))
    if result["direct"] != ["rattlestack_core:ascii", "sample:wire"]:
        raise RuntimeError(f"Unexpected two-package lock {result!r}")
    run("rattle-stack", "check", "--dry-run", "--json", cwd=root / "combined")
    print("Checked all eight launchers, including two packages in one locked project.")


if __name__ == "__main__":
    main()
