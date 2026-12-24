"""Version changes with an untouched caller and multiple independent package locks."""
from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import tempfile

import rattle_add as add
import rattle_init as init
import rattle_lock as lock
import rattle_stack as stack
from test_preview import release, mirror
from test_multiple import snapshot


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        for name in ("subprocess.Popen", "rattle_stack.build_opener", "socket.socket.connect"):
            self.enterContext(patch(name, side_effect=AssertionError(name)))
        self.old, self.zip1 = release("original", "1.2.0", "pub fn old() {}")
        self.new, self.zip2 = release("revision", "1.10.0", "pub fn new() {}")
        self.root = Path("sender")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(init.main(["sender", "--with", "binary"]), 0)
            self.assertEqual(add.main(["--project", "sender", "--catalog", str(self.old),
                                       "--apply", "wire", "text"]), 0)
        (self.root / "src/lib.rt").write_text("// My existing caller\n")
        (self.root / "proofs/Lib.antt").write_text("-- Changes since the last build\n")
        (self.root / "MODULE.bazel.lock").write_text("Leave this file to Bazel.\n")

    def cli(self, *args, code=0, project="sender", index=None):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            status = stack.main([*(["--index", str(index)] if index else []), *map(str, args),
                                 "--project", project, "--json"])
        self.assertEqual(status, code, out.getvalue())
        return json.loads(out.getvalue())

    def test_dry_run_apply_and_return_to_old_version(self):
        before = snapshot(self.root, times=True)
        plan = self.cli("upgrade", "--catalog", self.new)
        self.assertEqual(plan["status"], "dry_run")
        self.assertEqual(plan["direct"], ["text", "wire"])
        self.assertEqual(plan["previous_version"], "1.2.0")
        self.assertEqual(plan["version"], "1.10.0")
        self.assertEqual(before, snapshot(self.root, times=True))
        change = self.cli("upgrade", "--catalog", self.new, "--expect-sha256", plan["sha256"],
                          "--expect-plan", plan["plan_sha256"], "--apply")
        self.assertEqual(change, dict(plan, status="applied"))
        self.assertTrue(change["sha256_checked"])
        self.assertTrue(lock.check_project(self.root, self.new)["catalog_compared"])
        after = snapshot(self.root, times=True)
        for name, value in before.items():
            if name not in ("rattle.lock", "MODULE.bazel", "vendor"):
                self.assertEqual(after[name], value, name)
        repeated = self.cli("upgrade", "--catalog", self.new, "--apply")
        self.assertEqual(repeated["status"], "unchanged")
        self.assertEqual(after, snapshot(self.root, times=True))
        result = self.cli("rollback", "--catalog", self.old, "--apply")
        self.assertEqual(result["version"], "1.2.0")
        restored = snapshot(self.root)
        self.assertEqual({k: restored[k] for k in before}, {k: v[0] for k, v in before.items()})
        self.assertIn("vendor/sample_data-1.10.0/MODULE.bazel", restored)
        self.assertTrue(lock.check_project(self.root, self.old)["catalog_compared"])
        self.assertEqual(self.cli("upgrade", "--catalog", self.new, "--apply")["status"], "applied")

    def test_malformed_pins_or_wrong_direction_do_not_edit(self):
        start = snapshot(self.root, times=True)
        for args in (("rollback", "--catalog", self.new), ("upgrade", "core-binary"),
                     ("upgrade", "--catalog", self.new, "--catalog", self.new),
                     ("upgrade", "--catalog", self.new, "--archive", self.zip2),
                     ("upgrade", "--catalog", self.new, "--expect-sha256", "a" * 64),
                     ("upgrade", "sample-wire@1.10.0", "--catalog", self.new)):
            with self.subTest(args=args):
                self.cli(*args, "--apply", code=2)
                self.assertEqual(start, snapshot(self.root, times=True))
        self.zip2.write_bytes(b"changed")
        self.cli("upgrade", "--catalog", self.new, "--apply", code=2)
        self.assertEqual(start, snapshot(self.root, times=True))

    def test_dropping_an_unmentioned_direct_dependency_is_blocked(self):
        data = json.loads(self.new.read_bytes())
        data["libraries"].pop("text")
        self.new.write_text(json.dumps(data))
        before = snapshot(self.root)
        self.assertIn("drops direct", self.cli("upgrade", "--catalog", self.new, "--apply", code=2)["error"])
        self.assertEqual(before, snapshot(self.root))

    def test_rollback_never_reuses_a_modified_tree(self):
        self.cli("upgrade", "--catalog", self.new, "--apply")
        (self.root / "vendor/sample_data-1.2.0/NOTICE").write_bytes(b"user additions")
        before = snapshot(self.root, times=True)
        self.cli("rollback", "--catalog", self.old, "--apply", code=2)
        self.assertEqual(before, snapshot(self.root, times=True))

    def test_decline_to_overwrite_hand_edited_build_inputs(self):
        (self.root / "BUILD.bazel").write_text("# customized\n")
        before = snapshot(self.root)
        self.cli("upgrade", "--catalog", self.new, "--apply", code=2)
        self.assertEqual(before, snapshot(self.root))

    def test_changed_same_version_is_rejected(self):
        replaced, _ = release("conflict", "1.2.0", "pub fn replaced() {}")
        self.assertIn("same version", self.cli("upgrade", "--catalog", replaced, "--apply", code=2)["error"])

    def test_failed_lock_update_restores_both_release_and_previous_metadata(self):
        original = snapshot(self.root)
        write = add._update
        def fail(path, before, after):
            if path.name == "rattle.lock":
                raise OSError("simulated interrupted write")
            write(path, before, after)
        with patch.object(add, "_update", side_effect=fail):
            self.cli("upgrade", "--catalog", self.new, "--apply", code=2)
        self.assertEqual(snapshot(self.root), original)
        self.assertEqual(self.cli("upgrade", "--catalog", self.new, "--apply")["status"], "applied")

    def test_interrupted_change_requires_same_operation_and_target(self):
        import rattle_upgrade
        args = stack.make_parser().parse_args(["upgrade", "--catalog", str(self.new)])
        args.project = self.root
        edit, _, _, _ = rattle_upgrade.plan(args)
        (self.root / lock.PENDING).write_text(edit.receipt, newline="")
        (self.root / "MODULE.bazel").write_text(edit.after["MODULE.bazel"], newline="")
        with self.assertRaisesRegex(ValueError, "Unfinished"):
            lock.check_project(self.root)
        self.cli("rollback", "--catalog", self.old, "--apply", code=2)
        result = self.cli("upgrade", "--catalog", self.new, "--apply")
        self.assertTrue(result["resuming"])
        self.assertTrue(lock.check_project(self.root, self.new)["catalog_compared"])

    def test_registry_requires_exact_version_and_existing_source(self):
        old, first = release("host1", "1.1.0", "pub fn before() {}", remote=True)
        new, second = release("host2", "2.0.0", "pub fn after() {}", remote=True)
        index = mirror(old, new)
        with redirect_stdout(io.StringIO()):
            init.main(["web", "--catalog", str(old), "--with", "wire"])
        initial = snapshot(Path("web"))
        self.cli("upgrade", "sample-wire", "--apply", code=2, index=index, project="web")
        self.cli("upgrade", "--catalog", new, "--apply", code=2, project="web")
        self.cli("upgrade", "--catalog", new, "--archive", first, "--apply", code=2, project="web")
        self.assertEqual(snapshot(Path("web")), initial)
        result = self.cli("upgrade", "sample-wire@2.0.0", "--apply", index=index, project="web")
        self.assertFalse(result["sha256_checked"])
        self.assertEqual(lock.check_project(Path("web"))["version"], "2.0.0")
        self.cli("rollback", "sample-wire@1.1.0", "--apply", index=index, project="web")
        self.assertEqual(snapshot(Path("web")), initial)
        report = self.cli("upgrade", "--catalog", new, "--archive", second, "--apply", project="web")
        self.assertTrue(report["sha256_checked"])
        self.assertEqual(lock.check_project(Path("web"))["version"], "2.0.0")

    def test_interruption_after_lock_commit_can_retire_a_matching_receipt(self):
        import rattle_upgrade
        args = stack.make_parser().parse_args(["upgrade", "--catalog", str(self.new)])
        args.project = self.root
        edit, _, _, token = rattle_upgrade.plan(args)
        edit.apply()
        receipt = self.root / lock.PENDING
        receipt.write_text(edit.receipt, newline="")
        result = self.cli("upgrade", "--catalog", self.new, "--expect-plan", token, "--apply")
        self.assertTrue(result["resuming"])
        self.assertEqual(result["changed_files"], [])
        self.assertFalse(receipt.exists())
        lock.check_project(self.root, self.new)

    def test_plan_binds_metadata_unchanged_archive_and_publisher_identity(self):
        data = json.loads(self.new.read_bytes())
        initial = snapshot(self.root)
        result = self.cli("upgrade", "--catalog", self.new)
        data["libraries"]["wire"]["uses"] = ["text"]
        self.new.write_text(json.dumps(data))
        changed = self.cli("upgrade", "--catalog", self.new, "--apply",
                           "--expect-plan", result["plan_sha256"], code=2)
        self.assertIn("plan changed", changed["error"])
        self.assertEqual(initial, snapshot(self.root))
        import rattle_upgrade
        self.assertNotEqual(rattle_upgrade._publisher("https://GitHub.com/a/b/releases/download/v1/archive.zip"),
                            rattle_upgrade._publisher("https://GitHub.com/other/b/releases/download/v1/archive.zip"))
        self.assertEqual(rattle_upgrade._publisher("https://EXAMPLE.org/v1.0.0/archive.zip"),
                         ("example.org", None, None))

    def test_registry_rejects_withdrawn_and_changed_pins(self):
        old, _ = release("a", "1.1.0", "pub fn before() {}", remote=True)
        new, _ = release("b", "2.0.0", "pub fn after() {}", remote=True)
        index = mirror(old, new)
        with redirect_stdout(io.StringIO()):
            init.main(["web", "--catalog", str(old), "--with", "wire"])
        a = json.loads(index.read_bytes())
        a["modules"]["sample_data"]["yanked"]["2.0.0"] = "withdrawn"
        index.write_text(json.dumps(a))
        self.assertIn("withdrawn", self.cli("upgrade", "sample-wire@2.0.0", "--apply", code=2,
                                             index=index, project="web")["error"])
        a["modules"]["sample_data"]["yanked"] = {}
        a["modules"]["sample_data"]["versions"]["1.1.0"]["catalog_sha256"] = "0" * 64
        index.write_text(json.dumps(a))
        self.assertIn("checksum", self.cli("upgrade", "sample-wire@2.0.0", "--apply", code=2,
                                            index=index, project="web")["error"])
        self.assertEqual(lock.check_project(Path("web"))["version"], "1.1.0")


if __name__ == "__main__":
    unittest.main()
