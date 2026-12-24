"""Add selected packages to generated projects or inspect a catalog offline."""
import argparse
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
import difflib
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from rattle_catalog import Catalog, _reviewed_core, parse_catalog, read_json
from rattle_init import (CORE_VERSION, CORE_SHA256, CORE_URL, LIBRARIES, _build, _core_package,
                         _lock_text, _module, _name, _write, catalog, core_override, label, version_flag)
from rattle_lock import (PENDING, LockedPackage, Project, check_project, read_project, read_text as _read,
                         require_finished)
from rattle_vendor import _directory, verify_vendor


def _lf(text: str) -> str:
    """Accept a checkout using either LF or CRLF, never a mix within one file."""
    if "\r" in text:
        rest = text.replace("\r\n", "")
        if "\n" in rest or "\r" in rest:
            raise ValueError("Mixed or unsupported line endings in generated Bazel files.")
        return text.replace("\r\n", "\n")
    return text


def _writable(path: Path) -> int:
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
        raise ValueError(f"Expected a regular file with a single link at {path.name}.")
    if not meta.st_mode & 0o222 or not os.access(path, os.W_OK):
        raise ValueError(f"{path.name} is read-only.")
    return stat.S_IMODE(meta.st_mode)


def inspect(root: Path) -> tuple[str, tuple[str, ...], dict[str, str]]:
    """Only recognize the exact generator layouts. Never evaluate Starlark."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Provide a real project root.")
    require_finished(root)
    files = {k: _read(root / k) for k in ("MODULE.bazel", "BUILD.bazel")}
    module, build = _lf(files["MODULE.bazel"]), _lf(files["BUILD.bazel"])
    header = re.match(r'module\(name = "([a-z][a-z0-9_]*)"\)\n', module)
    if not header:
        raise ValueError("Cannot recognize the generated MODULE.bazel.")
    name = _name(header[1])
    if module not in (_module(name, False), _module(name, True)):
        raise ValueError("MODULE.bazel was customized or pins a different release.")
    selected = tuple(k for k in sorted(LIBRARIES) if f'"{label(k)}"' in build)
    if build != _build(name, selected):
        raise ValueError("BUILD.bazel differs from the generated template.")
    if selected and module != _module(name, True):
        raise ValueError("The selected targets are missing the Core archive pin.")
    return name, selected, files


def _core_lock(path, name, selected, requested):
    """Accept only the exact Core snapshot, including an interrupted final write."""
    try:
        previous = _read(path)
    except FileNotFoundError:
        return None  # Projects generated before 0.3 had no rattle.lock.
    if _lf(previous) == _lock_text(name, selected):
        return previous
    # If the build files were written before an interruption, adding the exact
    # same selection again safely completes the final lock write.
    try:
        old = json.loads(previous)
        direct = old.get("direct") if isinstance(old, dict) else None
        if (requested and isinstance(direct, list) and all(k in LIBRARIES for k in direct)
                and set(direct) | set(requested) == set(selected)
                and _lf(previous) == _lock_text(name, tuple(sorted(set(direct))))):
            return previous
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("rattle.lock was customized or no longer matches the project.") from exc
    raise ValueError("rattle.lock was customized or no longer matches the project.")


def _update(path: Path, before: str | None, after: str) -> None:
    """Stage a full file in the same directory. Preserve permissions and recheck for edits."""
    mode = _writable(path) if before is not None else None
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".rattle-add-") as folder:
        staged = Path(folder) / path.name
        with staged.open("xb") as f:
            f.write(after.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        if before is None:
            # Publish a complete file without replacing a racing writer. On
            # Windows rename refuses an existing destination.
            if os.name == "posix":
                os.link(staged, path)
            else:
                os.rename(staged, path)
            return
        os.chmod(staged, mode & 0o777)
        if _read(path) != before or _writable(path) != mode:
            raise ValueError(f"Concurrent edit to {path.name}. Left the changed file in place.")
        os.replace(staged, path)


def _metadata(libs: tuple[str, ...]) -> dict:
    return {
        "schema": "rattle-add/1",
        "module": "rattlestack_core",
        "version": CORE_VERSION,
        "sha256": CORE_SHA256,
        "url": CORE_URL,
        "targets": [
            {"library": key, "label": label(key), "imports": LIBRARIES[key].imports,
             "uses": list(LIBRARIES[key].uses)}
            for key in libs
        ],
    }


def _show(libs: tuple[str, ...]) -> None:
    print("# MODULE.bazel in the application root")
    print(core_override())
    print("# Add these labels to your library's deps")
    for lib in libs:
        print(f'    "{label(lib)}",')
    print("\n// Example imports for src/lib.rt")
    for lib in libs:
        print(LIBRARIES[lib].imports)


def _show_external(path: Path, names: tuple[str, ...], as_json: bool) -> None:
    """Handle external data before any access to the current project."""
    spec = parse_catalog(read_json(path))
    report = {
        "schema": "rattle-add/1",
        "module": spec.module,
        "version": spec.version,
        "sha256": spec.sha256,
        "url": spec.url,
        "strip_prefix": spec.strip_prefix,
    }
    if not names:
        if as_json:
            report["targets"] = [
                {"library": key, "label": lib.label, "crate": lib.crate,
                 "imports": lib.example, "uses": list(lib.uses)}
                for key, lib in spec.libraries.items()
            ]
            print(json.dumps(report))
        else:
            print(spec.listing())
        return

    plan = spec.select(path, names)
    if as_json:
        report.update(module_bazel=plan.module_bazel, deps=plan.deps, imports=plan.imports,
                      qualified=list(plan.qualified), sha256_checked=spec.url.startswith("./"),
                      direct=list(names), closure=plan.closure)
        print(json.dumps(report))
    else:
        print("# MODULE.bazel in the application root")
        print(plan.module_bazel)
        print("# Add these labels to your library's deps")
        for target in plan.deps:
            print(f'    "{target}",')
        if plan.imports:
            print("\n// Example imports for src/lib.rt")
            print("\n".join(plan.imports))
        for name in plan.qualified:
            print(f"// Use {name} directly to avoid a name collision.")


def _selection(project: Project, spec: Catalog, names: tuple[str, ...]) -> tuple[str, ...]:
    if not names:
        raise ValueError("Select at least one library. Use --list to see the catalog.")
    keys = set()
    for name in names:
        module, sep, key = name.rpartition(":")
        if sep and module != spec.module:
            raise ValueError(f"Select {spec.module}:LIBRARY with this catalog, got {name!r}.")
        if key not in spec.libraries:
            raise ValueError(f"Unknown library {key!r} in {spec.module}. Use --list.")
        if not sep:
            for item in project.packages:
                if item.spec.module != spec.module and key in item.spec.libraries:
                    raise ValueError(f"Ambiguous library {key!r}. Use {spec.module}:{key} for this "
                                     f"catalog or select {item.spec.module}:{key} from its catalog.")
        keys.add(key)
    return tuple(sorted(keys))


def _suggestions(project: Project, module: str, requested: tuple[str, ...]) -> tuple[list, list]:
    """Avoid suggesting unqualified imports that collide across direct dependencies."""
    symbols = {}
    reserved = {"identity", project.name}
    for item in project.packages:
        spec = item.spec
        reserved.update(lib.crate for lib in spec.libraries.values())
        for key in item.direct:
            symbol = spec.libraries[key].symbol
            if spec.module == "rattlestack_core" and spec.version == CORE_VERSION:
                symbol = LIBRARIES[key].imports.split("::")[-1].removesuffix(";")
            if symbol:
                symbols[spec.module, key] = symbol
    counts = Counter(symbols.values())
    imports, qualified = [], []
    spec = project.find(module).spec
    for key in requested:
        symbol = symbols.get((module, key))
        if symbol:
            reference = f"{spec.libraries[key].crate}::{symbol}"
            if symbol in reserved or counts[symbol] > 1:
                qualified.append(reference)
            else:
                imports.append(f"use {reference};")
    return imports, qualified


def _exists(directory, name: str) -> bool:
    # Checking directory entries also catches aliases on a case-sensitive host
    # before the project is committed and moved to a case-insensitive one.
    found = False
    with os.scandir(directory) as entries:
        for entry in entries:
            if entry.name.casefold() == name.casefold():
                if entry.name != name:
                    raise ValueError(f"Path {entry.name!r} conflicts with {name!r}.")
                found = True
    return found


def _vendor_destination(root: Path, spec: Catalog) -> Path | None:
    path = Path(spec.vendor_path)
    with _directory(root) as project:
        if not _exists(project, "vendor"):
            return Path("vendor")
        with _directory("vendor", project) as vendor:
            if not _exists(vendor, path.name):
                return path
    # A prior removal can leave a source tree to reuse. Verify the full byte
    # inventory and module identity before an edit may depend on this tree.
    verify_vendor(root, spec.module, spec.version, spec.files)
    return None


def _move_vendor(src: Path, dest: Path, path: Path, spec: Catalog) -> None:
    """Move only our complete, checked tree. Pin existing parent directories on POSIX."""
    verify_vendor(src, spec.module, spec.version, spec.files)

    def move(source, target):
        if _exists(target, path.name):
            raise ValueError(f"{path} appeared during the edit. Review its contents.")
        if os.name == "posix":
            os.rename(path.name, path.name, src_dir_fd=source, dst_dir_fd=target)
        else:
            os.rename(source / path.name, target / path.name)

    with _directory(src) as source, _directory(dest) as target:
        if path.parent != Path("."):
            with _directory("vendor", source) as old, _directory("vendor", target) as new:
                move(old, new)
        else:
            with _directory("vendor", source) as folder, os.scandir(folder) as entries:
                if [e.name for e in entries] != [Path(spec.vendor_path).name]:
                    raise ValueError("The vendor directory changed during the edit. Review its contents.")
            move(source, target)


def _withdraw(path: Path, expected: str, stage: Path) -> None:
    """Take back a file we created only while it still has its original contents."""
    if _read(path) != expected:
        raise ValueError(f"Concurrent edit to {path.name}. Left the changed file in place.")
    path.rename(stage / path.name)


@dataclass
class Edit:
    root: Path
    identity: os.stat_result
    project: Project
    package: LockedPackage
    requested: tuple[str, ...]
    before: dict[str, str | None]
    after: dict[str, str]
    vendor: Path | None
    sources: dict[str, bytes] | None
    receipt: str
    resuming: bool

    @classmethod
    def plan(cls, root: Path, path: Path | None, names: tuple[str, ...]):
        try:
            identity = root.lstat()
            current = read_project(root, editing=True)
        except FileNotFoundError as exc:
            raise ValueError("Expected a generated project with rattle.lock. For an older Core "
                             "project, repeat an existing Core selection with rattle-add first.") from exc
        spec = (parse_catalog(read_json(path)) if path else
                parse_catalog(_core_package(tuple(LIBRARIES))))
        requested = _selection(current, spec, names)
        previous = current.find(spec.module)
        if previous:
            sources = previous.compare(spec, path)
        else:
            sources = spec.local_sources(path) if spec.local else None
        direct = sorted(set(previous.direct if previous else ()) | set(requested))
        item = LockedPackage.parse(spec.snapshot(direct, sources), direct)
        return cls.prepare(root, identity, current, item, requested, sources if not previous else None)

    @classmethod
    def prepare(cls, root: Path, identity, current: Project, item: LockedPackage,
                requested: tuple[str, ...], sources, *, operation="add"):
        """Build one guarded edit for both additive installs and reviewed version changes."""
        spec = item.spec
        packages = {p.spec.module: p for p in current.packages}
        packages[spec.module] = item
        project = Project(current.name, tuple(packages[k] for k in sorted(packages)))
        after = {**project.bazel_files(), "rattle.lock": project.lock_text()}
        # A receipt contains no supplied paths or executable data. An abrupt stop
        # can only be resumed with this same exact selection and resulting lock.
        request = json.dumps([spec.module, requested, after["rattle.lock"]]).encode("utf-8")
        receipt = f"rattle-{operation}/1 " + sha256(request).hexdigest() + "\n"
        resuming = _exists(root, PENDING)
        if resuming and _read(root / PENDING) != receipt:
            raise ValueError("A different package edit is unfinished. Repeat the original "
                             "add, remove, upgrade or rollback command with the same inputs.")
        before = {}
        expected = {**current.bazel_files(), "rattle.lock": current.lock_text()}
        for name, original in expected.items():
            if not _exists(root, name):
                raise ValueError(f"Missing generated {name}.")
            text = _read(root / name)
            if _lf(text) != original and not (resuming and _lf(text) == after[name]):
                raise ValueError(f"{name} differs from the generated project. Review it before adding packages.")
            before[name] = text
            if "\r\n" in text:
                after[name] = after[name].replace("\n", "\r\n")
        vendor = None
        if sources is not None:
            vendor = _vendor_destination(root, item.spec)
            attrs = ".gitattributes"
            if _exists(root, attrs):
                if _lf(_read(root / attrs)).rstrip().split("\n")[-1] != "vendor/** -text":
                    raise ValueError("Existing .gitattributes is customized. Review it and add "
                                     "'vendor/** -text' as the last rule to preserve vendored bytes.")
            else:
                before[attrs] = None
                after[attrs] = "vendor/** -text\n"
        return cls(root, identity, project, item, requested, before, after, vendor,
                   sources if vendor else None, receipt, resuming)

    def changes(self):
        return [name for name in ("MODULE.bazel", ".gitattributes", "BUILD.bazel", "rattle.lock")
                if name in self.after and self.before[name] != self.after[name]]

    def report(self, dry_run: bool) -> dict:
        spec = self.package.spec
        changes = self.changes()
        diff = "".join(line for name in changes for line in difflib.unified_diff(
            _lf(self.before[name] or "").splitlines(True), _lf(self.after[name]).splitlines(True),
            fromfile="a/" + name if self.before[name] is not None else "/dev/null",
            tofile="b/" + name))
        files = [f"{spec.vendor_path}/{k}" for k in sorted(self.sources or {})]
        imports, qualified = _suggestions(self.project, spec.module, self.requested)
        status = "dry_run" if dry_run else "applied"
        if not (changes or files or self.resuming):
            status = "unchanged"
        return {
            "schema": "rattle-add-edit/1", "status": status, "project": self.project.name,
            "module": spec.module, "version": spec.version, "sha256": spec.sha256,
            "url": spec.url, "sha256_checked": spec.local, "requested": list(self.requested),
            "direct": list(self.package.direct), "closure": spec.closure(self.package.direct),
            "deps": [spec.libraries[k].label for k in self.package.direct],
            "imports": imports, "qualified": qualified, "changed_files": changes + files,
            "diff": diff, "resuming": self.resuming,
        }

    def _check_inputs(self):
        if not os.path.samestat(self.identity, self.root.lstat()):
            raise ValueError("Project root changed while planning the edit.")
        for name, previous in self.before.items():
            contents = _read(self.root / name) if _exists(self.root, name) else None
            if contents != previous:
                raise ValueError(f"Concurrent edit to {name}. Left the changed file in place.")

    def _finish_rollback(self, stage):
        # Retain the recovery receipt if another writer or a disk error prevented
        # restoration. Never accept a partially restored project for a build.
        self._check_inputs()
        if self.vendor and _exists(self.root / self.vendor.parent, self.vendor.name):
            raise ValueError(f"Review changes to {self.vendor} before retrying the interrupted edit.")
        _withdraw(self.root / PENDING, self.receipt, stage)

    def apply(self):
        changes = self.changes()
        if not (changes or self.vendor or self.resuming):
            return
        self._check_inputs()
        for name in changes:
            if self.before[name] is not None:
                _writable(self.root / name)
        # All vendor writes happen in a fresh, private sibling tree first. The
        # receipt blocks builds and unrelated edits until the lock commits.
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".rattle-add-") as tmp, ExitStack() as undo:
            stage = Path(tmp)
            if self.vendor:
                _write(stage, {f"{self.package.spec.vendor_path}/{k}": v for k, v in self.sources.items()})
            pending = self.root / PENDING
            if not self.resuming:
                _update(pending, None, self.receipt)
                undo.callback(self._finish_rollback, stage)
            elif _read(pending) != self.receipt:
                raise ValueError("The pending edit changed during recovery. Review the project.")
            if self.vendor:
                _move_vendor(stage, self.root, self.vendor, self.package.spec)
                undo.callback(_move_vendor, self.root, stage, self.vendor, self.package.spec)
            for name in changes:
                path = self.root / name
                _update(path, self.before[name], self.after[name])
                if self.before[name] is None:
                    undo.callback(_withdraw, path, self.after[name], stage)
                else:
                    undo.callback(_update, path, self.after[name], self.before[name])
            check_project(self.root, editing=True)
            _withdraw(pending, self.receipt, stage)
            undo.pop_all()


def _edit(root: Path, path: Path | None, wanted: tuple[str, ...], dry_run: bool, as_json: bool) -> None:
    plan = Edit.plan(root, path, wanted)
    report = plan.report(dry_run)
    if not dry_run:
        plan.apply()
    if as_json:
        print(json.dumps(report))
        return
    if report["status"] == "unchanged":
        print("All requested targets are already configured.")
        return
    if report["resuming"]:
        print("Resuming the interrupted package edit.")
    action = "Would configure" if dry_run else "Configured"
    print(f"{action} {report['module']} {report['version']} for //:{report['project']}")
    if dry_run:
        print(report["diff"], end="")
        for name in report["changed_files"]:
            if name.startswith("vendor/"):
                print(f"Would add {name}")
        print("Review the pin and sources, then replace --dry-run with --apply.")
    else:
        for name in report["changed_files"]:
            print(f"Updated {name}")
        print("Run rattle-lock to inspect the tree, then rattle-check in the trusted project.")
    if report["imports"]:
        print("Example imports for src/lib.rt")
        print("\n".join(report["imports"]))
    for name in report["qualified"]:
        print(f"Use {name} directly to avoid a name collision.")


def _managed(root: Path, *, checking=False) -> bool:
    """Keep pre-lock and Core-only projects on the existing Core edit path."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Provide a real project root.")
    try:
        data = read_json(root / "rattle.lock")
    except FileNotFoundError:
        return False
    package = data.get("package")
    if data.get("schema") == "rattle-lock/2":
        return True
    if not isinstance(package, dict):
        return False
    return (package.get("module") != "rattlestack_core"
            or (checking and package.get("version") != CORE_VERSION))


def _historical_pin(report: dict) -> dict | None:
    """Keep the single-Core check output compatible without substituting today's pin."""
    if report.get("module") != "rattlestack_core":
        return None
    known = _reviewed_core(report["version"])
    if known is None:
        return None
    targets = []
    for row in report["targets"]:
        if row["direct"]:
            key = row["library"]
            example = LIBRARIES[key].imports if key in LIBRARIES and label(key) == row["label"] else ""
            targets.append({"library": key, "label": row["label"], "uses": row["uses"], "imports": example})
    return {"schema": "rattle-add/1", "module": report["module"], "version": report["version"],
            "sha256": report["sha256"], "url": known["url"], "targets": targets}


def _check_managed(root: Path, as_json: bool):
    report = check_project(root)
    target = f"//:{report['project']}"
    packages = report.get("packages", [report])
    historical = _historical_pin(report)
    if as_json:
        if historical is not None:
            print(json.dumps({"target": target, "configured": True, "pin": historical}))
            return
        core = next((p for p in packages if p["module"] == "rattlestack_core"), None)
        print(json.dumps({"target": target, "configured": True, "pin": core, "packages": packages}))
        return
    print(f"Target {target}")
    for package in packages:
        if historical:
            print(f"Core pin matches {package['version']}")
        else:
            print(f"{package['module']} {package['version']}")
        for row in package["targets"]:
            if row["direct"]:
                print("  " + row["label"])
    print("Static configuration only. Use rattle-check for a build.")


class _CLI(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _main(argv) -> int:
    parser = _CLI(prog="rattle-add", description=__doc__, allow_abbrev=False,
                  epilog="Preview an edit with --project DIR --catalog FILE --dry-run LIBRARY. "
                         "Use --apply to make the change. Qualify ambiguous names as MODULE:LIBRARY.")
    version_flag(parser)
    parser.add_argument("libraries", nargs="*", metavar="LIBRARY")
    parser.add_argument("--project", type=Path, action="append", metavar="DIR",
                        help="root of a generated project, required for catalog edits")
    parser.add_argument("--catalog", type=Path, action="append", metavar="FILE",
                        help="select libraries from this local catalog instead of bundled Core")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="list the selected catalog, defaulting to bundled Core")
    mode.add_argument("--print", action="store_true", dest="show", help="print snippets for a custom project")
    mode.add_argument("--dry-run", action="store_true", help="show the exact proposed diff")
    mode.add_argument("--apply", action="store_true", help="apply a package edit to a generated project")
    mode.add_argument("--check", action="store_true", help="check the pin and list direct dependencies")
    parser.add_argument("--json", action="store_true", help="structured output for inspections and explicit edits")
    args = parser.parse_args(argv)
    wanted = tuple(sorted(set(args.libraries)))
    if args.project and len(args.project) != 1:
        parser.error("Provide --project only once.")
    args.project = args.project[0] if args.project else None
    if args.catalog:
        if len(args.catalog) != 1:
            parser.error("Provide one --catalog FILE per command.")
        if args.list or args.show:
            if args.project is not None:
                parser.error("Omit --project when listing a catalog or printing a snippet.")
            if args.list and wanted:
                raise ValueError("Omit library names with --list.")
            if args.show and not wanted:
                raise ValueError("Provide at least one library name with --print.")
            _show_external(args.catalog[0], wanted, args.json)
            return 0
        if args.project is None or not (args.dry_run or args.apply):
            parser.error("Use --catalog FILE with --list or --print for inspection. "
                         "For edits, specify --project DIR and either --dry-run or --apply.")
        _edit(args.project, args.catalog[0], wanted, args.dry_run, args.json)
        return 0
    if args.json and not (args.list or args.check or args.dry_run or args.apply):
        parser.error("--json requires --list, --check, --dry-run, --apply or --catalog with --print")
    if args.project is None:
        args.project = Path(".")
    if args.list or args.check:
        if wanted:
            parser.error("omit library names when using --list or --check")
    elif not wanted:
        parser.error("provide a library or use --list")
    if args.list:
        print(json.dumps(_metadata(tuple(LIBRARIES))) if args.json else catalog())
        return 0
    if args.apply or (args.dry_run and (args.json or any(":" in name for name in wanted)
                                      or _managed(args.project))):
        _edit(args.project, None, wanted, args.dry_run, args.json)
        return 0
    if args.check and _managed(args.project, checking=True):
        _check_managed(args.project, args.json)
        return 0
    unknown = sorted(set(wanted) - set(LIBRARIES))
    if unknown:
        parser.error(f"unknown libraries {', '.join(unknown)}. Use --list for available targets.")
    if args.show:
        _show(wanted)
        return 0
    if not (args.check or args.dry_run) and _managed(args.project):
        parser.error("For projects with external packages, preview with --dry-run and edit with --apply.")
    try:
        name, selected, before = inspect(args.project)
        before["rattle.lock"] = _core_lock(args.project / "rattle.lock", name, selected, wanted)
        total = tuple(sorted(set(selected) | set(wanted)))
        # A valid older project can share its name with a crate introduced
        # later. Only reject a selection that actually pulls in that crate.
        package = _core_package(total)
        if any(item["crate"] == name for item in package["libraries"].values()):
            raise ValueError(f"Project name {name!r} collides with a selected Core crate.")
        if args.check:
            pinned = _lf(before["MODULE.bazel"]) == _module(name, True)
            if args.json:
                print(json.dumps({"target": f"//:{name}", "configured": bool(selected),
                                  "pin": _metadata(selected) if pinned else None}))
                return 0
            print(f"Target //:{name}")
            if pinned:
                print(f"Core pin matches {CORE_VERSION}")
            for lib in selected:
                print(label(lib))
            if not selected:
                print("No Core targets selected.")
            print("Static configuration only. Use rattle-check for a build.")
            return 0
        after = {"MODULE.bazel": _module(name, True), "BUILD.bazel": _build(name, total),
                 "rattle.lock": _lock_text(name, total, package)}
        for key, original in before.items():
            if original and "\r\n" in original:
                after[key] = after[key].replace("\n", "\r\n")
        if before == after:
            print("All requested Core targets are already configured.")
            return 0
        if not args.dry_run:
            for key in after:
                if before[key] is not None and before[key] != after[key]:
                    _writable(args.project / key)
        # Pin before selecting new deps. Commit the lock only after the build files.
        for key in ("MODULE.bazel", "BUILD.bazel", "rattle.lock"):
            if before[key] == after[key]:
                continue
            if args.dry_run:
                print("".join(difflib.unified_diff(
                    _lf(before[key] or "").splitlines(True), _lf(after[key]).splitlines(True),
                    fromfile="a/" + key if before[key] is not None else "/dev/null", tofile="b/" + key)), end="")
            else:
                _update(args.project / key, before[key], after[key])
                print(f"Updated {key}")
        if not args.dry_run:
            print("Example imports for your source:")
            for lib in wanted:
                print(LIBRARIES[lib].imports)
            print("Run rattle-check to fetch the pinned source and check your target.")
        return 0
    except (OSError, ValueError, argparse.ArgumentTypeError) as error:
        if args.json:
            print(json.dumps({"error": str(error)}))
            return 2
        print(f"rattle-add: {error}", file=sys.stderr)
        print("Use --print LIBRARY for manual setup.", file=sys.stderr)
        return 2


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        return _main(argv)
    except (OSError, ValueError, argparse.ArgumentTypeError) as error:
        if "--json" in argv:
            report = {"error": str(error)}
            if "--dry-run" in argv or "--apply" in argv:
                report.update(schema="rattle-add-edit/1", status="error")
            print(json.dumps(report))
        else:
            print(f"rattle-add: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
