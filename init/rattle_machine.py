"""Check a finite state machine and an optional recorded table without executing project code."""

import argparse
from collections import deque
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from rattle_catalog import read_json
from rattle_init import _files, _name, _write
from rattle_vendor import _directory


MODEL = "rattle-machine/1"
OBSERVED = "rattle-observed/1"
REPORT = "rattle-model-check/1"
MAX_PAIRS = 64
MAX_RULES = 32
IDENTIFIER = re.compile(r"[a-z](?:[a-z0-9_]{0,30}[a-z0-9])?")
SCOPE = ("Checks cover the declared states, events and rules. Recorded rows describe supplied "
         "observations. No application code, compiler or proof checker ran.")


def register(sub):
    parser = sub.add_parser("model", allow_abbrev=False, description=__doc__,
                            help="check a state machine, replay failures and optionally generate Rattle")
    parser.add_argument("machine", type=Path, metavar="MACHINE.json")
    parser.add_argument("--observed", type=Path, action="append", metavar="TABLE.json",
                        help="compare one independently recorded outcome per state and event")
    parser.add_argument("--out", type=Path, action="append", metavar="NEW_PROJECT",
                        help="write an isolated Rattle project only after a passing check")
    parser.add_argument("--json", action="store_true", help="print one machine-readable report")
    return parser


def _fields(value, required, where, optional=()):
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object.")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    if missing:
        raise ValueError(f"{where} is missing {', '.join(sorted(missing))}.")
    if extra:
        raise ValueError(f"Unknown field in {where}: {min(extra)!r}.")


def _identifier(value, where):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"{where} needs a lowercase ASCII identifier of up to 32 characters, "
                         "starting with a letter and ending with a letter or digit.")
    return value


def _labels(value, where, limit):
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise ValueError(f"{where} must list 1 to {limit} names.")
    labels = []
    for i, item in enumerate(value):
        _identifier(item, f"{where}[{i}]")
        if item in labels:
            raise ValueError(f"Duplicate name {item!r} in {where}.")
        labels.append(item)
    return tuple(labels)


def _member(value, labels, where):
    if not isinstance(value, str) or value not in labels:
        raise ValueError(f"Unknown value for {where}: {value!r}. Expected one of {', '.join(labels)}.")


@dataclass(frozen=True)
class Machine:
    name: str
    initial: str
    states: tuple[str, ...]
    events: tuple[str, ...]
    effects: tuple[str, ...]
    rules: tuple[dict, ...]
    table: dict[tuple[str, str], dict]

    @classmethod
    def parse(cls, data):
        _fields(data, ("schema", "name", "initial", "states", "events", "effects",
                       "transitions", "forbid"), "Machine")
        if data["schema"] != MODEL:
            raise ValueError(f"Expected schema {MODEL} for the machine.")
        name = _identifier(data["name"], "name")
        try:
            _name(name)
        except argparse.ArgumentTypeError as exc:
            raise ValueError(f"Invalid machine name. {exc}") from exc
        states = _labels(data["states"], "states", 16)
        events = _labels(data["events"], "events", 16)
        effects = _labels(data["effects"], "effects", 32)
        if len(states) * len(events) > MAX_PAIRS:
            raise ValueError(f"Use at most {MAX_PAIRS} state and event pairs.")
        _member(data["initial"], states, "initial")
        rules = data["forbid"]
        if not isinstance(rules, list) or not 1 <= len(rules) <= MAX_RULES:
            raise ValueError(f"forbid must contain 1 to {MAX_RULES} rules.")
        model = cls(name, data["initial"], states, events, effects, (), {})
        table = model.transitions(data["transitions"], "machine")
        seen, predicates = set(), set()
        for i, rule in enumerate(rules):
            where = f"forbid[{i}]"
            _fields(rule, ("name", "from", "event"), where, ("to", "effect"))
            key = _identifier(rule["name"], where + ".name")
            if key in seen:
                raise ValueError(f"Duplicate rule name {key!r}.")
            if "to" not in rule and "effect" not in rule:
                raise ValueError(f"Rule {key!r} must forbid a destination, an effect or both.")
            model._row(rule, where)
            predicate = tuple(rule.get(k) for k in ("from", "event", "to", "effect"))
            if predicate in predicates:
                raise ValueError(f"Rule {key!r} repeats an existing forbidden outcome.")
            seen.add(key)
            predicates.add(predicate)
        missing = set(states) - model.paths(table).keys()
        if missing:
            raise ValueError("Unreachable model states: " + ", ".join(sorted(missing)) +
                             ". Every rule must be exercised from a reachable state.")
        return replace(model, rules=tuple(dict(r) for r in rules), table=table)

    def _row(self, row, where):
        for key, labels in (("from", self.states), ("event", self.events),
                            ("to", self.states), ("effect", self.effects)):
            if key in row:
                _member(row[key], labels, f"{where}.{key}")

    def pairs(self):
        return ((state, event) for state in self.states for event in self.events)

    def transitions(self, rows, side):
        if not isinstance(rows, list) or len(rows) > MAX_PAIRS:
            raise ValueError(f"{side}.transitions must list at most {MAX_PAIRS} rows.")
        table = {}
        for i, row in enumerate(rows):
            where = f"{side}.transitions[{i}]"
            _fields(row, ("from", "event", "to", "effect"), where)
            self._row(row, where)
            pair = row["from"], row["event"]
            if pair in table:
                raise ValueError(f"Duplicate {side} transition for {pair[0]} + {pair[1]}.")
            table[pair] = dict(row)
        for state, event in self.pairs():
            if (state, event) not in table:
                raise ValueError(f"Missing {side} transition for {state} + {event}.")
        return table

    def observations(self, data):
        _fields(data, ("schema", "name", "initial", "transitions"), "Observed table")
        if data["schema"] != OBSERVED:
            raise ValueError(f"Expected schema {OBSERVED} for the observed table.")
        if data["name"] != self.name or data["initial"] != self.initial:
            raise ValueError("The recorded name and initial state must match the machine.")
        return self.transitions(data["transitions"], "observed")

    def paths(self, table):
        """Shortest paths, breaking ties by declared event order, independent of row order."""
        paths = {self.initial: []}
        queue = deque([self.initial])
        while queue:
            state = queue.popleft()
            for event in self.events:
                target = table[state, event]["to"]
                if target not in paths:
                    paths[target] = [*paths[state], event]
                    queue.append(target)
        return paths

    def violations(self, side, table, paths):
        for rule in self.rules:
            state, event = rule["from"], rule["event"]
            row = table[state, event]
            if state in paths and all(row[k] == rule[k] for k in ("to", "effect") if k in rule):
                yield {"source": side, "rule": rule["name"], "transition": row,
                       "replay_from": self.initial, "replay": [*paths[state], event]}

    def check(self, observed=None):
        violations = list(self.violations("model", self.table, self.paths(self.table)))
        mismatches, unreachable, untested = [], [], []
        if observed is not None:
            actual = self.observations(observed)
            paths = self.paths(actual)
            unreachable = [s for s in self.states if s not in paths]
            untested = [r["name"] for r in self.rules if r["from"] not in paths]
            violations.extend(self.violations("observed", actual, paths))
            for pair in self.pairs():
                expected, found = self.table[pair], actual[pair]
                if expected == found:
                    continue
                state, event = pair
                # An earlier bug may disconnect a state. Never claim its row can
                # be replayed from the initial state when it needs direct setup.
                mismatches.append({
                    "from": state, "event": event,
                    "expected": {k: expected[k] for k in ("to", "effect")},
                    "observed": {k: found[k] for k in ("to", "effect")},
                    "replay_from": self.initial if state in paths else state,
                    "replay": [*paths.get(state, []), event],
                })

        def order(item):
            return (item["replay_from"] != self.initial, len(item["replay"]),
                    tuple(self.events.index(e) for e in item["replay"]))

        return {
            "schema": REPORT, "status": "failed" if violations or mismatches or unreachable else "passed",
            "name": self.name, "initial": self.initial, "states": list(self.states),
            "events": list(self.events), "effects": list(self.effects),
            "checked_pairs": len(self.table), "rules": [r["name"] for r in self.rules],
            "observed": observed is not None, "violations": sorted(violations, key=order),
            "mismatches": sorted(mismatches, key=order), "unreachable_observed": unreachable,
            "untested_observed_rules": untested, "project": None, "scope": SCOPE,
        }


def _source(model):
    """Generate typed numeric cases only. User identifiers never become executable expressions."""
    states = {key: n for n, key in enumerate(model.states)}
    events = {key: n for n, key in enumerate(model.events)}
    effects = {key: n for n, key in enumerate(model.effects)}
    lines = ["//! A finite transition table. See README.md for every numeric ID."]
    for kind, mapping in (("States", states), ("Events", events), ("Effects", effects)):
        lines.append(f"//! {kind}: " + ", ".join(f"{n} = {key}" for key, n in mapping.items()))
    lines.extend((
        "", "/// Return the next state and the effect of one event.", "#[total]",
        "pub fn step(state: u8, event: u8) -> (u8, u8)",
        f"    requires state_id {{ state < {len(states)} }}",
        f"    requires event_id {{ event < {len(events)} }}",
        f"    ensures next_id {{ result.0 < {len(states)} }}",
        f"    ensures effect_id {{ result.1 < {len(effects)} }}",
    ))
    for rule in model.rules:
        terms = [f"state ≡ {states[rule['from']]}", f"event ≡ {events[rule['event']]}"]
        if "to" in rule:
            terms.append(f"result.0 ≡ {states[rule['to']]}")
        if "effect" in rule:
            terms.append(f"result.1 ≡ {effects[rule['effect']]}")
        lines.append(f"    ensures rule_{rule['name']} {{ {' → '.join(terms)} → ⊥ }}")
    for state, event in model.pairs():
        row = model.table[state, event]
        s, e = states[state], events[event]
        target, effect = states[row["to"]], effects[row["effect"]]
        lines.append(f"    ensures edge_{s}_{e} {{ state ≡ {s} → event ≡ {e} → "
                     f"result.0 ≡ {target} × result.1 ≡ {effect} }}")
    lines.append("{")
    for state, s in states.items():
        final_state = s == len(states) - 1
        indent = "    " if final_state else "        "
        if not final_state:
            lines.append(f"    if state < {s + 1} {{")
        for event, e in events.items():
            row = model.table[state, event]
            result = f"({states[row['to']]}, {effects[row['effect']]})"
            if e < len(events) - 1:
                code = f"if event < {e + 1} {{ return {result}; }}"
            elif final_state:
                code = result
            else:
                code = f"return {result};"
            lines.append(f"{indent}{code} // {state} + {event}")
        if not final_state:
            lines.append("    }")
    return "\n".join([*lines, "}", ""])


def _project_files(model):
    files = _files(model.name, "", False)
    files["src/lib.rt"] = _source(model)
    doc = {"schema": MODEL, "name": model.name, "initial": model.initial, "states": model.states,
           "events": model.events, "effects": model.effects, "forbid": model.rules,
           "transitions": [model.table[pair] for pair in model.pairs()]}
    files["machine.json"] = json.dumps(doc, sort_keys=True, indent=2) + "\n"
    lines = [f"# {model.name}", "", "The generated [step function](src/lib.rt) implements one transition",
             "from [machine.json](machine.json). It returns a pair of numeric IDs",
             "for the next state and effect.", "",
             f"Begin in `{model.initial}` (state {model.states.index(model.initial)})."]
    for kind, labels in (("States", model.states), ("Events", model.events), ("Effects", model.effects)):
        lines += ["", f"## {kind}", ""]
        lines += [f"- {i} = `{label}`" for i, label in enumerate(labels)]
    lines += ["", "## Transitions", "", "| From | Event | To | Effect |", "| --- | --- | --- | --- |"]
    for pair in model.pairs():
        row = model.table[pair]
        lines.append(f"| `{row['from']}` | `{row['event']}` | `{row['to']}` | `{row['effect']}` |")
    lines += ["", "## Forbidden outcomes", ""]
    for rule in model.rules:
        conditions = " and ".join(f"{key} = `{rule[key]}`" for key in ("to", "effect") if key in rule)
        lines.append(f"- `rule_{rule['name']}` forbids {conditions} after `{rule['from']} + {rule['event']}`.")
    lines += ["", "## Check this library", "", "Run `rattle-stack check --dry-run` here to inspect the command.",
              "On a trusted Linux Rattle toolchain, run `rattle-stack check` for the proof build.",
              "Each edge clause fixes one state and event pair. Each rule states that",
              "the forbidden outcome would imply false (⊥). A successful check covers",
              "this generated library. It cannot establish how another application behaves.",
              "", "## Attribution", "", "The proof template follows the",
              "[Rattle guide](https://github.com/anthropics/rattle/blob/main/rattle/docs/GUIDE.md).",
              "Rattle, copyright 2026 Anthropic PBC. This product includes software developed",
              "at Anthropic PBC. RattleStack is an independent community project.", ""]
    files["README.md"] = "\n".join(lines)
    return files


def _emit(model, dest):
    if not dest.name or dest.name in (".", "..") or os.path.lexists(dest):
        raise ValueError("Choose a new, unoccupied project directory for --out.")
    with _directory(dest.parent):
        parent = dest.parent.resolve(strict=True)
    destination = parent / dest.name
    with TemporaryDirectory(dir=parent, prefix=".rattle-model-") as tmp:
        stage = Path(tmp) / "project"
        stage.mkdir()
        _write(stage, _project_files(model))
        if os.path.lexists(destination) or dest.parent.resolve(strict=True) != parent:
            raise ValueError("The output path changed while preparing the project.")
        stage.rename(destination)


def _render(report):
    yield (f"{report['name']}  {report['status']}  |  {report['checked_pairs']} state/event pairs  |  "
           f"{len(report['rules'])} rules")
    if report["observed"]:
        yield f"Recorded transitions differing from the model: {len(report['mismatches'])}"
    else:
        yield "Model only. No observed transitions were supplied."
    replays = set()
    for item in report["violations"]:
        row = item["transition"]
        yield (f"Forbidden by {item['rule']} ({item['source']})  "
               f"{row['from']} + {row['event']} -> {row['to']} / {row['effect']}")
        yield f"  Replay from {item['replay_from']}  " + " -> ".join(item["replay"])
        if item["source"] == "observed":
            replays.add((item["replay_from"], tuple(item["replay"])))
    for item in report["mismatches"]:
        expected, found = item["expected"], item["observed"]
        yield (f"Mismatch at {item['from']} + {item['event']}  "
               f"expected {expected['to']} / {expected['effect']}, observed {found['to']} / {found['effect']}")
        if (item["replay_from"], tuple(item["replay"])) not in replays:
            yield f"  Replay from {item['replay_from']}  " + " -> ".join(item["replay"])
    if report["unreachable_observed"]:
        yield "Unreachable in the recording  " + ", ".join(report["unreachable_observed"])
    if report["untested_observed_rules"]:
        yield "Rules unreachable in the recording  " + ", ".join(report["untested_observed_rules"])
    if report["project"]:
        path = report["project"]
        yield f"Created {path if path.isprintable() else ascii(path)} with target //:{report['name']}."
    yield report["scope"]


def error_report(message):
    return {"schema": REPORT, "status": "error", "error": message}


def run(args):
    try:
        if getattr(args, "index", None):
            raise ValueError("Omit --index for the offline model checker.")
        for flag, paths in (("--observed", args.observed), ("--out", args.out)):
            if paths and len(paths) != 1:
                raise ValueError(f"Use {flag} once.")
        model = Machine.parse(read_json(args.machine))
        report = model.check(read_json(args.observed[0]) if args.observed else None)
        if report["status"] == "passed" and args.out:
            _emit(model, args.out[0])
            report["project"] = str(args.out[0])
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps(error_report(str(exc))))
        else:
            print(f"rattle-stack model: {ascii(str(exc))[1:-1]}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        text = "\n".join(_render(report))
        print(text.encode(sys.stdout.encoding or "utf-8", "backslashreplace").decode(sys.stdout.encoding or "utf-8"))
    return 0 if report["status"] == "passed" else 1
