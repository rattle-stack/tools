"""Bundle a project's pinned archives, then build it from a second cache root with downloads blocked."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import mkdtemp
from urllib.request import urlopen

from native import locked_build, run, verify


TOOLS = Path(__file__).resolve().parents[1]
CORE = "https://github.com/rattle-stack/core/releases/download/"
LIMIT = 64 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def bundle(root, app, *args):
    result = subprocess.run(["rattle-stack", "bundle", "--project", app, *args, "--json"],
                            cwd=root, text=True, capture_output=True)
    return result.returncode, json.loads(result.stdout)


def prepare(root):
    """A Core archive pin plus a vendored reader, as a developer would have before going offline."""
    manifest = TOOLS / "init/examples/sample_data/rattle-package.json"
    run(root, "rattle-pack", manifest, "--out", root / "release")
    run(root, "rattle-init", "receiver", "--with", "binary")
    app = root / "receiver"
    run(root, "rattle-add", "--project", app, "--catalog", root / "release/catalog.json", "--apply", "wire")
    lock = json.loads((app / "rattle.lock").read_bytes())
    core, = (package for package in lock["packages"] if package["module"] == "rattlestack_core")
    name = core["url"].rsplit("/", 1)[1]
    require(core["url"].startswith(CORE), "Unexpected origin for the Core pin")
    downloads = root / "downloads"
    downloads.mkdir()

    code, report = bundle(root, app, "--archives", downloads, "--out", root / "offline")
    problem, = report["problems"]
    require(code == 2 and report["status"] == "incomplete" and not (root / "offline").exists()
            and (problem["module"], problem["version"], problem["file"], problem["problem"]) ==
            ("rattlestack_core", core["version"], name, "missing"), f"Missing archive was not identified: {report}")
    (downloads / name).write_bytes(b"a different file")
    code, report = bundle(root, app, "--archives", downloads, "--out", root / "offline")
    require(code == 2 and report["problems"][0]["problem"] == "changed" and not (root / "offline").exists(),
            f"Changed archive was not identified: {report}")
    (downloads / name).unlink()

    with urlopen(core["url"], timeout=60) as response:
        payload = response.read(LIMIT + 1)
    require(sha256(payload).hexdigest() == core["sha256"], "The published Core archive differs from the lock")
    (downloads / name).write_bytes(payload)
    code, report = bundle(root, app, "--archives", downloads, "--out", root / "offline")
    archive, vendored = report["packages"]
    require(code == 0 and report["status"] == "written"
            and (archive["source"], archive["file"], archive["inspected"]) == ("archive", name, True)
            and (vendored["source"], vendored["module"]) == ("vendored", "sample_data")
            and [n["path"] for n in archive["notices"]] == ["LICENSE", "NOTICE"]
            and [n["path"] for n in vendored["notices"]] == ["LICENSE", "NOTICE"], f"Unexpected bundle: {report}")
    distdir = root / "offline/distdir"
    require([p.name for p in distdir.iterdir()] == [name] and (distdir / name).read_bytes() == payload,
            "The bundle does not hold exactly the pinned archive")
    saved = json.loads((root / "offline/bundle.json").read_bytes())
    require(saved == {key: report[key] for key in saved}
            and saved["lock_sha256"] == sha256((app / "rattle.lock").read_bytes()).hexdigest(),
            "The manifest differs from the report or the lock")
    preview = json.loads(run(app, "rattle-check", "--dry-run", "--distdir", distdir, "--no-download", "--json"))
    require(preview["command"][-3:-1] == [f"--distdir={distdir.resolve()}", "--repository_disable_download"],
            "The build preview lacks the archive folder or the download block")
    print(f"Bundled {name} and the vendored reader. Missing and changed archives were refused.", flush=True)
    return app, distdir, core


def offline(root, app, distdir, core):
    """Emulate a machine that holds Bazel's other downloads but has never fetched the Core archive."""
    verify(app)
    locked_build(app)
    bazel = ["bazel", "--ignore_all_rc_files"]
    cache = Path(run(app, *bazel, "info", "repository_cache").strip())
    stored = cache / "content_addressable/sha256"
    require((stored / core["sha256"]).is_dir(), f"The connected build did not cache the Core archive under {stored}")
    subprocess.run([*bazel, "shutdown"], cwd=app, check=True)

    # A separate cache root starts a new server, output base, repository cache and repo contents cache.
    # A closed local proxy makes every Bazel download fail, including registry metadata.
    env = {key: value for key, value in os.environ.items() if key.lower() != "no_proxy"}
    env["XDG_CACHE_HOME"] = str(root / "second-machine")
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        env[key] = "http://127.0.0.1:9"
    fresh = Path(subprocess.run([*bazel, "info", "repository_cache"], cwd=app, env=env, text=True,
                                capture_output=True, check=True).stdout.strip())
    require(root / "second-machine" in fresh.parents, f"Bazel ignored the separate cache root: {fresh}")
    shutil.copytree(stored, fresh / "content_addressable/sha256", dirs_exist_ok=True,
                    ignore=lambda folder, names: [core["sha256"]] if Path(folder) == stored else [])
    require(not (fresh / "content_addressable/sha256" / core["sha256"]).exists(), "The Core archive was provisioned")

    locks = [app / name for name in ("rattle.lock", "MODULE.bazel.lock")]
    before = [path.read_bytes() for path in locks]

    def check(*extra):
        result = subprocess.run(["rattle-check", "--locked", "--no-download", "--json", *extra],
                                cwd=app, env=env, text=True, capture_output=True)
        report = json.loads(result.stdout)
        require(report["bazel_exit_code"] == result.returncode and "--repository_disable_download" in report["command"],
                f"Unexpected report: {report}")
        return report, result.stderr

    try:
        report, log = check()
        refused = [line for line in log.splitlines() if "download is disabled" in line]
        require(report["status"] == "failed" and any("rattlestack_core" in line for line in refused),
                "Without the bundle, the build should stop at the Core archive.\n" + log[-4000:])
        print("Without the bundle:", refused[0].strip(), flush=True)
        report, log = check("--distdir", distdir)
        require(report["status"] == "passed" and not report["goals"] and not report["proof_errors"],
                "The bundled build did not pass.\n" + log[-6000:])
        require([path.read_bytes() for path in locks] == before, "The offline build changed a lock")
    finally:
        subprocess.run([*bazel, "shutdown"], cwd=app, env=env, check=False)
    print("Built //:receiver with downloads blocked, using the bundled Core archive and the vendored reader.",
          flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-only", action="store_true", help="bundle and preview without Bazel")
    options = parser.parse_args()
    home = Path(mkdtemp(prefix="rattlestack-bundle-"))
    project, archives, pin = prepare(home)
    if not options.prepare_only:
        offline(home, project, archives, pin)
