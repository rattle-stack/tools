"""Collect the source archives a locked project needs for a build without downloads."""

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from rattle_catalog import _regular, safe_member
from rattle_inspect import checked_project
from rattle_vendor import read_member


SCHEMA = "rattle-bundle/1"
ARCHIVE_LIMIT = 64 * 1024 * 1024
NOTICES = ("LICENSE", "NOTICE")
SCOPE = ("Covers the source archives and vendored trees pinned in rattle.lock. Bazel, the Rattle "
         "toolchain and their own dependencies are provisioned separately.")


def register(sub):
    cli = sub.add_parser("bundle", allow_abbrev=False,
                         help="collect the locked source archives for a build without downloads")
    cli.add_argument("--project", type=Path, action="append", metavar="DIR", help="generated project directory")
    cli.add_argument("--archives", type=Path, action="append", metavar="DIR",
                     help="folder of release archives you already downloaded")
    cli.add_argument("--out", type=Path, action="append", metavar="DIR",
                     help="new folder for the bundle. Omit to check the archives only")
    cli.add_argument("--json", action="store_true")


def _once(values, flag, required=False):
    if not values:
        if required:
            raise ValueError(f"Provide {flag} DIR.")
        return None
    if len(values) != 1:
        raise ValueError(f"Use {flag} once.")
    return values[0]


def _folder(path, flag):
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"Provide a real directory for {flag}.")
    return path


def _notice(name):
    return PurePosixPath(name).name in NOTICES


def _archive(spec, folder, row, problems):
    """Return the exact reviewed bytes and notice files, or record why the archive is unusable."""
    name = row["file"]
    label = f"{spec.module} {spec.version}"
    try:
        with _regular(folder / name, ARCHIVE_LIMIT) as stream:
            payload = stream.read(ARCHIVE_LIMIT + 1)
    except FileNotFoundError:
        problems.append({"module": spec.module, "version": spec.version, "file": name, "problem": "missing",
                         "expected": spec.sha256, "found": None, "url": spec.url})
        return None, {}
    found = sha256(payload).hexdigest()
    if len(payload) > ARCHIVE_LIMIT or found != spec.sha256:
        problems.append({"module": spec.module, "version": spec.version, "file": name, "problem": "changed",
                         "expected": spec.sha256, "found": found, "url": spec.url})
        return None, {}
    row["size"] = len(payload)
    if not name.endswith(".zip"):
        # The digest pins the bytes. Other archive formats are not opened here.
        row.update(inspected=False, notices=None)
        return payload, {}
    try:
        members = spec.verified_bytes(payload)
    except ValueError as exc:
        raise ValueError(f"{name} for {label} matches its pin but is not a usable source ZIP. {exc}") from exc
    notices = {member: data for member, data in members.items() if _notice(member)}
    row.update(inspected=True, members=len(members))
    return payload, notices


def plan(root, folder):
    """Validate every locked package. Read each archive once and keep exactly the checked bytes."""
    project = checked_project(root)
    with _regular(root / "rattle.lock", 1024 * 1024) as stream:
        lock_digest = sha256(stream.read()).hexdigest()
    rows, files, problems, owners = [], {}, [], {}
    for item in project.packages:
        spec = item.spec
        label = safe_member(f"{spec.module}-{spec.version}")
        row = {"module": spec.module, "version": spec.version, "sha256": spec.sha256,
               "direct": list(item.direct), "closure": spec.closure(item.direct)}
        if spec.local:
            # read_project already compared every vendored file with the lock.
            row.update(source="vendored", path=spec.vendor_path, files=len(spec.files))
            notices = {}
            for member in sorted(name for name in spec.files if _notice(name)):
                data = read_member(root / "vendor" / label, member)
                if sha256(data).hexdigest() != spec.files[member]:
                    raise ValueError(f"Changed vendored file {label}/{member}.")
                notices[member] = data
        else:
            name = safe_member(PurePosixPath(urlsplit(spec.url).path).name)
            other = owners.setdefault(name.lower(), f"{spec.module} {spec.version}")
            if other != f"{spec.module} {spec.version}":
                raise ValueError(f"{other} and {spec.module} {spec.version} both download a file named "
                                 f"{name!r}. One archive folder cannot hold both.")
            row.update(source="archive", url=spec.url, file=name)
            payload, notices = _archive(spec, folder, row, problems)
            if payload is not None:
                files[f"distdir/{name}"] = payload
        if row.get("notices", ()) is not None:
            row["notices"] = [{"path": member, "sha256": sha256(data).hexdigest()}
                              for member, data in sorted(notices.items())]
            for member, data in notices.items():
                files[f"licenses/{label}/{member}"] = data
        rows.append(row)
    manifest = {"schema": SCHEMA, "project": project.name, "lock_sha256": lock_digest,
                "distdir": "distdir", "packages": rows, "scope": SCOPE}
    return manifest, files, problems


def _write(out, files):
    """Create a new tree only. The manifest goes last, so an interrupted copy is recognizable."""
    try:
        os.mkdir(out)
    except FileExistsError as exc:
        raise ValueError(f"{out} already exists. Choose a new --out folder.") from exc
    (out / "distdir").mkdir()
    for name in sorted(files, key=lambda item: (item == "bundle.json", item)):
        target = out.joinpath(*name.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "xb") as stream:
            stream.write(files[name])


def _describe(problem):
    label = f"{problem['module']} {problem['version']}"
    if problem["problem"] == "missing":
        return f"Missing {problem['file']} for {label}. Download {problem['url']} into the archive folder."
    return (f"{problem['file']} does not match the pin for {label}. Expected SHA-256 "
            f"{problem['expected']}, found {problem['found']}.")


def run(args):
    folder = _folder(_once(args.archives, "--archives", required=True), "--archives")
    out = _once(args.out, "--out")
    if out is not None:
        if os.path.lexists(out):
            raise ValueError(f"{out} already exists. Choose a new --out folder.")
        _folder(out.parent, "the parent of --out")
    manifest, files, problems = plan(args.project, folder)
    report = dict(manifest, status="incomplete" if problems else "checked", problems=problems,
                  out=None, archives=sum(name.startswith("distdir/") for name in files),
                  notice_files=sum(name.startswith("licenses/") for name in files))
    if out is not None and not problems:
        files["bundle.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
        _write(out, files)
        report.update(status="written", out=str(out))
    if args.json:
        print(json.dumps(report))
        return 2 if problems else 0
    print(f"//:{manifest['project']}")
    for row in manifest["packages"]:
        if row["source"] == "vendored":
            detail = f"vendored in {row['path']}, {row['files']} files checked"
        elif "size" in row:
            detail = f"{row['file']}, {row['size']} bytes"
            if not row["inspected"]:
                detail += ", digest only"
        else:
            detail = f"{row['file']} is not ready"
        print(f"  {row['module']} {row['version']}  {detail}")
    if not manifest["packages"]:
        print("  No selected packages.")
    for problem in problems:
        print("  " + _describe(problem))
    if problems:
        print("No bundle was written.")
        return 2
    summary = (f"{report['archives']} archive{'' if report['archives'] == 1 else 's'} and "
               f"{report['notice_files']} license and notice files")
    if out is None:
        print(f"Checked {summary}. Add --out NEW_FOLDER to write the bundle.")
        return 0
    print(f"Wrote {summary} to {out} with bundle.json.")
    print("On the build machine, with Bazel and the toolchain already provisioned, run")
    print(f"  rattle-stack check --locked --distdir {out / 'distdir'} --no-download")
    return 0
