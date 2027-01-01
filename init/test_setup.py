"""Offline checks for the public setup command. No GitHub, Bazel or containers."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import unittest
from unittest.mock import patch

import rattle_init as init
import rattle_lock
import rattle_setup as setup
import rattle_stack
from test_core import EXPECTED_USES, all_selections, expected_closure


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.sandbox / "folder with spaces"
        self.work.mkdir()
        self.enterContext(contextlib.chdir(self.work))
        for hook in ("rattle_stack.fetch", "urllib.request.OpenerDirector.open", "socket.getaddrinfo",
                     "socket.create_connection", "subprocess.Popen", "os.system"):
            self.enterContext(patch(hook, side_effect=AssertionError(f"Unexpected call to {hook}")))

    def cli(self, *args, status=0, text=False):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = rattle_stack.main(list(args))
            except SystemExit as failure:
                code = failure.code
        self.assertEqual(code, status, out.getvalue() + err.getvalue())
        if "--json" in args and not text:
            self.assertEqual(err.getvalue(), "")
            data = json.loads(out.getvalue())
            if "setup" in args or "exit_code" in data:
                self.assertEqual(data["exit_code"], status)
            return data
        if status:
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("Traceback", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def setup(self, *args, **kwargs):
        return self.cli("setup", *args, "--json", **kwargs)

    def test_json_argument_errors_do_not_start_work(self):
        schemas = {"setup": "rattle-stack-setup/1", "doctor": "rattle-stack-doctor/1",
                   "model": "rattle-model-check/1", "check": "rattle-check/1", "lock": "rattle-lock-check/1"}
        for args, detail in (
            (("--index", "--json"), "--index"),
            (("show", "--json"), "ID"),
            (("doctor", "--project", "--json"), "--project"),
            (("model", "--json"), "MACHINE.json"),
            (("setup", "app", "--unknown", "--json"), "--unknown"),
            (("setup", "app", "--with", "--json"), "--with"),
            (("setup", "app", "--json", "--workflow", "--no-workflow"), "--workflow"),
            (("add", "binary", "--apply", "--dry-run", "--json"), "--dry-run"),
            (("lock", "--project", "--json"), "--project"),
            (("pack", "--json"), "manifest"),
            (("pack", "package.json", "--list", "--out", "release", "--json"), "--out"),
            (("check", "--target", "--json"), "--target"),
        ):
            with self.subTest(args=args):
                result = self.cli(*args, status=2)
                expected = {"check": "setup_error", "doctor": "usage_error"}.get(args[0], "error")
                self.assertEqual(result["status"], expected)
                if args[0] in schemas:
                    self.assertEqual(result["schema"], schemas[args[0]])
                self.assertIn(detail, result["error"])
                self.assertEqual(list(self.work.iterdir()), [])

    def test_human_help_and_usage(self):
        for command in ("show", "setup", "lock", "pack"):
            with self.subTest(command=command):
                self.assertIn("--json", self.cli(command, "--help"))
                self.assertIn("--unknown", self.cli(command, "--unknown", "app", status=2))
        self.assertIn("--with", self.cli("setup", "--json", "--help", text=True))
        self.assertIn("--json", self.cli("show", "extra", "--", "--json", status=2, text=True))

    def test_default_preview_matches_actual_files_and_existing_tools(self):
        plan = self.setup("packets", "--dry-run")
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertEqual(plan["schema"], "rattle-stack-setup/1")
        self.assertEqual(plan["status"], "dry_run")
        report = self.setup("packets")
        self.assertEqual(report, dict(plan, status="created"))
        project = Path("packets")
        self.assertEqual(report["target"], "//:packets")
        self.assertEqual(report["example_target"], "//example:run_example")
        self.assertEqual(report["direct"], ["binary"])
        self.assertEqual(report["closure"], ["binary", "bytes"])
        self.assertEqual(report["core"], {"version": init.CORE_VERSION, "sha256": init.CORE_SHA256,
                                          "url": init.CORE_URL})
        written = {p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file()}
        self.assertEqual(written, set(report["files"]))
        self.assertFalse((project / "MODULE.bazel.lock").exists())
        self.assertEqual(set(self.work.iterdir()), {self.work / "packets"})
        with contextlib.chdir(project):
            self.assertIn("packet_length", Path("src/lib.rt").read_text(encoding="utf-8"))
            main = Path("example/src/main.rt").read_text(encoding="utf-8")
            self.assertIn("use packets::packet_length;", main)
            self.assertIn("packet_length(&[0x12u8, 0x34])", main)
            self.assertIn("packet_length(&[0x12u8])", main)
            self.assertIn("length != 4660", main)
            self.assertIn("retry != 0", main)
            self.assertIn('deps = ["//:packets"]', Path("example/BUILD.bazel").read_text())
            self.assertEqual(Path("example/proofs/Lib.antt").read_text(encoding="utf-8"), init._PROOFS)
            self.assertEqual(self.cli("lock", "--check", "--json")["closure"], report["closure"])
            self.assertIn("binary -> bytes", self.cli("why", "bytes"))
            self.assertEqual(self.cli("doctor", "--project", ".", "--json")["project"]["status"], "ok")
            for target in (report["target"], report["example_target"]):
                dry = self.cli("check", "--dry-run", "--target", target, "--json")
                self.assertEqual(dry["status"], "dry_run")
                self.assertEqual(dry["target"], target)
                self.assertIsNone(dry["bazel_exit_code"])

    def test_repeated_selections_are_deduplicated_and_replace_the_default(self):
        report = self.setup("vectors", "--with", "linear", "--with", "core-linear",
                            "--with", f"ascii@{init.CORE_VERSION}")
        self.assertEqual(report["direct"], ["ascii", "linear"])
        self.assertEqual(report["closure"], ["ascii", "linear", "math"])
        self.assertEqual(report["example_libraries"], report["direct"])
        root = Path("vectors")
        self.assertEqual(rattle_lock.check_project(root)["direct"], report["direct"])
        self.assertNotIn("stack_math", (root / "BUILD.bazel").read_text())
        main = (root / "example/src/main.rt").read_text(encoding="utf-8")
        self.assertIn("extend_length(", main)
        self.assertIn("direction(", main)
        self.assertNotIn("packet_length", main)
        self.assertEqual(self.setup("release", "--with", f"core-binary@{init.CORE_VERSION}")["direct"],
                         ["binary"])

    def test_enroll_brings_passkey(self):
        report = self.setup("site", "--with", "enroll")
        self.assertEqual(report["direct"], ["enroll", "passkey"])
        self.assertEqual(report["example_libraries"], ["enroll", "passkey"])
        self.assertEqual(rattle_lock.check_project(Path("site"))["direct"], ["enroll", "passkey"])

    def test_botauth_brings_httpsig(self):
        report = self.setup("site", "--with", "botauth")
        self.assertEqual(report["direct"], ["botauth", "httpsig"])
        self.assertEqual(report["example_libraries"], ["botauth", "httpsig"])
        self.assertEqual(rattle_lock.check_project(Path("site"))["direct"], ["botauth", "httpsig"])

    def test_every_supported_combination_uses_the_original_scaffold(self):
        self.assertEqual(init.LIBRARIES.keys(), EXPECTED_USES.keys())
        self.assertEqual(setup.EXAMPLES.keys(), EXPECTED_USES.keys())
        for selected in all_selections():
            with self.subTest(selected=selected):
                if not selected:
                    bare = init._files("client", "rattle-check", False)
                    self.assertEqual(bare["src/lib.rt"], init._SOURCE)
                    self.assertIsNone(json.loads(bare["rattle.lock"])["package"])
                    continue
                files, report = setup._plan("client", selected, True)
                self.assertEqual(report["direct"], list(selected))
                self.assertEqual(report["example_libraries"], list(selected))
                self.assertEqual(report["closure"], expected_closure(selected))
                standard = init._files("client", report["native_commands"][0], False, selected)
                for path in ("MODULE.bazel", "BUILD.bazel", "rattle.lock", "src/lib.rt", "proofs/Lib.antt"):
                    self.assertEqual(files[path], standard[path])
                source = standard["src/lib.rt"]
                needs_list = bool({"binary", "frames", "queue", "rle", "text"}.intersection(selected))
                self.assertEqual(source.count("from native.List use get_or"), int(needs_list))
                self.assertEqual(source.count("from Rattle.core.specs.Text.Bytes use Lacks"), int("text" in selected))
                for key, lib in init.LIBRARIES.items():
                    self.assertEqual(source.count(lib.imports), int(key in selected))
                    self.assertEqual(source.count(lib.example), int(key in selected))
                    self.assertEqual(standard["BUILD.bazel"].count(init.label(key)), int(key in selected))
                for n, key in enumerate(selected, 1):
                    for symbol in setup._symbols(key):
                        self.assertRegex(standard["src/lib.rt"], rf"pub fn {symbol}[(<]")
                        self.assertIn(f"use client::{symbol};", files["example/src/main.rt"])
                    self.assertIn(f"return {n};", files["example/src/main.rt"])

    def test_all_starters_with_repeated_and_versioned_choices(self):
        keys = list(EXPECTED_USES)
        flags = [arg for key in reversed(keys) for arg in ("--with", f"core-{key}@{init.CORE_VERSION}")]
        report = self.setup("all_starters", *flags, "--with", "queue", "--with", "core-text")
        self.assertEqual(report["direct"], keys)
        self.assertEqual(report["example_libraries"], keys)
        project = Path("all_starters")
        self.assertEqual(rattle_lock.check_project(project)["closure"], keys)
        main = (project / "example/src/main.rt").read_text(encoding="utf-8")
        for symbol in [name for key in keys for name in setup._symbols(key)]:
            self.assertEqual(main.count(f"use all_starters::{symbol};"), 1)
            self.assertIn(f"{symbol}(", main)
        self.assertEqual(re.findall(r"return (\d+);", main), [str(i) for i in range(1, len(keys) + 1)])

    def test_bundled_export_without_a_runtime_case_is_disclosed(self):
        extra = init.Library("Additional example", "use stack_extra::sample;", "pub fn extra() {}")
        with patch.dict(init.LIBRARIES, {"extra": extra}):
            only = self.setup("smoke", "--with", "extra")
            mixed = self.setup("mixed", "--with", "extra", "--with", "bytes")
        self.assertEqual(only["direct"], ["extra"])
        self.assertEqual(only["example_libraries"], [])
        self.assertIn("pub fn identity(", Path("smoke/src/lib.rt").read_text(encoding="utf-8"))
        self.assertIn("identity(42)", Path("smoke/example/src/main.rt").read_text())
        self.assertEqual(mixed["example_libraries"], ["bytes"])
        self.assertNotIn("identity(", Path("mixed/src/lib.rt").read_text(encoding="utf-8"))
        for project in ("smoke", "mixed"):
            self.assertIn("no runtime cases", Path(project, "README.md").read_text(encoding="utf-8"))

    def test_editor_commands_match_the_documented_native_and_offline_steps(self):
        report = self.setup("project2")
        root = Path("project2")
        tasks = json.loads((root / ".vscode/tasks.json").read_text())["tasks"]
        self.assertEqual(len(tasks), 4)
        self.assertTrue(all(t["type"] == "process" and "runOptions" not in t for t in tasks))
        preview, lock, *native = tasks
        self.assertEqual(preview["group"], {"kind": "build", "isDefault": True})
        self.assertEqual(preview["args"], ["check", "--dry-run"])
        self.assertEqual(lock["args"], ["lock", "--check"])
        for task in (preview, lock):
            self.assertEqual(task["command"], "rattle-stack")
            self.assertEqual(task["problemMatcher"], [])
            with contextlib.chdir(root):
                self.cli(*task["args"])
        readme = (root / "README.md").read_text(encoding="utf-8")
        for task, command in zip(native, report["native_commands"], strict=True):
            self.assertIn(command, readme)
            self.assertIn("--ignore_all_rc_files", task["args"])
            self.assertEqual(task["problemMatcher"], "$rattle")
            self.assertEqual(shlex.split(command), [task["command"], *[
                arg.replace("${env:RATTLE_HOME}", "$RATTLE_HOME") for arg in task["args"]]])

    def test_pinned_container_has_no_setup_commands(self):
        self.setup("demo")
        self.assertEqual(Path("demo/.bazelversion").read_text(), "9.3.1\n")
        container = json.loads(Path("demo/.devcontainer/devcontainer.json").read_text(encoding="utf-8"))
        self.assertEqual(container, {
            "name": "Rattle · demo",
            "image": "ghcr.io/rattle-tools/rattle:0.1.0@sha256:"
                     "ff09f5093b914aea80bc271a891cda615477ca611154a0b06011c178809f7a19",
            "containerEnv": {"RATTLE_HOME": "/opt/rattle"},
            "hostRequirements": {"cpus": 4, "memory": "16gb"},
        })

    def test_workflow_is_manual_read_only_and_pinned(self):
        report = self.setup("demo", "--workflow")
        flow = Path("demo", report["workflow"]).read_text()
        self.assertIn('"on":\n  workflow_dispatch:\npermissions:\n  contents: read\n', flow)
        self.assertIn("runs-on: ubuntu-24.04", flow)
        self.assertIn("persist-credentials: false", flow)
        self.assertIn("cache: 'false'", flow)
        self.assertIn("version: '0.1.0'", flow)
        self.assertIn("sha256: '94dc2f19f27feeee0e90350d67dbfc0f532b18d9d28e5c50a3641145bb983963'", flow)
        self.assertEqual(re.findall(r"uses: (\S+)", flow), [
            "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803",
            "rattle-tools/setup-rattle@04c1b83591a5d5435658aaa8b92043b7b97a53cb",
        ])
        self.assertEqual(re.findall(r"run: (.+)", flow), report["native_commands"])
        for unsafe in ("push:", "pull_request", "write", "secrets.", "upload", "curl ", "pip install"):
            self.assertNotIn(unsafe, flow)

    def test_workflow_opt_out_and_runner_collision(self):
        report = self.setup("run_example", "--no-workflow")
        self.assertIsNone(report["workflow"])
        self.assertFalse(Path("run_example/.github").exists())
        self.assertNotIn(".github/workflows", Path("run_example/README.md").read_text(encoding="utf-8"))
        self.assertEqual(report["example_target"], "//example:example_main")
        self.assertIn('name = "example_main"', Path("run_example/example/BUILD.bazel").read_text())
        self.assertIn("//example:example_main", report["native_commands"][1])
        self.cli("setup", "other", "--workflow", "--no-workflow", status=2)
        self.assertFalse(Path("other").exists())

    def test_invalid_inputs_fail_before_creation(self):
        for name in ("../escape", "/tmp/escape", r"bad\name", "bad-name", "two/path", "a" * 65,
                     "stack_ascii", "stack_bytes", "rattle", "aux", "bad;id", "code\nrun"):
            self.assertEqual(self.setup(name, status=2)["status"], "error")
        for key in ("unknown", "binary@", "core-binary@9.8.7", "../binary", "sample-wire"):
            self.assertIn("error", self.setup("bad", "--with", key, status=2))
        self.cli("--index", "index.json", "setup", "demo", "--json", status=2)
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertFalse((self.sandbox / "escape").exists())

    def test_existing_directories_files_and_symlinks_are_never_reused(self):
        Path("present").mkdir()
        Path("present/notes.txt").write_bytes(b"untouched")
        Path("file").write_bytes(b"untouched")
        names = ["present", "file"]
        if os.name == "posix":
            Path("link").symlink_to("present")
            Path("dangling").symlink_to("missing")
            names.extend(["link", "dangling"])
        for name in names:
            for flags in ((), ("--dry-run",)):
                self.assertIn("already exists", self.setup(name, *flags, status=2)["error"])
        self.assertEqual(Path("present/notes.txt").read_bytes(), b"untouched")
        self.assertEqual(Path("file").read_bytes(), b"untouched")
        self.assertFalse(Path("missing").exists())

    def test_partial_write_reports_the_directory_and_never_retries_into_it(self):
        with patch.object(setup, "_write", side_effect=OSError("no space")):
            error = self.setup("partial", status=2)
        self.assertIn("Incomplete project left in partial/", error["error"])
        self.assertTrue(Path("partial").is_dir())
        self.assertIn("already exists", self.cli("setup", "partial", status=2))

    @unittest.skipUnless(os.name == "posix", "symlink check uses POSIX directory descriptors")
    def test_preexisting_link_inside_new_root_cannot_redirect_a_write(self):
        outside = self.sandbox / "elsewhere"
        outside.mkdir()
        write = setup._write

        def insert_link(root, files):
            (root / "src").symlink_to(outside, target_is_directory=True)
            write(root, files)

        with patch.object(setup, "_write", side_effect=insert_link):
            self.assertIn("Incomplete", self.setup("interrupted", status=2)["error"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_human_preview_and_first_steps(self):
        preview = self.cli("setup", "demo", "--dry-run")
        report = self.setup("demo", "--dry-run")
        for path in report["files"]:
            self.assertIn(f"  demo/{path}\n", preview)
        self.assertFalse(Path("demo").exists())
        created = self.cli("setup", "demo")
        for line in report["next_commands"]:
            self.assertIn(line, created)
        self.assertIn(report["native_commands"][1], created)


if __name__ == "__main__":
    unittest.main()
