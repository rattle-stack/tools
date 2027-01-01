#!/usr/bin/env python3
"""Find jumps, memory addresses and divisions that depend on a secret in a compiled program.

timing_leaks.py [options] PROGRAM...

Write a small program that calls your code with a secret, and put the marker bytes where the secret
would be. The default marker is the 32 bytes RATTLESTACK-TIMING-SECRET-BYTES! and --marker changes it.

For each of several secrets this makes a copy of the program with the marker replaced and runs it
under Valgrind's Lackey tool, which lists every instruction address and every memory address in order.
From the start of `main` the lists must be the same for every secret, and no division may run in the
code under test, since many processors divide some numbers faster than others. The test cannot see
which numbers are divided: read the code, and use --public-division if they are public.

Optimizing compilers take a constant apart. Keep the marker whole by putting it in a `static` and
reading it through `core::hint::black_box(&SECRET)`.

With --coverage it also lists the code that no secret reached: the functions in the program that never
ran, and the branches that always went the same way. Nothing is known about the timing of that code.

Exit code: 0 if nothing was found in any program, 1 if a leak was found, 2 if a program could not be
tested. 1 wins over 2. With --expect-leak the programs are controls: 0 if every one is caught, 1 if
one is not, 2 if one could not be tested.

It needs Linux on x86-64, Python 3.11, Valgrind and objdump. This is a test and not a proof. It covers
the secrets and lengths that ran, in the machine code of this build. It says nothing about other
instructions whose time depends on their operands, caches shared with other programs, speculation,
power use, or secrets that stay in memory.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import resource
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading

MARKER = b"RATTLESTACK-TIMING-SECRET-BYTES!"
BRANCH = re.compile(r"(?:bnd )?(?:j(?!mp)\w+|loop\w*)(?:,p[nt])?\s+([0-9a-f]+)\b")
PANIC = re.compile(r"(?:\b|_)(?:panic|overflow|out_of_bounds)")
STEP = re.compile(rb"^(I | [SLM]) +([0-9a-f]+),(\d+)$")

MISSING = "the marker is missing: the program does not use it, or the compiler took it apart"


class CannotTest(Exception):
    """The program gave no answer, which must never count as a pass."""


def secrets_for(length: int) -> dict[str, bytes]:
    def random(name: str) -> bytes:
        return hashlib.shake_256(f"timing secret {name}".encode()).digest(length)
    return {
        "zeros": bytes(length),
        "ones": b"\xff" * length,
        "first byte set": b"\x01" + bytes(length - 1),
        "last byte set": bytes(length - 1) + b"\x80",
        "random 1": random("1"),
        "random 2": random("2"),
    }


def plant(program: bytes, marker: bytes, secret: bytes, loads=None) -> bytes:
    """Replace every copy of the marker, and refuse a program that holds only part of one.

    `loads` are the parts of the file that the program runs with, as (offset, address, length). Names
    for debuggers lie outside them, and may look like a piece.
    """
    if len(marker) != len(secret):
        raise CannotTest("the secret and the marker have different lengths")
    if marker not in program:
        raise CannotTest(MISSING)
    # Overlapping copies cannot happen with a sensible marker, and would leave pieces behind.
    planted = program.replace(marker, secret)
    pieces = [marker[start:start + 8] for start in range(len(marker) - 7)]
    pieces += [marker[start:start + 4] for start in range(0, len(marker) - 3, 4)]
    parts = [planted] if loads is None else [planted[at:at + length] for at, _, length in loads]
    if any(piece in part and piece not in secret for piece in pieces for part in parts):
        raise CannotTest("a piece of the marker is left in the program, so part of the secret would not change")
    return planted


def allow_stack(program: bytes) -> bytes:
    """Let a Rattle program start under Valgrind.

    Rattle's startup code asks the kernel whether the stack may grow to its full size, by passing an
    address there to a system call and comparing the answer with EINVAL. Valgrind answers EFAULT for
    stack that is not in use yet, so the program would settle for a tiny stack and stop. This turns
    that one conditional jump into a plain one. It runs once, before `main`, in every copy alike.
    Programs without that code are left as they are.
    """
    probe = re.compile(rb"\x48\x83\xf8\xea\x0f\x84(.{4})", re.S)  # cmp $-22, %rax; je
    if len(probe.findall(program)) != 1:
        return program
    return probe.sub(lambda found: b"\x48\x83\xf8\xea\x90\xe9" + found[1], program)


class Elf:
    """The few facts about the file that the test needs."""

    def __init__(self, data: bytes):
        if data[:4] != b"\x7fELF" or len(data) < 64:
            raise CannotTest("this is not a Linux program")
        if data[4] != 2 or struct.unpack_from("<H", data, 18)[0] != 62:
            raise CannotTest("this is not an x86-64 program")
        self.data = data
        self.entry, table = struct.unpack_from("<QQ", data, 24)
        size, count = struct.unpack_from("<HH", data, 54)
        self.loads = []
        for index in range(count):
            kind, _, offset, address, _, length = struct.unpack_from("<IIQQQQ", data, table + index * size)
            if kind == 1:
                self.loads.append((offset, address, length))
            if kind == 3:
                raise CannotTest("the program is dynamically linked. Link it statically")

    def places(self, marker: bytes) -> list[int]:
        """The address of every copy of the marker, as linked."""
        found, at = [], self.data.find(marker)
        if at < 0:
            raise CannotTest(MISSING)
        while at >= 0:
            found += [address + at - offset for offset, address, length in self.loads if offset <= at < offset + length]
            at = self.data.find(marker, at + len(marker))
        if not found:
            raise CannotTest("the marker is in the file but not in the part that is loaded")
        return found


class Listing:
    """Function names, divisions and the text of single instructions, from objdump."""

    def __init__(self, path: Path, entry: str, crates: list[str], public: list[str]):
        self.path = path
        found = subprocess.run(["objdump", "-d", "--no-show-raw-insn", "-C", str(path)], text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if found.returncode:
            raise CannotTest(f"objdump failed: {found.stderr.strip()}")
        self.names, self.divisions, self.text, current = [], {}, {}, ""
        for line in found.stdout.splitlines():
            if start := re.match(r"([0-9a-f]+) <(.+)>:$", line):
                current = start[2]
                self.names.append((int(start[1], 16), current))
            elif step := re.match(r" *([0-9a-f]+):\s+(.+?)\s*$", line):
                address = int(step[1], 16)
                self.text[address] = step[2]
                if re.match(r"i?div[bwlq]?\s", step[2]) and (
                        covered(current, crates)) and not any(
                        re.fullmatch(name, current) for name in public):
                    self.divisions[address] = current
        order = list(self.text)
        self.after = dict(zip(order, order[1:]))
        mains = [address for address, name in self.names if re.fullmatch(entry, name)]
        if len(mains) != 1:
            raise CannotTest(f"{len(mains)} functions match the entry pattern {entry!r}, and there must be one. "
                             "A stripped program has no names")
        self.main = mains[0]

    def function(self, address: int) -> str:
        inside = [name for start, name in self.names if start <= address]
        return inside[-1] if inside else "unknown code"

    def branches(self, crates: list[str]) -> dict[int, tuple[str, int, int]]:
        """Each conditional jump in the code under test: its function, where it jumps, and what follows it."""
        found, starts, current = {}, dict(self.names), ""
        for address, text in self.text.items():
            current = starts.get(address, current)
            if covered(current, crates) and (jump := BRANCH.match(text)) and address in self.after:
                found[address] = current, int(jump[1], 16), self.after[address]
        return found

    def panics(self, address: int) -> bool:
        """Whether the code here runs straight into a panic, as the far side of a bounds check does."""
        if PANIC.search(self.function(address)):
            return True
        for _ in range(40):
            text = self.text.get(address, "ret")
            if re.match(r"(?:call|jmp)\b", text) and PANIC.search(text):
                return True
            if jump := re.match(r"(?:bnd )?jmp\s+([0-9a-f]+)\b", text):
                address = int(jump[1], 16)
            elif (BRANCH.match(text) and not PANIC.search(text)) or re.match(r"(?:repz |bnd )?ret|ud2|hlt|(?:bnd )?jmp", text):
                return False  # a check of the stack before the panic is no other way out
            else:
                address = self.after.get(address, -1)
        return False


def covered(function: str, crates: list[str]) -> bool:
    return not crates or function.lstrip("<").startswith(tuple(crates))


def coverage(listing: Listing, crates: list[str], ran: set[int], sides: set[tuple[int, int]]) -> dict:
    """The functions and the sides of branches that no run reached. Inlined code counts where it landed."""
    functions = {name: False for _, name in listing.names if covered(name, crates)}
    for address in ran & dict(listing.names).keys():
        if (name := listing.function(address)) in functions:
            functions[name] = True
    branches = listing.branches(crates)
    both, never, one_way = 0, 0, []
    for address, (function, target, following) in sorted(branches.items()):
        jumped, fell = (address, target) in sides, (address, following) in sides
        if jumped and fell:
            both += 1
        elif not jumped and not fell:
            never += 1
        else:
            one_way.append({"function": function, "address": f"{address:x}", "instruction": listing.text[address],
                            "always": "jumped" if jumped else "went on",
                            "other_side_panics": listing.panics(following if jumped else target)})
    return {"functions": len(functions), "unreached_functions": sorted(name for name, run in functions.items() if not run),
            "branches": len(branches), "both_sides": both, "never_ran": never, "one_side": one_way}


def trace(path: Path, entry: int, main: int, timeout: float):
    """Yield (kind, address, size) for everything that one run touches, from the start of `main`.

    What runs before `main` never reads the secret, and is not the same every time: Rattle's startup
    code looks for the end of the strings above the stack, and on Linux it can walk through the
    kernel's 16 random bytes there until it meets a zero.
    """
    start = None
    read, write = os.pipe()
    process = subprocess.Popen(
        ["valgrind", "--tool=lackey", "--vgdb=no", "--trace-mem=yes", f"--log-fd={write}", str(path)],
        pass_fds=[write], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")}, cwd=path.parent)
    os.close(write)
    late = threading.Event()

    def stop():
        late.set()
        process.kill()

    clock = threading.Timer(timeout, stop)
    clock.start()
    finished = False
    try:
        with open(read, "rb") as lines:
            for line in lines:
                if not (step := STEP.match(line)):
                    continue
                kind, address, size = step[1].strip(), int(step[2], 16), int(step[3])
                if start is None:
                    start = address - entry + main  # the first instruction is the program's entry point
                if start:
                    if kind != b"I" or address != start:
                        continue
                    start = 0
                yield kind, address, size
        finished = True
    finally:
        if not finished:
            process.kill()
        code = process.wait()
        clock.cancel()
    if late.is_set():
        raise CannotTest(f"the program did not finish in {timeout:g} seconds under Valgrind")
    if code < 0:
        raise CannotTest(f"the program stopped on signal {signal.Signals(-code).name}")
    if start != 0:
        raise CannotTest(f"the program never reached `main`, and Valgrind ended with {code}")


def run(job) -> dict:
    """One run as a digest, with the code that ran, the sides that `branches` took and the marker bytes read."""
    path, entry, main, timeout, places, length, branches = job
    digest, count, code, touched, first = hashlib.sha256(), 0, set(), set(), None
    sides, branch = set(), None
    for kind, address, size in trace(path, entry, main, timeout):
        digest.update(b"%b%x,%d;" % (kind, address, size))
        count += 1
        if first is None:
            first = address
        if kind == b"I":
            code.add(address)
            if branch is not None:
                sides.add((branch, address - (first - main)))
            branch = address - (first - main) if address - (first - main) in branches else None
        if kind != b"S":
            for place in places:
                at = address - (first - main) - place
                if -size < at < length:
                    touched.update(range(max(at, 0), min(at + size, length)))
    return {"digest": digest.hexdigest(), "steps": count, "code": code, "touched": touched, "base": first - main,
            "sides": sides}


def explain(one: Path, two: Path, listing: Listing, entry: int, base: int, timeout: float) -> dict | None:
    """Where two runs first part, or None if they do not."""
    last = 0
    for step, (left, right) in enumerate(zip_longest(trace(one, entry, listing.main, timeout),
                                                     trace(two, entry, listing.main, timeout))):
        if left != right:
            jump = left is None or right is None or b"I" in (left[0], right[0])
            return {"kind": "jump" if jump else "address", "function": listing.function(last - base),
                    "address": f"{last - base:x}", "instruction": listing.text.get(last - base, "unknown"), "step": step}
        if left[0] == b"I":
            last = left[1]
    return None


def check(path: Path, options) -> dict:
    """Test one program. The answer is `same`, `leak` or `untested`."""
    answer = {"program": str(path), "result": "untested", "steps": None, "secrets": list(options.secrets), "problems": []}
    try:
        # A program that crashes should not leave a core file.
        resource.setrlimit(resource.RLIMIT_CORE, (0, resource.getrlimit(resource.RLIMIT_CORE)[1]))
        program = path.read_bytes()
        elf = Elf(program)
        places = elf.places(options.marker)
        copies_of = {label: plant(allow_stack(program), options.marker, secret, elf.loads)
                     for label, secret in options.secrets.items()}
        listing = Listing(path, options.entry, options.crate, options.public_division)
        with tempfile.TemporaryDirectory(prefix="timing-leaks-") as folder:
            copies = {}
            for number, (label, data) in enumerate(copies_of.items()):
                # Names of one length keep the stack at the same address in every run.
                copies[label] = Path(folder, f"copy{number:03}")
                copies[label].write_bytes(data)
                copies[label].chmod(0o755)
            first, *others = copies
            branches = frozenset(listing.branches(options.crate)) if options.coverage else frozenset()

            def job(label, places=()):
                return copies[label], elf.entry, listing.main, options.timeout, places, len(options.marker), branches

            jobs = [job(first, places), job(first), *map(job, others)]
            with ProcessPoolExecutor(options.jobs) as pool:
                one, again, *rest = pool.map(run, jobs)
            answer["steps"] = one["steps"]
            if one["digest"] != again["digest"]:
                raise CannotTest("two runs with the same secret differ, so the program is not repeatable")
            base = one["base"]
            ran = {address - base for address in one["code"]}
            panics = sorted({listing.function(address) for address in ran
                             if re.search(r"\bpanic", listing.function(address))})
            if panics:
                raise CannotTest(f"the program panicked, in {panics[0]}")
            if not one["touched"]:
                raise CannotTest("the program never read the secret")
            for address in sorted(ran & listing.divisions.keys()):
                answer["problems"].append({"kind": "division", "function": listing.divisions[address],
                                           "address": f"{address:x}", "instruction": listing.text[address]})
            for label, other in zip(others, rest):
                if other["digest"] != one["digest"]:
                    found = explain(copies[first], copies[label], listing, elf.entry, base, options.timeout)
                    if found is None:
                        raise CannotTest("a difference did not appear a second time, so the program is not repeatable")
                    answer["problems"].append({**found, "secret": label, "compared_with": first})
            if options.coverage:
                runs = [one, *rest]
                answer["coverage"] = coverage(listing, options.crate,
                                              {address - each["base"] for each in runs for address in each["code"]},
                                              set().union(*(each["sides"] for each in runs)))
            if answer["problems"]:
                answer["result"] = "leak"
            elif len(one["touched"]) < len(options.marker):
                raise CannotTest(f"the program read only {len(one['touched'])} of the secret's {len(options.marker)} bytes")
            else:
                answer["result"] = "same"
    except (CannotTest, OSError) as problem:
        answer.update(result="untested", reason=str(problem))
    return answer


def sentence(problem: dict) -> str:
    at = f"{problem['function']}, at {problem['address']}: {problem['instruction']}"
    if problem["kind"] == "division":
        return f"a division runs in {at}. It is a leak if a number in it depends on the secret"
    what = "a jump" if problem["kind"] == "jump" else "a memory address"
    return f"{what} depends on the secret in {at} (secret {problem['secret']!r})"


def unreached(name: str, found: dict) -> list[str]:
    """The coverage as lines of text. Sides that only panic are counted and not listed."""
    total, missing = found["functions"], found["unreached_functions"]
    checks = sum(side["other_side_panics"] for side in found["one_side"])
    lines = [f"{name}: {total - len(missing)} of {total} functions ran, and {found['both_sides']} of {found['branches']} branches "
             f"went both ways. {checks} went one way and only panic on the other, and {found['never_ran']} never ran"]
    lines += [f"{name}: never ran: {function}" for function in missing]
    lines += [f"{name}: always {side['always']}: {side['function']}, at {side['address']}: {side['instruction']}"
              for side in found["one_side"] if not side["other_side_panics"]]
    return lines


def parse(arguments: list[str] | None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("programs", nargs="+", type=Path, metavar="PROGRAM")
    parser.add_argument("--marker", default=MARKER.decode(), help="the bytes that stand for the secret, as text of 8 or more characters")
    parser.add_argument("--secret", action="append", metavar="HEX", help="a secret to try instead of the built-in six. Give two or more")
    parser.add_argument("--crate", action="append", default=[], metavar="PREFIX",
                        help="refuse divisions only in functions whose names start with this. Without it, all code from `main` on counts")
    parser.add_argument("--public-division", action="append", default=[], metavar="REGEX",
                        help="accept divisions in functions with this whole name, after you have read that they divide public numbers only, such as a length")
    parser.add_argument("--entry", default=r"\w+::main", metavar="REGEX", help="the whole name of the function to start at (default %(default)s)")
    parser.add_argument("--timeout", type=float, default=600, metavar="SECONDS", help="for one run (default %(default)s)")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), help="runs at the same time (default %(default)s)")
    parser.add_argument("--coverage", action="store_true",
                        help="also list the functions and the sides of branches, in the --crate code, that no secret reached")
    parser.add_argument("--json", action="store_true", help="write one JSON object")
    parser.add_argument("--expect-leak", action="store_true", help="require every program to be caught")
    options = parser.parse_args(arguments)
    options.marker = options.marker.encode()
    length = len(options.marker)
    if length < 8:
        parser.error("the marker needs 8 bytes or more")
    options.secrets = secrets_for(length)
    if options.secret:
        try:
            chosen = [bytes.fromhex(text) for text in options.secret]
        except ValueError:
            parser.error("--secret takes hex digits")
        if len(set(chosen)) < 2 or any(len(secret) != length for secret in chosen):
            parser.error(f"give two different secrets or more, each as long as the marker ({length} bytes)")
        options.secrets = {f"{number}": secret for number, secret in enumerate(chosen, 1)}
    try:
        for pattern in (options.entry, *options.public_division):
            re.compile(pattern)
    except re.error as problem:
        parser.error(f"{pattern!r} is not a pattern: {problem}")
    if options.jobs < 1 or options.timeout <= 0:
        parser.error("--jobs and --timeout must be above zero")
    return options


def verdict(results: list[str], expect_leak: bool) -> int:
    if expect_leak:
        return 1 if "same" in results else 2 if "untested" in results else 0
    return 1 if "leak" in results else 2 if "untested" in results else 0


def main(arguments: list[str] | None = None) -> int:
    options = parse(arguments)
    missing = [tool for tool in ("valgrind", "objdump") if not shutil.which(tool)]
    if missing:
        answers = [{"program": str(path), "result": "untested", "reason": f"{' and '.join(missing)} not found"}
                   for path in options.programs]
    else:
        answers = [check(path, options) for path in options.programs]
    code = verdict([answer["result"] for answer in answers], options.expect_leak)
    if options.json:
        print(json.dumps({"schema": "timing-leaks/1", "exit": code, "programs": answers}, indent=2))
        return code
    for answer in answers:
        name = Path(answer["program"]).name
        if answer["result"] == "same":
            print(f"{name}: {answer['steps']} steps, the same for {len(answer['secrets'])} secrets")
        elif answer["result"] == "untested":
            print(f"{name}: NOT TESTED: {answer['reason']}", file=sys.stderr)
        for problem in answer.get("problems", []):
            print(f"{name}: {sentence(problem)}", file=sys.stderr)
        if "coverage" in answer:
            print("\n".join(unreached(name, answer["coverage"])))
        if options.expect_leak and answer["result"] != "untested":
            print(f"{name}: {'caught' if answer['result'] == 'leak' else 'NOT caught'}")
    return code


if __name__ == "__main__":
    sys.exit(main())
