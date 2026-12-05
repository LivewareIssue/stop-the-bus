# Trained networks

Four Stop the Bus networks saved as [ONNX](https://onnx.ai) files. An ONNX file holds the layers
and the weights together, so it runs with ONNX Runtime (Python, JavaScript, C++, …) without this
repository's Python code or PyTorch.

| File | Inputs | What it is | Four-player games won |
|---|---|---|---|
| `round1-start.onnx` | 317 | Copies the earlier rules agent | 24.3% ± 1.6 against three of the earlier rules agent |
| `round1-selfplay.onnx` | 317 | The above after 17 minutes of self-play | 29.4% ± 1.4 against three of the earlier rules agent; 23.3% ± 1.1 against three of the current one |
| `round2-start.onnx` | 433 | Copies the current rules agent | 23.9% ± 0.9 against three of the current rules agent |
| `round2-selfplay.onnx` | 433 | The above after 17 minutes of self-play | 24.9% ± 0.7 against three of the current rules agent |

An equal player wins 25%. The current rules agent (`SimpleAgent`) wins 24.6% ± 0.8 from the same
seat, so none of these beats it; `round1-selfplay` is what showed how to improve it. See
[`training/README.md`](../training/README.md) for how they were made and measured.

## Using one

```python
import numpy as np
import onnxruntime

session = onnxruntime.InferenceSession("models/round2-selfplay.onnx")
features = np.zeros((1, 433), dtype=np.float32)   # one row per decision, see below
draw, discard, stop, pickup, value = session.run(None, {"features": features})
```

| Output | Shape | Meaning |
|---|---|---|
| `draw` | 2 | 0 = draw from the deck, 1 = take the top discard. Play the higher score. |
| `discard` | 52 | One score per card. Throw the highest-scoring card that is in the hand. |
| `stop` | 2 | 0 = stop the bus, 1 = carry on. Only meaningful when stopping is allowed. |
| `pickup` | 52 | Round 2 only. For each card, the log-odds that the next player picks it up if thrown. Not used to choose a move. |
| `value` | 1 | Self-play files only. How the round is expected to go for this player. |

Cards are numbered `suit × 13 + rank`, with suits in the order spades, diamonds, clubs, hearts and
ranks from ace = 0 to king = 12 (`Card.index`).

## The inputs

`features` is built by `features(view, phase, thrown_by)` in
[`training/wide.py`](../training/wide.py). The same list is stored inside each file as metadata
(`inputs`), so it travels with the weights. Round 1 files read the first 317 numbers; round 2
files read all 433.

| Position | Count | Meaning |
|---|---|---|
| 0 | 52 | 1 for each card held |
| 52 | 4 | Points held in each suit ÷ 31 |
| 56 | 4 | Cards held in each suit ÷ 4 |
| 60 | 13 | Cards held of each rank ÷ 4 |
| 73 | 1 | Value of the hand ÷ 44 |
| 74 | 13 | Rank of the top discard, one-hot |
| 87 | 4 | Suit of the top discard, one-hot |
| 91 | 3 | Which decision this is: draw, discard, stop |
| 94 | 1 | 1 once someone has stopped the bus |
| 95 | 1 | 1 when deciding whether to stop and it is allowed |
| 96 | 1 | Turn number in the round ÷ 40, capped at 1 |
| 97 | 1 | Cards left in the deck ÷ 52 |
| 98 | 7 | Players in the round, one-hot for 2 to 8 |
| 105 | 1 | My lives ÷ 5 |
| 106 | 1 | Fewest lives among the others ÷ 5 |
| 107 | 1 | Average lives of the others ÷ 5 |
| 108 | 1 | Lives of the next player ÷ 5 |
| 109 | 52 | 1 for each card in the discard pile |
| 161 | 52 | Cards the next player picked up from the pile and still holds |
| 213 | 52 | Cards any other player picked up and still holds |
| 265 | 52 | Cards the next player has thrown away this round |
| 317 | 52 | Round 2: cards the player before me has thrown away this round |
| 369 | 52 | Round 2: with four cards in hand, the value left if this card is thrown ÷ 44 |
| 421 | 4 | Round 2: cards of each suit not yet seen anywhere ÷ 13 |
| 425 | 4 | Round 2: their points ÷ 95 |
| 429 | 1 | Round 2, when drawing: average gain from a card off the deck ÷ 10 |
| 430 | 1 | Round 2, when drawing: gain from taking the top discard ÷ 10 |
| 431 | 1 | Round 2, bus stopped: players still to play after me ÷ 7 |
| 432 | 1 | Round 2: 1 when the bus is stopped and nobody plays after me |

## Making them again

```
uv run --with onnx --with onnxruntime python training/export_onnx.py
```

This reads the PyTorch files produced by training (kept out of git) and checks every exported
file against PyTorch and against the code the agents play with.
