"""Offline bundles from a locked project, with real ZIPs, a vendored tree and damaged inputs."""
from contextlib import chdir, redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import rattle_add as add
import rattle_check as check
import rattle_init as init
import rattle_stack as stack
from test_multiple import hosted, snapshot
from test_preview import release

CORE_ZIP = "rattlestack-core-" + init.CORE_VERSION + ".zip"


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        for name in ("subprocess.Popen", "rattle_stack.build_opener", "socket.socket.connect", "os.system"):
            blocked = self.enterContext(patch(name, side_effect=AssertionError(name)))
            self.addCleanup(blocked.assert_not_called)
        self.catalog, self.zip = release("hosted", "1.2.0", "pub fn old() {}", remote=True)
        self.downloads = Path("downloads")
        self.downloads.mkdir()
        shutil.copy(self.zip, self.downloads)

    def quiet(self, tool, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(tool.main(list(map(str, args))), 0, args)

    def project(self, name, *core, catalog=None, libraries=("wire",)):
        self.quiet(init, name, *(arg for key in core for arg in ("--with", key)))
        if catalog is not None:
            self.quiet(add, "--project", name, "--catalog", catalog, "--apply", *libraries)
        return Path(name)

    def bundle(self, *args, code=0, project="app", text=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = stack.main(["bundle", "--project", project, *map(str, args), *([] if text else ["--json"])])
        self.assertEqual(status, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue() if text else json.loads(out.getvalue())

    def test_writes_exact_archive_notices_and_manifest_without_touching_the_project(self):
        root = self.project("app", catalog=self.catalog)
        before = snapshot(root, times=True)
        checked = self.bundle("--archives", self.downloads)
        self.assertEqual((checked["status"], checked["out"], checked["problems"]), ("checked", None, []))
        self.assertFalse(Path("offline").exists())
        report = self.bundle("--archives", self.downloads, "--out", "offline")
        self.assertEqual((report["status"], report["out"], report["archives"]), ("written", "offline", 1))
        row, = report["packages"]
        payload = self.zip.read_bytes()
        self.assertEqual((row["module"], row["version"], row["source"], row["file"]),
                         ("sample_data", "1.2.0", "archive", self.zip.name))
        self.assertEqual((row["sha256"], row["size"], row["inspected"]),
                         (sha256(payload).hexdigest(), len(payload), True))
        self.assertEqual((row["direct"], row["closure"]), (["wire"], ["wire"]))
        self.assertEqual([item["path"] for item in row["notices"]], ["LICENSE", "NOTICE"])
        written = snapshot(Path("offline"))
        files = {name for name, data in written.items() if data is not None}
        self.assertEqual(files, {"bundle.json", "distdir/" + self.zip.name,
                                 "licenses/sample_data-1.2.0/LICENSE", "licenses/sample_data-1.2.0/NOTICE"})
        self.assertEqual(written["distdir/" + self.zip.name], payload)
        for item in row["notices"]:
            data = written["licenses/sample_data-1.2.0/" + item["path"]]
            self.assertEqual(sha256(data).hexdigest(), item["sha256"])
        manifest = json.loads(written["bundle.json"])
        self.assertEqual(manifest, {key: report[key] for key in manifest})
        self.assertEqual(manifest["schema"], "rattle-bundle/1")
        self.assertEqual(manifest["lock_sha256"], sha256((root / "rattle.lock").read_bytes()).hexdigest())
        self.assertNotIn("out", manifest)
        self.assertEqual(before, snapshot(root, times=True))
        kept = snapshot(Path("offline"), times=True)
        self.assertIn("already exists", self.bundle("--archives", self.downloads, "--out", "offline", code=2)["error"])
        self.assertEqual(kept, snapshot(Path("offline"), times=True))
        text = self.bundle("--archives", self.downloads, "--out", "second", text=True)
        self.assertIn("rattle-stack check --locked --distdir", text)
        self.assertEqual(snapshot(Path("second")), written)

    def test_missing_or_changed_archive_names_the_module_version_and_writes_nothing(self):
        self.project("app", "binary", catalog=self.catalog)
        report = self.bundle("--archives", self.downloads, "--out", "offline", code=2)
        problem, = report["problems"]
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual((problem["module"], problem["version"], problem["file"], problem["problem"]),
                         ("rattlestack_core", init.CORE_VERSION, CORE_ZIP, "missing"))
        self.assertTrue(problem["url"].endswith("/" + CORE_ZIP))
        self.assertFalse(Path("offline").exists())
        text = self.bundle("--archives", self.downloads, "--out", "offline", code=2, text=True)
        self.assertIn(f"Missing {CORE_ZIP} for rattlestack_core {init.CORE_VERSION}.", text)
        self.assertIn("No bundle was written.", text)

        (self.downloads / CORE_ZIP).write_bytes(b"not the release")
        (self.downloads / self.zip.name).write_bytes(self.zip.read_bytes() + b"\0")
        report = self.bundle("--archives", self.downloads, "--out", "offline", code=2)
        self.assertEqual([(p["module"], p["problem"]) for p in report["problems"]],
                         [("rattlestack_core", "changed"), ("sample_data", "changed")])
        core = report["problems"][0]
        self.assertEqual(core["found"], sha256(b"not the release").hexdigest())
        self.assertEqual(core["expected"], report["packages"][0]["sha256"])
        self.assertFalse(Path("offline").exists())
        text = self.bundle("--archives", self.downloads, code=2, text=True)
        self.assertIn(f"{self.zip.name} does not match the pin for sample_data 1.2.0.", text)

    def test_vendored_tree_is_checked_against_the_lock_and_its_notices_are_listed(self):
        local, _ = release("local", "1.0.0", "pub fn old() {}")
        root = self.project("app", catalog=local)
        empty = Path("none")
        empty.mkdir()
        report = self.bundle("--archives", empty, "--out", "offline")
        row, = report["packages"]
        self.assertEqual((row["source"], row["path"], row["files"], report["archives"]),
                         ("vendored", "vendor/sample_data-1.0.0", 9, 0))
        self.assertEqual([item["path"] for item in row["notices"]], ["LICENSE", "NOTICE"])
        written = snapshot(Path("offline"))
        self.assertEqual(written["licenses/sample_data-1.0.0/NOTICE"],
                         (root / "vendor/sample_data-1.0.0/NOTICE").read_bytes())
        self.assertIsNone(written["distdir"])
        with (root / "vendor/sample_data-1.0.0/codec/wire/src/lib.rt").open("ab") as stream:
            stream.write(b"// edited\n")
        failure = self.bundle("--archives", empty, "--out", "again", code=2)
        self.assertIn("Changed vendored file sample_data-1.0.0/codec/wire/src/lib.rt", failure["error"])
        self.assertFalse(Path("again").exists())

    def test_other_archive_formats_are_pinned_by_digest_only(self):
        payload = b"opaque source release"
        spec = hosted("tarred", url="https://example.org/v2.0.0/tarred-2.0.0.tar.gz",
                      sha256=sha256(payload).hexdigest())
        Path("tarred.json").write_text(json.dumps(spec))
        self.project("app", catalog=Path("tarred.json"), libraries=("frames",))
        (self.downloads / "tarred-2.0.0.tar.gz").write_bytes(payload)
        report = self.bundle("--archives", self.downloads, "--out", "offline")
        row, = report["packages"]
        self.assertEqual((row["inspected"], row["notices"], row["closure"]), (False, None, ["base", "frames"]))
        self.assertEqual(Path("offline/distdir/tarred-2.0.0.tar.gz").read_bytes(), payload)
        self.assertFalse(Path("offline/licenses").exists())
        self.assertIn("digest only", self.bundle("--archives", self.downloads, text=True))

    def test_two_modules_cannot_share_one_archive_name(self):
        for module in ("one", "two"):
            spec = hosted(module, url=f"https://example.org/{module}/v2.0.0/source.zip")
            for item in spec["libraries"].values():
                item["crate"] = f"{module}_{item['crate']}"
                item["label"] = item["label"].rsplit(":", 1)[0] + ":" + item["crate"]
                item.pop("symbol", None)
            Path(module + ".json").write_text(json.dumps(spec))
        self.project("app", catalog=Path("one.json"), libraries=("base",))
        self.quiet(add, "--project", "app", "--catalog", "two.json", "--apply", "two:base")
        error = self.bundle("--archives", self.downloads, code=2)["error"]
        self.assertIn("one 2.0.0 and two 2.0.0 both download a file named 'source.zip'", error)

    def test_refuses_unsafe_folders_repeated_flags_and_a_pinned_zip_with_a_bad_layout(self):
        self.project("app", catalog=self.catalog)
        Path("link").symlink_to(self.downloads, target_is_directory=True)
        for args, message in ((("--archives", "link"), "real directory"),
                              (("--archives", "absent"), "real directory"),
                              ((), "Provide --archives"),
                              (("--archives", self.downloads, "--archives", self.downloads), "Use --archives once"),
                              (("--archives", self.downloads, "--out", "a", "--out", "b"), "Use --out once"),
                              (("--archives", self.downloads, "--out", "absent/new"), "parent of --out")):
            with self.subTest(args=args):
                self.assertIn(message, self.bundle(*args, code=2)["error"])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(stack.main(["--index", "x.json", "bundle", "--archives", "downloads", "--json"]), 2)
        self.assertIn("Omit --index", json.loads(out.getvalue())["error"])
        # A release whose digest matches the pin but whose files are not a source module is refused.
        bad = hosted("broken", url="https://example.org/v2.0.0/broken-2.0.0.zip", sha256=sha256(b"PK").hexdigest())
        Path("broken.json").write_text(json.dumps(bad))
        self.project("second", catalog=Path("broken.json"), libraries=("base",))
        (self.downloads / "broken-2.0.0.zip").write_bytes(b"PK")
        error = self.bundle("--archives", self.downloads, "--out", "offline", code=2, project="second")["error"]
        self.assertIn("broken-2.0.0.zip for broken 2.0.0 matches its pin but is not a usable source ZIP", error)
        self.assertFalse(Path("offline").exists())

    def test_check_passes_the_archive_folder_and_download_block_to_bazel(self):
        self.project("app", catalog=self.catalog)
        self.bundle("--archives", self.downloads, "--out", "offline")
        folder = Path("offline/distdir").resolve()

        def preview(*args, code=0):
            out = io.StringIO()
            with chdir("app"), redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(check.main([*map(str, args), "--dry-run", "--json"]), code)
            return json.loads(out.getvalue())

        plain = preview()["command"]
        command = preview("--distdir", "../offline/distdir", "--no-download")["command"]
        self.assertEqual(command, [*plain[:-1], f"--distdir={folder}", "--repository_disable_download", plain[-1]])
        self.assertEqual(preview("--distdir", folder)["command"], [*plain[:-1], f"--distdir={folder}", plain[-1]])
        self.assertEqual(preview("--no-download")["command"], [*plain[:-1], "--repository_disable_download", plain[-1]])
        for args, message in ((("--distdir", "../missing"), "existing archive folder"),
                              (("--distdir", "../offline/bundle.json"), "existing archive folder"),
                              (("--distdir", folder, "--distdir", folder), "only once")):
            with self.subTest(args=args):
                report = preview(*args, code=2)
                self.assertEqual((report["status"], report["command"]), ("setup_error", []))
                self.assertIn(message, report["error"])


if __name__ == "__main__":
    unittest.main()
