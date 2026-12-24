"""Exercise the public CLI with real files in isolated working directories."""

import contextlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import rattle_init


class InitTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.sandbox / "work with spaces"
        self.work.mkdir()
        self.enterContext(contextlib.chdir(self.work))

    def invoke(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = rattle_init.main(list(args))
            except SystemExit as error:
                status = error.code
        self.assertEqual(status, expect, err.getvalue())
        if expect:
            self.assertEqual(out.getvalue(), "")
            self.assertNotIn("Traceback", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def snapshot(self):
        return {
            path.as_posix(): path.read_bytes()
            for path in Path(".").rglob("*") if path.is_file()
        }

    def test_default_library(self):
        output = self.invoke("demo")
        files = self.snapshot()
        self.assertEqual(set(files), {
            "demo/MODULE.bazel", "demo/BUILD.bazel", "demo/src/lib.rt",
            "demo/proofs/Lib.antt", "demo/README.md", "demo/.gitignore", "demo/rattle.lock",
            "demo/AGENTS.md", "demo/CLAUDE.md",
        })
        self.assertEqual(json.loads(files['demo/rattle.lock']),
                         dict(schema='rattle-lock/1', project='demo', direct=[], package=None))
        self.assertIn(b'module(name = "demo")', files["demo/MODULE.bazel"])
        self.assertIn(b'bazel_dep(name = "rattle")', files["demo/MODULE.bazel"])
        build = files["demo/BUILD.bazel"].decode()
        self.assertIn('load("@rattle//bazel:rules.bzl", "rattle_library")', build)
        self.assertIn('rattle_library(\n    name = "demo",', build)
        self.assertEqual(files["demo/src/lib.rt"].decode(), (
            "#[total]\npub fn identity(value: u16) -> u16\n"
            "    ensures preserved { result ≡ value }\n{\n    value\n}\n"
        ))
        self.assertEqual(files["demo/proofs/Lib.antt"].decode(), (
            "from RattleGenerated.Prelude use ThisTarget\n"
            "mod proofs ⦃this_target : ThisTarget⦄ where\n\n"
            "pub from Rattle.core.specs.Lemmas.Auto use auto as default_tactic\n"
        ))
        self.assertIn("cd ./demo", output)
        self.assertIn("//:demo", output)
        self.assertNotIn(b"VS Code", files["demo/README.md"])
        self.assertIn(b"Anthropic PBC", files["demo/README.md"])

    def test_agent_instructions_quote_only_commands_this_release_accepts(self):
        import re
        import rattle_stack
        self.invoke("packet_2", "--with", "binary")
        files = self.snapshot()
        self.assertEqual(files["packet_2/CLAUDE.md"], b"@AGENTS.md\n")
        text = files["packet_2/AGENTS.md"].decode("utf-8")
        self.assertLess(len(text.splitlines()), 50)
        self.assertIn(f'python3 -m pip install "rattle-init=={rattle_init.__version__}"', text)
        self.assertIn("`rattle-check --locked` builds `//:packet_2`", text)
        self.assertIn("$RATTLE_HOME/skills/rattle/SKILL.md", text)
        self.assertIn("https://rattle-stack.github.io/registry/llms.txt", text)
        parser = rattle_stack.make_parser()
        for command in (["search", "WORD"], ["show", "ID"], ["add", "ID@1.2.3"],
                        ["add", "ID@1.2.3", "--apply"], ["upgrade", "ID@1.2.3"], ["remove", "ID"]):
            with self.subTest(command=command):
                self.assertEqual(parser.parse_args(command).action, command[0])
        self.assertTrue(parser.parse_args(["add", "ID@1.2.3", "--apply"]).apply)
        self.assertFalse(parser.parse_args(["add", "ID@1.2.3"]).apply)
        self.assertLessEqual({"lock", "check"}, set(rattle_stack.LOCAL_COMMANDS))
        named = set(re.findall(r"rattle-stack ([a-z]+)", text))
        self.assertEqual(named, {"search", "show", "add", "lock", "check"})
        for word in ("`upgrade`", "`remove`", "`--apply`", "rattle-stack lock --check", "rattle-stack check --dry-run"):
            self.assertIn(word, text)

    def test_package_name_launch_reaches_the_mcp_server_only_with_a_root(self):
        import rattle_stack
        launch = ["rattle-init", "mcp", "--root", str(self.work), "--describe"]
        with patch.object(sys, "argv", launch), patch.object(rattle_stack, "main", return_value=7) as server:
            self.assertEqual(rattle_init.main(), 7)
        server.assert_called_once_with(launch[1:])
        with patch.object(sys, "argv", ["rattle-init", "mcp", "--root=" + str(self.work)]), \
                patch.object(rattle_stack, "main", return_value=0) as server:
            self.assertEqual(rattle_init.main(), 0)
        server.assert_called_once()
        # A project may still be called mcp, from either command.
        with patch.object(rattle_stack, "main") as server:
            out = io.StringIO()
            with patch.object(sys, "argv", ["rattle-init", "mcp", "--dry-run"]), contextlib.redirect_stdout(out):
                self.assertEqual(rattle_init.main(), 0)
            self.assertIn("Would create //:mcp", out.getvalue())
            self.assertIn("Would create //:mcp", self.invoke("mcp", "--dry-run"))
            self.invoke("mcp", "--root", ".", expect=2)
        server.assert_not_called()
        self.assertEqual(list(self.work.iterdir()), [])

    def test_dry_run_lists_exact_files_without_creating_anything(self):
        preview = self.invoke("--vscode", "packet_2", "--dry-run")
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertIn("//:packet_2", preview)
        self.invoke("packet_2", "--vscode")
        planned = [line.strip() for line in preview.splitlines()[1:]]
        self.assertCountEqual(planned, [str(Path(p)) for p in self.snapshot()])

    def test_editor_and_documentation_build_the_same_target(self):
        output = self.invoke("wire_2", "--vscode")
        project = Path("wire_2")
        config = json.loads((project / ".vscode/tasks.json").read_text(encoding="utf-8"))
        self.assertEqual(config["version"], "2.0.0")
        task, = config["tasks"]
        self.assertEqual(task["type"], "process")
        self.assertEqual(task["command"], "bazel")
        self.assertEqual(task["problemMatcher"], "$rattle")
        self.assertEqual(task["group"], {"kind": "build", "isDefault": True})
        self.assertNotIn("runOptions", task)
        self.assertIn("--color=no", task["args"])
        self.assertEqual(task["args"][:2], ["--ignore_all_rc_files", "build"])
        self.assertEqual(task["args"][-1], "//:wire_2")
        self.assertIn("--override_module=rattle=${env:RATTLE_HOME}/rattle", task["args"])
        command = output.splitlines()[-1].strip()
        self.assertIn(command, (project / "README.md").read_text(encoding="utf-8"))
        home = "/opt/with spaces"
        self.assertEqual(
            shlex.split(command.replace("$RATTLE_HOME", home)),
            ["bazel"] + [arg.replace("${env:RATTLE_HOME}", home) for arg in task["args"]],
        )

    def test_script_works_with_only_the_standard_library_and_is_reproducible(self):
        self.invoke("x", "--vscode")
        expected = self.snapshot()
        other = self.sandbox / "other"
        other.mkdir()
        with contextlib.chdir(other):
            subprocess.run(
                [sys.executable, "-I", "-S", "-B", rattle_init.__file__, "--vscode", "x"],
                capture_output=True, check=True, env={"PATH": ""},
            )
            self.assertEqual(self.snapshot(), expected)

    def test_rejects_paths_invalid_names_and_reserved_names(self):
        for name in (
            "", ".", "..", "../outside", str(self.sandbox / "outside"),
            "nested/demo", r"nested\demo", ".hidden", "_bad", "bad_", "-flag",
            "3demo", "demo-name", "demo.name", "Demo", "démo", "demo\n",
            "two words", "x;echo", 'x")', "$(echo)", "rattle", "std", "core",
            "bazel_tools", "fn", "self", "record", "where", "all", "con", "com1", "lpt9",
        ):
            with self.subTest(name=name):
                self.assertIn("error", self.invoke("--", name, expect=2))
        self.assertEqual(list(self.sandbox.iterdir()), [self.work])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_rejects_missing_extra_and_abbreviated_options(self):
        for argv in ([], ["a", "b"], ["a", "--dry"], ["a", "--force"]):
            with self.subTest(argv=argv):
                self.assertIn("usage", self.invoke(*argv, expect=2))
        self.assertEqual(list(self.work.iterdir()), [])

    def test_refuses_files_and_even_empty_directories(self):
        Path("empty").mkdir()
        Path("file").write_bytes(b"original")
        self.invoke("project")
        before = self.snapshot()
        for name in ("file", "empty", "project"):
            for options in ([], ["--dry-run"]):
                with self.subTest(name=name, options=options):
                    error = self.invoke(name, "--vscode", *options, expect=2)
                    self.assertIn("already exists", error)
        self.assertEqual(list(Path("empty").iterdir()), [])
        self.assertEqual(self.snapshot(), before)

    def test_refuses_live_and_dangling_symlinks(self):
        Path("existing").mkdir()
        try:
            Path("live").symlink_to("existing", target_is_directory=True)
            Path("dangling").symlink_to("absent", target_is_directory=True)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"Symlinks unavailable: {error}")
        for name in ("live", "dangling"):
            for options in ([], ["--dry-run"]):
                self.assertIn("already exists", self.invoke(name, *options, expect=2))
            self.assertTrue(Path(name).is_symlink())
        self.assertFalse(Path("absent").exists())
        self.assertEqual(list(Path("existing").iterdir()), [])

    def test_late_collision_cannot_replace_a_file(self):
        write = rattle_init._write

        def race(root, files):
            (root / "BUILD.bazel").write_bytes(b"someone else's file")
            write(root, files)

        with patch.object(rattle_init, "_write", side_effect=race):
            self.assertIn("Incomplete project", self.invoke("demo", expect=2))
        self.assertEqual(Path("demo/BUILD.bazel").read_bytes(), b"someone else's file")
        self.assertIn("already exists", self.invoke("demo", expect=2))

    def test_io_errors_are_reported_without_success_output(self):
        with patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
            self.assertIn("denied", self.invoke("demo", expect=2))
        with patch.object(Path, "lstat", side_effect=PermissionError("denied")):
            self.assertIn("denied", self.invoke("demo", "--dry-run", expect=2))
        self.assertFalse(Path("demo").exists())


if __name__ == "__main__":
    unittest.main()
