# Check a state machine against a real game

Can a player collect the same reward twice? A model can describe the
intended behavior and still disagree with the shipping code. Compare
both, get a short replay, and generate a Rattle library for the rules
you want to keep.

[Play Mothlight Vault](examples/reward_game/) ·
[Read its model](examples/reward_game/machine.json) ·
[See how the recording works](examples/reward_game/record.py)

## Try the installed demo

```sh
python3 -m pip install "rattle-init==0.11.0"
rattle-stack demo --out vault
rattle-stack model vault/machine.json --observed vault/fixed.json --out checked_game
```

The first command installs the client. The next two commands run offline.
The output directory `checked_game` contains a generated Rattle model to inspect.
Use [the exploration guide](EXPLORE.md) to prepare an agent task for another project.

## Find a double claim

Use Python 3.11+ with this Tools checkout installed in a virtual
environment (`python3 -m pip install ./init`). Run these commands from
the repository root. They read JSON and need no compiler or network.

```sh
cd init/examples/reward_game
rattle-stack model machine.json
rattle-stack model machine.json --observed broken.json
```

The model passes all four rules. The second command exits 1. It finds
one rule violation and one different outcome among the 16 recorded
state and event pairs. Both point to the same turn.

| Start | Command | Next room | Effect |
| --- | --- | --- | --- |
| trail | `left` | bridge | none |
| bridge | `right` | vault | none |
| vault | `claim` | claimed | coin |
| claimed | `claim` | claimed | **coin again** |

The model says the empty chest pays nothing. The recording says it
pays a second coin. Try the four commands in `python3 -B game.py` and
repeat them in `python3 -B fixed.py`. The first wallet ends with two
coins, the second with one. Use `quit` to leave either game.

The model checker never launches a game or loads an adapter. To
reproduce the recordings yourself, inspect the three Python files and
run the adapter explicitly. Choose fresh filenames for the recordings.

```sh
python3 -B record.py broken > trial-broken.json
python3 -B record.py fixed > trial-fixed.json
rattle-stack model machine.json --observed trial-fixed.json --json
```

The [adapter](examples/reward_game/record.py) calls each edition's
actual one-turn function for every room and command. It never reads the
answer key in `machine.json`. These recordings cover turns. The running
wallet balance is a display counter and cannot affect a turn here.

## Review a proposal offline

The [sample proposal](examples/reward_game/proposal.json) is **hand-authored**
to illustrate the structured reply a coding agent could supply. The
following commands use that file locally, without contacting an agent.
Run them from `init/examples/reward_game/` before changing directories.
Choose a fresh output directory.

```sh
rattle-stack explore . --file game.py --goal "A chest pays only once until restart." --proposal proposal.json --out review
rattle-stack model review/machine.json --observed broken.json
rattle-stack model review/machine.json --observed fixed.json
```

Inspect the four source citations and the assumptions in
`review/proposal.json`. The proposed model captures the **intended**
behavior. It can pass its own rules while the first recording still
fails. The second recording should match. Review the recording and
adapter independently before drawing conclusions about the program.
In the proposal, `null` means an omitted rule condition. The saved
`review/machine.json` uses the normalized machine format below.

Check how the recorded history is represented. Here `claimed` must
stay closed on both movement commands until `restart`. A guard against
two consecutive claims alone would miss a detour that reopened the
chest. Compare the whole table, including the movement rows.

## Generate a Rattle library

From the same example directory, choose a fresh output path whose
parent exists.

```sh
rattle-stack model machine.json --observed fixed.json --out reward_proof
cd reward_proof
rattle-stack lock --check
rattle-stack check --dry-run
```

Previewing the build checks local inputs and prints the Bazel command.
On a [trusted Linux toolchain](README.md#check-the-example-on-linux), run
`rattle-stack check` for a proof verdict. The generated project contains
the reviewed model, a numeric ID map, a public `step` function, its
proof entry, a Bazel target and a dependency lock. The target name comes
from the model, so this example builds `//:reward_game`.

The public function receives the current state and event as `u8` IDs.
It returns the next state and effect as a pair. List positions determine
IDs, starting at zero. In the example, state 3 is `claimed`, event 2
is `claim`, and effect 1 is `coin`. Look for these clauses in
`src/lib.rt`.

```rust
ensures rule_no_double_claim { state ≡ 3 → event ≡ 2 → result.1 ≡ 1 → ⊥ }
ensures edge_3_2 { state ≡ 3 → event ≡ 2 → result.0 ≡ 3 × result.1 ≡ 0 }
```

The first says that giving a coin on this input would imply false
(`⊥`). The second fixes the exact outcome. The generated code also
states the allowed input and output ranges. Every pair has an edge
clause. Every forbidden outcome has its own named clause.

**What a pass means** depends on the step you ran.

| Check | Evidence |
| --- | --- |
| `model` alone | The complete finite table satisfies the listed rules. |
| `model --observed FILE` | The supplied recording also agrees on every declared pair. Recording quality depends on the adapter. |
| `model --out DIR` | A passing table was translated to a fresh project. No build ran. |
| A successful native `check` | The generated Rattle library meets its written contracts under the toolchain's assumptions. |

A proof of this library does not verify the Python game, a production
service, or unrecorded effects. The [native exercise](../ci/machine_consumer.py)
also changes the empty-chest branch in a separate target and expects
the proof checker to reject the extra reward.

## Describe a machine

Start with one small, deterministic decision. This complete example
models a free pass that can be spent once.

```json
{
  "schema": "rattle-machine/1",
  "name": "free_pass",
  "initial": "ready",
  "states": ["ready", "spent"],
  "events": ["redeem"],
  "effects": ["none", "admit"],
  "transitions": [
    {"from": "ready", "event": "redeem", "to": "spent", "effect": "admit"},
    {"from": "spent", "event": "redeem", "to": "spent", "effect": "none"}
  ],
  "forbid": [
    {"name": "one_admission", "from": "spent", "event": "redeem", "effect": "admit"}
  ]
}
```

- Supply exactly one transition per state and event pair, including
  invalid actions that leave the state unchanged. All states must be
  reachable from `initial`. Every reference must use a declared name.
- Each rule needs a unique `name`, a `from` state, an `event`, and a
  forbidden `to` state or `effect`. If both are given, both must match
  to violate the rule. Repeating a predicate under another name is an
  error. A rule covers that specific input. For a property about history,
  store the relevant history in a state such as `spent`.
- Use lowercase ASCII identifiers of at most 32 characters. Start with
  a letter. Digits and internal underscores are allowed. The machine
  name must also be a valid Rattle Init project name. Names must be
  unique within each list.
- Each input must be a UTF-8 JSON object in a regular, single-link file
  of at most 1 MiB. Unknown fields and repeated JSON keys are rejected.
  Use 1–16 states, 1–16 events, 1–32 effects, at most 64 pairs and 1–32
  rules. Keep larger systems in small, separately reviewed models.

## Compare an independent recording

Use `rattle-observed/1` and the same machine name and initial state.
Record the actual output of each pair without rewriting it to match
the model. All names, including observed destinations and effects, must
come from the declared domains. Here is a faulty recording for the free
pass above.

```json
{
  "schema": "rattle-observed/1",
  "name": "free_pass",
  "initial": "ready",
  "transitions": [
    {"from": "ready", "event": "redeem", "to": "spent", "effect": "admit"},
    {"from": "spent", "event": "redeem", "to": "spent", "effect": "admit"}
  ]
}
```

For an existing application, find the handler that updates state. In an
isolated test, reset to each declared state, call that handler and record
the next state and observable effect. Replace external payments, storage
and network calls with test doubles. If two runs from an identical state
can differ, identify the missing inputs or hidden history before relying
on this representation. The checker compares a finite table and does
not sample continuous time, concurrent schedules or random outcomes.

An agent can help trace the handler, propose a model and write the
adapter. Review the intended rules independently of the implementation.
Ask for a fresh recording and a replay when a discrepancy appears. After
a fix, repeat the original replay and compare all the pairs again.

## Read the result

The checker uses breadth-first search from the initial state. For each
forbidden turn it lists a shortest event sequence, breaking ties by the
declared event order. It searches the model and recording independently.
The recorded path to a faulty state can differ from the intended one.

| Exit | Meaning |
| --- | --- |
| 0 | All requested checks passed. A requested project was generated. |
| 1 | A reachable rule violation or recorded discrepancy was found. No project was generated. |
| 2 | An input, option or destination was invalid, or a file operation failed. |

`--json` emits a `rattle-model-check/1` result. `checked_pairs` counts
distinct input pairs, `rules` names the checks, and `observed` indicates
whether a recording was supplied. `violations` distinguishes model and
observed behavior. `mismatches` compares expected and recorded outputs
even when no rule is broken. A replay starts at `replay_from` and follows
the events in `replay`.

When a recorded transition makes a state unreachable, the checker
reports `unreachable_observed` and `untested_observed_rules`. A mismatch
in one of those rows needs direct setup at its source state. It gets a
one-event replay with that state in `replay_from`. The model itself
cannot contain unreachable states. A failed or invalid check leaves
the destination alone. Generation never overwrites an existing project.
