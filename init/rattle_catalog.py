"""Read a local Rattle library catalog as data, without evaluating build files."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib

import rattle_init
from rattle_vendor import check_module, require_layout, source_layout, source_name


_SCHEMA = "rattle-catalog/1"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MODULE = re.compile(r"[a-z](?:[a-z0-9_.-]*[a-z0-9])?")
_NAME = re.compile(r"[a-z](?:[a-z0-9_]*[a-z0-9])?")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _reviewed_core(version: str) -> dict | None:
    # Retain the original release's exact reachable graph checks after a
    # bundle upgrade. Never derive historical entries from today's exports.
    if version in ("0.1.0", "0.2.0"):
        edges = {"binary": ["bytes"], "bytes": [], "linear": ["math"], "math": [], "spans": []}
        digest = "322c1cbb7606de90dec6f8cd5158f713c3e6b6c4832065e3f16f61c2567eb514"
        if version == "0.2.0":
            edges["ascii"] = []
            digest = "6046e01d4efeeabf5bd38f8178f42a146f124529d7e615aabcec6f14aa5064d1"
        prefix = f"rattlestack-core-{version}"
        return {
            "url": f"https://github.com/rattle-stack/core/releases/download/v{version}/{prefix}.zip",
            "sha256": digest,
            "strip_prefix": prefix,
            "libraries": {
                key: {"label": f"@rattlestack_core//{key}:stack_{key}",
                      "crate": f"stack_{key}", "uses": uses}
                for key, uses in edges.items()
            },
        }
    if version == rattle_init.CORE_VERSION:
        return rattle_init._core_package(tuple(rattle_init.LIBRARIES))
    return None


@contextmanager
def _regular(path: Path, limit: int):
    """Open the explicit input only. Check type and size before reading."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Expected a regular file with one link up to {limit} bytes at {path}.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1 or opened.st_size > limit:
            raise ValueError(f"Input changed while reading {path}.")
        yield stream


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key {key!r}.")
        obj[key] = value
    return obj


def read_json(path: Path) -> dict:
    limit = 1024 * 1024
    with _regular(path, limit) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Manifest or catalog exceeds 1 MiB.")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep.") from exc
    if not isinstance(doc, dict):
        raise ValueError("Expected a JSON object.")
    return doc


def safe_member(name: str) -> str:
    """Use a conservative shared subset of POSIX, Windows and Bazel paths."""
    if (not isinstance(name, str) or not 1 <= len(name) <= 240
            or any(not _COMPONENT.fullmatch(part) or part.endswith(".") or _DEVICE.fullmatch(part)
                   for part in name.split("/"))):
        raise ValueError(f"Expected a safe relative path, got {name!r}.")
    return name


def _fields(obj, required, optional, context):
    if not isinstance(obj, dict):
        raise ValueError(f"{context} must be an object.")
    missing = required - obj.keys()
    if missing:
        raise ValueError(f"{context} needs {', '.join(sorted(missing))}.")
    unknown = obj.keys() - required - optional
    if unknown:
        raise ValueError(f"Unexpected field in {context}: {sorted(unknown)[0]!r}.")


def _name(value, kind):
    pattern = _MODULE if kind == "module" else _NAME
    if not isinstance(value, str) or len(value) > 64 or not pattern.fullmatch(value):
        raise ValueError(f"Invalid {kind} name {value!r}.")
    return value


def _sha(value, field):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{field} must be a 64-digit lowercase SHA-256 digest.")


def _source(url, version):
    """Local archives are adjacent only. Remote URLs are never dereferenced here."""
    if not isinstance(url, str) or not url.isascii() or not url.isprintable() or len(url) > 2048:
        raise ValueError("Invalid source URL.")
    if url.startswith("./"):
        name = safe_member(url[2:])
        if "/" in name or not name.endswith(".zip"):
            raise ValueError("Local URL must be ./NAME.zip next to the catalog.")
        path = name
    else:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (not url.startswith("https://") or len(host) > 253
                or any(not _HOST.fullmatch(piece) for piece in host.split("."))
                or parts.netloc.lower() != host or parts.query or parts.fragment
                or "?" in url or "#" in url):
            raise ValueError("Use an HTTPS archive URL without credentials, port, query or fragment.")
        path = safe_member(parts.path[1:])
        if not path.endswith((".zip", ".tar.gz", ".tar.xz", ".tar.bz2")):
            raise ValueError("Expected a supported source archive URL.")
    if not re.search(rf"(?:^|[-/_\.])v?{re.escape(version)}(?=$|[-/_\.])", path):
        raise ValueError("The URL path must include the declared version.")


def _check_zip(stream, prefix: str, files: dict[str, str] | None) -> dict[str, bytes]:
    """Read a bounded ZIP into memory. Never call extract or follow a member path."""
    members = {}
    directories = set()
    seen = set()
    module_found = False
    total = 0
    try:
        with ZipFile(stream) as source:
            for entry in source.infolist():
                name = entry.orig_filename
                if entry.is_dir():
                    name = name[:-1]
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if entry.is_dir() and (kind not in (0, stat.S_IFDIR) or entry.file_size):
                    raise ValueError("Invalid ZIP directory entry.")
                if name == prefix and entry.is_dir():
                    continue
                if not name.startswith(prefix + "/"):
                    raise ValueError("A ZIP member is outside the declared strip prefix.")
                name = safe_member(name[len(prefix) + 1:])
                if entry.is_dir():
                    if name in directories:
                        raise ValueError(f"Duplicate directory {name!r}.")
                    directories.add(name)
                    continue
                if kind not in (0, stat.S_IFREG) or entry.flag_bits & 1:
                    raise ValueError(f"Expected an ordinary, unencrypted file at {name!r}.")
                if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError("Source ZIP needs stored or deflated entries.")
                if name.lower() in seen:
                    raise ValueError(f"Ambiguous ZIP entry {name!r}.")
                seen.add(name.lower())
                module_found |= name == "MODULE.bazel"
                total += entry.file_size
                if len(seen) > 1024 or entry.file_size > 4 * 1024**2 or total > 32 * 1024**2:
                    raise ValueError("Source ZIP exceeds the file count or size limit.")
                source_name(name)
                members[name] = source.read(entry)
                if files is not None and files.get(name) != sha256(members[name]).hexdigest():
                    raise ValueError(f"Unexpected or changed ZIP member {name!r}.")
    except (BadZipFile, RuntimeError, EOFError, zlib.error) as exc:
        raise ValueError("Could not read the local source ZIP.") from exc
    if not module_found or (files is not None and len(files) != len(seen)):
        raise ValueError("Missing MODULE.bazel or catalog members from the local ZIP.")
    if directories - source_layout(members):
        raise ValueError("Unexpected or conflicting source directory.")
    return members


@dataclass(frozen=True)
class Export:
    label: str
    crate: str
    uses: tuple[str, ...]
    symbol: str | None

    @property
    def example(self) -> str:
        return f"use {self.crate}::{self.symbol};" if self.symbol else ""


@dataclass(frozen=True)
class Selection:
    module_bazel: str
    deps: tuple[str, ...]
    imports: tuple[str, ...]
    qualified: tuple[str, ...]
    closure: tuple[str, ...]
    sources: dict[str, bytes] | None


@dataclass(frozen=True)
class Catalog:
    module: str
    version: str
    url: str
    sha256: str
    strip_prefix: str
    libraries: dict[str, Export]
    files: dict[str, str] | None

    def closure(self, names):
        seen, pending = set(), list(names)
        while pending:
            name = pending.pop()
            if name not in self.libraries:
                raise ValueError(f"Unknown library {name!r} in {self.module}. Use --list.")
            if name not in seen:
                seen.add(name)
                pending.extend(self.libraries[name].uses)
        return sorted(seen)

    @property
    def local(self) -> bool:
        return self.url.startswith("./")

    @property
    def vendor_path(self) -> str:
        return f"vendor/{self.module}-{self.version}"

    def snapshot(self, direct, members=None) -> dict:
        """Lock the selected dependency graph, without machine-specific paths."""
        exports = {}
        for name in self.closure(direct):
            lib = self.libraries[name]
            row = {"label": lib.label, "crate": lib.crate, "uses": list(lib.uses)}
            if lib.symbol:
                row["symbol"] = lib.symbol
            exports[name] = row
        doc = {
            "schema": "rattlestack-core/1" if self.module == "rattlestack_core" else _SCHEMA,
            "module": self.module, "version": self.version, "url": self.url,
            "sha256": self.sha256, "strip_prefix": self.strip_prefix, "libraries": exports,
        }
        if self.local:
            doc["files"] = ({name: sha256(data).hexdigest() for name, data in members.items()}
                            if members is not None else self.files)
        return doc

    def vendor_override(self) -> str:
        return f'''# Vendored source archive SHA-256 {self.sha256}
bazel_dep(name = "{self.module}", version = "{self.version}")
local_path_override(
    module_name = "{self.module}",
    path = "{self.vendor_path}",
)
'''

    def local_sources(self, path: Path) -> dict[str, bytes]:
        """Return precisely the bytes that were checked, never a second path read."""
        if not self.local:
            raise ValueError("Expected an adjacent ZIP.")
        return self.verified_zip(path.parent / self.url[2:])

    def verified_zip(self, archive: Path) -> dict[str, bytes]:
        """Verify a specified local copy without ever changing the catalog's URL."""
        if not self.url.endswith(".zip"):
            raise ValueError("A source ZIP catalog is required.")
        limit = 64 * 1024 * 1024
        with _regular(archive, limit) as stream:
            payload = stream.read(limit + 1)
        return self.verified_bytes(payload)

    def verified_bytes(self, payload: bytes) -> dict[str, bytes]:
        """Verify a bounded in-memory copy, including the source inventory."""
        if not self.url.endswith(".zip"):
            raise ValueError("A source ZIP catalog is required.")
        if len(payload) > 64 * 1024 * 1024 or sha256(payload).hexdigest() != self.sha256:
            raise ValueError("The adjacent ZIP does not match the catalog SHA-256.")
        # Parse exactly the bytes we hashed, even if the author replaces the ZIP.
        sources = _check_zip(BytesIO(payload), self.strip_prefix, self.files)
        require_layout(sources, (lib.label for lib in self.libraries.values()))
        check_module(sources["MODULE.bazel"], self.module, self.version)
        return sources

    def listing(self) -> str:
        lines = [f"{self.module} {self.version}"]
        for key, lib in self.libraries.items():
            extra = f" (uses {', '.join(lib.uses)})" if lib.uses else ""
            lines.append(f"  {key:<12} {lib.label}{extra}")
        return "\n".join(lines)

    def select(self, path: Path, names, *, vendor=False) -> Selection:
        names = sorted(set(names))
        closure = tuple(self.closure(names))
        direct = [self.libraries[name] for name in names]
        symbols = [lib.symbol for lib in direct if lib.symbol]
        reserved = {"identity", *(lib.crate for lib in direct)}
        conflicts = reserved | {symbol for symbol in symbols if symbols.count(symbol) > 1}
        imports = tuple(lib.example for lib in direct if lib.symbol and lib.symbol not in conflicts)
        qualified = tuple(f"{lib.crate}::{lib.symbol}" for lib in direct if lib.symbol in conflicts)
        sources = self.local_sources(path) if self.local and vendor else None
        module = self.vendor_override() if sources is not None else self.override(path)
        return Selection(module, tuple(lib.label for lib in direct), imports, qualified, closure, sources)

    def override(self, path: Path) -> str:
        url = self.url
        if self.local:
            self.local_sources(path)
            url = (path.parent / url[2:]).resolve(strict=True).as_uri()
        return f'''bazel_dep(name = "{self.module}", version = "{self.version}")
archive_override(
    module_name = "{self.module}",
    urls = ["{url}"],
    sha256 = "{self.sha256}",
    strip_prefix = "{self.strip_prefix}",
)
'''


def _exports(raw, module):
    if not isinstance(raw, dict) or not 1 <= len(raw) <= 128:
        raise ValueError("libraries must map 1 to 128 names to exports.")
    libraries = {}
    crates = set()
    for key, item in sorted(raw.items()):
        _name(key, "library")
        _fields(item, {"label", "crate", "uses"}, {"symbol"}, key)
        crate = _name(item["crate"], "crate")
        if (crate in crates or (crate in raw and crate != key)
                or (crate in rattle_init._RESERVED and not crate.startswith("stack_"))):
            raise ValueError(f"Ambiguous or reserved crate name {crate!r}.")
        crates.add(crate)
        label = item["label"]
        if not isinstance(label, str) or not label.startswith(f"@{module}//"):
            raise ValueError(f"Label for {key} must belong to @{module}.")
        package, _, target = label[len(module) + 3:].partition(":")
        if target != crate:
            raise ValueError(f"Label for {key} must name the crate {crate!r}.")
        if package:
            safe_member(package)
        uses = item["uses"]
        if not isinstance(uses, list) or any(not isinstance(k, str) or k not in raw for k in uses):
            raise ValueError(f"Invalid or unknown dependency in {key}.uses.")
        if len(set(uses)) != len(uses):
            raise ValueError(f"Duplicate dependency in {key}.uses.")
        symbol = item.get("symbol")
        if "symbol" in item and _name(symbol, "symbol") in rattle_init._RESERVED:
            raise ValueError(f"Reserved symbol in {key}.")
        libraries[key] = Export(label, crate, tuple(sorted(uses)), symbol)

    # Validate *all* exports, including components not selected for printing.
    complete = set()

    def visit(key, path):
        if key in path:
            raise ValueError("Dependency cycle: " + " -> ".join((*path, key)))
        if key not in complete:
            for child in libraries[key].uses:
                visit(child, (*path, key))
            complete.add(key)

    for key in libraries:
        visit(key, ())
    return libraries


def parse_catalog(data: dict) -> Catalog:
    _fields(data, {"schema", "module", "version", "url", "sha256", "strip_prefix", "libraries"},
            {"files"}, "Catalog")
    module = _name(data["module"], "module")
    core = data["schema"] == "rattlestack-core/1" and module == "rattlestack_core"
    if data["schema"] != _SCHEMA and not core:
        raise ValueError(f"Unsupported catalog schema. Expected {_SCHEMA}.")
    if _DEVICE.fullmatch(module) or (not core and module in rattle_init._RESERVED):
        raise ValueError(f"Reserved module name {module!r}.")
    version = data["version"]
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError("Use a numeric X.Y.Z version without leading zeros.")
    _source(data["url"], version)
    _sha(data["sha256"], "sha256")
    prefix = safe_member(data["strip_prefix"])
    libraries = _exports(data["libraries"], module)
    known = _reviewed_core(version) if core else None
    if known is not None:
        if (any(data[k] != known[k] for k in ("url", "sha256", "strip_prefix"))
                or any(item != known["libraries"].get(k) for k, item in data["libraries"].items())):
            raise ValueError("The supplied Core pin or dependency graph differs from the bundled release.")
    files = data.get("files", {})
    if not isinstance(files, dict) or len(files) > 1024:
        raise ValueError("files must map at most 1024 paths to SHA-256 digests.")
    seen = set()
    for name, sha in files.items():
        folded = safe_member(name).lower()
        if folded in seen:
            raise ValueError(f"Duplicate portable file path {name!r}.")
        seen.add(folded)
        _sha(sha, name)
    return Catalog(module, version, data["url"], data["sha256"], prefix, libraries, data.get("files"))
