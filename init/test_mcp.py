"""The optional transport is exercised separately with a real client in ci/mcp_smoke.py."""
from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import rattle_stack as stack
from rattle_stack_mcp import Snapshot, _bounded, _excerpt
from test_preview import mirror, release, snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.home = Path(".").resolve()
        for call in ("socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen", "rattle_stack.build_opener"):
            self.enterContext(patch(call, side_effect=AssertionError(call)))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(stack.main(["setup", "client", "--with", "frames"]), 0)
            self.assertEqual(stack.main(["demo", "--out", "sample"]), 0)
        self.inputs = ("sample/machine.json", "sample/broken.json", "sample/fixed.json")
        self.lock = Path("client/rattle.lock")

    def test_tools_read_an_immutable_snapshot_and_no_program_source(self):
        before = snapshot()
        data = Snapshot(self.home, inputs=self.inputs)
        report = data.workspace()
        project = Snapshot(Path("client"))
        self.assertEqual(project.project()["direct"], ["frames"])
        self.assertEqual(project.why("bytes")["paths"], [["frames", "binary", "bytes"]])
        self.assertEqual(data.package("core-matrix")["dependencies"], ["linear"])
        self.assertIn("core-queue", [i["id"] for i in data.search("queue")["results"]])
        import rattle_init
        import rattle_stack_mcp
        self.assertEqual(set(rattle_stack_mcp._CORE_TAGS), set(rattle_init.LIBRARIES))
        packet = data.search("packet")
        self.assertEqual((packet["match"], packet["origin"]), ("all", "bundled_core"))
        self.assertEqual([i["id"] for i in packet["results"]], ["core-binary", "core-bytes", "core-frames"])
        loose = data.search("verified packet reader for sensor telemetry")
        self.assertEqual(loose["match"], "some")
        self.assertEqual(loose["results"][0]["id"], "core-binary")
        self.assertLessEqual({"core-bytes", "core-frames"}, {i["id"] for i in loose["results"]})
        self.assertEqual(data.search("zzzz-nothing")["results"], [])
        self.assertEqual(data.search("zzzz-nothing")["match"], "all")
        self.assertEqual(data.search("")["total"], len(rattle_init.LIBRARIES))
        self.assertEqual(len(report["tools"]), 10)
        self.assertNotIn(str(self.home), json.dumps(report))
        self.assertEqual(before, snapshot())
        Path("sample/fixed.json").write_text("{}", encoding="utf-8")
        self.assertEqual(data.model(self.inputs[0], self.inputs[2])["status"], "passed")
        self.assertEqual(data.model(self.inputs[0], self.inputs[1])["violations"][0]["replay"],
                         ["left", "right", "claim", "claim"])
        self.assertEqual(data.workspace(), report)
        with self.assertRaises(ValueError):
            Snapshot(self.home, inputs=self.inputs)

    def test_damaged_lock_does_not_start_a_server(self):
        self.lock.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            Snapshot(Path("client"))

    def test_no_other_files_can_be_requested_after_start(self):
        Path("other.log").write_text("unselected")
        selected = Snapshot(self.home, inputs=self.inputs)
        with patch("builtins.open", side_effect=AssertionError), patch("os.open", side_effect=AssertionError):
            for name in ("other.log", "../input.log", "/tmp/input.log"):
                with self.assertRaisesRegex(ValueError, "allowed input"):
                    selected.proof_goals(name)
            with self.assertRaises(ValueError):
                selected.contracts("client/src/lib.rt")
            with self.assertRaises(ValueError):
                selected.preview("old", "new")
            self.assertEqual(selected.model(self.inputs[0])["status"], "passed")

    def test_no_source_execution_or_automatic_discovery(self):
        for name in ("../client/src/lib.rt", "sample/game.py", "sample/record.py", ".secret.log",
                     "sample//machine.json", str(self.home / "sample/machine.json")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Snapshot(self.home, inputs=[name])
        with self.assertRaises(ValueError):
            Snapshot(self.home, inputs=["sample/proposal.json"])
        with self.assertRaises(ValueError):
            Snapshot(self.home, inputs=self.inputs * 2)
        with self.assertRaises(ValueError):
            Snapshot(self.home, inputs=[f"{n}.log" for n in range(25)])

    def test_reject_linked_sources_and_directories(self):
        try:
            Path("alias.rt").symlink_to("client/src/lib.rt")
            Path("linked").symlink_to("client", target_is_directory=True)
            Path("more.rt").hardlink_to("client/src/lib.rt")
        except OSError:
            self.skipTest("Link creation not supported")
        for name in ("alias.rt", "more.rt", "linked/src/lib.rt"):
            with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                Snapshot(self.home, inputs=[name])
        with self.assertRaises(ValueError):
            Snapshot(Path("linked"))

    def test_release_alias_is_bound_to_verified_bytes(self):
        root = Path(__file__).resolve().parent
        self.enterContext(patch.object(sys, "path", [str(root.parent / "contracts"), *sys.path]))
        one, a = release("first", "1.0.0", "pub fn foo() -> u8 { 0 }")
        two, b = release("second", "2.0.0", "pub fn bar() -> u8 { 0 }")
        arguments = (("v1", str(one), str(a)), ("v2", str(two), str(b)))
        snap = Snapshot(self.home, releases=arguments)
        b.write_bytes(b"incorrect")
        changes = snap.preview("v1", "v2")["functions"]
        self.assertEqual((changes["added"], changes["removed"]), (1, 1))
        with self.assertRaises(ValueError):
            Snapshot(self.home, releases=arguments)
        with self.assertRaises(ValueError):
            Snapshot(self.home, releases=[arguments[0], arguments[0]])

    def test_optional_offline_index_and_restricted_selections(self):
        one, _ = release("a", "1.0.0", "pub fn a() {}", remote=True)
        two, _ = release("b", "2.0.0", "pub fn b() {}", remote=True)
        local = mirror(one, two)
        data = Snapshot(self.home, index=local)
        self.assertEqual(data.package("sample-wire")["version"], "2.0.0")
        self.assertEqual(data.search("sample")["origin"], "local_index")
        with self.assertRaises(ValueError):
            data.package("sample-wire@1.0.0")
        with self.assertRaises(ValueError):
            data.search("x", limit=0)
        with self.assertRaises(ValueError):
            Snapshot(Path("client"), index=local.resolve())
        listing = json.loads(local.read_bytes())
        listing["packages"][0]["artifact"]["sha256"] = "b" * 64
        local.write_text(json.dumps(listing))
        with self.assertRaisesRegex(ValueError, "conflicts"):
            Snapshot(self.home, index=local)

    def test_snapshot_digest_covers_bundled_dependencies_and_version(self):
        before = Snapshot(self.home)
        package = before.package("core-frames")
        self.assertEqual(package["dependencies"], ["binary"])
        self.assertEqual(package["dependency_ids"], ["core-binary"])
        with patch("rattle_init.CORE_VERSION", "99.0.0"):
            self.assertNotEqual(before.digest, Snapshot(self.home).digest)

    def test_control_characters_and_truncation_are_explicit(self):
        self.assertEqual(_bounded({"context": [{"name": "a\u200bb"}]})["context"][0]["name"], r"a\u200bb")
        self.assertEqual(_excerpt("samples", 4, "statement"),
                         dict(statement="samp", original_length=7, truncated=True))
        with self.assertRaisesRegex(ValueError, "96 KiB"):
            _bounded({"large": "s" * 100000})

    def test_describe_is_dependency_free_but_start_explains_the_optional_install(self):
        args = ["mcp", "--root", ".", "--input", self.inputs[0]]
        with patch.dict(sys.modules, {"mcp.server": None}):
            with redirect_stdout(io.StringIO()) as stream:
                self.assertEqual(stack.main([*args, "--describe"]), 0)
                self.assertEqual(json.loads(stream.getvalue())["inputs"], [self.inputs[0]])
            with redirect_stderr(io.StringIO()) as error:
                self.assertEqual(stack.main(args), 2)
                self.assertIn("rattle-init[mcp]", error.getvalue())


if __name__ == "__main__":
    unittest.main()
