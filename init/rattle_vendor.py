"""Check a locked, source-only Rattle module without evaluating its build files."""

from collections.abc import Iterable
from contextlib import contextmanager
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tokenize


MEMBER_LIMIT = 4 * 1024 * 1024
SOURCE_LIMIT = 32 * 1024 * 1024


def require_layout(names: Iterable[str], labels: Iterable[str]) -> None:
    required = {"MODULE.bazel", "LICENSE"}
    for label in labels:
        package = label.split("//", 1)[1].split(":", 1)[0]
        for member in ("BUILD.bazel", "src/lib.rt", "proofs/Lib.antt"):
            required.add(f"{package}/{member}" if package else member)
    missing = required.difference(names)
    if missing:
        raise ValueError("Missing required files: " + ", ".join(sorted(missing)))


def check_module(contents: bytes, module: str, version: str) -> None:
    """Read literal identity fields in a conventional module() declaration only."""
    # Starlark's ordinary keyword-argument declarations use Python token syntax.
    # Never import, evaluate or run MODULE.bazel, even on the author side.
    tokens = tokenize.generate_tokens(StringIO(contents.decode("utf-8")).readline)
    stream = (t.string for t in tokens if t.type not in (
        tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT
    ))
    try:
        first = next(stream)
        if first != "module" or next(stream) != "(":
            raise ValueError("Start MODULE.bazel with module(name = ..., version = ...).")
        fields = {}
        depth, arg = 1, []
        for token in stream:
            if token in ("(", "[", "{"):
                depth += 1
            elif token in (")", "]", "}"):
                depth -= 1
            if depth == 0 or (depth == 1 and token == ","):
                if arg and arg[0] in ("name", "version"):
                    if len(arg) != 3 or arg[1] != "=" or arg[0] in fields:
                        raise ValueError("Use literal module name and version fields in MODULE.bazel.")
                    fields[arg[0]] = arg[2]
                if depth == 0:
                    break
                arg = []
            else:
                arg.append(token)
        if depth != 0:
            raise ValueError("Unterminated module declaration in MODULE.bazel.")
    except (tokenize.TokenError, StopIteration, IndentationError) as exc:
        raise ValueError("Cannot read the module declaration in MODULE.bazel.") from exc
    for key, expected in (("name", module), ("version", version)):
        if fields.get(key) not in {f'"{expected}"', f"'{expected}'"}:
            raise ValueError(f"Expected literal {key} = {expected!r} in MODULE.bazel.")


def source_name(name: str) -> str:
    """Check a portable relative path and the packer's source allowlist."""
    from rattle_catalog import safe_member

    path = PurePosixPath(safe_member(name))
    if (path.name not in {"MODULE.bazel", "BUILD.bazel", "LICENSE", "NOTICE"}
            and path.suffix not in {".rt", ".antt"}):
        raise ValueError(f"Unsupported source file {name!r}.")
    return name


def source_layout(names: Iterable[str]) -> set[str]:
    """Reject ambiguous trees before materializing them. Return the expected directories."""
    files = set()
    folders = {}
    for index, name in enumerate(names):
        if index >= 1024:
            raise ValueError("A source module can contain at most 1024 files.")
        key = source_name(name).lower()
        if key in files or key in folders:
            raise ValueError(f"Duplicate or conflicting source path {name!r}.")
        files.add(key)
        # Two distinct spellings of a parent alias each other on a case-insensitive disk.
        parent = name
        while "/" in parent:
            parent = parent.rsplit("/", 1)[0]
            key = parent.lower()
            if key in files or folders.setdefault(key, parent) != parent:
                raise ValueError(f"Conflicting source directory {parent!r}.")
    return set(folders.values())


@contextmanager
def _directory(name, parent=None):
    """On POSIX, pin each directory by its descriptor and never follow links."""
    if os.name == "posix":
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)
    else:
        path = Path(name) if parent is None else parent / name
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Expected an ordinary directory at {path}.")
        yield path


@contextmanager
def _binary_file(parent, name, flags, mode):
    """Own the raw descriptor even if creating or closing its stream fails."""
    # 0o644 is deliberate. New files here are a project's starter sources, which a development
    # container running as another user must be able to read. The umask can still narrow it.
    fd = os.open(name, flags, 0o644, dir_fd=parent)
    try:
        with os.fdopen(fd, mode, closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _read(parent, name: str) -> bytes:
    target = name.rsplit("/", 1)[-1]
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if os.name == "posix":
        flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    else:
        target = parent / target
        parent = None
    before = os.stat(target, dir_fd=parent, follow_symlinks=False)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or getattr(before, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Expected a regular file with one link at {name!r}.")
    if before.st_size > MEMBER_LIMIT:
        raise ValueError(f"Source {name!r} exceeds 4 MiB.")
    with _binary_file(parent, target, flags, "rb") as source:
        opened = os.fstat(source.fileno())
        if not os.path.samestat(before, opened) or opened.st_nlink != 1:
            raise ValueError(f"Source changed while opening {name!r}.")
        data = source.read(MEMBER_LIMIT + 1)
    if len(data) > MEMBER_LIMIT:
        raise ValueError(f"Source {name!r} exceeds 4 MiB.")
    return data


def _read_relative(root: Path, name: str) -> bytes:
    """Keep each ancestor pinned until the leaf has been read."""
    parts = name.split("/")
    if any(part in ("", ".", "..") or Path(part).name != part for part in parts):
        raise ValueError("Expected a relative path with ordinary components.")

    def descend(parent, index):
        if index == len(parts) - 1:
            return _read(parent, name)
        with _directory(parts[index], parent) as child:
            return descend(child, index + 1)

    with _directory(root) as directory:
        return descend(directory, 0)


def read_member(root: Path, name: str) -> bytes:
    """Read one allowed source through a chain of ordinary directories."""
    return _read_relative(root, source_name(name))


def verify_vendor(root: Path, module: str, version: str, files: dict[str, str]) -> None:
    """Require the exact locked tree at vendor/MODULE-VERSION beneath a project."""
    from rattle_catalog import safe_member

    if "/" in safe_member(module) or "/" in safe_member(version):
        raise ValueError("Module and version must each be a single path component.")
    folder = safe_member(f"{module}-{version}")
    if not isinstance(files, dict) or not files:
        raise ValueError(f"Missing the file digests for {folder}.")
    directories = source_layout(files)
    for name, digest in files.items():
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid SHA-256 for {folder}/{name}.")

    remaining = set(files)
    total = 0

    def visit(directory, prefix):
        nonlocal total
        with os.scandir(directory) as entries:
            for entry in entries:
                name = prefix + entry.name
                if name in directories:
                    with _directory(entry.name, directory) as child:
                        visit(child, name + "/")
                elif name in remaining:
                    data = _read(directory, name)
                    total += len(data)
                    if total > SOURCE_LIMIT:
                        raise ValueError(f"Vendored sources for {folder} exceed 32 MiB.")
                    if sha256(data).hexdigest() != files[name]:
                        raise ValueError(f"Changed vendored file {folder}/{name}.")
                    if name == "MODULE.bazel":
                        check_module(data, module, version)
                    remaining.remove(name)
                else:
                    raise ValueError(f"Unexpected vendored path {folder}/{name}.")

    try:
        with _directory(root) as project, _directory("vendor", project) as vendor:
            with _directory(folder, vendor) as module_dir:
                visit(module_dir, "")
    except OSError as exc:
        raise ValueError(f"Cannot verify vendor/{folder}: {exc}") from exc
    if remaining:
        raise ValueError(f"Missing vendored file {folder}/{min(remaining)}.")
