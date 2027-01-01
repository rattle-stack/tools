"""Tests for timing_leaks.py.

The tests of `Programs` build tiny programs with `as` and `ld` and run them under Valgrind.
"""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timing_leaks as tool  # noqa: E402

READY = all(shutil.which(name) for name in ("valgrind", "objdump", "as", "ld"))
MARKER = tool.MARKER.decode()


def call(*arguments) -> tuple[int, dict]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = tool.main(["--json", *map(str, arguments)])
    return code, json.loads(out.getvalue())


class Parts(unittest.TestCase):
    def test_every_copy_is_replaced(self):
        planted = tool.plant(b"a" + tool.MARKER + b"b" + tool.MARKER, tool.MARKER, bytes(32))
        self.assertEqual(planted, b"a" + bytes(32) + b"b" + bytes(32))

    def test_missing_marker(self):
        with self.assertRaisesRegex(tool.CannotTest, "missing"):
            tool.plant(b"nothing here", tool.MARKER, bytes(32))

    def test_pieces_left_behind(self):
        for piece in (tool.MARKER[:8], tool.MARKER[3:11], tool.MARKER[24:], tool.MARKER[4:8]):
            with self.subTest(piece), self.assertRaisesRegex(tool.CannotTest, "piece"):
                tool.plant(tool.MARKER + b"." + piece, tool.MARKER, bytes(32))

    def test_names_outside_the_program_are_no_pieces(self):
        data = tool.MARKER + b"SECRET"
        self.assertTrue(tool.plant(data, tool.MARKER, bytes(32), [(0, 0, 32)]))
        with self.assertRaisesRegex(tool.CannotTest, "piece"):
            tool.plant(data, tool.MARKER, bytes(32), [(0, 0, len(data))])

    def test_secrets(self):
        for length in (8, 16, 33, 64):
            secrets = tool.secrets_for(length)
            self.assertEqual({len(secret) for secret in secrets.values()}, {length})
            self.assertEqual(len(set(secrets.values())), 6)

    def test_verdict(self):
        for results, plain, controls in ((["same"], 0, 1), (["leak"], 1, 0), (["untested"], 2, 2),
                                         (["same", "leak"], 1, 1), (["same", "untested"], 2, 1),
                                         (["leak", "untested"], 1, 2)):
            self.assertEqual((tool.verdict(results, False), tool.verdict(results, True)), (plain, controls), results)

    def test_arguments(self):
        for bad in (["--marker", "short"], ["--secret", "00" * 32], ["--secret", "zz", "--secret", "00"],
                    ["--secret", "00" * 32, "--secret", "00" * 32], ["--entry", "("], ["--jobs", "0"]):
            with self.subTest(bad), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                tool.parse([*bad, "program"])
            self.assertEqual(stop.exception.code, 2)

    def test_not_a_program(self):
        for data in (b"", b"#!/bin/sh\n", b"\x7fELF" + bytes(80)):
            with self.subTest(data), self.assertRaises(tool.CannotTest):
                tool.Elf(data)

    def test_missing_tools_are_not_a_pass(self):
        with mock.patch.object(tool.shutil, "which", return_value=None):
            code, answer = call("anything")
        self.assertEqual((code, answer["programs"][0]["result"]), (2, "untested"))


EXIT = "mov $60, %eax\n xor %edi, %edi\n syscall\n"
# The values are stored again, because Valgrind leaves out a read whose result nothing uses.
READ = "".join(f" mov secret+{8 * n}(%rip), %{register}\n mov %{register}, table+{8 * n}(%rip)\n"
               for n, register in enumerate(("rax", "rbx", "rcx", "rdx")))


@unittest.skipUnless(READY, "needs Linux with Valgrind and binutils")
class Programs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def build(self, body: str, secret: str = MARKER, main: str = "x::main", extra: str = "") -> Path:
        source, program = self.folder / "a.s", self.folder / "program"
        source.write_text(f'.globl _start\n_start: jmp "{main}"\n"{main}":\n{body}{EXIT}{extra}'
                          f'.data\n.balign 64\nsecret: .ascii "{secret}"\n.balign 64\ntable: .zero 4096\n')
        subprocess.run(["as", "-o", self.folder / "a.o", source], check=True)
        subprocess.run(["ld", "-o", program, self.folder / "a.o"], check=True)
        return program

    def one(self, *arguments) -> tuple[int, dict]:
        code, answer = call(*arguments)
        return code, answer["programs"][0]

    def untested(self, reason: str, *arguments):
        code, answer = self.one(*arguments)
        self.assertEqual((code, answer["result"]), (2, "untested"), answer)
        self.assertRegex(answer["reason"], reason)

    def test_same(self):
        code, answer = self.one(self.build(READ))
        self.assertEqual((code, answer["result"], answer["problems"]), (0, "same", []), answer)
        # Eight moves with a memory access each, and three instructions to leave.
        self.assertEqual(answer["steps"], 19)

    def test_jump(self):
        code, answer = self.one(self.build(READ + "test %al, %al\n jz 1f\n nop\n1:\n"))
        self.assertEqual(code, 1)
        self.assertEqual({problem["kind"] for problem in answer["problems"]}, {"jump"})
        self.assertRegex(answer["problems"][0]["instruction"], "^je")
        self.assertEqual(answer["problems"][0]["function"], "x::main")

    def test_address(self):
        code, answer = self.one(self.build(READ + "movzbl %al, %eax\n lea table(%rip), %rdi\n mov (%rdi,%rax,8), %rax\n mov %rax, table(%rip)\n"))
        self.assertEqual((code, answer["problems"][0]["kind"]), (1, "address"))
        self.assertIn("(%rdi,%rax,8)", answer["problems"][0]["instruction"])

    def test_division_and_crates(self):
        body = READ + "xor %edx, %edx\n mov $7, %eax\n or $1, %rcx\n call \"y::divide\"\n"
        program = self.build(body, extra='"y::divide": div %rcx\n ret\n')
        for options, code in (([], 1), (["--crate", "y::"], 1), (["--crate", "x::"], 0),
                              (["--public-division", "y::divide"], 0), (["--public-division", "y::"], 1)):
            self.assertEqual(self.one(*options, program)[0], code, options)

    def test_a_division_that_does_not_run(self):
        self.assertEqual(self.one(self.build(READ, extra="div %rcx\n"))[0], 0)

    def test_marker_of_another_length(self):
        program = self.build("mov secret(%rip), %rax\n xor secret+8(%rip), %rax\n mov %rax, table(%rip)\n", secret="sixteen byte key")
        self.assertEqual(self.one("--marker", "sixteen byte key", program)[0], 0)
        self.untested("marker is missing", program)

    def test_chosen_secrets(self):
        program = self.build(READ + "cmp $1, %al\n jz 1f\n nop\n1:\n")
        pair = ["--secret", "02" * 32, "--secret", "03" * 32]
        self.assertEqual(self.one(*pair, program)[0], 0)
        self.assertEqual(self.one(*pair, "--secret", "01" * 32, program)[0], 1)

    def test_other_entry(self):
        program = self.build(READ, main="begin")
        self.untested("0 functions match", program)
        self.assertEqual(self.one("--entry", "begin", program)[0], 0)

    def test_what_is_no_answer(self):
        self.untested("never read", self.build(""))
        self.untested("only 8 of", self.build("mov secret(%rip), %rax\n mov %rax, table(%rip)\n"))
        self.untested("SIGILL", self.build(READ + "ud2\n"))
        self.untested("did not finish", "--timeout", "3", self.build(READ + "1: jmp 1b\n"))
        self.untested("panicked", self.build(READ + 'call "core::panicking::panic"\n',
                                             extra='"core::panicking::panic": ret\n'))

    def test_a_program_that_is_not_repeatable(self):
        # rdtsc gives another number on each run, and it picks the address.
        body = READ + "rdtsc\n and $4088, %eax\n lea table(%rip), %rdi\n mov (%rdi,%rax), %rax\n"
        self.untested("not repeatable", self.build(body + "rdtsc\n and $2040, %eax\n mov (%rdi,%rax), %rax\n" * 4))

    def test_coverage(self):
        # One branch goes both ways in a loop, one always goes on, one guards a panic, and one never runs.
        body = READ + ('mov $3, %r8\n1: dec %r8\n jnz 1b\n test %r8, %r8\n jnz 2f\n nop\n2: cmp $9, %r8\n ja 3f\n'
                       ' call "x::used"\n')
        extra = ('3: nop\n call "core::panicking::panic"\n"x::used": ret\n"x::unused": test %r8, %r8\n jz 4f\n nop\n4: ret\n'
                 '"y::other": ret\n"core::panicking::panic": ret\n')
        program = self.build(body, extra=extra)
        code, answer = self.one("--coverage", "--crate", "x::", program)
        self.assertEqual((code, answer["result"]), (0, "same"), answer)
        found = answer["coverage"]
        self.assertEqual((found["functions"], found["unreached_functions"]), (3, ["x::unused"]))
        self.assertEqual((found["branches"], found["both_sides"], found["never_ran"]), (4, 1, 1), found)
        self.assertEqual([(side["always"], side["other_side_panics"]) for side in found["one_side"]],
                         [("went on", False), ("went on", True)])
        lines = tool.unreached("program", found)
        self.assertIn("2 of 3 functions ran, and 1 of 4 branches went both ways. 1 went one way", lines[0])
        self.assertEqual(len(lines), 3)
        self.assertNotIn("coverage", self.one(program)[1])

    def test_sides_that_only_panic(self):
        for far, panics in (('jmp "core::slice::out_of_bounds"', True), ('jmp 4f\n4: call "core::panicking::panic"', True),
                            ('cmp %r15, %rsp\n jl "_overflow"\n call "core::panicking::panic"', True),
                            ('test %r8, %r8\n jz 4f\n4: call "core::panicking::panic"', False),
                            ('ret\n call "core::panicking::panic"', False), ('call "x::used"', False)):
            program = self.build(READ + "xor %r8, %r8\n test %r8, %r8\n jnz 3f\n", extra=f'3: {far}\n ret\n' + "".join(
                f'"{name}": ret\n' for name in ("core::slice::out_of_bounds", "core::panicking::panic", "_overflow", "x::used")))
            sides = self.one("--coverage", program)[1]["coverage"]["one_side"]
            self.assertEqual([side["other_side_panics"] for side in sides], [panics], far)

    def test_coverage_counts_every_secret(self):
        # Zeros jump and the other secrets go on, so together they reach both sides.
        code, answer = self.one("--coverage", self.build(READ + "test %rax, %rax\n jz 1f\n nop\n1:\n"))
        self.assertEqual((code, answer["coverage"]["both_sides"], answer["coverage"]["one_side"]), (1, 1, []))

    def test_dynamic_program(self):
        if Path("/bin/true").exists():
            self.untested("dynamically linked", "--marker", "/lib64/ld-linux", "/bin/true")


if __name__ == "__main__":
    unittest.main()
