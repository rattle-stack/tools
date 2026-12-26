"""Create a new Bazel Rattle library without invoking a build or installing tools."""

import argparse
import json
from pathlib import Path
import re
import sys
from typing import NamedTuple


__version__ = "0.6.0"


def version_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")


def wants_json(argv) -> bool:
    # Parsing can fail before argparse reaches --json.
    for arg in sys.argv[1:] if argv is None else argv:
        if arg == "--":
            break
        if arg == "--json":
            return True
    return False


class _JSONParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def argument_parser(json_mode, **kwargs):
    # argparse uses the same class for all subparsers.
    parser = _JSONParser if json_mode else argparse.ArgumentParser
    return parser(**kwargs)


# The name must work in Bazel, a Rattle import and generated AnTT modules.
_RESERVED = frozenset("""
    all bazel_tools core platforms rattle std rattlestack_core
    stack_bytes stack_spans stack_math stack_linear stack_binary
    as break const continue crate else ensures enum extern false fn for ghost if
    impl in let loop match mod mut pub requires result return self struct super
    trait true type unsafe use while
    abbrev elim from record unfoldable unfolding where
""".split())

_SOURCE = """#[total]
pub fn identity(value: u16) -> u16
    ensures preserved { result ≡ value }
{
    value
}
"""

_PROOFS = """from RattleGenerated.Prelude use ThisTarget
mod proofs ⦃this_target : ThisTarget⦄ where

pub from Rattle.core.specs.Lemmas.Auto use auto as default_tactic
"""

_GUIDE = (
    "https://github.com/anthropics/rattle/blob/"
    "3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/GUIDE.md"
)


# One reviewed source archive, independently selectable Bazel targets.
# Bump the revision and checksum together after the Core verification run.
CORE_VERSION = "0.3.0"
CORE_SHA256 = "8678b6e46a33b085df9940ea0654d3c8785f2895918487fef89e4c2d053a7fe9"
CORE_URL = (f"https://github.com/rattle-stack/core/releases/download/v{CORE_VERSION}/"
            f"rattlestack-core-{CORE_VERSION}.zip")


class Library(NamedTuple):
    summary: str
    imports: str
    example: str
    uses: tuple[str, ...] = ()


LIBRARIES = {
    "ascii": Library(
        "Parse decimal and hexadecimal digits with checked decimal accumulation",
        "use stack_ascii::push_decimal_u32;",
        """/// Consume a digit or preserve the previous length on invalid input or overflow.
#[total]
pub fn extend_length(prefix: u32, byte: u8) -> (u32, bool)
    ensures preserved { result.1 ≡ false → result.0 ≡ prefix }
    ensures exact { result.1 ≡ true → result.0 + 48 ≡ prefix * 10 + byte }
{
    push_decimal_u32(prefix, byte)
}""",
    ),
    "binary": Library(
        "Read checked 16-bit and 32-bit words in both byte orders",
        "use stack_binary::read_u16_be;",
        """/// Read a big-endian length at the front of a packet.
#[total]
pub fn packet_length(data: &[u8]) -> (usize, u16, bool)
    ensures short { length data.now < 2 → result.0 ≡ 0 × result.2 ≡ false }
    ensures empty { length data.now < 2 → result.1 ≡ 0 }
    ensures full { 2 ≤ length data.now → result.0 ≡ 2 × result.2 ≡ true }
    ensures word {
        2 ≤ length data.now →
            result.1 ≡ get_or data.now 0 0 * 256 + get_or data.now 1 0
    }
{
    read_u16_be(data, 0)
}""",
        ("bytes",),
    ),
    "bytes": Library(
        "Encode and decode unsigned words in wire order",
        "use stack_bytes::read_be;",
        """/// Combine a pair of wire bytes into a port number.
#[total]
pub fn port(high: u8, low: u8) -> u16
    ensures wire { result ≡ high * 256 + low }
{
    read_be(high, low)
}""",
    ),
    "frames": Library(
        "Read length-prefixed messages and report split or oversized frames",
        "use stack_frames::read_frame;",
        """/// Accept at most 1024 payload bytes. Status 0 is complete, 1 needs more, 2 is oversized.
#[total]
pub fn next_message(data: &[u8], cursor: usize, eof: bool) -> (usize, u16, u8)
    ensures size {
        cursor + 2 ≤ length data.now →
            result.1 ≡ get_or data.now cursor 0 * 256 + get_or data.now (cursor + 1) 0
    }
    ensures complete { result.1 ≤ 1024 → cursor + 2 + result.1 ≤ length data.now → result.2 ≡ 0 }
    ensures consumed { result.2 ≡ 0 → result.0 ≡ cursor + 2 + result.1 × result.0 ≤ length data.now }
    ensures oversized { 1024 < result.1 → result.2 ≡ 2 }
    ensures retry { result.2 ≢ 0 → result.0 ≡ cursor }
{
    read_frame(data, cursor, 1024, eof)
}""",
        ("binary",),
    ),
    "linear": Library(
        "Compute vector products, squared lengths and unit directions",
        "use stack_linear::normalize2_f32;",
        """/// Return a unit direction or the zero vector for invalid input.
#[total]
pub fn direction(x: f32, y: f32) -> (f32, f32)
    ensures invalid { valid2 x y ≡ false → result.0 ≡ zero × result.1 ≡ zero }
    ensures first { valid2 x y ≡ true → canonicalize result.0 ≡ component x (dot2 x y x y) }
    ensures second { valid2 x y ≡ true → canonicalize result.1 ≡ component y (dot2 x y x y) }
{
    normalize2_f32((x, y))
}""",
        ("math",),
    ),
    "math": Library(
        "Compute reciprocal square roots with explicit floating-point rules",
        "use stack_math::rsqrt_f32;",
        """/// Return the reciprocal length from a squared length.
#[total]
pub fn inverse_length(squared: f32) -> f32
    ensures ieee { canonicalize result ≡ reciprocal binary32 (sqrt binary32 (canonicalize squared)) }
{
    rsqrt_f32(squared)
}""",
    ),
    "matrix": Library(
        "Apply and compose 2 by 2 transforms, transpose matrices and find determinants",
        "use stack_matrix::transpose2_f32;",
        """/// Convert two column vectors into one row-major transform.
#[total]
pub fn from_axes(horizontal: (f32, f32), vertical: (f32, f32)) -> (f32, f32, f32, f32)
    ensures rows { result ≡ (horizontal.0, vertical.0, horizontal.1, vertical.1) }
{
    transpose2_f32((horizontal.0, horizontal.1, vertical.0, vertical.1))
}""",
        ("linear",),
    ),
    "queue": Library(
        "Push, pop and inspect bytes in a caller-owned circular queue",
        "use stack_queue::pop_byte;",
        """/// Take the oldest byte and return the head and count for the next operation.
#[total]
pub fn take_oldest(data: &[u8], head: usize, used: usize) -> (usize, usize, u8, bool)
    ensures available { head < length data.now → 0 < used → used ≤ length data.now → result.3 ≡ true }
    ensures oldest { result.3 ≡ true → result.2 ≡ get_or data.now head 0 }
    ensures count { result.3 ≡ true → result.1 + 1 ≡ used }
    ensures direct { result.3 ≡ true → head + 1 < length data.now → result.0 ≡ head + 1 }
    ensures wrap { result.3 ≡ true → head + 1 ≡ length data.now → result.0 ≡ 0 }
    ensures kept { result.3 ≡ false → result.0 ≡ head × result.1 ≡ used × result.2 ≡ 0 }
{
    pop_byte(data, head, used)
}""",
    ),
    "rle": Library(
        "Compress and expand byte runs one byte at a time",
        "use stack_rle::next_byte;",
        """/// Read one byte of a run. Keep the record offset and repeat count between calls.
#[total]
pub fn expand_byte(wire: &[u8], cursor: usize, consumed: u8) -> (usize, u8, u8, bool)
    ensures available {
        cursor + 2 ≤ length wire.now → consumed < get_or wire.now cursor 0 → result.3 ≡ true
    }
    ensures value { result.3 ≡ true → result.2 ≡ get_or wire.now (cursor + 1) 0 }
    ensures inside {
        result.3 ≡ true → consumed + 1 < get_or wire.now cursor 0 →
            result.0 ≡ cursor × result.1 ≡ consumed + 1
    }
    ensures boundary {
        result.3 ≡ true → consumed + 1 ≡ get_or wire.now cursor 0 →
            result.0 ≡ cursor + 2 × result.1 ≡ 0
    }
    ensures kept { result.3 ≡ false → result.0 ≡ cursor × result.1 ≡ consumed × result.2 ≡ 0 }
{
    next_byte(wire, cursor, consumed)
}""",
    ),
    "spans": Library(
        "Consume an exact length or preserve the cursor on short input",
        "use stack_spans::take_exact;",
        """/// Reserve four bytes for a header.
#[total]
pub fn header(cursor: u32, size: u32) -> (u32, u32)
    requires { cursor ≤ size }
    ensures short { size < cursor + 4 → result.0 ≡ cursor × result.1 ≡ 0 }
    ensures full { cursor + 4 ≤ size → result.0 ≡ cursor + 4 × result.1 ≡ 4 }
{
    take_exact(cursor, 4, size)
}""",
    ),
    "text": Library(
        "Search bounded fields, match a prefix or decode one UTF-8 scalar",
        "use stack_text::find_byte;",
        """/// Find the first comma before the field's exclusive end.
#[total]
pub fn first_comma(data: &[u8], end: usize) -> (usize, bool)
    ensures bounds { result.1 ≡ true → result.0 < end × end ≤ length data.now }
    ensures comma { result.1 ≡ true → get_or data.now result.0 0 ≡ 44 }
    ensures first { result.1 ≡ true → Lacks data.now 44 0 result.0 }
    ensures absent { result.1 ≡ false → end ≤ length data.now → Lacks data.now 44 0 end }
    ensures kept { result.1 ≡ false → result.0 ≡ 0 }
{
    find_byte(data, 0, end, b',')
}""",
    ),
}


def label(lib: str) -> str:
    if lib not in LIBRARIES:
        raise ValueError(f"unknown Core target {lib!r}")
    return f"@rattlestack_core//{lib}:stack_{lib}"


def catalog() -> str:
    lines = [f"Core {CORE_VERSION}"]
    for lib, info in LIBRARIES.items():
        also = f" (uses {', '.join(info.uses)})" if info.uses else ""
        lines.append(f"  {lib:<8} {info.summary}{also}")
    return "\n".join(lines)


def core_override() -> str:
    return f'''bazel_dep(name = "rattlestack_core", version = "{CORE_VERSION}")
archive_override(
    module_name = "rattlestack_core",
    urls = ["{CORE_URL}"],
    sha256 = "{CORE_SHA256}",
    strip_prefix = "rattlestack-core-{CORE_VERSION}",
)
'''


def _module(name: str, core: bool) -> str:
    base = f'module(name = "{name}")\n\nbazel_dep(name = "rattle")\n'
    return base + ("\n" + core_override() if core else "")


def _core_package(libs: tuple[str, ...]) -> dict:
    reachable = set()
    pending = list(libs)
    while pending:
        lib = pending.pop()
        if lib not in reachable:
            reachable.add(lib)
            pending.extend(LIBRARIES[lib].uses)
    return {
        "schema": "rattlestack-core/1", "module": "rattlestack_core", "version": CORE_VERSION,
        "url": CORE_URL, "sha256": CORE_SHA256, "strip_prefix": f"rattlestack-core-{CORE_VERSION}",
        "libraries": {
            lib: {"label": label(lib), "crate": f"stack_{lib}", "uses": list(LIBRARIES[lib].uses)}
            for lib in sorted(reachable)
        },
    }


def _lock_text(name: str, libs: tuple[str, ...], package: dict | None = None) -> str:
    if package is None and libs:
        package = _core_package(libs)
    doc = {"schema": "rattle-lock/1", "project": name, "direct": sorted(libs), "package": package}
    text = json.dumps(doc, sort_keys=True, indent=2) + "\n"
    if len(text) > 1024 * 1024:
        raise ValueError("Generated lock exceeds 1 MiB.")
    return text


def _build(name: str, libs: tuple[str, ...]) -> str:
    return _build_labels(name, tuple(label(lib) for lib in libs))


def _build_labels(name: str, targets: tuple[str, ...]) -> str:
    deps = ""
    if targets:
        labels = "".join(f'        "{target}",\n' for target in targets)
        deps = f"    deps = [\n{labels}    ],\n"
    return f'''load("@rattle//bazel:rules.bzl", "rattle_library")

rattle_library(
    name = "{name}",
    visibility = ["//visibility:public"],
{deps})
'''


def _starter(libs: tuple[str, ...]) -> str:
    if not libs:
        return _SOURCE
    imports = "\n".join(LIBRARIES[lib].imports for lib in libs)
    ghosts = []
    if any(key in libs for key in ("binary", "frames", "queue", "rle", "text")):
        ghosts.append("from native.List use get_or")
    if "text" in libs:
        ghosts.append("from Rattle.core.specs.Text.Bytes use Lacks")
    if "linear" in libs:
        ghosts.append("from Rattle.stack_linear.specs use valid2, zero, component, dot2")
    if "math" in libs:
        ghosts.extend((
            "from RattleIeee.Float use binary32, canonicalize",
            "from RattleIeee.Arithmetic use sqrt",
            "from Rattle.core.specs.Numbers.F64.Plain use reciprocal",
        ))
    elif "linear" in libs:
        ghosts.append("from RattleIeee.Float use canonicalize")
    if ghosts:
        imports += "\n\n" + "\n".join(f"ghost {{ {stmt} }};" for stmt in ghosts)
    examples = "\n\n".join(LIBRARIES[lib].example for lib in libs)
    return f"{imports}\n\n{examples}\n"


def _name(value: str) -> str:
    if not re.fullmatch(r"[a-z](?:[a-z0-9_]*[a-z0-9])?", value):
        raise argparse.ArgumentTypeError(
            "use a single lowercase ASCII name such as packet_2, starting with a letter "
            "and ending with a letter or digit"
        )
    if value in _RESERVED or re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[1-9]", value):
        raise argparse.ArgumentTypeError(f"{value!r} is reserved, choose another name")
    return value


def _build_args(name: str, module: str) -> list[str]:
    return [
        "--ignore_all_rc_files", "build", "--jobs=3",
        f"--override_module=rattle={module}", "--color=no", "--noshow_progress",
        f"//:{name}",
    ]


def _tasks(name: str) -> str:
    task = {
        "label": f"Check Rattle {name}",
        "type": "process",
        "command": "bazel",
        "args": _build_args(name, "${env:RATTLE_HOME}/rattle"),
        "group": {"kind": "build", "isDefault": True},
        "problemMatcher": "$rattle",
    }
    return json.dumps({"version": "2.0.0", "tasks": [task]}, indent=2) + "\n"


def _readme(name: str, command: str, vscode: bool, libs: tuple[str, ...] = ()) -> str:
    editor = ""
    if vscode:
        editor = """
## VS Code

Install [Rattle and AnTT](https://github.com/rattle-stack/tools/tree/main/vscode)
for the `$rattle` problem matcher. Open this directory with `RATTLE_HOME` set
in VS Code's environment and run **Tasks: Run Build Task**. Check **Problems**
for source locations and the terminal for proof details.
"""
    description = """The `identity` function in [src/lib.rt](src/lib.rt) promises to return
its input for every `u16` value. The `preserved` clause states that promise."""
    example = """To see a failed proof, change only the body of `identity` to `0` and rebuild.
Look for `returns-clause-preserved` in the output. Restore `value` and
run the build again. A successful build should exit with status 0."""
    if libs:
        lines = [
            f"- [stack_{lib}](https://github.com/rattle-stack/core/tree/v{CORE_VERSION}/{lib}) — {LIBRARIES[lib].summary}"
            for lib in libs
        ]
        description = (
            "The [starter](src/lib.rt) uses these RattleStack Core targets.\n\n"
            + "\n".join(lines)
            + f"\n\nThe root MODULE.bazel pins Core to `{CORE_VERSION}` "
            "and checks the downloaded archive digest."
        )
        example = ("Inspect the public functions with `rattle-contracts list --whole-file --public src/lib.rt`. "
                   "This optional reader shows the written contracts. Use the build for proof checking.")
    return f"""# {name}

{description}

[proofs/Lib.antt](proofs/Lib.antt) selects the automatic AnTT tactic.

## Check the library

Commit `rattle.lock` with this project. After a successful build, commit
`MODULE.bazel.lock` too. Run `rattle-lock --check` for a local dependency
check or `rattle-check --locked` to enforce both files during the build.

Use x86-64 Linux with AVX2, GCC, Bazel 9.3.1 and a built Rattle toolchain.
Set `RATTLE_HOME` to the absolute directory containing `rattle/MODULE.bazel`
and `rattle/build/rattle`. Run this command from the project root.

```sh
{command}
```

{example}
{editor}
## Attribution

The proof template and build layout follow the [Rattle guide]({_GUIDE}).
Rattle, copyright 2026 Anthropic PBC. This product includes software developed
at Anthropic PBC. See the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
"""


_SKILL = "https://github.com/anthropics/rattle/blob/main/skills/rattle/SKILL.md"
_DIRECTORY = "https://rattle-stack.github.io/registry/llms.txt"


def _agents(name: str) -> str:
    """Short standing instructions for a coding agent. Every line costs the reader context."""
    return f"""# Working in this Rattle project

Rattle is not Rust, and its proofs are written in AnTT. Before you write a
`.rt` or `.antt` file, read `$RATTLE_HOME/skills/rattle/SKILL.md` from the
Rattle checkout, or [the same skill online]({_SKILL}).

## Look for a library before you write one

A byte reader, parser or numeric helper with contracts and proofs may already
be published. Search first. Writing and proving your own comes second.

```sh
rattle-stack search WORD
rattle-stack show ID
rattle-stack add ID@VERSION
```

`search` takes a word such as `packet` or `queue`. `show` gives the author,
exact version, release digest and what was checked. `add` only previews the
change to `BUILD.bazel` and `rattle.lock`, then prints example imports for
`src/lib.rt`. Show that preview to the project owner, and repeat the command
with `--apply` once they agree. The whole directory is one page of plain text
at {_DIRECTORY}.

If `rattle-stack` is missing, run `python3 -m pip install "rattle-init=={__version__}"`
in a Python 3.11+ virtual environment.

## Check your work

- `rattle-stack lock --check` confirms that `rattle.lock` matches the build
  files. Run it after any dependency change.
- `rattle-check --locked` builds `//:{name}` and checks its proofs. It needs
  x86-64 Linux, the Rattle toolchain and `RATTLE_HOME`. Report the exit status.
  Output without diagnostics does not show that a proof passed.
- `rattle-stack check --dry-run` prints the build command and runs nothing, so
  it is no evidence either way.

Change dependencies with `rattle-stack add`, `upgrade` and `remove`. Leave
`rattle.lock`, `MODULE.bazel.lock` and anything under `vendor/` to those commands.
"""


def _files(name: str, command: str, vscode: bool, libs: tuple[str, ...] = ()) -> dict[str, str]:
    files = {
        "MODULE.bazel": _module(name, bool(libs)),
        "BUILD.bazel": _build(name, libs),
        "rattle.lock": _lock_text(name, libs),
        "src/lib.rt": _starter(libs),
        "proofs/Lib.antt": _PROOFS,
        ".gitignore": "/bazel-*\n",
        "README.md": _readme(name, command, vscode, libs),
        "AGENTS.md": _agents(name),
        # Claude Code reads CLAUDE.md. This one line imports the shared file.
        "CLAUDE.md": "@AGENTS.md\n",
    }
    if vscode:
        files[".vscode/tasks.json"] = _tasks(name)
    return files


def _external_files(name, command, vscode, spec, path, libraries):
    """Create a fresh project only. No expressions or source come from the catalog."""
    plan = spec.select(path, libraries, vendor=True)
    if name == spec.module or any(name == spec.libraries[k].crate for k in plan.closure):
        raise ValueError(f"Project name {name!r} conflicts with a selected module or crate.")
    files = _files(name, command, vscode)
    files["MODULE.bazel"] += "\n" + plan.module_bazel
    files["BUILD.bazel"] = _build_labels(name, plan.deps)
    files["rattle.lock"] = _lock_text(name, libraries, spec.snapshot(libraries, plan.sources))
    if plan.sources is not None:
        files[".gitattributes"] = "vendor/** -text\n"
        files.update({f"{spec.vendor_path}/{key}": body for key, body in plan.sources.items()})
    lines = [
        f"## Using {spec.module} {spec.version}",
        "",
        "The generated identity example exercises the build. The selected libraries are",
        "available for your own functions. Review the package and its build rules first.",
        "",
        *(f"- `{label}`" for label in plan.deps),
    ]
    if plan.imports:
        lines.extend(["", "Example imports for `src/lib.rt`", "", "```rust", *plan.imports, "```"])
    if plan.qualified:
        lines.extend(["", "Call these symbols by their qualified names to avoid collisions."])
        lines.extend(f"- `{name}`" for name in plan.qualified)
    if spec.local:
        lines.extend(["", f"Commit the verified sources under `{spec.vendor_path}/` with `rattle.lock`.",
                      "Use `rattle-lock --check` to detect changed, missing or extra files."])
    files["README.md"] += "\n" + "\n".join(lines) + "\n"
    return files


def _write(root: Path, files: dict[str, str | bytes]) -> None:
    # Create every parent exactly once. Nothing inside the new root may already exist.
    parents = {p for name in files for p in Path(name).parents if p != Path(".")}
    for parent in sorted(parents):
        (root / parent).mkdir()
    for path, contents in files.items():
        with (root / path).open("xb") as stream:
            stream.write(contents if isinstance(contents, bytes) else contents.encode("utf-8"))


def _server_launch(argv: list[str]) -> bool:
    """True for `rattle-init mcp --root DIR ...`. The generator has no --root option."""
    return argv[:1] == ["mcp"] and any(a == "--root" or a.startswith("--root=") for a in argv[1:])


def main(argv: list[str] | None = None) -> int:
    if argv is None and _server_launch(sys.argv[1:]):
        # An MCP client that starts this package by its own name, such as
        # `uvx --with "rattle-init[mcp]" rattle-init mcp --root DIR`, lands here.
        import rattle_stack
        return rattle_stack.main(sys.argv[1:])
    parser = argparse.ArgumentParser(
        prog="rattle-init", allow_abbrev=False,
        description="Create a new Bazel Rattle library in the current directory.",
    )
    version_flag(parser)
    parser.add_argument("name", nargs="?", type=_name, help="library and folder name, e.g. packet_2")
    parser.add_argument("--dry-run", action="store_true", help="preview files without writing")
    parser.add_argument("--vscode", action="store_true", help="include a $rattle build task")
    parser.add_argument("--with", action="append", dest="libraries", metavar="LIBRARY",
                        default=[], help="select a target. Repeat for multiple targets")
    parser.add_argument("--catalog", type=Path, action="append", metavar="FILE",
                        help="select from an external catalog instead of Core")
    parser.add_argument("--list", action="store_true", help="show available targets")
    args = parser.parse_args(argv)
    spec = None
    if args.catalog:
        if len(args.catalog) != 1:
            parser.error("provide only one --catalog FILE")
        if not args.list and not args.libraries:
            parser.error("use --with LIBRARY to select a target from the catalog")
        # Keep the standalone, Core-only generator usable without the package.
        from rattle_catalog import parse_catalog, read_json
        try:
            spec = parse_catalog(read_json(args.catalog[0]))
        except (OSError, ValueError) as error:
            parser.error(str(error))
    if args.list:
        if args.name or args.vscode or args.libraries or args.dry_run:
            parser.error("use --list on its own")
        print(spec.listing() if spec else catalog())
        return 0
    if args.name is None:
        parser.error("provide a new library name")
    libraries = tuple(sorted(set(args.libraries)))
    root = Path(args.name)
    command = " ".join(["bazel", *_build_args(args.name, '"$RATTLE_HOME/rattle"')])
    if spec:
        try:
            files = _external_files(args.name, command, args.vscode, spec, args.catalog[0], libraries)
        except (OSError, ValueError) as error:
            parser.error(str(error))
    else:
        unknown = sorted(set(libraries) - set(LIBRARIES))
        if unknown:
            parser.error(f"unknown Core libraries {', '.join(unknown)}. Use --list.")
        if any(args.name == f"stack_{lib}" for lib in libraries):
            parser.error("Project name conflicts with a selected Core crate.")
        files = _files(args.name, command, args.vscode, libraries)

    try:
        if args.dry_run:
            # A dangling symlink also occupies the destination.
            try:
                root.lstat()
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError
        else:
            root.mkdir()
    except FileExistsError:
        print(f"rattle-init: {root} already exists. Choose a new name.", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"rattle-init: {error}", file=sys.stderr)
        return 2

    if libraries:
        title = f"{spec.module} {spec.version}" if spec else f"Core {CORE_VERSION}"
        print(f"{title} - direct targets: {', '.join(libraries)}")
    if args.dry_run:
        print(f"Would create //:{args.name}")
        for path in files:
            print(f"  {root / path}")
        return 0

    try:
        _write(root, files)
    except OSError as error:
        print(f"rattle-init: {error}. Incomplete project left in {root}/.", file=sys.stderr)
        return 2

    print(f"Created {root}/ with target //:{args.name}.")
    print("On Linux with RATTLE_HOME set, use rattle-check in your new project or run")
    print(f"  cd ./{root}\n  {command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
