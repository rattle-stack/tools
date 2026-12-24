"""Plan or apply one explicit module version change in a generated project."""

from pathlib import Path
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from rattle_add import Edit
from rattle_catalog import parse_catalog, read_json
from rattle_lock import LockedPackage, read_project


def register(sub):
    for command, direction in (("upgrade", "newer"), ("rollback", "previous")):
        cli = sub.add_parser(command, allow_abbrev=False,
                             help=f"review or apply an explicit {direction} version of a locked package")
        cli.add_argument("selector", nargs="?", metavar="ID@X.Y.Z")
        cli.add_argument("--catalog", type=Path, action="append",
                         help="use one trusted release catalog instead of the registry")
        cli.add_argument("--archive", type=Path, action="append",
                         help="local copy of the ZIP for an HTTPS release")
        cli.add_argument("--project", type=Path, action="append", help="generated project directory")
        cli.add_argument("--expect-sha256", action="append", help="require the archive digest seen during review")
        cli.add_argument("--expect-plan", action="append", help="require the reviewed lock transition and selection")
        cli.add_argument("--json", action="store_true")
        group = cli.add_mutually_exclusive_group()
        group.add_argument("--apply", action="store_true", help="write the reviewed dependency files")
        group.add_argument("--dry-run", action="store_true", help="preview edits only (default)")


def _single(values, name):
    if not values:
        return None
    if len(values) > 1:
        raise ValueError(f"Use --{name} only once.")
    return values[0]


def _release(args, current):
    # Import lazily to share the exact listing, publisher and withdrawal checks used by add.
    from rattle_stack import ID, VERSION, get_release, lookup, read_index, verified_catalog

    path = _single(args.catalog, "catalog")
    if bool(path) == bool(args.selector):
        raise ValueError("Choose one exact ID@X.Y.Z or one --catalog file.")
    if path:
        if args.index:
            raise ValueError("Omit --index when using an explicit catalog.")
        spec = parse_catalog(read_json(path))
        return spec, path
    name, _, pin = args.selector.partition("@")
    if not ID.fullmatch(name) or not VERSION.fullmatch(pin):
        raise ValueError("Supply an explicit version, for example core-binary@0.2.0.")
    modules, entries = read_index(args.index)
    row, version = lookup(entries, args.selector)
    if row["kind"] == "tool":
        raise ValueError("Only libraries can be upgraded in a generated project.")
    old = current.find(row["module"])
    if old is None or row["name"] not in old.direct:
        raise ValueError("Choose a direct dependency shown by rattle-stack lock.")
    info = modules[row["module"]]
    if old.spec.local or old.spec.version not in info["versions"]:
        raise ValueError("The existing pin is outside this index. Use a trusted --catalog instead.")
    # A withdrawn old pin may still be upgraded. Never accept an altered one.
    _, prior = get_release(args.index, modules, old.spec.module, old.spec.version)
    old.compare(prior, None)
    return verified_catalog(args.index, modules, row, version)[1], None


def _version(value):
    return tuple(int(i) for i in value.split("."))


def _publisher(url: str) -> tuple[str, str | None, str | None]:
    location = urlsplit(url)
    host = location.hostname
    if host is None:
        raise ValueError("An HTTPS package needs a publisher host.")
    if host == "github.com":
        parts = location.path.split("/")
        if len(parts) < 7 or parts[3:5] != ["releases", "download"]:
            raise ValueError("Use a GitHub release URL with an identifiable owner and repository.")
        return host, parts[1].casefold(), parts[2].casefold()
    return host, None, None


def plan(args):
    root = args.project
    identity = root.lstat()
    current = read_project(root, editing=True)
    archive = _single(args.archive, "archive")
    expected = _single(args.expect_sha256, "expect-sha256")
    reviewed = _single(args.expect_plan, "expect-plan")
    for pin in (expected, reviewed):
        if pin is not None and not re.fullmatch("[0-9a-f]{64}", pin):
            raise ValueError("Expected a 64-character lowercase SHA-256 digest.")
    spec, path = _release(args, current)
    item = current.find(spec.module)
    if not item:
        raise ValueError("The selected module is absent from the lock. Use add for new dependencies.")
    prior = item.spec
    if prior.local != spec.local:
        raise ValueError("Cannot switch between vendored and HTTPS sources in a version change.")
    if not prior.local and _publisher(prior.url) != _publisher(spec.url):
        raise ValueError("Publisher changed. Review migration separately.")
    if expected is not None and expected != spec.sha256:
        raise ValueError("The requested SHA-256 differs from the selected release.")
    if prior.version != spec.version and ((_version(prior.version) < _version(spec.version)) != (args.action == "upgrade")):
        raise ValueError("Use upgrade for a newer version or rollback for an older version.")
    missing = set(item.direct) - spec.libraries.keys()
    if missing:
        raise ValueError("This version drops direct dependencies: " + ", ".join(sorted(missing)))
    if spec.local and archive:
        raise ValueError("Omit --archive for a catalog with an adjacent ZIP.")
    if not spec.local and path and archive is None:
        raise ValueError("Supply --archive PATH to verify an explicit HTTPS catalog offline.")
    sources = spec.local_sources(path) if spec.local else None
    if archive:
        spec.verified_zip(archive)
    updated = LockedPackage.parse(spec.snapshot(item.direct, sources), item.direct)
    if prior.version == spec.version and updated.spec.snapshot(item.direct) != prior.snapshot(item.direct):
        raise ValueError("A different release cannot replace a pin at the same version.")
    edit = Edit.prepare(root, identity, current, updated, item.direct, sources, operation=args.action)
    # Bind the full transition, including URL, selected targets, graph and other pins.
    contents = [args.action, current.lock_text(), edit.project.lock_text(), bool(archive or spec.local)]
    token = sha256(json.dumps(contents, separators=(",", ":")).encode()).hexdigest()
    # The lock is the last file committed. An interruption between that write
    # and retiring the matching receipt needs no further package changes.
    finished = edit.resuming and not edit.changes() and not edit.vendor and prior.version == spec.version
    if reviewed is not None and token != reviewed and not finished:
        raise ValueError("The plan changed since review. Run a new dry run before applying.")
    return edit, prior, bool(archive or spec.local), token


def run(args):
    edit, prior, verified, token = plan(args)
    report = edit.report(not args.apply)
    report.update(schema="rattle-version-edit/1", operation=args.action, previous_version=prior.version,
                  previous_sha256=prior.sha256, sha256_checked=verified, plan_sha256=token,
                  previous_closure=prior.closure(edit.package.direct),
                  previous_vendor=prior.vendor_path if prior.local else None)
    if args.apply:
        edit.apply()
    if args.json:
        print(json.dumps(report, sort_keys=True))
        return 0
    print(f"{report['module']}  {prior.version} -> {report['version']}  ({report['status']})")
    print("SHA-256", report["sha256"])
    if not verified:
        print("Registry catalog checked. Bazel will verify archive bytes at build time.")
    if report["status"] == "unchanged":
        return 0
    if args.apply:
        for path in report["changed_files"]:
            print("Updated", path)
        print("Review the source and build rules before running rattle-stack check.")
    else:
        print(report["diff"], end="")
        print("Review the changes, then repeat with --apply --expect-plan", token)
    if prior.local:
        print("The previous vendor directory stays in place for a verified return to that release.")
    return 0
