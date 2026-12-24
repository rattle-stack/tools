"""Run the installed, platform-independent Init wheel from outside the source tree."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "init/examples/sample_data/rattle-package.json"


def check(wheel_dir: Path):
    root = Path(tempfile.mkdtemp(prefix="rs-test-"))
    environment = root / "env"
    # Match python -m venv. Copying a relocatable POSIX launcher can lose its stdlib.
    venv.create(environment, with_pip=True, symlinks=sys.platform != "win32")
    scripts = environment / ("Scripts" if sys.platform == "win32" else "bin")
    suffix = ".exe" if sys.platform == "win32" else ""
    wheel, = wheel_dir.glob("rattle_init-*.whl")
    subprocess.run([scripts / ("python" + suffix), "-m", "pip", "--disable-pip-version-check",
                    "install", "--no-index", "--no-deps", wheel.resolve()], cwd=root, check=True)

    def run(cmd, *args, cwd=root, status=0):
        p = subprocess.run([scripts / (cmd + suffix), *args], text=True, capture_output=True, cwd=cwd)
        if p.returncode != status:
            raise ValueError(f"{cmd} returned {p.returncode}. {p.stdout} {p.stderr}")
        return p.stdout

    if run("rattle-stack", "--version").split()[-1] != run("rattle-init", "--version").split()[-1]:
        raise ValueError("Inconsistent package entry points")
    demo = json.loads(run("rattle-stack", "demo", "--out", "vault", "--json"))
    if demo["witness"] != ["left", "right", "claim", "claim"]:
        raise ValueError("Unexpected game replay")
    for recorded, expected in (("broken", 1), ("fixed", 0)):
        run("rattle-stack", "model", "machine.json", "--observed", recorded + ".json",
            cwd=root / "vault", status=expected)
    run("rattle-stack", "setup", "offline_starter", "--with", "queue", "--with", "matrix")
    run("rattle-stack", "lock", "--check", cwd=root / "offline_starter")

    # These intentionally include a space and a non-ASCII character.
    dist = root / "café exports"
    catalog = dist / "catalog.json"
    planned = json.loads(run("rattle-pack", MANIFEST, "--dry-run", "--json"))
    run("rattle-pack", MANIFEST, "--out", dist)
    if json.loads(catalog.read_bytes()) != planned:
        raise ValueError("The dry run did not match the actual catalog")
    archive = dist / "sample_data-1.0.0.zip"
    if sha256(archive.read_bytes()).hexdigest() != planned["sha256"]:
        raise ValueError("Published digest does not describe the archive")
    print("Sample ZIP", planned["sha256"], flush=True)
    run("rattle-add", "--catalog", catalog, "--print", "wire", "--json")
    run("rattle-init", "sender", "--catalog", catalog, "--with", "wire", "--vscode")
    moved = root / "other location"
    shutil.copytree(root / "sender", moved)
    result = json.loads(run("rattle-lock", "--catalog", catalog, "--json", cwd=moved))
    if result["direct"] != ["wire"] or result["vendored_files"] != len(planned["files"]):
        raise ValueError(result)
    run("rattle-check", "--dry-run", "--json", cwd=moved)
    src = moved / "vendor/sample_data-1.0.0/codec/wire/src/lib.rt"
    with src.open("ab") as output:
        output.write(b"// deliberate test change\n")
    failure = json.loads(run("rattle-check", "--dry-run", "--json", cwd=moved, status=2))
    if failure["status"] != "setup_error" or "Changed vendored file" not in failure["error"]:
        raise ValueError(failure)
    run("rattle-init", "app", "--with", "binary")
    run("rattle-add", "--project", "app", "linear")
    report = json.loads(run("rattle-lock", "--project", "app", "--json"))
    if report["closure"] != ["binary", "bytes", "linear", "math"]:
        raise ValueError(report)
    # A direct byte import can be dropped while the packet reader still needs it.
    app = root / "app"
    run("rattle-stack", "add", "--help")
    run("rattle-add", "--project", app, "bytes")
    plan = json.loads(run("rattle-stack", "remove", "bytes", "--json", cwd=app))
    result = json.loads(run("rattle-stack", "remove", "bytes", "--json", "--apply",
                            "--expect-plan", plan["plan_sha256"], cwd=app))
    if result["paths"] != [["binary", "bytes"]] or result["pruned"]:
        raise ValueError("The indirect bytes target should remain reachable")
    run("rattle-stack", "lock", "--check", cwd=app)
    run("rattle-init", "receiver", "--with", "binary")
    app = root / "receiver"
    command = ("rattle-add", "--project", app, "--catalog", catalog, "wire", "--json")
    files = ("MODULE.bazel", "BUILD.bazel", "rattle.lock", "src/lib.rt", "proofs/Lib.antt")
    before = {name: (app / name).read_bytes() for name in files}
    preview = json.loads(run(*command, "--dry-run"))
    if preview["status"] != "dry_run" or any((app / n).read_bytes() != before[n] for n in files):
        raise ValueError("The catalog preview changed the client")
    applied = json.loads(run(*command, "--apply"))
    if applied != dict(preview, status="applied") or any((app / n).read_bytes() != before[n] for n in files[-2:]):
        raise ValueError(applied)
    clone = root / "client copy"
    shutil.copytree(app, clone)
    dist.rename(root / "archived release")
    result = json.loads(run("rattle-lock", "--check", "--json", cwd=clone))
    if (result["closure"] != ["rattlestack_core:binary", "rattlestack_core:bytes", "sample_data:wire"]
            or result["vendored_files"] != len(planned["files"])):
        raise ValueError(result)
    run("rattle-check", "--dry-run", "--json", cwd=clone)
    print("Verified relocation, vendor integrity and mixed module selection", sys.platform, sys.version)

    # A bundle needs every pinned archive. A vendored module contributes its notices only.
    shelf = root / "saved archives"
    shelf.mkdir()
    kit = root / "offline kit"
    gap = json.loads(run("rattle-stack", "bundle", "--project", clone, "--archives", shelf, "--out", kit,
                         "--json", status=2))
    problem, = gap["problems"]
    if (gap["status"], problem["module"], problem["problem"]) != ("incomplete", "rattlestack_core", "missing") \
            or kit.exists():
        raise ValueError(gap)
    made = json.loads(run("rattle-stack", "bundle", "--project", "sender", "--archives", shelf, "--out", kit,
                          "--json"))
    package, = made["packages"]
    notices = sorted(p.relative_to(kit).as_posix() for p in kit.rglob("*") if p.is_file())
    if (made["status"], package["source"], package["files"]) != ("written", "vendored", len(planned["files"])) \
            or notices != ["bundle.json", "licenses/sample_data-1.0.0/LICENSE", "licenses/sample_data-1.0.0/NOTICE"] \
            or not (kit / "distdir").is_dir():
        raise ValueError(made)
    offline = json.loads(run("rattle-check", "--dry-run", "--distdir", kit / "distdir", "--no-download", "--json",
                             cwd=root / "sender"))
    if offline["command"][-3:-1] != ["--distdir=" + str((kit / "distdir").resolve()), "--repository_disable_download"]:
        raise ValueError(offline)
    print("Verified a vendored bundle, a reported missing archive and the offline build preview")

    no_reader = json.loads(run("rattle-stack", "preview", "--demo", "--json", status=2))
    if "rattle-contracts" not in no_reader.get("error", ""):
        raise ValueError("Preview should explain its optional reader")
    contracts, = wheel_dir.glob("rattle_contracts-*.whl")
    subprocess.run([scripts / ("python" + suffix), "-m", "pip", "--disable-pip-version-check",
                    "install", "--no-index", "--no-deps", contracts.resolve()], cwd=root, check=True)
    example = json.loads(run("rattle-stack", "preview", "--demo", "--json"))
    change, = example["functions"]["changes"]
    if change["name"] != "reserve" or change["fields"] != ["requires", "ensures"]:
        raise ValueError(change)
    print("Verified preview before and after adding the optional contract reader")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
