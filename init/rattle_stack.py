"""Manage Rattle packages and check state machines. Builds and agent requests are explicit."""

import argparse
from difflib import SequenceMatcher
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from urllib.request import HTTPRedirectHandler, Request, build_opener

import rattle_add
import rattle_bundle
import rattle_check
import rattle_demo
import rattle_doctor
import rattle_explore
import rattle_inspect
import rattle_init
import rattle_lock
import rattle_machine
import rattle_stack_mcp
import rattle_pack
import rattle_preview
import rattle_publish
import rattle_remove
import rattle_setup
import rattle_upgrade
from rattle_catalog import _unique, parse_catalog
from rattle_vendor import _read_relative

BASE = "https://rattle-stack.github.io/registry/"
# Resolve bundled modules directly, never a same-named executable from PATH.
LOCAL_COMMANDS = {
    "check": (rattle_check, "verify the project, or preview the build with --dry-run"),
    "lock": (rattle_lock, "inspect the dependency tree or check the local lock"),
    "pack": (rattle_pack, "pack a source library and its release catalog"),
}
LIMIT = 1024 * 1024
MODULE = re.compile(r"[a-z](?:[a-z0-9_.-]{0,62}[a-z0-9])?")
ID = re.compile(r"[a-z][a-z0-9_-]{0,96}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
SOURCE = re.compile(r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


class DirectOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Index redirects are disabled. Check the registry location.")


def field(value, pattern=None):
    if (not isinstance(value, str) or not value.strip() or len(value) > 1024
            or not value.isprintable() or (pattern and not pattern.fullmatch(value))):
        raise ValueError("Malformed registry field.")
    return value


def fetch(index: Path | None, relative: str) -> bytes:
    # The only network destination is the built-in registry. Catalog paths are
    # formed from validated identities, never from server-supplied URLs.
    if index is None:
        request = Request(BASE + relative, headers={"User-Agent": "rattle-init/" + rattle_init.__version__})
        with build_opener(DirectOnly).open(request, timeout=15) as response:
            raw = response.read(LIMIT + 1)
    else:
        name = index.name if relative == "index.json" else relative
        raw = _read_relative(index.parent, name)
    if len(raw) > LIMIT:
        raise ValueError("Registry metadata exceeds 1 MiB.")
    return raw


def parse(raw):
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(doc, dict):
        raise ValueError("Expected an object.")
    return doc


def read_index(index):
    return index_records(fetch(index, "index.json"))


def index_records(raw):
    """Parse the same validated metadata for CLI and read-only local clients."""
    doc = parse(raw)
    if (doc.get("schema") != "rattlestack-index/1" or not isinstance(doc.get("packages"), list)
            or not isinstance(doc.get("modules"), dict)):
        raise ValueError("Unsupported RattleStack index.")
    items = {}
    for row in doc["packages"]:
        if not isinstance(row, dict):
            raise ValueError("Malformed package.")
        uid = field(row["id"], ID)
        if uid in items or row["kind"] not in ("tool", "library", "example"):
            raise ValueError("Duplicate listing or unknown kind.")
        field(row["source"], SOURCE)
        field(row["version"], VERSION)
        field(row["name"], ID)
        if not isinstance(row["tags"], list):
            raise ValueError("Expected a list of tags.")
        for value in (row["author"], row["summary"], row["license"], *row["tags"]):
            field(value)
        if row["kind"] != "tool":
            field(row["module"], MODULE)
        items[uid] = row
    for module, info in doc["modules"].items():
        field(module, MODULE)
        field(info["source"], SOURCE)
        field(info["short"], ID)
        if not isinstance(info["versions"], dict) or not isinstance(info["yanked"], dict):
            raise ValueError("Invalid release history.")
        for version in info["versions"]:
            field(version, VERSION)
    return doc["modules"], items


def lookup(items, selector):
    key, sep, version = selector.partition("@")
    field(key, ID)
    if sep:
        field(version, VERSION)
    matches = [items[key]] if key in items else [row for row in items.values() if row["name"] == key]
    if len(matches) != 1:
        if not matches:
            ranked = []
            for row in items.values():
                id_score = SequenceMatcher(None, key, row["id"]).ratio()
                name_score = SequenceMatcher(None, key, row["name"]).ratio()
                score = max(id_score, name_score)
                if score >= 0.75:
                    ranked.append((-score, -id_score, row["id"]))
            suggestions = ", ".join(uid for _, _, uid in sorted(ranked)[:3])
            hint = f"Did you mean: {suggestions}?" if suggestions else "Try rattle-stack search."
            raise ValueError(f"Unknown listing {key}. {hint}")
        raise ValueError(f"Ambiguous listing {key}. Choose a full ID: " + ", ".join(r["id"] for r in matches))
    row = matches[0]
    if row["kind"] == "tool" and version and version != row["version"]:
        raise ValueError("Only the listed tool version is available.")
    return row, version or row["version"]


def verified_catalog(index, modules, row, version, *, loader=None):
    module = row["module"]
    info = modules[module]
    if row["source"] != info["source"] or row["id"] != info["short"] + "-" + row["name"].replace("_", "-"):
        raise ValueError("Publisher or package identity does not match the index.")
    if version in info["yanked"]:
        raise ValueError(f"{module}@{version} is withdrawn. Review the author's release notes.")
    available = info["versions"]
    if version not in available or row["name"] not in available[version]["exports"]:
        raise ValueError(f"Unknown version for {row['id']}.")
    raw, spec = (get_release(index, modules, module, version) if loader is None
                 else loader(module, version))
    if version == row["version"] and (row["artifact"] != {"sha256": spec.sha256, "url": spec.url}
                                      or row["target"] != spec.libraries[row["name"]].label):
        raise ValueError("Current listing conflicts with the release catalog.")
    return raw, spec


def get_release(index, modules, module, version):
    raw = fetch(index, f"modules/{field(module, MODULE)}/{field(version, VERSION)}/catalog.json")
    return validate_catalog_bytes(raw, modules, module, version)


def validate_catalog_bytes(raw, modules, module, version):
    info = modules[module]
    available = info["versions"]
    if sha256(raw).hexdigest() != available[version]["catalog_sha256"]:
        raise ValueError("Catalog checksum mismatch. No project changes were made.")
    doc = parse(raw)
    spec = parse_catalog(doc)
    if (spec.module != module or spec.version != version or spec.local
            or not spec.url.startswith(info["source"] + "/releases/download/")
            or not spec.url.endswith(".zip")
            or sorted(spec.libraries) != available[version]["exports"]):
        raise ValueError("Catalog does not match the publisher or selected release.")
    return raw, spec


def make_parser(json_mode=False):
    parser = rattle_init.argument_parser(json_mode, prog="rattle-stack", description=__doc__, allow_abbrev=False)
    rattle_init.version_flag(parser)
    parser.add_argument("--index", type=Path, action="append", help="local index.json and its modules/ tree for offline use")
    sub = parser.add_subparsers(dest="action", required=True)
    for command, (_, description) in LOCAL_COMMANDS.items():
        sub.add_parser(command, help=description)
    rattle_inspect.register(sub)
    rattle_doctor.register(sub)
    rattle_publish.register(sub)
    rattle_preview.register(sub)
    rattle_machine.register(sub)
    rattle_explore.register(sub)
    rattle_upgrade.register(sub)
    rattle_remove.register(sub)
    rattle_bundle.register(sub)
    rattle_setup.register(sub)
    rattle_demo.register(sub)
    rattle_stack_mcp.register(sub)
    search = sub.add_parser("search", help="search names, authors, descriptions and tags")
    search.add_argument("terms", nargs="*")
    search.add_argument("--json", action="store_true")
    show = sub.add_parser("show", help="review the publisher, source and exact pin")
    show.add_argument("package", metavar="ID[@X.Y.Z]")
    show.add_argument("--json", action="store_true")
    new = sub.add_parser("new", help="start a project, optionally with a dependency", allow_abbrev=False)
    new.add_argument("name")
    new.add_argument("--with", dest="package", action="append", metavar="ID[@X.Y.Z]")
    new.add_argument("--vscode", action="store_true")
    new.add_argument("--dry-run", action="store_true")
    add = sub.add_parser("add", help="preview or apply a dependency to a generated project", allow_abbrev=False)
    add.add_argument("package", metavar="ID[@X.Y.Z]")
    add.add_argument("--project", type=Path, action="append")
    add.add_argument("--json", action="store_true")
    mode = add.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write this change after review")
    mode.add_argument("--dry-run", action="store_true", help="preview edits (default)")
    return parser


def run(args):
    for attr, flag, default in (("index", "--index", None), ("project", "--project", Path(".")),
                                ("package", "--with", None)):
        values = getattr(args, attr, None)
        if isinstance(values, list):
            if len(values) != 1:
                raise ValueError(f"Use {flag} once.")
            setattr(args, attr, values[0])
        elif values is None:
            setattr(args, attr, default)
    if args.action == "doctor":
        return rattle_doctor.run(args)
    if args.action == "setup":
        return rattle_setup.run(args)
    if args.action == "demo":
        return rattle_demo.run(args)
    if args.action == "mcp":
        return rattle_stack_mcp.run(args)
    if args.action == "preview":
        return rattle_preview.run(args)
    if args.action == "model":
        return rattle_machine.run(args)
    if args.action == "explore":
        return rattle_explore.run(args)
    if args.action in ("upgrade", "rollback"):
        return rattle_upgrade.run(args)
    if args.action == "remove":
        return rattle_remove.run(args)
    if args.action == "bundle":
        if args.index:
            raise ValueError("Omit --index when bundling local archives.")
        return rattle_bundle.run(args)
    if args.action == "prepare":
        if args.index:
            raise ValueError("Omit --index when preparing an offline submission.")
        return rattle_publish.run(args)
    if args.action == "why":
        project = rattle_inspect.checked_project(args.project)
        return rattle_inspect.display(rattle_inspect.why(project, args.library), args.json)
    if args.action in LOCAL_COMMANDS:
        raise ValueError("Omit --index for local commands.")
    if args.action == "new" and not args.package:
        return rattle_init.main([args.name, *(["--vscode"] if args.vscode else []),
                                 *(["--dry-run"] if args.dry_run else [])])
    modules, items = read_index(args.index)
    if args.action == "audit":
        project = rattle_inspect.checked_project(args.project)
        report = rattle_inspect.audit(project, modules,
            lambda module, version: get_release(args.index, modules, module, version)[1])
        return rattle_inspect.display(report, args.json)
    if args.action == "search":
        hits = []
        for uid in sorted(items):
            row = items[uid]
            words = " ".join([uid, row["author"], row["name"], row["summary"], *row["tags"]]).casefold()
            if all(term.casefold() in words for term in args.terms):
                hits.append({k: row[k] for k in ("id", "version", "kind", "author", "source", "summary")})
        if args.json:
            print(json.dumps(hits))
        else:
            for hit in hits:
                print(f"{hit['id']}@{hit['version']}  {hit['kind']} by {hit['author']}\n  {hit['summary']}")
            if not hits:
                print("No matching listings.")
        return 0
    row, version = lookup(items, args.package)
    report = {"id": row["id"], "version": version, "author": row["author"], "source": row["source"],
              "page": BASE + "packages/" + row["id"] + "/"}
    if row["kind"] == "tool":
        if args.action != "show":
            raise ValueError("Select a library or example. Open the tool page for installation steps.")
    else:
        raw, spec = verified_catalog(args.index, modules, row, version)
        key = row["name"]
        report.update(module=spec.module, archive=spec.url, sha256=spec.sha256,
                      target=spec.libraries[key].label, closure=spec.closure([key]))
    if args.action == "show":
        if args.json:
            print(json.dumps(report))
        else:
            for name, value in report.items():
                print(f"{name:>9}  {value if isinstance(value, str) else ', '.join(value)}")
        return 0
    # Pass only validated data to the same local installers as user-supplied files.
    # Remote catalog instructions and source code are never executed.
    with TemporaryDirectory(prefix="rattlestack-catalog-") as temp:
        path = Path(temp) / "catalog.json"
        path.write_bytes(raw)
        if args.action == "new":
            # Keep bundled Core examples when their release and export match.
            pinned = (spec.module == "rattlestack_core" and spec.version == rattle_init.CORE_VERSION)
            opts = [] if pinned else ["--catalog", str(path)]
            if args.vscode:
                opts.append("--vscode")
            if args.dry_run:
                opts.append("--dry-run")
            return rattle_init.main([args.name, "--with", key, *opts])
        return rattle_add.main(["--project", str(args.project), "--catalog", str(path),
                                "--apply" if args.apply else "--dry-run",
                                *(["--json"] if args.json else []), f"{spec.module}:{key}"])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in LOCAL_COMMANDS:
        return LOCAL_COMMANDS[argv[0]][0].main(argv[1:])
    json_mode = rattle_init.wants_json(argv)
    parser = make_parser(json_mode)
    args = argparse.Namespace()
    try:
        parser.parse_args(argv, namespace=args)
        return run(args)
    except (KeyError, AttributeError, TypeError, RecursionError, OSError, ValueError, HTTPException) as exc:
        if json_mode or getattr(args, "json", False):
            reports = {"setup": rattle_setup.error_report, "doctor": rattle_doctor.error_report,
                       "model": rattle_machine.error_report}
            report = reports.get(getattr(args, "action", None))
            print(json.dumps(report(str(exc)) if report else {"status": "error", "error": str(exc)}))
        else:
            print(f"rattle-stack: {ascii(str(exc))[1:-1]}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
