"""Check the pinned packages and direct build inputs of a generated project."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys

from rattle_catalog import Catalog, _regular, parse_catalog, read_json
from rattle_init import _build_labels, _lock_text, _module, _name, argument_parser, version_flag, wants_json
from rattle_vendor import _directory, require_layout, verify_vendor


PENDING = ".rattle-add.pending"


def require_finished(root: Path) -> None:
    try:
        (root / PENDING).lstat()
    except FileNotFoundError:
        return
    raise ValueError(f"Unfinished package edit ({PENDING}). Review the changes and repeat "
                     "the original add, remove, upgrade or rollback command with --apply.")


def read_text(path: Path) -> str:
    with _regular(path, 1024 * 1024) as f:
        raw = f.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError(f"{path.name} exceeds 1 MiB.")
    return raw.decode("utf-8")


@dataclass(frozen=True)
class LockedPackage:
    """Only the selected exports and their dependencies, plus the full local inventory."""

    spec: Catalog
    direct: tuple[str, ...]

    @classmethod
    def parse(cls, snapshot, direct):
        spec = parse_catalog(snapshot)
        if not direct:
            raise ValueError(f"Missing direct selections for {spec.module}.")
        if snapshot != spec.snapshot(direct):
            raise ValueError("Lock contains unselected exports or inconsistent dependency metadata.")
        if spec.local:
            if not spec.files or "MODULE.bazel" not in spec.files:
                raise ValueError("Local packages must lock the complete vendored source inventory.")
            require_layout(spec.files, (entry.label for entry in spec.libraries.values()))
        return cls(spec, tuple(direct))

    def compare(self, current: Catalog, path: Path | None) -> dict[str, bytes] | None:
        """Reject a changed pin before opening the newly supplied local archive."""
        if current.version != self.spec.version or current.sha256 != self.spec.sha256:
            raise ValueError(f"Conflicting pin for {self.spec.module}. Locked {self.spec.version} "
                             f"({self.spec.sha256}), supplied {current.version} ({current.sha256}). "
                             "Adding a library cannot replace a pinned version or digest.")
        contents = current.local_sources(path) if current.local else None
        if current.snapshot(self.direct, contents) != self.spec.snapshot(self.direct):
            raise ValueError(f"The supplied catalog differs from locked {self.spec.module}. "
                             "Review its source and dependency metadata.")
        return contents

    def report(self, compared: bool) -> dict:
        spec = self.spec
        closure = spec.closure(self.direct)
        return {
            "module": spec.module, "version": spec.version, "sha256": spec.sha256,
            "direct": list(self.direct), "closure": closure,
            "targets": [
                {"library": key, "label": spec.libraries[key].label,
                 "uses": list(spec.libraries[key].uses), "direct": key in self.direct}
                for key in closure
            ],
            "vendored_files": len(spec.files) if spec.local else 0, "catalog_compared": compared,
        }


@dataclass(frozen=True)
class Project:
    name: str
    packages: tuple[LockedPackage, ...]

    def __post_init__(self):
        modules = [item.spec.module for item in self.packages]
        if modules != sorted(set(modules)):
            raise ValueError("Lock packages must be unique and sorted by module name.")
        owners = {}
        for package in self.packages:
            spec = package.spec
            if self.name == spec.module:
                raise ValueError(f"Project name {self.name!r} collides with a locked module.")
            for lib in spec.libraries.values():
                if self.name == lib.crate:
                    raise ValueError(f"Project name {self.name!r} collides with a locked crate.")
                if lib.crate in owners:
                    raise ValueError(f"Crate {lib.crate!r} is provided by both {owners[lib.crate]} "
                                     f"and {spec.module}. Select distinct crates.")
                owners[lib.crate] = spec.module

    def find(self, module: str) -> LockedPackage | None:
        return next((p for p in self.packages if p.spec.module == module), None)

    def direct(self) -> list[str]:
        return sorted(f"{p.spec.module}:{key}" for p in self.packages for key in p.direct)

    def lock_text(self) -> str:
        if not self.packages:
            return _lock_text(self.name, ())
        if len(self.packages) == 1:
            item, = self.packages
            return _lock_text(self.name, item.direct, item.spec.snapshot(item.direct))
        # Keep the exact indentation of each v1 catalog object across migration.
        # Joining the objects as [{...}, {...}] avoids reindenting existing pins.
        header = {"schema": "rattle-lock/2", "project": self.name, "direct": self.direct()}
        body = ", ".join(json.dumps(p.spec.snapshot(p.direct), sort_keys=True, indent=2)
                         .replace("\n", "\n  ") for p in self.packages)
        text = (json.dumps(header, indent=2).removesuffix("\n}") +
                ',\n  "packages": [' + body + ']\n}\n')
        if len(text) > 1024 * 1024:
            raise ValueError("Generated lock exceeds 1 MiB.")
        return text

    def bazel_files(self) -> dict[str, str]:
        module = _module(self.name, False)
        labels = []
        for item in self.packages:
            spec = item.spec
            module += "\n" + (spec.vendor_override() if spec.local else spec.override(Path("rattle.lock")))
            labels.extend(spec.libraries[key].label for key in item.direct)
        return {"MODULE.bazel": module, "BUILD.bazel": _build_labels(self.name, tuple(labels))}

    def report(self, compared: set[str]) -> dict:
        rows = [p.report(p.spec.module in compared) for p in self.packages]
        report = {"schema": "rattle-lock-check/1", "status": "ok", "project": self.name}
        if not rows:
            return dict(report, module=None, version=None, sha256=None, direct=[], closure=[],
                        targets=[], vendored_files=0, catalog_compared=False)
        if len(rows) == 1:
            return {**report, **rows[0]}
        return dict(report, schema="rattle-lock-check/2", packages=rows, direct=self.direct(),
                    closure=sorted(f"{row['module']}:{key}" for row in rows for key in row["closure"]),
                    vendored_files=sum(row["vendored_files"] for row in rows),
                    catalog_compared=bool(compared))


def read_project(root: Path, *, editing=False) -> Project:
    """Validate both lock generations and all vendored source trees before an edit or build."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Provide a real project directory.")
    with _directory(root):
        if not editing:
            require_finished(root)
        data = read_json(root / "rattle.lock")
    single = data.get("schema") == "rattle-lock/1"
    if ((not single and data.get("schema") != "rattle-lock/2")
            or set(data) != {"schema", "project", "direct", "package" if single else "packages"}):
        raise ValueError("Expected a rattle-lock/1 or rattle-lock/2 project lock.")
    try:
        name = _name(data["project"]) if isinstance(data["project"], str) else None
    except argparse.ArgumentTypeError as exc:
        raise ValueError("Invalid project name in rattle.lock.") from exc
    if not name:
        raise ValueError("Missing project name in rattle.lock.")
    direct = data["direct"]
    if (not isinstance(direct, list) or not all(isinstance(key, str) for key in direct)
            or direct != sorted(set(direct))):
        raise ValueError("Invalid direct dependency list in rattle.lock.")
    packages = []
    if single:
        if bool(direct) != (data["package"] is not None):
            raise ValueError("Direct dependencies and package in rattle.lock disagree.")
        if direct:
            packages.append(LockedPackage.parse(data["package"], direct))
    else:
        if not isinstance(data["packages"], list) or len(data["packages"]) < 2:
            raise ValueError("A rattle-lock/2 project needs at least two distinct packages.")
        selections = {}
        for identifier in direct:
            module, _, key = identifier.partition(":")
            if not module or not key:
                raise ValueError("Use module:library selections in a rattle-lock/2 lock.")
            selections.setdefault(module, []).append(key)
        for snapshot in data["packages"]:
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("module"), str):
                raise ValueError("Expected a catalog with a module name in rattle.lock.")
            packages.append(LockedPackage.parse(snapshot, selections.get(snapshot["module"])))
    project = Project(name, tuple(packages))
    if not single and project.direct() != direct:
        raise ValueError("Unknown module in the direct selections in rattle.lock.")
    for item in project.packages:
        spec = item.spec
        if spec.local:
            verify_vendor(root, spec.module, spec.version, spec.files)
    return project


def check_project(root: Path, catalog: Path | list[Path] | None = None, *, editing=False) -> dict:
    """Verify offline using the project snapshot, independently of today's bundled versions."""
    project = read_project(root, editing=editing)
    for name, expected in project.bazel_files().items():
        if read_text(root / name).replace("\r\n", "\n") != expected:
            raise ValueError(f"{name} differs from rattle.lock. Review the change before building.")
    compared = set()
    paths = catalog if isinstance(catalog, list) else ([] if catalog is None else [catalog])
    for path in paths:
        current = parse_catalog(read_json(path))
        locked = project.find(current.module)
        if locked is None:
            raise ValueError(f"No locked package named {current.module} to compare.")
        if current.module in compared:
            raise ValueError(f"Compare only one catalog for {current.module}.")
        locked.compare(current, path)
        compared.add(current.module)
    return project.report(compared)


def _tree(report):
    print(f"//:{report['project']}")
    for package in report.get("packages", [report]):
        _package_tree(package)


def _package_tree(report):
    if not report["module"]:
        print("  No selected packages.")
        return
    print(f"  {report['module']} {report['version']}")
    entries = {row["library"]: row for row in report["targets"]}
    printed = set()

    def visit(key, indent):
        node = entries[key]
        suffix = " (already shown)" if key in printed else ""
        print(f"{indent}{key}  {node['label']}{suffix}")
        if key not in printed:
            printed.add(key)
            for child in node["uses"]:
                visit(child, indent + "  ")

    for name in report["direct"]:
        visit(name, "    ")


def main(argv=None) -> int:
    json_mode = wants_json(argv)
    parser = argument_parser(json_mode, prog="rattle-lock", description=__doc__, allow_abbrev=False)
    version_flag(parser)
    parser.add_argument("--project", type=Path, default=Path("."), help="path to a generated project")
    parser.add_argument("--catalog", type=Path, action="append",
                        help="compare selected exports with a catalog. Repeat for distinct modules")
    parser.add_argument("--check", action="store_true", help="print a short verdict instead of the dependency tree")
    parser.add_argument("--json", action="store_true", help="report machine-readable dependencies and status")
    try:
        args = parser.parse_args(argv)
        report = check_project(args.project, args.catalog)
    except (OSError, ValueError) as exc:
        if json_mode:
            print(json.dumps({"schema": "rattle-lock-check/1", "status": "error", "error": str(exc)}))
        else:
            print(f"rattle-lock: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report))
    else:
        if not args.check:
            _tree(report)
        print(f"Lock matches //:{report['project']}. {len(report['direct'])} direct targets, "
              f"{report['vendored_files']} vendored files checked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
