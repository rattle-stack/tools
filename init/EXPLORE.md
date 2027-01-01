# Find one rule worth checking

Start with a small piece of behavior. A whole game has rendering, input, timing, saved data and networking. A useful first question is whether an empty chest can pay a second time.

Install `rattle-init==0.11.0` for Python 3.11+ in a virtual environment. Run these commands from a directory where `vault`, `notes` and `review` do not exist yet.

```sh
rattle-stack demo --out vault
rattle-stack explore vault
rattle-stack explore vault --file game.py --goal "A chest pays once until restart." --out notes
```

The first command shows a replay using the two **included recordings** and copies the game into `vault/`. Run `python vault/game.py` and `python vault/fixed.py` yourself to play the two editions. Type `left`, `right`, `claim`, `claim`, then `quit`. The faulty version shows two coins. The fixed one shows one.

## What exploration reads

By default the command looks for words associated with state, events, repeated actions, resource counters and boundaries. It reports relative file names, line hints, review questions and content hashes. It can inspect Python, Rust, Rattle, JS, TS, C#, GDScript, Lua, Go, Java, C, C++, Swift and Kotlin source. It does no type or control-flow analysis. A comment can produce a hit and a computed transition may be invisible.

- Narrow the root or repeat `--file` with up to eight relative source paths. Use forward slashes.
- Directory discovery skips hidden entries, common generated folders, linked files, some sensitive names, unsupported names and files above 128 KiB. It does not read Git configuration or apply every pattern in `.gitignore`. Review the reported exclusions.
- The scan considers up to 20,000 directory entries, 512 source reads and 16 MiB of source. The report lists at most 20 candidates. A limit or skipped file reduces coverage.
- The output folder contains `map.json`, `TASK.md` and `reply.schema.json`. The map and task can disclose filenames, digest values, your goal and line locations. No source files are copied into the handoff. The offline mode never launches a subprocess or contacts a registry.

## Check a saved reply offline

A reviewer can use the instructions and the selected source to draft a model. A local agent can do the same. This example uses a **hand-authored** reply to make the result reproducible.

```sh
rattle-stack explore vault --file game.py --goal "A chest pays once until restart." \
  --proposal vault/proposal.json --from-map notes/map.json --out review
rattle-stack model review/machine.json --observed vault/broken.json
rattle-stack model review/machine.json --observed vault/fixed.json
```

The broken recording exits 1 with the shortest replay of the duplicate payment. The second exits 0 after comparing all 16 state and event combinations for this example. Use the [recording script](examples/reward_game/record.py) to see how these rows are obtained by running the corresponding Python functions. For another program, implement a separate recorder from that program's real transitions. Never fill in observations from the proposed table.

The reply must cite exactly one selected source location per rule. Line bounds are checked. Read each cited line to decide whether the reasoning is right. `--from-map` checks the selected files against the digests in the earlier map. It cannot establish the origin or truth of the submitted reply. Without it the report marks citations as unbound.

## Ask the Codex CLI for a draft

The following optional command uses your installed, signed-in [Codex CLI](https://developers.openai.com/codex/noninteractive/). It sends your goal, the chosen file names and **their contents** to the configured service and may count against your usage. Run it only on material you have permission to share. Inspect the files and your environment yourself. Name filters and simple content checks cannot identify every secret.

```sh
rattle-stack explore vault --file game.py \
  --goal "Use reward_game with the declared state, command and effect names. A chest pays once until restart." \
  --agent codex --out draft
```

This is an experimental integration. The published tests use a simulated CLI response and the hand-authored example. They do not require a live model account. A compatible Codex installation must support the read-only sandbox, structured output, ephemeral runs, disabling subagents and ignoring user configuration. If these options are unavailable, use the saved-reply workflow. The adapter limits submitted source to 48 KiB, uses a fresh working directory outside the selected project and times out after four minutes. It passes the prompt on standard input. Read-only mode limits edits. It does not guarantee that an agent cannot read other accessible local information. For sensitive work use an isolated environment and the offline route.

## What the output means

`needs_review` means the proposed machine satisfies the local checks. Review the recorded assumptions and evidence in `proposal.json`, then check the actual program with independently recorded data. A complete, consistent model produces `rattle/` with a transition library, contracts, proofs and lockfile. Inspect it before a real build. From `review/rattle/`, use `rattle-stack check --dry-run` to see the command and `rattle-stack check` on a trusted Linux toolchain to run it.

An agent may decline to model behavior that needs more context. That produces `unmodeled`. A forbidden transition produces `failed` with a replay. Both exit 1 without generating a Rattle library. Invalid input exits 2. The [machine guide](MACHINE.md) describes the domain limits, checks and export format. A passing proof covers the generated library and the rules it states. It cannot verify an arbitrary game engine, network or rendering loop.
