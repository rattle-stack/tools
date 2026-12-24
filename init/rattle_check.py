"""Build one trusted Rattle target and optionally summarize compiler diagnostics."""

import argparse
from dataclasses import asdict
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys

from rattle_init import _build_args, _name, version_flag


class _CLI(argparse.ArgumentParser):
    def error(self, message):
        # Keep --json machine-readable even for an invalid command line.
        raise ValueError(message)


def _target(explicit: str | None) -> str:
    module = Path("MODULE.bazel")
    if not module.is_file():
        raise ValueError("Run from the project root containing MODULE.bazel.")
    if explicit is not None:
        # Exclude target patterns, repository aliases, traversal and extra flags.
        part = r"[A-Za-z0-9_][A-Za-z0-9_.+-]*"
        label = re.fullmatch(rf"//(?:{part}(?:/{part})*)?:({part})", explicit)
        if not label or label[1] in {"all", "all-targets"}:
            raise ValueError("Use one exact --target //path:name or //:name, without wildcards.")
        return explicit

    hint = "Cannot infer a single generated library. Pass --target //path:name or //:name."
    header = re.match(r'module\(name = "([a-z0-9_]+)"\)\n', module.read_text(encoding="utf-8"))
    build = Path("BUILD.bazel")
    if not header or not build.is_file():
        raise ValueError(hint)
    try:
        name = _name(header[1])
    except argparse.ArgumentTypeError as exc:
        raise ValueError(hint) from exc
    # Match only the generator's root rule. Do not evaluate Starlark or guess
    # a label from a folder name, a macro or a multi-target build file.
    literal_list = r'\[\s*(?:"[^"\n]*"\s*,\s*)*(?:"[^"\n]*"\s*)?\]'
    deps = rf'deps\s*=\s*{literal_list},\s*'
    visibility = r'visibility\s*=\s*\["//visibility:public"\],\s*'
    library = (
        r'load\("@rattle//bazel:rules\.bzl", "rattle_library"\)\s*'
        rf'rattle_library\(\s*name\s*=\s*"{name}",\s*'
        rf'(?:{visibility}(?:{deps})?|{deps}{visibility})\)\s*'
    )
    if not re.fullmatch(library, build.read_text(encoding="utf-8")):
        raise ValueError(hint)
    return f"//:{name}"


def _check_locks(locked: bool) -> None:
    if not locked:
        # Only absence opts out. A dangling symlink must still reach validation.
        try:
            Path("rattle.lock").lstat()
        except FileNotFoundError:
            return

    try:
        from rattle_lock import check_project
    except ImportError as exc:
        raise ValueError(f"Cannot load the rattle.lock validator. Check your rattle-init installation. {exc}") from exc

    check_project(Path("."))
    if locked:
        try:
            info = Path("MODULE.bazel.lock").lstat()
        except FileNotFoundError as exc:
            raise ValueError("Missing MODULE.bazel.lock. Run rattle-check without --locked first.") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular MODULE.bazel.lock with no symbolic or hard links.")


def _lock_hashes() -> dict[str, bytes]:
    """Detect a changed, missing or redirected lock even when a build exits successfully."""
    from rattle_catalog import _regular

    hashes = {}
    for name in ("rattle.lock", "MODULE.bazel.lock"):
        with _regular(Path(name), sys.maxsize) as stream:
            hashes[name] = file_digest(stream, "sha256").digest()
    return hashes


def _verify_unchanged(report: dict, before: dict[str, bytes]) -> None:
    try:
        after = _lock_hashes()
        changed = [name for name in before if before[name] != after[name]]
        if changed:
            raise ValueError("Changed " + ", ".join(changed))
    except (OSError, ValueError) as exc:
        report.update(status="failed", exit_code=report["exit_code"] or 2,
                      error=f"Locked build did not preserve both lockfiles. {exc}")


def _distdir(value: str) -> str:
    """Resolve a prepared archive folder to the absolute path Bazel needs. Never create it."""
    path = Path(value)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Use --distdir with an existing archive folder, such as the distdir of a bundle.")
    resolved = str(path.resolve(strict=True))
    if resolved.startswith("-") or any(ord(c) < 32 for c in resolved):
        raise ValueError("Unsupported --distdir path.")
    return resolved


def _command(target: str, dry_run: bool, locked: bool = False, distdir: str | None = None,
             no_download: bool = False) -> list[str]:
    home = os.environ.get("RATTLE_HOME")
    module = Path(home or "$RATTLE_HOME") / "rattle"
    if not dry_run:
        if not home or not module.is_absolute():
            raise ValueError("Set RATTLE_HOME to the absolute directory containing rattle/MODULE.bazel.")
        if not (module / "MODULE.bazel").is_file():
            raise ValueError(f"Missing {module / 'MODULE.bazel'}. Check RATTLE_HOME.")
        compiler = module / "build/rattle"
        if not compiler.is_file() or not os.access(compiler, os.X_OK):
            raise ValueError(f"Expected an executable at {compiler}. Use a built Rattle toolchain.")
        if shutil.which("bazel") is None:
            raise ValueError("Cannot find bazel on PATH. Install Bazel or Bazelisk as bazel.")
    args = _build_args(target.split(":")[1], str(module) if home else "$RATTLE_HOME/rattle")
    args[-1] = target
    if locked:
        args.insert(-1, "--lockfile_mode=error")
    if distdir is not None:
        args.insert(-1, "--distdir=" + distdir)
    if no_download:
        # Bazel still serves the repository cache and --distdir. Other fetches fail.
        args.insert(-1, "--repository_disable_download")
    return ["bazel", *args]


def _build(report: dict) -> list[str]:
    """Forward the original merged log while Bazel runs, even without a parser."""
    try:
        import rattle_goals
    except Exception as exc:
        # An absent or incompatible optional package cannot block a build.
        if not isinstance(exc, ModuleNotFoundError) or exc.name != "rattle_goals":
            report["diagnostic_error"] = str(exc)
        rattle_goals = None

    lines = []
    with subprocess.Popen(report["command"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        for raw in proc.stdout:
            if hasattr(sys.stderr, "buffer"):
                sys.stderr.buffer.write(raw)
            else:
                sys.stderr.write(raw.decode("utf-8", errors="replace"))
            sys.stderr.flush()
            if rattle_goals is not None:
                lines.append(raw.decode("utf-8", errors="replace"))
        code = proc.wait()

    report.update(status="failed" if code else "passed", bazel_exit_code=code,
                  exit_code=code if code >= 0 else 128 - code)
    if rattle_goals is None:
        return []
    try:
        goals = list(rattle_goals.parse(lines))
        errors = list(rattle_goals.parse_proof_errors(lines))
        summary = []
        if goals:
            summary.append(rattle_goals.render(goals, as_json=False))
        if errors:
            summary.append(rattle_goals.render_proof_errors(errors, as_json=False))
        report.update(parser="rattle-goals", goals=[goal.record() for goal in goals],
                      proof_errors=[asdict(error) for error in errors])
        return summary
    except Exception as exc:
        # Older readers and unexpected formats must never mask Bazel's verdict.
        report["diagnostic_error"] = str(exc)
    return []


def _show(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        # Some build consoles cannot print AnTT symbols. Keep the child status.
        print(text.encode("ascii", errors="backslashreplace").decode("ascii"))


def main(argv: list[str] | None = None) -> int:
    cli = _CLI(prog="rattle-check", allow_abbrev=False, description=__doc__)
    version_flag(cli)
    cli.add_argument("--target", action="append", help="one exact local Bazel label, e.g. //packets:wire")
    cli.add_argument("--locked", action="store_true",
                     help="check rattle.lock and require Bazel to use the existing MODULE.bazel.lock")
    cli.add_argument("--distdir", action="append", metavar="DIR",
                     help="look for pinned source archives in DIR before any download")
    cli.add_argument("--no-download", action="store_true",
                     help="fail instead of downloading a source archive that is missing from --distdir "
                          "and Bazel's cache. Bazel still looks up registry metadata it has not cached")
    cli.add_argument("--dry-run", action="store_true", help="preview the command without running Bazel")
    cli.add_argument("--json", action="store_true", help="write a JSON summary to stdout and the build log to stderr")
    argv = sys.argv[1:] if argv is None else argv
    report = dict(schema="rattle-check/1", status="setup_error", target=None, command=[],
                  exit_code=2, bazel_exit_code=None, error=None, parser=None,
                  goals=[], proof_errors=[], diagnostic_error=None)
    try:
        args = cli.parse_args(argv)
        if args.target and len(args.target) > 1:
            raise ValueError("Specify --target only once.")
        if args.distdir and len(args.distdir) > 1:
            raise ValueError("Specify --distdir only once.")
        distdir = _distdir(args.distdir[0]) if args.distdir else None
        _check_locks(args.locked)
        target = report["target"] = _target(args.target[0] if args.target else None)
        command = report["command"] = _command(target, args.dry_run, args.locked, distdir, args.no_download)
        if args.dry_run:
            report.update(status="dry_run", exit_code=0)
        else:
            before = _lock_hashes() if args.locked else None
            summary = _build(report)
            if before is not None:
                _verify_unchanged(report, before)
    except (OSError, ValueError) as exc:
        report["error"] = str(exc) or type(exc).__name__

    if "--json" in argv:
        print(json.dumps(report))
    elif report["status"] == "setup_error":
        print(f"rattle-check: {report['error']}", file=sys.stderr)
    elif report["status"] == "dry_run":
        _show(shlex.join(command).replace(
            "'--override_module=rattle=$RATTLE_HOME/rattle'", '--override_module=rattle="$RATTLE_HOME/rattle"'
        ))
    else:
        if report["error"]:
            _show(report["error"])
        else:
            print(f"Bazel build {report['status']} for {target} (exit {report['exit_code']}).")
        for block in summary:
            _show(block)
        if report["diagnostic_error"]:
            _show(f"Could not summarize diagnostics. {report['diagnostic_error']}")
        elif report["exit_code"] and not summary:
            if report["parser"]:
                print("No recognized proof diagnostics. See the Bazel log on stderr.")
            else:
                print("See the Bazel log on stderr. Install rattle-goals for diagnostic summaries.")
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
