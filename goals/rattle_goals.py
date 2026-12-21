"""Read Rattle proof diagnostics without executing a compiler or a submitted program."""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from typing import Iterable, Iterator


# Match actual Rattle diagnostic headers. Ignore build progress and snippets.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_HEADER = re.compile(r"^error: `([^`]+)` has goals that its tactic doesn't prove")
_LOCATION = re.compile(r"^\s*--> (.+):(\d+):(\d+)\s*$")
_GOAL = re.compile(r"^\s+goal ([^\s,]+), line (\d+)\s*:\s*(.*)$")
_VALUE = re.compile(r"`known\.args\.([a-zA-Z_][a-zA-Z_0-9]*)`\s*=\s*`([0-9]+)`")
_END = re.compile(r"^(?:found \d+ errors?|ERROR:|INFO:|error:|\s+if a goal is false)")


@dataclass
class Goal:
    function: str
    path: str | None
    declaration_line: int | None
    name: str
    line: int
    statement: str
    reported_arguments: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """An identifier that survives line moves, for comparisons within a project."""
        text = json.dumps([self.path, self.function, self.name, self.statement], ensure_ascii=False)
        return sha256(text.encode()).hexdigest()

    def record(self) -> dict:
        return {"id": self.key, **asdict(self)}


def _diagnostic_lines(lines: Iterable[str]) -> Iterator[str]:
    """Join a wrapped statement or a run of solver comments, never two goals."""
    indent = 0
    started = False
    statement: list[str] = []
    comments: list[str] = []
    for raw in lines:
        line = _ANSI.sub("", raw.rstrip("\r\n"))
        text = line.lstrip()
        if statement:
            if (len(line) - len(text) > indent and text and not text.startswith("--")
                    and not _GOAL.match(line) and not _END.match(line)
                    and (started or text.startswith("⟦"))):
                statement.append(text.strip())
                started = True
                if "⟧" not in text:
                    continue
                yield " ".join(statement)
                statement = []
                continue
            yield " ".join(statement)
            statement = []

        if text.startswith("--") and not text.startswith("-->"):
            comments.append(text[2:].strip())
            continue
        if comments:
            yield "-- " + " ".join(comments)
            comments = []

        match = _GOAL.match(line)
        if match and (not match[3] or match[3].startswith("⟦") and "⟧" not in match[3]):
            indent = len(line) - len(text)
            started = bool(match[3])
            statement = [line.rstrip()]
        else:
            yield line
    if statement:
        yield " ".join(statement)
    if comments:
        yield "-- " + " ".join(comments)


def parse(lines: Iterable[str]) -> Iterator[Goal]:
    """Extract goals from an unprefixed terminal log, preserving their original order."""
    function = path = declaration = current = None
    for line in _diagnostic_lines(lines):
        if header := _HEADER.match(line):
            if current is not None:
                yield current
            function = header[1]
            path = declaration = current = None
            continue
        if not function:
            continue
        if _END.match(line):
            if current is not None:
                yield current
            function = current = None
            continue
        if current is None and (location := _LOCATION.match(line)):
            path, declaration = location[1], int(location[2])
        if match := _GOAL.match(line):
            if current is not None:
                yield current
            current = Goal(function, path, declaration, match[1], int(match[2]),
                           match[3].split(" where ", 1)[0].strip())
        elif current is not None and line.startswith("--"):
            marker = re.search(r"hypotheses hold|goal fails", line)
            if marker:
                # Discard notes before this goal's solver report and incomplete values.
                current.reported_arguments.update(_VALUE.findall(line, marker.end()))
    if current is not None:
        yield current


def render(goals: list[Goal], *, as_json: bool) -> str:
    if as_json:
        return json.dumps({
            "schema": "rattle-goals/1",
            "count": len(goals),
            "goals": [goal.record() for goal in goals],
        }, ensure_ascii=False)
    if not goals:
        return "No recognized open goals. Check the compiler exit status separately."
    output = []
    for goal in goals:
        output.append(f"{goal.path or '<unknown>'}:{goal.line}  {goal.function}  {goal.name}")
        output.append(f"  {goal.statement}")
        if goal.reported_arguments:
            values = ", ".join(f"{k}={v}" for k, v in goal.reported_arguments.items())
            output.append(f"  prover reported {values}")
    return "\n".join(output)


def compare_goals(baseline: Iterable[Goal], current: Iterable[Goal]) -> dict:
    """Match occurrences in log order without losing repeated goals or line moves."""
    previous = list(baseline)
    available: dict[str, deque[int]] = defaultdict(deque)
    for index, goal in enumerate(previous):
        available[goal.key].append(index)
    added, retained, paired = [], [], set()
    for goal in current:
        positions = available.get(goal.key)
        if positions:
            index = positions.popleft()
            paired.add(index)
            retained.append({"before": previous[index].record(), "after": goal.record()})
        else:
            added.append(goal.record())
    absent = [goal.record() for index, goal in enumerate(previous) if index not in paired]
    return {
        "schema": "rattle-goal-diff/1",
        "counts": {"added": len(added), "absent": len(absent), "retained": len(retained)},
        "added": added, "absent": absent, "retained": retained,
    }


def render_comparison(report: dict, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(report, ensure_ascii=False)
    lines = ["{added} new · {absent} no longer reported · {retained} retained".format(**report["counts"])]
    for sign, field in (("+", "added"), ("-", "absent")):
        for item in report[field]:
            lines.append(f"{sign} {item['path'] or '<unknown>'}:{item['line']}  "
                         f"{item['function']}  {item['name']}")
            lines.append(f"  {item['statement']}")
    lines.append("Comparing recognized goals only. Check both build exit codes.")
    return "\n".join(lines)


@dataclass
class ProofError:
    path: str
    line: int
    column: int
    message: str
    expected: str | None = None
    found: str | None = None


def parse_proof_errors(lines: Iterable[str]) -> Iterator[ProofError]:
    """Read compiler errors attached to AnTT files, including partial diagnostics."""
    message = None
    current = None
    for raw in lines:
        line = _ANSI.sub("", raw.rstrip("\r\n"))
        if _END.match(line):
            if current is not None:
                yield current
            current = None
            message = line[7:] if line.startswith("error: ") else None
            continue
        if message is not None and (location := _LOCATION.match(line)):
            if location[1].endswith(".antt"):
                current = ProofError(location[1], int(location[2]), int(location[3]), message)
            message = None
            continue
        if current is not None:
            match = re.fullmatch(r"\s*(expected type|but this has type) `(.*)`\s*", line)
            if match and match[1] == "expected type":
                current.expected = match[2]
            elif match:
                current.found = match[2]
    if current is not None:
        yield current


def render_proof_errors(errors: list[ProofError], *, as_json: bool) -> str:
    if as_json:
        return json.dumps({
            "schema": "rattle-proof-errors/1",
            "count": len(errors),
            "errors": [asdict(item) for item in errors],
        }, ensure_ascii=False)
    if not errors:
        return "No recognized AnTT errors. Check the compiler exit status separately."
    output = []
    for item in errors:
        output.append(f"{item.path}:{item.line}:{item.column}  {item.message}")
        if item.expected:
            output.append(f"  expected  {item.expected}")
        if item.found:
            output.append(f"  found     {item.found}")
    return "\n".join(output)


def main(argv=None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("log", nargs="?", type=Path, help="compiler log, default stdin")
    cli.add_argument("--json", action="store_true", help="write one structured JSON object")
    cli.add_argument("--proof-errors", action="store_true",
                     help="show errors attached to AnTT files instead of open goals")
    cli.add_argument("--fail-on-goals", action="store_true",
                     help="exit 1 if the selected diagnostic kind was found")
    cli.add_argument("--baseline", type=Path, help="compare recognized goals with this prior log")
    cli.add_argument("--fail-on-new", action="store_true", help="exit 1 if the baseline comparison adds a goal")
    args = cli.parse_args(argv)
    if args.fail_on_new and args.baseline is None:
        cli.error("--fail-on-new requires --baseline")
    if args.baseline is not None and (args.proof_errors or args.fail_on_goals):
        cli.error("--baseline is for goals only. Use --fail-on-new for a comparison.")
    reader = parse_proof_errors if args.proof_errors else parse
    formatter = render_proof_errors if args.proof_errors else render
    try:
        if args.baseline is not None:
            with args.baseline.open(encoding="utf-8", errors="replace") as stream:
                before = list(parse(stream))
        if args.log is None:
            goals = list(reader(sys.stdin))
        else:
            with args.log.open(encoding="utf-8", errors="replace") as stream:
                goals = list(reader(stream))
    except OSError as exc:
        cli.error(str(exc))
    if args.baseline is not None:
        report = compare_goals(before, goals)
        print(render_comparison(report, as_json=args.json))
        return int(args.fail_on_new and bool(report["added"]))
    print(formatter(goals, as_json=args.json))
    return int(bool(goals) and args.fail_on_goals)


if __name__ == "__main__":
    sys.exit(main())
