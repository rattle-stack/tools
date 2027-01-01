# Mothlight Vault

A moth, a bridge and a chest that should pay exactly once per expedition.
Use Python 3.11+ in this directory.

```sh
python3 -B game.py
```

Try `left`, `right`, `claim`, then `claim` again. The wallet shows **2**
even though the chest was empty. Type `restart` to begin another run
or `quit` to exit. Repeat the same commands in `python3 -B fixed.py`.
The corrected wallet shows **1**.

With the RattleStack tools installed, compare both recordings.
The first command exits 1 as expected. The second should pass.

```sh
rattle-stack model machine.json --observed broken.json
rattle-stack model machine.json --observed fixed.json
```

The separate [recording script](record.py) runs the reviewed game
functions and prints one result per room and command. Use
`python3 -B record.py broken` or `python3 -B record.py fixed` to
inspect what it observes. The model checker only reads JSON.

For an offline example of the agent review process, try this
**hand-authored** [proposal](proposal.json). It cites a source line
for each rule and lists its assumptions. No agent is contacted.

```sh
rattle-stack explore . --file game.py --goal "A chest pays only once until restart." --proposal proposal.json --out review
rattle-stack model review/machine.json --observed broken.json
```

See [the state machine guide](https://github.com/rattle-stack/tools/blob/rattle-init-v0.16.0/init/MACHINE.md) to generate and verify a
Rattle library. A library proof covers the generated transition table.
Use the recordings and the interactive replay to check the game itself.
