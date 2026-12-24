"""Remove one direct selection from a generated project using only its validated lock."""

from dataclasses import dataclass
import difflib
from hashlib import sha256
import json
from pathlib import Path
import re

from rattle_add import Edit, _exists, _lf
from rattle_catalog import _name, _sha
from rattle_inspect import why
from rattle_lock import PENDING, LockedPackage, Project, read_project, read_text
from rattle_vendor import verify_vendor


def register(sub):
    cli = sub.add_parser("remove", allow_abbrev=False,
                         help="drop a direct library selection while preserving sources and vendor files")
    cli.add_argument("library", metavar="[MODULE:]LIBRARY", help="a direct export shown by rattle-stack lock")
    cli.add_argument("--project", type=Path, action="append", help="generated project directory")
    cli.add_argument("--expect-plan", action="append", help="require the reviewed removal plan digest")
    cli.add_argument("--json", action="store_true")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="preview changes only (default)")
    mode.add_argument("--apply", action="store_true", help="write the reviewed dependency files")


def _without(current, selector):
    info = why(current, selector)
    module, key = info["module"], info["library"]
    if not info["direct"]:
        paths = ", ".join(" -> ".join(path) for path in info["paths"])
        raise ValueError(f"{module}:{key} is indirect. Still required by {paths}. "
                         "Only direct selections can be removed.")
    previous = current.find(module)
    direct = tuple(k for k in previous.direct if k != key)
    packages = [p for p in current.packages if p != previous]
    if direct:
        # Snapshot retains the original version, digest and full local file inventory.
        packages.append(LockedPackage.parse(previous.spec.snapshot(direct), direct))
    updated = Project(current.name, tuple(sorted(packages, key=lambda p: p.spec.module)))
    return updated, previous, f"{module}:{key}"


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _token(qualified, original_digest, proposed_digest):
    return _digest(json.dumps(["rattle-remove/1", qualified, original_digest, proposed_digest]))


def _recovery(receipt, selector, current, digest):
    """Recognize the narrow window after the lock was committed but before receipt retirement."""
    match = re.fullmatch(r"rattle-remove/1 ([^:\s]{1,64}):([^:\s]{1,64}) "
                         r"([0-9a-f]{64}) ([0-9a-f]{64})\n", receipt)
    if not match:
        raise ValueError("Another edit is pending or its receipt is invalid. Review the original edit.")
    module, key, original, token = match.groups()
    qualified = f"{_name(module, 'module')}:{_name(key, 'library')}"
    if selector != qualified and (selector != key or any(
            p.spec.module != module and key in p.spec.libraries for p in current.packages)):
        raise ValueError("A different removal is unfinished. Repeat the original selection.")
    if original == digest:
        return None  # The original lock is intact. Recompute and match the entire receipt.
    if qualified in current.direct() or _token(qualified, original, digest) != token:
        raise ValueError("The current lock does not match the pending removal. Review the project.")
    return qualified, token


@dataclass
class _Removal(Edit):
    # The prior package may already be gone when resuming after the final lock write.
    # Edit.apply only stages metadata here. No source or vendor tree is ever supplied.
    package: LockedPackage | None
    qualified: str
    token: str

    def _check_inputs(self):
        super()._check_inputs()
        if self.package and self.package.spec.local:
            spec = self.package.spec
            verify_vendor(self.root, spec.module, spec.version, spec.files)

    def report(self, dry_run):
        changes = self.changes()
        diff = "".join(line for name in changes for line in difflib.unified_diff(
            _lf(self.before[name]).splitlines(True), _lf(self.after[name]).splitlines(True),
            fromfile="a/" + name, tofile="b/" + name))
        module, key = self.qualified.split(":")
        remaining = self.project.find(module)
        reachable = remaining.spec.libraries if remaining else {}
        paths = why(self.project, self.qualified)["paths"] if key in reachable else []
        prior = self.package.spec if self.package else None
        return {
            "schema": "rattle-remove/1", "status": "dry_run" if dry_run else "applied",
            "project": self.project.name, "module": module, "library": key,
            "version": prior.version if prior else None, "sha256": prior.sha256 if prior else None,
            "removed_label": prior.libraries[key].label if prior else None,
            "review_crate": prior.libraries[key].crate if prior else None,
            "retained_vendor": prior.vendor_path if prior and prior.local else None,
            "pruned": sorted(prior.libraries.keys() - reachable.keys()) if prior else None,
            "closure": sorted(reachable), "paths": paths, "direct": self.project.direct(),
            "reachable_labels": [reachable[k].label for k in sorted(reachable)],
            "changed_files": changes, "diff": diff, "plan_sha256": self.token,
            "resuming": self.resuming, "already_committed": prior is None,
        }


def plan(args):
    if args.index:
        raise ValueError("Omit --index. Removal uses only the project lock.")
    if args.expect_plan and len(args.expect_plan) != 1:
        raise ValueError("Use --expect-plan only once.")
    if args.expect_plan:
        _sha(args.expect_plan[0], "--expect-plan")
    root = args.project
    identity = root.lstat()
    current = read_project(root, editing=True)
    original = current.lock_text()
    digest = _digest(original)
    pending = read_text(root / PENDING) if _exists(root, PENDING) else None
    finished = _recovery(pending, args.library, current, digest) if pending is not None else None
    if finished:
        qualified, token = finished
        updated, previous, receipt = current, None, pending
    else:
        updated, previous, qualified = _without(current, args.library)
        token = _token(qualified, digest, _digest(updated.lock_text()))
        receipt = f"rattle-remove/1 {qualified} {digest} {token}\n"
        if pending is not None and pending != receipt:
            raise ValueError("The pending removal differs from the requested edit. Review the project.")
    if args.expect_plan and args.expect_plan[0] != token:
        raise ValueError("The plan changed since review. Run a new dry run before applying.")

    # Accept only exact generated inputs or an already-written file from this same edit.
    after = {**updated.bazel_files(), "rattle.lock": updated.lock_text()}
    before = {}
    for name, expected in {**current.bazel_files(), "rattle.lock": original}.items():
        if not _exists(root, name):
            raise ValueError(f"Missing generated {name}.")
        text = read_text(root / name)
        normalized = _lf(text)
        if normalized != expected and not (pending and normalized == after[name]):
            raise ValueError(f"{name} differs from the generated project. Review the file before removal.")
        before[name] = text
        if "\r\n" in text:
            after[name] = after[name].replace("\n", "\r\n")
    return _Removal(root=root, identity=identity, project=updated, package=previous,
                    requested=(args.library,), before=before, after=after, vendor=None, sources=None,
                    receipt=receipt, resuming=pending is not None, qualified=qualified, token=token)


def run(args):
    edit = plan(args)
    report = edit.report(not args.apply)
    if args.apply:
        edit.apply()
    if args.json:
        print(json.dumps(report, sort_keys=True))
        return 0
    if report["resuming"]:
        print("Resuming the interrupted removal.")
    if report["already_committed"]:
        print("Confirmed the committed lock and retired the recovery receipt." if args.apply else
              "The lock already records the removal. Only the recovery receipt remains to be retired.")
    else:
        action = "Removed" if args.apply else "Would remove"
        print(f"{action} {report['removed_label']} from //:{report['project']}")
        print(f"Review imports and uses of {report['review_crate']}:: in your source.")
        if report["pruned"]:
            print("No longer reachable", ", ".join(f"{report['module']}:{key}" for key in report["pruned"]))
        for path in report["paths"]:
            print("Still required by", " -> ".join(path))
        for label in report["reachable_labels"]:
            print("Still reachable", label)
        if report["retained_vendor"]:
            print("Keeping", report["retained_vendor"])
    if args.apply:
        for name in report["changed_files"]:
            print("Updated", name)
    else:
        print(report["diff"], end="")
        print("Review the changes, then repeat with --apply --expect-plan", edit.token)
    return 0
