"""Offline removal, closure preservation, reviewed writes and interrupted lock transitions."""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import rattle_add as add
import rattle_catalog as catalog
import rattle_init as init
import rattle_lock as lock
import rattle_pack as pack
import rattle_remove as remove
import rattle_stack as stack
from test_multiple import LOCAL, MANAGED, SAMPLE, VENDOR, WIRE, hosted, snapshot


ROOT = Path("receiver")


class RemoveTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        for name in ("subprocess.Popen", "os.system", "rattle_stack.build_opener",
                     "socket.getaddrinfo", "socket.socket.connect"):
            blocked = self.enterContext(patch(name, side_effect=AssertionError(name)))
            self.addCleanup(blocked.assert_not_called)

    def cli(self, *args, tool=stack, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = tool.main(list(map(str, args)))
        self.assertEqual(status, code, err.getvalue() or out.getvalue())
        if "--json" in args:
            self.assertEqual(err.getvalue(), "")
            return json.loads(out.getvalue())
        return out.getvalue()

    def new(self, *libraries, source=None):
        self.cli(ROOT, "--vscode", *(["--catalog", source] if source else []),
                 *(arg for name in libraries for arg in ("--with", name)), tool=init)
        for path in ("src/lib.rt", "proofs/Lib.antt", "README.md"):
            with (ROOT / path).open("ab") as f:
                f.write(b"// local changes\n")
        (ROOT / "MODULE.bazel.lock").write_bytes(b"Leave this to Bazel.\n")

    def vendor(self, *exports):
        self.cli(SAMPLE, "--out", LOCAL.parent, tool=pack)
        self.cli("--project", ROOT, "--catalog", LOCAL, "--apply", *exports, tool=add)

    def drop(self, *args, root=ROOT, code=0):
        return self.cli("remove", *args, "--project", root, "--json", code=code)

    def plan(self, name, root=ROOT):
        args = stack.make_parser().parse_args(["remove", name])
        args.project = root
        return remove.plan(args)

    def test_shared_dependency_stays_reachable_and_repeated_removal_explains_why(self):
        self.new("binary", "bytes")
        before = snapshot(ROOT, times=True)
        preview = self.drop("bytes")
        self.assertEqual(preview["status"], "dry_run")
        self.assertEqual(preview["changed_files"], ["BUILD.bazel", "rattle.lock"])
        self.assertEqual(preview["removed_label"], init.label("bytes"))
        self.assertEqual(preview["review_crate"], "stack_bytes")
        self.assertEqual(preview["pruned"], [])
        self.assertEqual(preview["direct"], ["rattlestack_core:binary"])
        self.assertEqual(preview["closure"], ["binary", "bytes"])
        self.assertEqual(preview["reachable_labels"], [init.label(k) for k in ("binary", "bytes")])
        self.assertEqual(preview["paths"], [["binary", "bytes"]])
        self.assertIn('-        "' + init.label("bytes") + '"', preview["diff"])
        with chdir(ROOT):
            human = self.cli("remove", "bytes", "--dry-run")
        for line in ("binary -> bytes", "stack_bytes::", preview["plan_sha256"], init.label("bytes")):
            self.assertIn(line, human)
        self.assertEqual(snapshot(ROOT, times=True), before)
        result = self.drop("rattlestack_core:bytes", "--apply", "--expect-plan", preview["plan_sha256"])
        self.assertEqual(result, dict(preview, status="applied"))
        current = lock.check_project(ROOT)
        self.assertEqual(current["sha256"], init.CORE_SHA256)
        self.assertEqual(current["direct"], ["binary"])
        self.assertEqual(self.cli("why", "bytes", "--project", ROOT, "--json")["paths"], preview["paths"])
        after = snapshot(ROOT, times=True)
        self.assertEqual(set(after), set(before))
        self.assertEqual([k for k in sorted(before) if after[k] != before[k]], preview["changed_files"])
        error = self.drop("bytes", "--apply", code=2)
        self.assertIn("binary -> bytes", error["error"])
        self.assertEqual(snapshot(ROOT, times=True), after)

    def test_transitive_paths_for_all_remaining_direct_exports(self):
        self.new("frames", "binary", "bytes")
        self.assertEqual(self.drop("bytes", "--apply")["paths"],
                         [["binary", "bytes"], ["frames", "binary", "bytes"]])
        self.assertEqual(self.drop("binary", "--apply")["paths"], [["frames", "binary"]])
        self.assertIn("frames -> binary -> bytes", self.drop("bytes", code=2)["error"])
        self.assertEqual(lock.check_project(ROOT)["closure"], ["binary", "bytes", "frames"])

    def test_only_unreachable_children_are_pruned_from_a_shared_graph(self):
        data = hosted()
        libraries = data["libraries"]
        libraries["extra"] = {"crate": "helper", "label": "@other//:helper", "uses": []}
        libraries["frames"]["uses"].append("extra")
        libraries["unused"]["uses"] = ["base"]
        source = Path("shared.json")
        source.write_text(json.dumps(data))
        self.new("frames", "unused", source=source)
        result = self.drop("frames", "--apply")
        self.assertEqual(result["pruned"], ["extra", "frames"])
        self.assertEqual(result["closure"], ["base", "unused"])
        self.assertEqual(lock.check_project(ROOT, source)["direct"], ["unused"])
        self.assertEqual(self.cli("why", "base", "--project", ROOT, "--json")["paths"], [["unused", "base"]])

    def test_last_direct_selection_restores_empty_lock_and_preserves_sources(self):
        self.new("binary")
        before = snapshot(ROOT, times=True)
        report = self.drop("binary", "--apply")
        self.assertEqual(report["pruned"], ["binary", "bytes"])
        self.assertEqual(report["direct"], [])
        self.assertEqual(report["closure"], [])
        self.assertEqual((ROOT / "rattle.lock").read_text(), init._lock_text(ROOT.name, ()))
        self.assertIsNone(lock.check_project(ROOT)["module"])
        after = snapshot(ROOT, times=True)
        self.assertEqual(set(after), set(before))
        self.assertEqual({k for k in before if after[k] != before[k]}, set(MANAGED))
        self.assertIn("locked graph", self.drop("binary", "--apply", code=2)["error"])
        self.assertEqual(snapshot(ROOT, times=True), after)

    def test_vendor_inventory_survives_partial_and_last_local_removal(self):
        self.new("binary")
        original = snapshot(ROOT)
        self.vendor("wire", "text")
        (ROOT / ".gitattributes").write_text("# user rule\nvendor/** -text\n")
        before = snapshot(ROOT, times=True)
        result = self.drop("wire", "--apply")
        self.assertEqual(result["removed_label"], WIRE)
        self.assertEqual(result["closure"], ["text"])
        self.assertEqual(result["pruned"], ["wire"])
        inventory = json.loads(LOCAL.read_bytes())["files"]
        self.assertEqual(lock.check_project(ROOT, LOCAL)["vendored_files"], len(inventory))
        report = self.drop("sample_data:text", "--apply")
        self.assertEqual(report["retained_vendor"], VENDOR.as_posix())
        self.assertEqual(lock.check_project(ROOT)["direct"], ["binary"])
        after = snapshot(ROOT, times=True)
        self.assertEqual(set(after), set(before))
        for name in after:
            if name in MANAGED:
                self.assertEqual(after[name][0], original[name], name)
            else:
                self.assertEqual(after[name], before[name], name)

    def test_mixed_to_one_local_pin_then_empty_keeps_every_vendor_byte(self):
        self.new("binary")
        self.vendor("wire")
        tree = snapshot(ROOT / VENDOR, times=True)
        previous = json.loads((ROOT / "rattle.lock").read_bytes())
        local = next(p for p in previous["packages"] if p["module"] == "sample_data")
        self.drop("binary", "--apply")
        single = json.loads((ROOT / "rattle.lock").read_bytes())
        self.assertEqual(single["schema"], "rattle-lock/1")
        self.assertEqual(single["package"], local)
        self.assertEqual(lock.check_project(ROOT, LOCAL)["direct"], ["wire"])
        self.drop("wire", "--apply")
        self.assertIsNone(lock.check_project(ROOT)["module"])
        self.assertEqual(tree, snapshot(ROOT / VENDOR, times=True))

    def test_readd_uses_only_a_complete_unchanged_retained_tree(self):
        self.new("binary")
        self.vendor("wire")
        original = snapshot(ROOT)
        tree = snapshot(ROOT / VENDOR, times=True)
        self.drop("wire", "--apply")
        args = ("--catalog", LOCAL, "--project", ROOT, "wire", "--json")
        before = snapshot(ROOT, times=True)
        plan = self.cli(*args, "--dry-run", tool=add)
        self.assertEqual(plan["changed_files"], list(MANAGED))
        self.assertEqual(before, snapshot(ROOT, times=True))
        result = self.cli(*args, "--apply", tool=add)
        self.assertEqual(result, dict(plan, status="applied"))
        self.assertEqual(original, snapshot(ROOT))
        self.assertEqual(tree, snapshot(ROOT / VENDOR, times=True))
        lock.check_project(ROOT, LOCAL)

        self.drop("wire", "--apply")
        # Even a local edit to an unselected export must block the entire reattachment.
        (ROOT / VENDOR / "codec/text/src/lib.rt").write_text("// local work\n")
        modified = snapshot(ROOT, times=True)
        for mode in ("--dry-run", "--apply"):
            self.assertIn("error", self.cli(*args, mode, tool=add, code=2))
            self.assertEqual(modified, snapshot(ROOT, times=True))
        self.assertEqual(lock.check_project(ROOT)["direct"], ["binary"])

    def test_historical_core_never_replaced_by_bundled_release(self):
        old = Path("old.json")
        old.write_text(json.dumps(dict(catalog._reviewed_core("0.1.0"), module="rattlestack_core",
                                       version="0.1.0", schema="rattlestack-core/1")))
        self.new("bytes", "binary", source=old)
        self.drop("bytes", "--apply")
        remaining = lock.check_project(ROOT, old)
        self.assertEqual(remaining["version"], "0.1.0")
        self.assertEqual(remaining["closure"], ["binary", "bytes"])

    def test_ambiguous_name_needs_a_module_even_when_other_export_is_indirect(self):
        self.new("binary")
        data = hosted()
        data["libraries"]["bytes"] = data["libraries"].pop("frames")
        source = Path("collision.json")
        source.write_text(json.dumps(data))
        self.cli("--project", ROOT, "--catalog", source, "--apply", "other:bytes", tool=add)
        before = snapshot(ROOT, times=True)
        message = self.drop("bytes", "--apply", code=2)["error"]
        for option in ("rattlestack_core:bytes", "other:bytes"):
            self.assertIn(option, message)
        self.assertIn("binary -> bytes", self.drop("rattlestack_core:bytes", code=2)["error"])
        self.assertEqual(before, snapshot(ROOT, times=True))
        edit = self.plan("other:bytes")
        self.assertEqual(self.drop("other:bytes", "--apply")["pruned"], ["base", "bytes"])
        (ROOT / lock.PENDING).write_text(edit.receipt, newline="")
        self.drop("bytes", "--apply", code=2)
        self.assertTrue(self.drop("other:bytes", "--apply")["already_committed"])
        self.assertEqual(lock.check_project(ROOT)["direct"], ["binary"])

    def test_selector_options_and_stale_plan_refused_before_writes(self):
        self.new("binary", "bytes")
        token = self.drop("bytes")["plan_sha256"]
        self.cli("--project", ROOT, "--apply", "math", tool=add)
        before = snapshot(ROOT, times=True)
        for args in (("bytes", "--expect-plan", token), ("binary", "--expect-plan", token),
                     ("bytes", "--expect-plan", "123"),
                     ("bytes", "--expect-plan", "a" * 64, "--expect-plan", token),
                     ("absent",), (":bytes",), ("wrong:bytes",), ("other:core:bytes",),
                     ("bytes", "--project", ROOT)):
            with self.subTest(args=args):
                self.assertIn("error", self.drop(*args, "--apply", code=2))
        self.cli("--index", "missing", "remove", "bytes", "--project", ROOT, "--apply", "--json", code=2)
        self.assertEqual(before, snapshot(ROOT, times=True))

    def test_generated_file_edits_and_changed_vendor_block_removal(self):
        self.new("binary")
        self.vendor("wire")
        for i, name in enumerate((*MANAGED, VENDOR / "NOTICE")):
            root = Path(f"edited {i}")
            shutil.copytree(ROOT, root)
            with (root / name).open("ab") as f:
                f.write(b"\n")
            before = snapshot(root, times=True)
            self.drop("wire", "--apply", root=root, code=2)
            self.assertEqual(before, snapshot(root, times=True))

    @unittest.skipUnless(os.name == "posix", "POSIX links")
    def test_symlinked_root_or_hardlinked_metadata_never_edited(self):
        self.new("binary")
        Path("linked").symlink_to(ROOT)
        self.drop("binary", "--apply", root="linked", code=2)
        os.link(ROOT / "rattle.lock", "second-link")
        before = snapshot(ROOT, times=True)
        self.drop("binary", "--apply", code=2)
        self.assertEqual(before, snapshot(ROOT, times=True))

    def test_preserve_line_endings_and_permissions(self):
        self.new("binary")
        for name in MANAGED:
            path = ROOT / name
            path.write_bytes(path.read_text().replace("\n", "\r\n").encode())
            path.chmod(0o640)
        self.drop("binary", "--apply")
        for name in MANAGED:
            data = (ROOT / name).read_bytes()
            self.assertIn(b"\r\n", data)
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
            if os.name == "posix":
                self.assertEqual((ROOT / name).stat().st_mode & 0o777, 0o640)
        lock.check_project(ROOT)

    def test_stale_in_memory_edit_rechecks_metadata_and_removed_vendor(self):
        self.new("binary")
        self.vendor("wire")
        for i, name in enumerate(("BUILD.bazel", VENDOR / "NOTICE")):
            root = Path(f"race{i}")
            shutil.copytree(ROOT, root)
            edit = self.plan("wire", root)
            (root / name).write_text("my edits\n")
            before = snapshot(root, times=True)
            with self.assertRaises(ValueError):
                edit.apply()
            self.assertEqual(snapshot(root, times=True), before)

    def test_all_write_failures_restore_metadata_and_leave_no_receipt(self):
        self.new("binary")
        self.vendor("wire")
        before = snapshot(ROOT)
        update = add._update
        for point in (lock.PENDING, *MANAGED):
            def fail(path, old, new):
                if path.name == point:
                    raise OSError("no space for " + point)
                update(path, old, new)
            with self.subTest(point=point), patch.object(add, "_update", side_effect=fail):
                self.assertIn(point, self.drop("wire", "--apply", code=2)["error"])
                self.assertEqual(snapshot(ROOT), before)
                lock.check_project(ROOT)
        self.assertEqual(self.drop("wire", "--apply")["status"], "applied")

    def test_failed_rollback_retains_receipt_until_exact_retry(self):
        self.new("binary")
        expected = self.drop("binary")["plan_sha256"]
        write = add._update
        def failed_disk(path, old, new):
            if path.name == "rattle.lock" or (path.name == "BUILD.bazel" and "deps =" in new):
                raise OSError("injected interrupted write")
            write(path, old, new)
        with patch.object(add, "_update", side_effect=failed_disk):
            self.drop("binary", "--apply", code=2)
        self.assertTrue((ROOT / lock.PENDING).is_file())
        with self.assertRaisesRegex(ValueError, "Unfinished"):
            lock.check_project(ROOT)
        report = self.drop("binary", "--expect-plan", expected, "--apply")
        self.assertTrue(report["resuming"])
        self.assertEqual(lock.check_project(ROOT)["direct"], [])

    def test_crash_at_each_commit_boundary_requires_same_request_and_plan(self):
        self.new("binary")
        self.vendor("wire")
        for count in range(4):
            root = Path(f"interrupted{count}")
            shutil.copytree(ROOT, root)
            edit = self.plan("wire", root)
            receipt = root / lock.PENDING
            receipt.write_text(edit.receipt, newline="")
            for name in edit.changes()[:count]:
                (root / name).write_text(edit.after[name], newline="")
            with self.subTest(count=count):
                before = snapshot(root, times=True)
                self.drop("binary", "--apply", root=root, code=2)
                self.drop("wire", "--expect-plan", "f" * 64, "--apply", root=root, code=2)
                self.cli("--project", root, "--apply", "math", "--json", tool=add, code=2)
                preview = self.drop("wire", "--expect-plan", edit.token, root=root)
                self.assertTrue(preview["resuming"])
                self.assertEqual(preview["already_committed"], count == 3)
                self.assertEqual(preview["changed_files"], edit.changes()[count:])
                self.assertEqual(snapshot(root, times=True), before)
                applied = self.drop("wire", "--apply", "--expect-plan", edit.token, root=root)
                self.assertEqual(applied, dict(preview, status="applied"))
                self.assertFalse(receipt.exists())
                self.assertEqual(lock.check_project(root)["direct"], ["binary"])

    def test_foreign_malformed_or_stale_receipt_is_never_retired(self):
        self.new("bytes", "binary")
        edit = self.plan("bytes")
        for i, text in enumerate((edit.receipt.replace("rattle-remove", "rattle-add"),
                                  "rattle-remove/1 " + "a:" * 10_000,
                                  edit.receipt.replace(edit.token, "0" * 64), "", edit.receipt.rstrip())):
            root = Path(f"foreign{i}")
            shutil.copytree(ROOT, root)
            (root / lock.PENDING).write_text(text, newline="")
            before = snapshot(root, times=True)
            self.drop("bytes", "--apply", root=root, code=2)
            self.assertEqual(before, snapshot(root, times=True))

    def test_committed_receipt_for_an_indirect_export_cannot_confirm_a_different_lock(self):
        self.new("binary", "bytes")
        edit = self.plan("bytes")
        edit.apply()
        receipt = ROOT / lock.PENDING
        receipt.write_text(edit.receipt, newline="")
        report = self.drop("bytes", "--expect-plan", edit.token, "--apply")
        self.assertTrue(report["already_committed"])
        self.assertEqual(report["paths"], [["binary", "bytes"]])
        self.cli("--project", ROOT, "--apply", "math", tool=add)
        receipt.write_text(edit.receipt, newline="")
        before = snapshot(ROOT, times=True)
        self.drop("bytes", "--expect-plan", edit.token, "--apply", code=2)
        self.assertEqual(snapshot(ROOT, times=True), before)


if __name__ == "__main__":
    unittest.main()
