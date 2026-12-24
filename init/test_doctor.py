"""Offline doctor tests. Synthetic hosts and in-memory projects only."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import rattle_doctor as doctor
import rattle_init
import rattle_lock
import rattle_stack


PRIVATE = "private-project-marker"
ROOT = Path(__file__).resolve().parent
HOME = ROOT / PRIVATE / "toolchain"


def entry(mode=stat.S_IFREG, links=1, attributes=0, size=100):
    return SimpleNamespace(st_mode=mode, st_nlink=links, st_file_attributes=attributes, st_size=size)


def parser():
    cli = argparse.ArgumentParser()
    cli.add_argument("--index")
    doctor.register(cli.add_subparsers(dest="action", required=True))
    return cli


class HostTests(unittest.TestCase):
    def setUp(self):
        self.cli = parser()
        self.enterContext(patch.object(subprocess, "Popen", side_effect=AssertionError("launched a binary")))
        self.enterContext(patch.object(os, "system", side_effect=AssertionError("launched a shell")))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("requested a network")))
        self.host = self.enterContext(patch.object(doctor, "_host", return_value=("Linux", "x86_64", (3, 12, 4))))
        self.cpu = self.enterContext(patch.object(doctor, "_avx2", return_value=True))
        self.tools = {"bazel": str(HOME / "bazel"), "gcc": str(HOME / "gcc")}
        self.which = self.enterContext(patch.object(doctor.shutil, "which", side_effect=self.tools.get))
        self.home = self.enterContext(patch.object(os, "getenv", return_value=str(HOME)))
        self.modules = {HOME / "rattle/MODULE.bazel", HOME / "rattle/build/rattle"}
        self.file = self.enterContext(patch.object(Path, "is_file", autospec=True,
                                                   side_effect=self.modules.__contains__))
        self.access = self.enterContext(patch.object(os, "access", return_value=True))

    def invoke(self, *options, expected=0, text=False):
        args = self.cli.parse_args(["doctor", *options, *([] if text else ["--json"])])
        out, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(error):
            code = doctor.run(args)
        self.assertEqual(code, expected, out.getvalue() + error.getvalue())
        self.assertNotIn(PRIVATE, out.getvalue() + error.getvalue())
        self.assertNotIn(str(ROOT), out.getvalue() + error.getvalue())
        if text:
            return out.getvalue() + error.getvalue()
        self.assertEqual(error.getvalue(), "")
        report = json.loads(out.getvalue())
        self.assertEqual(report["schema"], "rattle-stack-doctor/1")
        self.assertEqual(report["exit_code"], code)
        return report

    def statuses(self, *options, expected=0):
        report = self.invoke(*options, expected=expected)
        return {c["id"]: c["status"] for c in report["checks"]}

    def test_native_prerequisites_do_not_launch_tools(self):
        report = self.invoke("--require-build")
        self.assertTrue(report["offline_ready"])
        self.assertTrue(report["native_prerequisites"])
        self.assertEqual(report["status"], "ok")
        self.assertIsNone(report["project"])
        self.assertEqual(set(call.args[0] for call in self.which.call_args_list), {"gcc", "bazel"})
        self.home.assert_called_once_with("RATTLE_HOME")
        self.access.assert_called_once_with(HOME / "rattle/build/rattle", os.X_OK)
        self.assertIn("9.3.1", self.invoke(text=True))

    def test_resource_estimates_honor_cgroup_and_preserve_readiness(self):
        gib = 1 << 30
        mount = Path("/sys/fs/cgroup")
        data = {
            Path("/proc/self/cgroup"): "0::/pool/job\n",
            Path("/proc/self/mountinfo"): "31 22 0:26 / /sys/fs/cgroup rw - cgroup2 cgroup rw\n",
            mount / "pool/job/memory.max": "max\n",
            mount / "memory.max": "max\n",
        }

        def read(path):
            if path not in data:
                raise PermissionError(str(path))
            return data[path]

        with patch.object(Path, "read_text", autospec=True, side_effect=read), \
                patch.object(doctor, "_physical_memory", return_value=32 * gib), \
                patch.dict(os.environ, {"TMPDIR": str(HOME)}), \
                patch.object(Path, "is_dir", autospec=True, return_value=True), \
                patch.object(doctor.shutil, "disk_usage", return_value=SimpleNamespace(free=12 * gib)) as usage:
            for ceiling, expected in ((str(8 * gib), 8 * gib), ("max", 32 * gib), (None, 32 * gib)):
                with self.subTest(ceiling=ceiling):
                    parent = mount / "pool/memory.max"
                    if ceiling is None:
                        del data[parent]
                    else:
                        data[parent] = ceiling
                    report = self.invoke("--require-build")
                    self.assertTrue(report["offline_ready"])
                    self.assertTrue(report["native_prerequisites"])
                    rows = {row["id"]: row for row in report["checks"]}
                    self.assertEqual(rows["memory"]["bytes"], expected)
                    self.assertEqual(rows["scratch_disk"]["bytes"], 12 * gib)
                    self.assertIn("GiB", rows["memory"]["message"])
                    usage.assert_called_with(str(HOME))

    def test_legacy_cgroup_ignores_unlimited_sentinel(self):
        mount = Path("/sys/fs/cgroup/memory")
        data = {
            Path("/proc/self/cgroup"): "7:memory:/slice/job\n",
            Path("/proc/self/mountinfo"): "31 22 0:26 /slice /sys/fs/cgroup/memory rw - cgroup cgroup rw,memory\n",
            mount / "job/memory.limit_in_bytes": str((1 << 63) - 4096),
            mount / "memory.limit_in_bytes": str(8 << 30),
        }
        with patch.object(Path, "read_text", autospec=True, side_effect=data.__getitem__):
            self.assertEqual(doctor._cgroup_memory(), 8 << 30)

    def test_unavailable_resource_estimates_do_not_block_readiness(self):
        with patch.object(doctor, "_physical_memory", return_value=None), \
                patch.object(doctor, "_cgroup_memory", return_value=None), \
                patch.object(doctor, "_scratch_free", return_value=None):
            report = self.invoke("--require-build")
            self.assertTrue(report["offline_ready"])
            self.assertTrue(report["native_prerequisites"])
            rows = {row["id"]: row for row in report["checks"]}
            for key in ("memory", "scratch_disk"):
                self.assertEqual(rows[key]["status"], "unknown")
                self.assertIsNone(rows[key]["bytes"])

    def test_never_infers_current_project(self):
        args = self.cli.parse_args(["doctor", "--json"])
        args.project = Path(".")  # Existing CLI defaults for unrelated subcommands.
        with patch.object(doctor, "_project", side_effect=AssertionError("implicit project check")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(doctor.run(args), 0)
        self.assertIsNone(json.loads(out.getvalue())["project"])

    def test_real_cli_routes_doctor_before_registry_fetches(self):
        with patch.object(rattle_stack, "read_index", side_effect=AssertionError("opened index")), \
                patch.object(rattle_stack, "fetch", side_effect=AssertionError("fetched registry")):
            for args, code in (([], 0), (["--index", PRIVATE], 2)):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(rattle_stack.main([*args, "doctor", "--json"]), code)
                report = json.loads(output.getvalue())
                self.assertEqual(report["schema"], "rattle-stack-doctor/1")
                self.assertEqual(report["exit_code"], code)
                self.assertNotIn(PRIVATE, output.getvalue())
                self.assertNotIn(str(ROOT), output.getvalue())

    def test_offline_platforms_do_not_fail_by_default(self):
        for system, cpu in (("macOS", "arm64"), ("Windows", "x86_64"), ("Linux", "arm64")):
            self.host.return_value = system, cpu, (3, 11, 0)
            with self.subTest(system=system):
                plain = self.invoke(text=True)
                self.assertIn("preview builds offline", plain)
                self.assertIn("x86-64 Linux", plain)
                self.assertIn("rattle-init --list", plain)
                self.assertFalse(self.invoke("--require-build", expected=1)["native_prerequisites"])
        self.cpu.assert_not_called()

    def test_old_python_fails_offline_checks(self):
        self.host.return_value = "Linux", "x86_64", (3, 10, 9)
        report = self.invoke(expected=1)
        self.assertFalse(report["offline_ready"])
        self.assertFalse(report["native_prerequisites"])
        self.assertEqual(report["next_commands"], [])

    def test_missing_or_unreadable_cpu_flags_do_not_pass(self):
        for result, expected in ((False, "missing"), (None, "unknown")):
            self.cpu.return_value = result
            self.assertEqual(self.statuses("--require-build", expected=1)["avx2"], expected)
            self.assertTrue(self.invoke()["offline_ready"])

    def test_missing_bazel_and_gcc_are_separate_findings(self):
        self.tools.clear()
        statuses = self.statuses("--require-build", expected=1)
        self.assertEqual((statuses["bazel"], statuses["gcc"]), ("missing", "missing"))
        self.assertIn("Bazelisk", self.invoke(text=True))

    def test_missing_relative_incomplete_and_non_executable_toolchain(self):
        for home in (None, "", "relative"):
            self.home.return_value = home
            self.assertEqual(self.statuses("--require-build", expected=1)["rattle_home"], "missing")
        self.file.assert_not_called()
        self.home.return_value = str(HOME)
        self.access.return_value = False
        self.assertIn("executable", self.invoke("--require-build", expected=1, text=True))
        self.modules.clear()
        self.assertIn("MODULE.bazel", self.invoke("--require-build", expected=1, text=True))
        self.file.side_effect = PermissionError(PRIVATE)
        self.assertEqual(self.statuses("--require-build", expected=1)["rattle_home"], "unknown")

    def test_usage_errors_are_machine_readable(self):
        for options in (("--locked",), ("--project", PRIVATE, "--project", "second")):
            report = self.invoke(*options, expected=2)
            self.assertEqual(report["status"], "usage_error")
        args = self.cli.parse_args(["--index", PRIVATE, "doctor", "--json"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(doctor.run(args), 2)
        self.assertNotIn(PRIVATE, out.getvalue())
        self.assertIn("Omit --index", json.loads(out.getvalue())["error"])

    def project(self):
        # Reuse the real generator and lock validator. Only file reads are substituted.
        contents = rattle_init._files("trial", "rattle-check", False, ("binary",))
        table = {ROOT: entry(stat.S_IFDIR), ROOT / "src": entry(stat.S_IFDIR),
                 ROOT / "proofs": entry(stat.S_IFDIR)}
        table.update({ROOT / key: entry() for key in contents})

        def metadata(path):
            if path not in table:
                raise FileNotFoundError(PRIVATE)
            return table[path]

        self.enterContext(patch.object(Path, "lstat", autospec=True, side_effect=metadata))
        self.lock = self.enterContext(patch.object(rattle_lock, "read_json",
                                                   return_value=json.loads(contents["rattle.lock"])))
        self.enterContext(patch.object(rattle_lock, "read_text", side_effect=lambda path: contents[path.name]))
        return table, contents

    def test_generated_project_and_first_build(self):
        self.project()
        report = self.invoke("--project", str(ROOT))
        self.assertEqual(report["project"], {
            "status": "ok", "layout": "generated", "direct_targets": 1,
            "vendored_files": 0, "bazel_lock": "missing",
        })
        self.assertIn("rattle-check", report["next_commands"])
        self.assertIn("first trusted build", self.invoke("--project", str(ROOT), "--locked",
                                                        expected=1, text=True))

    def test_locked_host_and_portable_locked_preview(self):
        files, _ = self.project()
        files[ROOT / "MODULE.bazel.lock"] = entry()
        options = ["--project", str(ROOT), "--locked"]
        ready = self.invoke(*options, "--require-build")
        self.assertIn("rattle-check --locked", ready["next_commands"])
        self.host.return_value = "macOS", "arm64", (3, 14, 0)
        preview = self.invoke(*options)
        self.assertIn("rattle-check --locked --dry-run", preview["next_commands"])
        self.assertNotIn("rattle-check --locked", preview["next_commands"])
        self.invoke(*options, "--require-build", expected=1)

    def test_mixed_module_lock_checks_all_local_package_members(self):
        _, contents = self.project()
        core = rattle_lock.LockedPackage.parse(self.lock.return_value["package"], ["binary"])
        files = dict.fromkeys(("LICENSE", "MODULE.bazel", "BUILD.bazel", "src/lib.rt", "proofs/Lib.antt"),
                              "a" * 64)
        example = rattle_lock.LockedPackage.parse({
            "schema": "rattle-catalog/1", "module": "sample_data", "version": "1.0.0",
            "url": "./sample_data-1.0.0.zip", "sha256": "b" * 64,
            "strip_prefix": "sample_data-1.0.0", "files": files,
            "libraries": {"wire": {"label": "@sample_data//:packet_reader",
                                    "crate": "packet_reader", "uses": []}},
        }, ["wire"])
        project = rattle_lock.Project("trial", (core, example))
        self.lock.return_value = json.loads(project.lock_text())
        contents.update(project.bazel_files())
        with patch.object(rattle_lock, "verify_vendor") as verify:
            report = self.invoke("--project", str(ROOT))
            verify.assert_called_once_with(ROOT, "sample_data", "1.0.0", files)
            self.assertEqual(report["project"]["direct_targets"], 2)
            self.assertEqual(report["project"]["vendored_files"], 5)
            self.assertNotIn("sample_data", json.dumps(report))
            verify.side_effect = ValueError("changed vendored source " + PRIVATE)
            self.assertEqual(self.statuses("--project", str(ROOT), expected=1)["rattle_lock"], "invalid")

    def test_custom_project_can_preview_but_cannot_use_locked_mode(self):
        self.project()
        with patch.object(doctor, "_entry", side_effect=lambda path, **kw:
                          "missing" if path.name in ("rattle.lock", rattle_lock.PENDING) else "ok"), \
                patch.object(rattle_lock, "check_project", side_effect=AssertionError("unexpected lock read")):
            report = self.invoke("--project", str(ROOT))
            self.assertEqual(report["project"]["layout"], "custom")
            self.assertIn("--target", report["next_commands"][0])
            self.invoke("--project", str(ROOT), "--locked", expected=1)

    def test_doctor_rejects_links_special_files_and_unfinished_edits(self):
        files, _ = self.project()
        for path, bad in (("src", entry(stat.S_IFLNK)), ("proofs/Lib.antt", entry(stat.S_IFIFO)),
                          ("MODULE.bazel", entry(links=2)), ("rattle.lock", entry(stat.S_IFLNK)),
                          ("MODULE.bazel.lock", entry(links=2)), ("MODULE.bazel.lock", entry(size=0)),
                          (rattle_lock.PENDING, entry()),
                          ("src/lib.rt", entry(attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT))):
            with self.subTest(path=path), patch.dict(files, {ROOT / path: bad}):
                self.assertEqual(self.invoke("--project", str(ROOT), expected=1)["project"]["status"],
                                 "attention")

    def test_bad_lock_and_invalid_project_never_expose_private_data(self):
        _, contents = self.project()
        contents["BUILD.bazel"] += PRIVATE
        self.assertEqual(self.statuses("--project", str(ROOT), expected=1)["rattle_lock"], "invalid")
        self.assertEqual(self.statuses("--project", str(HOME), expected=1)["project"], "invalid")
        with patch.object(rattle_lock, "check_project", side_effect=ValueError(PRIVATE)):
            self.assertIn("rattle-lock --check", self.invoke("--project", str(ROOT), text=True, expected=1))


class DetectionTests(unittest.TestCase):
    def test_kernel_flags_require_a_distinct_avx2_token_on_every_flag_line(self):
        for text, value in (("flags : avx avx2\nflags : avx2 other\n", True),
                            ("flags : avx2\nflags : avx\n", False),
                            ("flags : avx2_extra\n", False), ("model name: avx2\n", None)):
            with self.subTest(text=text), patch.object(Path, "open", return_value=io.StringIO(text)):
                self.assertIs(doctor._avx2(), value)
        with patch.object(Path, "open", side_effect=OSError(PRIVATE)):
            self.assertIsNone(doctor._avx2())

    def test_host_identity_never_reports_unknown_kernel_values(self):
        with patch.object(sys, "platform", "linux"), \
                patch.object(os, "uname", create=True, return_value=SimpleNamespace(machine=PRIVATE)):
            self.assertEqual(doctor._host()[:2], ("Linux", "other"))
        with patch.object(sys, "platform", "win32"), patch.object(sys, "version", "3.12 (AMD64)"):
            self.assertEqual(doctor._host()[:2], ("Windows", "x86_64"))
        with patch.object(sys, "platform", "darwin"), \
                patch.object(os, "uname", create=True, return_value=SimpleNamespace(machine="arm64")):
            self.assertEqual(doctor._host()[:2], ("macOS", "arm64"))

    def test_host_smoke_never_needs_an_index_or_a_program(self):
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected execution")), \
                patch("socket.create_connection", side_effect=AssertionError("unexpected network")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(doctor.run(parser().parse_args(["doctor", "--json"])), 0)
        report = json.loads(output.getvalue())
        self.assertIsNone(report["project"])
        self.assertTrue(report["offline_ready"])
        self.assertNotIn(str(ROOT), output.getvalue())
