# Training a neural agent

Scripts for teaching a network to play Stop the Bus: first by copying the rules agent
(`SimpleAgent`), then by self-play. Everything runs on a CPU in minutes; the networks have a few
hundred thousand weights. The exported results are in [`models/`](../models/README.md).

Run every script from the repository root with `uv run python training/<script>.py`. Recorded
games, PyTorch files and run folders are written under `training/data`, `training/checkpoints`
and `training/runs`, which are not kept in git.

## The steps

| Script | What it does |
|---|---|
| `discard_table.py` | Works out the rules agent's discard for all 270,725 four-card hands once (about 75 seconds). The Datalog query behind the discard is 90% of the agent's running time; with the table it plays about 16 times faster. Needed by everything below. |
| `pretrain_wide.py` | Plays rules-agent games for a fixed time, then trains the network to make the same choices. |
| `selfplay.py run` | Self-play in time-boxed runs. Stops when the time is up, saves everything needed to carry on, and picks up from there next time. |
| `selfplay.py eval` | One seat against three rules agents: games won, with the margin of error. |
| `export_onnx.py` | Saves the trained networks as ONNX files in `models/`. |
| `wide.py` | What the network sees, the network, and the agents that play with it. |

`expert_data.py` and `pretrain.py` are the first, smaller experiment on the network in
`src/stop_the_bus/Encoding.py`. It showed that network cannot learn discards: it chooses a hand
position, but its inputs do not say what order the cards are in.

## What the experiments found

All figures are four-player games with one tested seat and three rules agents; 25% is level, and
the ± is a 95% margin.

**Round 1.** A network that copied the rules agent won 24.3% ± 1.6. After 17 minutes of
self-play it won 29.4% ± 1.4. `diverge.py` compares its choices with the rules agent's: it stops
the bus on 21 and 22 where the rules waited for 23, and once the bus is stopped it plays for the
final hand.

**Back into the rules agent.** Those two habits were written into `SimpleAgent`: stop whenever
the rules allow, and on the last turn keep the three cards worth most and take the top discard
when its certain gain is at least what a blind card is worth on average. The changed agent won
30.1% ± 1.2 against three of the earlier one, as much as the network.

**Round 2.** More inputs, a second task (predict whether the next player picks up the card
thrown), rounds scored by the change in the chance of winning the game, and tougher opponents.
After 17 minutes: 24.9% ± 0.7 against three of the current rules agent, which wins 24.6% ± 0.8
from the same seat. No gain, and no sign of learning to avoid feeding the next player.

**How much is luck.** `ceiling.py` and `lookahead.py` give one seat information no player has.

| What the seat can see | Games won |
|---|---|
| Nothing extra (rules agent) | about 24% |
| The next player's hand, used only to choose discards | 27.7% ± 0.9 |
| Every hand, not the deck | 40.4% ± 4.6 |
| Every hand and the order of the deck, planning one turn | 93.9% ± 1.5 |
| The same, planning two turns | 97.6% ± 1.9 |

So little of the game is pure chance, most of the gap is the order of the deck, and the part
within reach is knowing what the others hold. Dealing the unseen cards to the others at random
and looking ahead does worse than the rules agent (about 15%), because real opponents have been
improving their hands all round. The open idea is to keep, for each opponent, only the hands that
would have played exactly as they have, and look ahead against those.

`lookahead.py check` confirms the round simulator used for these agents against the real engine.

## German whist

`whist_worth.py` works out what each card is worth to the agent in `tracker/whist_agent.py`, by
solving the last 13 tricks of 40,000 deals exactly. It takes half a minute and prints the numbers
to copy in. The agent uses them to judge how the last 13 tricks will go while there is still a
pile to draw from, and is typically one trick out.

## Blob

The agents in the online game of Blob (`tracker/blob.py`) estimate how many blobs each bid or card
would leave them with. `blob_train.py` has them play each other and teaches two small networks what
those estimates get wrong. The result is `tracker/blob_net.json`, which the site reads with plain
Python. It took one round with `--fresh`, then two more with `--wander 0.2`, about three minutes in
all. With every seat playing its best:

| Players | Blobs a game, estimates only | With the networks |
|---|---|---|
| 3 | 9.5 | 7.2 |
| 4 | 7.2 | 6.0 |
| 5 | 5.8 | 5.1 |
| 7 | 4.3 | 4.0 |

People would find that hard to beat, so each agent also misjudges by its own amount, set when the
game is created. They average about 8 blobs a game, from about 6 (7 with 3 players) to 10, on a bell
curve: most are between 7 and 9, and few are near the ends.

`blob_ceiling.py` measures how much better a player could do. With 4 players, against three agents
from the game:

| Player | Blobs a game | Games won |
|---|---|---|
| An agent from the game | 7.9 ± 0.2 | about 25% |
| The sharpest of them | 5.9 ± 0.2 | 48% |
| `expert`: plays each choice out, knowing only what a player could | 5.8 ± 0.5 | 46% |
| `all-seeing`: the same, shown every hand | 2.2 ± 0.3 | 95% |

So the sharpest agents already play about as well as thinking each choice through, and most of
what is left is not knowing the other hands.
