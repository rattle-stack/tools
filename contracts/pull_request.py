"""Summarize contract changes between two commits as Markdown, for a CI job."""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

from rattle_contracts import (
    ContractError,
    _render_diff,
    compare,
    compare_declarations,
    outline,
)

_LIMIT = 60_000  # GitHub drops a step summary that is over 1 MiB, and nobody reads one that long.


def _git(repo: Path, *args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if done.returncode:
        raise ContractError(done.stderr.decode("utf-8", "replace").strip() or "git failed")
    return done.stdout


def changed_files(repo: Path, base: str, head: str) -> Iterator[tuple[str | None, str | None]]:
    """Yield old and new paths of each changed Rattle file. A missing side is None."""
    raw = _git(repo, "diff", "--name-status", "-z", "-M", base, head, "--", "*.rt")
    fields = iter(raw.decode("utf-8", "surrogateescape").split("\0"))
    for status in fields:
        if not status:
            return
        old = next(fields)
        if status[0] in "RC":
            yield old, next(fields)
        else:
            yield (None if status[0] == "A" else old), (None if status[0] == "D" else old)


def _fenced(lines: Sequence[str], language: str = "") -> str:
    """Use a fence that is longer than any run of backticks in the source."""
    text = "\n".join(lines)
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text}\n{fence}"


def report(repo: Path, base: str, head: str) -> tuple[str, int, int]:
    """Return the summary, how many files changed a contract, and how many were unreadable."""
    start = _git(repo, "merge-base", base, head).decode().strip()
    sections, unreadable, count = [], [], 0
    for old, new in changed_files(repo, start, head):
        count += 1
        name = new or old
        try:
            sides = [
                outline(_git(repo, "show", f"{commit}:{path}").decode("utf-8"), path)
                if path
                else ((), ())
                for commit, path in ((start, old), (head, new))
            ]
        except (ContractError, UnicodeDecodeError) as error:
            unreadable.append(f"{name}: {error}")
            continue
        (before, before_others), (after, after_others) = sides
        changes = compare(before, after)
        # A new or deleted function with no clauses changes no contract.
        changes = tuple(
            c for c in changes if c.kind == "modified" or (c.before or c.after).clauses
        )
        others = compare_declarations(before_others, after_others)
        lines = list(_render_diff(old or "/dev/null", new or "/dev/null", changes))
        if not changes:
            lines = []
        if others:
            lines.append("Other declarations changed:")
            lines += [f"  {item.kind} {item.name} {change}" for change, item in others]
        if lines:
            sections.append(_fenced(lines, "diff"))
    text = ["## Rattle contract changes", ""]
    if sections:
        text.append(f"{len(sections)} of {count} changed `.rt` files need a contract review.")
    else:
        text.append(f"No contract changes in {count} changed `.rt` files.")
    for section in sections:
        text += ["", section]
    if unreadable:
        text += ["", "These files could not be read, so check them by hand.", ""]
        text.append(_fenced(unreadable))
    text += [
        "",
        "This compares text and does not run the compiler. Contracts on closures and nested "
        "functions inside a body are not compared.",
        "",
    ]
    result = "\n".join(text)
    if len(result) > _LIMIT:
        result = (
            f"## Rattle contract changes\n\n{len(sections)} of {count} changed `.rt` files need a "
            f"contract review and {len(unreadable)} could not be read. The full diff is too long "
            "to show here. Run `rattle-contracts diff --whole-file` on each file.\n"
        )
    return result, len(sections), len(unreadable)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Exits 2 on errors, and 1 with --fail-on-change if anything needs a review.",
    )
    parser.add_argument("base", help="commit that the change starts from")
    parser.add_argument("head", help="commit to review")
    parser.add_argument("--repo", type=Path, default=Path("."), help="path to the checkout")
    parser.add_argument("--fail-on-change", action="store_true")
    args = parser.parse_args(argv)
    if args.base.startswith("-") or args.head.startswith("-"):
        parser.error("a commit can't start with a dash")
    try:
        text, changed, unreadable = report(args.repo, args.base, args.head)
    except ContractError as error:
        print(f"pull_request: {error}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    return int(args.fail_on_change and bool(changed or unreadable))


if __name__ == "__main__":
    raise SystemExit(main())
