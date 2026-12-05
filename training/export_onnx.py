"""Save the trained networks as ONNX files, which run anywhere without this code or PyTorch.

    uv run --with onnx --with onnxruntime python training/export_onnx.py

Reads the PyTorch files under training/ (not kept in git) and writes models/*.onnx. Each file is
then loaded with ONNX Runtime and checked against both PyTorch and the plain-array version the
agents play with.

An ONNX file takes `features` (one row per decision, built by wide.features) and returns the
scores for each kind of decision. What each number in `features` means is stored inside the file
as metadata, and described in models/README.md.
"""

import json
from pathlib import Path

import numpy as np
import onnx
import onnxruntime
import torch
import wide
from torch import nn
from wide import DISCARD, DRAW, STOP, Policy, WideNet, load_net, state_arrays

OUT = Path("models")

MODELS: list[dict[str, str]] = [
    {
        "name": "round1-start",
        "source": "training/checkpoints/wide_pretrained.pt",
        "about": "Trained only to copy the rules agent as it was before it learned to stop on 21 "
        "and to play its last turn for the final hand.",
    },
    {
        "name": "round1-selfplay",
        "source": "training/runs/selfplay-v1/net-0032.pt",
        "about": "round1-start after 17 minutes of self-play (32 iterations, 56,000 games). Won "
        "29.4% +/- 1.4 of four-player games against three of the earlier rules agent, and 23.3% "
        "+/- 1.1 against three of the current one.",
    },
    {
        "name": "round2-start",
        "source": "training/checkpoints/wide2_pretrained.pt",
        "about": "Trained only to copy the current rules agent, with the round 2 inputs and the "
        "pickup prediction. Won 23.9% +/- 0.9 against three of the current rules agent.",
    },
    {
        "name": "round2-selfplay",
        "source": "training/runs/selfplay-v2/net-0034.pt",
        "about": "round2-start after 17 minutes of self-play (34 iterations, 40,000 games). Won "
        "24.9% +/- 0.7 against three of the current rules agent, which itself wins 24.6% +/- 0.8 "
        "from the same seat.",
    },
]

# name, first position, how many, meaning
LAYOUT: list[tuple[str, int, int, str]] = [
    ("hand", wide.HAND, 52, "1 for each card held"),
    ("suit_sum", wide.SUIT_SUM, 4, "points held in each suit / 31"),
    ("suit_count", wide.SUIT_COUNT, 4, "cards held in each suit / 4"),
    ("rank_count", wide.RANK_COUNT, 13, "cards held of each rank / 4"),
    ("value", wide.VALUE, 1, "value of the hand / 44"),
    ("top_rank", wide.TOP_RANK, 13, "rank of the top discard, one-hot"),
    ("top_suit", wide.TOP_SUIT, 4, "suit of the top discard, one-hot"),
    ("phase", wide.PHASE, 3, "which decision: draw, discard, stop"),
    ("bus_stopped", wide.BUS_STOPPED, 1, "1 once someone has stopped the bus"),
    ("can_stop", wide.CAN_STOP, 1, "1 when deciding to stop and it is allowed"),
    ("turn", wide.TURN, 1, "turn number in the round / 40, capped at 1"),
    ("deck_left", wide.DECK_LEFT, 1, "cards left in the deck / 52"),
    ("players", wide.PLAYERS, 7, "players in the round, one-hot for 2 to 8"),
    ("own_lives", wide.OWN_LIVES, 1, "my lives / 5"),
    ("lowest_other_lives", wide.LOWEST_OTHER_LIVES, 1, "fewest lives among the others / 5"),
    ("mean_other_lives", wide.MEAN_OTHER_LIVES, 1, "average lives of the others / 5"),
    ("next_lives", wide.NEXT_LIVES, 1, "lives of the next player / 5"),
    ("thrown", wide.THROWN, 52, "1 for each card in the discard pile"),
    ("next_holds", wide.NEXT_HOLDS, 52, "cards the next player picked up and still holds"),
    ("others_hold", wide.OTHERS_HOLD, 52, "cards any other player picked up and still holds"),
    ("next_threw", wide.NEXT_THREW, 52, "cards the next player has thrown this round"),
    ("previous_threw", wide.PREVIOUS_THREW, 52, "cards the player before me has thrown"),
    ("keep_value", wide.KEEP_VALUE, 52, "four-card hand: value left if this card is thrown / 44"),
    ("unseen_count", wide.UNSEEN_COUNT, 4, "cards of each suit not seen anywhere / 13"),
    ("unseen_points", wide.UNSEEN_POINTS, 4, "their points / 95"),
    ("blind_gain", wide.BLIND_GAIN, 1, "drawing: average gain from a card off the deck / 10"),
    ("pile_gain", wide.PILE_GAIN, 1, "drawing: gain from taking the top discard / 10"),
    ("still_to_play", wide.STILL_TO_PLAY, 1, "bus stopped: players after me this round / 7"),
    ("last_to_play", wide.LAST_TO_PLAY, 1, "bus stopped and nobody plays after me"),
]

OUTPUTS: dict[str, str] = {
    "draw": "2 scores: 0 = draw from the deck, 1 = take the top discard. Play the higher.",
    "discard": "52 scores, one per card (suit x 13 + rank; suits spades, diamonds, clubs, "
    "hearts; ranks ace = 0 to king = 12). Throw the highest-scoring card that is in the hand.",
    "stop": "2 scores: 0 = stop the bus, 1 = carry on. Only meaningful when stopping is allowed.",
    "pickup": "52 scores: for each card, the log-odds that the next player picks it up if it is "
    "thrown now. A prediction only; it is not used to choose a move.",
    "value": "Expected change in the chance of winning the game from this round "
    "(round 1: expected lives the others lose, on average, minus lives I lose).",
}


class Exported(nn.Module):
    """The network as one plain function from features to every kind of score."""

    def __init__(self, net: WideNet, outputs: list[str]) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.net, self.outputs = net, outputs

    def forward(self, features: torch.Tensor) -> tuple[torch.Tensor, ...]:
        hidden = self.net.backbone(features)
        heads = {
            "draw": self.net.draw_head,
            "discard": self.net.card_head,
            "stop": self.net.stop_head,
            "pickup": self.net.pickup_head,
        }
        return tuple(
            self.net.critic(features).squeeze(1) if name == "value" else heads[name](hidden)
            for name in self.outputs
        )


def example_rows(dim: int, count: int = 256) -> np.ndarray:
    """Rows to check with: real recorded decisions when the data is here, otherwise made up."""
    recorded = Path("training/data/wide_0.npz")
    if recorded.exists():
        return np.load(recorded)["x"][:count, :dim].astype(np.float32)
    rng = np.random.default_rng(0)
    rows = rng.random((count, dim), dtype=np.float32)
    rows[:, :52] = 0.0
    for row in rows:
        row[rng.choice(52, size=3, replace=False)] = 1.0
    return rows


def export(model: dict[str, str]) -> None:
    net = load_net(model["source"])
    net.eval()
    self_play = "selfplay" in model["name"]
    has_pickup = any(key.startswith("pickup_head") for key in torch.load(model["source"]))
    outputs = ["draw", "discard", "stop"]
    outputs += ["pickup"] if has_pickup else []
    outputs += ["value"] if self_play else []  # the estimator is only trained during self-play

    path = OUT / f"{model['name']}.onnx"
    exported = Exported(net, outputs)
    torch.onnx.export(
        exported,
        (torch.zeros(1, net.dim),),
        str(path),
        input_names=["features"],
        output_names=outputs,
        dynamic_axes={name: {0: "batch"} for name in ["features", *outputs]},
        opset_version=17,
        dynamo=False,
    )

    saved = onnx.load(str(path))
    saved.doc_string = f"Stop the Bus agent ({model['name']}). {model['about']}"
    details = {
        "about": model["about"],
        "inputs": json.dumps(
            [
                {"name": name, "start": start, "count": count, "meaning": meaning}
                for name, start, count, meaning in LAYOUT
                if start < net.dim
            ]
        ),
        "outputs": json.dumps({name: OUTPUTS[name] for name in outputs}),
        "features_built_by": "training/wide.py: features(view, phase, thrown_by)",
        "layers": f"{net.dim} inputs -> 256 -> LayerNorm -> 256 -> heads",
    }
    for key, value in details.items():
        entry = saved.metadata_props.add()
        entry.key, entry.value = key, value
    onnx.checker.check_model(saved)
    onnx.save(saved, str(path))

    # Check: ONNX Runtime against PyTorch, and against the arrays the agents actually play with
    rows = example_rows(net.dim)
    session = onnxruntime.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    got = dict(zip(outputs, session.run(None, {"features": rows}), strict=True))
    with torch.no_grad():
        want = dict(zip(outputs, exported(torch.from_numpy(rows)), strict=True))
    worst = max(float(np.abs(got[name] - want[name].numpy()).max()) for name in outputs)
    policy = Policy(state_arrays(net))
    for name, phase in (("draw", DRAW), ("discard", DISCARD), ("stop", STOP)):
        for row, scores in zip(rows[:64], got[name][:64], strict=True):
            worst = max(worst, float(np.abs(policy.scores(row, phase) - scores).max()))
    assert worst < 1e-3, worst
    print(
        f"{path}  {path.stat().st_size / 1e6:.2f} MB  inputs {net.dim}"
        f"  outputs {', '.join(outputs)}"
        f"  largest difference from PyTorch and the playing arrays {worst:.1e}"
    )


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for model in MODELS:
        export(model)


if __name__ == "__main__":
    main()
