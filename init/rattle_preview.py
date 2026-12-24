"""Review two releases offline. No install, build, network request or project edit."""

from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import re
import sys

from rattle_catalog import _reviewed_core, parse_catalog, read_json
from rattle_lock import read_text


SCOPE = ("Counts cover pub-marked functions by path and name. Files and imports may "
         "change without a signature change. No name resolution, build or proof was run.")
SCHEMA = "rattle-preview/1"
DEMO_BEFORE = """// A caller can reserve up to 16 slots.
#[total]
pub fn reserve(used: u8, extra: u8) -> u8
    requires room { used + extra ≤ 16 }
    ensures exact { result ≡ used + extra }
{
    used + extra
}

#[total]
pub fn capacity() -> u8
    ensures { result ≡ 16 }
{
    16
}
"""
DEMO_AFTER = """// The implementation still returns the sum.
#[total]
pub fn reserve(used: u8, extra: u8) -> u8
    requires room { used + extra ≤ 15 }
    ensures lower { used + extra ≤ result }
    ensures upper {
        result ≤ used + extra + 1
    }
{
    used + extra
}

#[total]
pub fn capacity() -> u8
    ensures { result ≡ 16 }
{
    16
}
"""


def register(sub):
    cli = sub.add_parser("preview", allow_abbrev=False, description=__doc__,
                         help="compare package files, exports and contracts offline")
    for side in ("before", "after"):
        cli.add_argument(side, nargs="?", help="local catalog or, with --index, ID@X.Y.Z")
        cli.add_argument(f"--{side}-zip", action="append", type=Path, metavar="PATH",
                         help="local copy of the ZIP for an HTTPS catalog")
    cli.add_argument("--demo", action="store_true", help="compare the built-in reserve example")
    cli.add_argument("--project", action="append", type=Path, dest="preview_project",
                     help="check the old pin and flag possible uses in src/lib.rt")
    cli.add_argument("--json", action="store_true", help="include changed declarations and metadata")


def reader():
    # Never search for clients, plugins or an executable inside the inspected package.
    try:
        import rattle_contracts
        for name in ("outline", "compare", "compare_declarations"):
            if not callable(getattr(rattle_contracts, name, None)):
                raise ImportError
    except ImportError as exc:
        raise ValueError("Preview needs the optional contract reader. In this environment run "
                         "python -m pip install rattle-contracts==0.3.1") from exc
    return rattle_contracts


def _one(paths, name):
    if not paths:
        return None
    if len(paths) != 1:
        raise ValueError(f"Use --{name} only once.")
    return paths[0]


def _sources(side, spec, catalog, archive):
    if spec.local:
        if archive:
            raise ValueError(f"Omit --{side}-zip for an adjacent local archive.")
        archive = catalog.parent / spec.url[2:]
    elif archive is None:
        raise ValueError(f"Pass --{side}-zip PATH for the HTTPS release. Preview never downloads files.")
    validate_release(spec, side)
    try:
        return spec.verified_zip(archive)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot verify {side} ZIP. {exc}") from exc


def validate_release(spec, side):
    if not spec.files:
        raise ValueError(f"The {side} catalog needs a complete file inventory.")
    if spec.module == "rattlestack_core":
        expected = _reviewed_core(spec.version)
        if expected and set(spec.libraries) != set(expected["libraries"]):
            raise ValueError(f"Use the complete {side} Core catalog, not a selection from a lock.")


def inputs(args):
    """Read explicit files, or require both exact versions in a supplied offline index."""
    if not args.before or not args.after:
        raise ValueError("Provide two catalogs or use --demo.")
    left_zip = _one(args.before_zip, "before-zip")
    right_zip = _one(args.after_zip, "after-zip")
    if args.index is not None:
        from rattle_stack import lookup, read_index, verified_catalog

        modules, items = read_index(args.index)

        def pinned(selector):
            if "@" not in selector:
                raise ValueError("Use explicit ID@X.Y.Z versions with the local index.")
            row, version = lookup(items, selector)
            if row["kind"] == "tool":
                raise ValueError("Choose a library or example, not a tool.")
            return verified_catalog(args.index, modules, row, version)[1]

        before, after = pinned(args.before), pinned(args.after)
    else:
        before = parse_catalog(read_json(Path(args.before)))
        after = parse_catalog(read_json(Path(args.after)))
    if before.module != after.module:
        raise ValueError("Both catalogs must describe the same module.")
    if before.version == after.version:
        raise ValueError("Choose two distinct versions. Replacing a published pin is unsafe.")
    old = _sources("before", before, Path(args.before), left_zip)
    new = _sources("after", after, Path(args.after), right_zip)
    return before, old, after, new


def _outline(api, data, path, side):
    try:
        functions, context = api.outline(data.decode("utf-8"), path)
        return [fn for fn in functions if fn.signature.public], context
    except (ValueError, IndexError, RecursionError) as exc:
        raise ValueError(f"Cannot read {side} declarations in {path}. {exc}") from exc


def _kind(old, new):
    return "added" if old is None else "removed" if new is None else "modified"


def _declaration(fn):
    if fn is None:
        return None
    return {"line": fn.span.start.line, "text": fn.text}


def compare_files(api, old, new):
    edits, context, files = [], [], []
    previous = current = 0
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) != new.get(path):
            files.append({"path": path, "kind": _kind(old.get(path), new.get(path))})
        if not path.endswith(".rt"):
            continue
        left, a = _outline(api, old.get(path, b""), path, "before")
        right, b = _outline(api, new.get(path, b""), path, "after")
        previous += len(left)
        current += len(right)
        for change in api.compare(left, right):
            edits.append(dict(path=path, name=change.name, kind=change.kind, fields=list(change.fields),
                              before=_declaration(change.before), after=_declaration(change.after)))
        for kind, item in api.compare_declarations(a, b):
            context.append(dict(path=path, kind=kind, category=item.kind, name=item.name,
                                line=item.span.start.line))
    counts = Counter(change["kind"] for change in edits)
    return dict(files=files, context=context, functions=dict(
        before=previous, after=current, unchanged=previous - counts["removed"] - counts["modified"],
        added=counts["added"], removed=counts["removed"], modified=counts["modified"], changes=edits))


def _library(export):
    if export is None:
        return None
    return dict(asdict(export), uses=list(export.uses))


def exports(before, after):
    changes = []
    for key in sorted(before.libraries.keys() | after.libraries.keys()):
        old = _library(before.libraries.get(key))
        new = _library(after.libraries.get(key))
        if old != new:
            changes.append(dict(library=key, kind=_kind(old, new), before=old, after=new))
    return changes


def _identity(spec):
    return dict(version=spec.version, sha256=spec.sha256, url=spec.url,
                files_verified=len(spec.files), libraries=sorted(spec.libraries))


def _caller(root, spec, members, report):
    from rattle_inspect import checked_project

    project = checked_project(root)
    selected = project.find(spec.module)
    if not selected or selected.spec.snapshot(selected.direct) != spec.snapshot(selected.direct, members):
        raise ValueError("The project's lock does not match the before catalog.")
    code = read_text(root / "src/lib.rt")
    changes = report["functions"]["changes"]
    names = {item["name"].split("::")[-1] for item in changes if item["kind"] != "added"}
    names.update(item["before"]["crate"] for item in report["exports"] if item["before"])
    mentions = []
    for number, line in enumerate(code.splitlines(), 1):
        tokens = set(re.findall(r"[A-Za-z_]\w*", line))
        for name in sorted(names & tokens):
            mentions.append({"line": number, "name": name})
    return {"project": project.name, "source": "src/lib.rt", "direct": list(selected.direct),
            "selected": spec.closure(selected.direct), "mentions": mentions,
            "scope": "Text matches only. Aliases and other files may be missed. Comments may match."}


def release_diff(api, before, old, after, new):
    if before.module != after.module or before.version == after.version:
        raise ValueError("Select two distinct versions of the same module.")
    return dict(module=before.module, before=_identity(before), after=_identity(after),
                exports=exports(before, after), **compare_files(api, old, new))


def compare(args):
    api = reader()
    root = _one(args.preview_project, "project")
    report = dict(schema=SCHEMA, status="ok", demo=args.demo, scope=SCOPE)
    if args.demo:
        if args.index or args.before or args.after or args.before_zip or args.after_zip or root:
            raise ValueError("Use --demo without package or project arguments.")
        report.update(module="reserve_example", before=None, after=None, exports=[],
                      **compare_files(api, {"src/lib.rt": DEMO_BEFORE.encode()},
                                      {"src/lib.rt": DEMO_AFTER.encode()}))
    else:
        before, old, after, new = inputs(args)
        report.update(release_diff(api, before, old, after, new))
        if root:
            report["caller"] = _caller(root, before, old, report)
    return report


def _lines(report):
    if report["demo"]:
        yield "Reserve a slot  |  Built-in example, no package files"
    else:
        a, b = report["before"], report["after"]
        yield f"{report['module']}  {a['version']} -> {b['version']}"
        yield f"Checked both ZIPs and {a['files_verified']} + {b['files_verified']} file digests against the supplied catalogs."
    f = report["functions"]
    yield (f"Public declarations  {f['before']} -> {f['after']}   {f['added']} added   "
           f"{f['modified']} modified   {f['removed']} removed")
    for item in report["exports"]:
        yield f"  {item['kind']} export {item['library']}"
        for sign, key in (("-", "before"), ("+", "after")):
            if item[key]:
                lib = item[key]
                yield f"    {sign} {lib['label']}  uses {lib['uses']}  example {lib['symbol'] or '-'}"
    for item in f["changes"]:
        yield f"  {item['kind']} {item['path']}  {item['name']}  {', '.join(item['fields'])}".rstrip()
        if item["kind"] == "modified":
            for sign, key in (("-", "before"), ("+", "after")):
                side = item[key]
                for line, content in enumerate(side["text"].splitlines(), side["line"]):
                    yield f"    {sign} {line:4}  {content}"
    for entry in report["context"]:
        yield f"  {entry['kind']} {entry['category']} {entry['path']}:{entry['line']}  {entry['name']}"
    if report["demo"]:
        yield "reserve(15, 1) used to meet the limit. It now exceeds 15."
        yield "reserve(4, 2) still returns 6 here. The new contract also permits 7."
    else:
        yield "All changed files"
        for entry in report["files"]:
            yield f"  {entry['kind']:8} {entry['path']}"
    if "caller" in report:
        caller = report["caller"]
        yield f"Possible uses in {caller['project']}  {caller['scope']}"
        for entry in caller["mentions"]:
            yield f"  {caller['source']}:{entry['line']}  {entry['name']}"
    yield report["scope"]


def _printable(line):
    # Source declarations can include comments and control characters.
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in line)


def run(args):
    result = compare(args)
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        text = "\n".join(_printable(line) for line in _lines(result))
        print(text.encode(sys.stdout.encoding or "utf-8", "backslashreplace").decode(sys.stdout.encoding or "utf-8"))
    return 0
