"""Build a local, reproducible source ZIP and catalog from a Rattle package manifest."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import stat
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from rattle_catalog import parse_catalog, read_json
from rattle_init import argument_parser, version_flag, wants_json
from rattle_vendor import SOURCE_LIMIT, check_module, read_member as _read_member, require_layout, source_layout


CATALOG_LIMIT = 1024 * 1024


def _plan(manifest: dict, url: str | None) -> dict:
    fields = {"schema", "module", "version", "libraries", "files"}
    if set(manifest) != fields or manifest["schema"] != "rattle-package/1":
        raise ValueError("Expected a rattle-package/1 manifest with module, version, libraries and files.")
    names = manifest["files"]
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("files must be a list of relative file paths.")
    source_layout(names)

    prefix = f'{manifest["module"]}-{manifest["version"]}'
    filename = prefix + ".zip"
    if url is not None and not (url.startswith("https://") and url.endswith("/" + filename)):
        raise ValueError(f"--url must be an HTTPS URL ending in /{filename}.")

    # Apply the installer's checks to the entire plan before opening a single source.
    pending = "0" * 64
    catalog = {
        **manifest,
        "schema": "rattle-catalog/1",
        "strip_prefix": prefix,
        "url": url or "./" + filename,
        "sha256": pending,
        "files": dict.fromkeys(sorted(names), pending),
    }
    parse_catalog(catalog)
    require_layout(names, (lib["label"] for lib in catalog["libraries"].values()))
    return catalog


def _build(manifest: Path, url: str | None) -> tuple[str, bytes, bytes]:
    catalog = _plan(read_json(manifest), url)
    root = manifest.parent.resolve(strict=True)
    prefix = catalog["strip_prefix"]
    output = BytesIO()
    total = 0
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        for name in catalog["files"]:
            data = _read_member(root, name)
            if name == "MODULE.bazel":
                check_module(data, catalog["module"], catalog["version"])
            total += len(data)
            if total > SOURCE_LIMIT:
                raise ValueError("The listed source files exceed 32 MiB in total.")
            catalog["files"][name] = sha256(data).hexdigest()
            # The ZIP epoch, Unix file type and 0644 mode are independent of the checkout.
            entry = ZipInfo(prefix + "/" + name)
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, data)
    payload = output.getvalue()
    catalog["sha256"] = sha256(payload).hexdigest()
    parse_catalog(catalog)
    metadata = (json.dumps(catalog, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(metadata) > CATALOG_LIMIT:
        raise ValueError("The generated catalog exceeds 1 MiB.")
    return prefix + ".zip", payload, metadata


def main(argv: list[str] | None = None) -> int:
    json_mode = wants_json(argv)
    cli = argument_parser(
        json_mode, prog="rattle-pack", description=__doc__, allow_abbrev=False,
        epilog="List only MODULE.bazel, BUILD.bazel, LICENSE, NOTICE, .rt and .antt files. "
               "Review their contents for secrets. This offline command does not run Bazel, "
               "check proofs, upload files or verify the release URL.",
    )
    version_flag(cli)
    cli.add_argument("manifest", type=Path, help="local rattle-package/1 JSON manifest")
    cli.add_argument("--out", type=Path, help="new output directory, required when writing")
    cli.add_argument("--url", help="future HTTPS archive URL, default ./MODULE-VERSION.zip")
    preview = cli.add_mutually_exclusive_group()
    preview.add_argument("--dry-run", action="store_true", help="validate and hash without writing files")
    preview.add_argument("--list", action="store_true", help="show the exact archive members without writing")
    cli.add_argument("--json", action="store_true", help="print the catalog or, with --list, the member names")
    try:
        args = cli.parse_args(argv)
        if not (args.out or args.dry_run or args.list):
            cli.error("provide --out NEW_DIR, or use --list or --dry-run")
        if args.out and args.list:
            cli.error("omit --out with --list")
        if args.out and (args.out.exists() or args.out.is_symlink()):
            raise ValueError(f"{args.out} already exists. Choose a new directory.")
        filename, payload, metadata = _build(args.manifest, args.url)
        if args.list:
            members = list(json.loads(metadata)["files"])
            print(json.dumps(members) if args.json else "\n".join(members))
            return 0
        if not args.dry_run:
            args.out.mkdir(parents=True, exist_ok=False)
            for name, contents in ((filename, payload), ("catalog.json", metadata)):
                with (args.out / name).open("xb") as stream:
                    stream.write(contents)
    except (OSError, ValueError) as exc:
        if json_mode:
            print(json.dumps({"status": "error", "error": str(exc)}))
            return 2
        cli.error(str(exc))
    if args.json:
        print(metadata.decode("utf-8"), end="")
        return 0
    action = "Would create" if args.dry_run else "Created"
    dest = args.out or Path(".")
    message = f"{action} {dest / filename} and {dest / 'catalog.json'}"
    try:
        print(message)
    except UnicodeEncodeError:
        print(message.encode("ascii", "backslashreplace").decode("ascii"))
    print("SHA-256", sha256(payload).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
