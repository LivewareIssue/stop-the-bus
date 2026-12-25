"""Teach the Blob agent what its own estimates get wrong, by having it play itself.

    uv run python training/blob_train.py --rounds 3

Each round plays games with a little random misjudgement, so that all sorts of choices get tried,
and notes for every choice what the agent estimated and how many blobs that player really ended
the hand with. A small network for bids and another for cards learn the difference. The next round
is played with those corrections. The result is written to `tracker/blob_net.json`, which the
agent reads with plain Python, so the site does not need PyTorch.
"""

import argparse
import json
import random
import sys
import time
from multiprocessing import Pool
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import blob  # noqa: E402

type Samples = dict[str, np.ndarray]

HIDDEN: tuple[int, int] = (24, 12)
# Small tables are where good judgement counts most
TABLES: tuple[int, ...] = (3, 3, 3, 4, 4, 4, 5, 5, 6, 7)


def play(job: tuple[int, float, dict[str, Any], float]) -> Samples:
    """Play for a while. Every row is what the network saw, then the blobs it should have added."""
    seed, seconds, network, wander = job
    random.seed(seed)
    blob.NETWORK = network
    rows: dict[str, list[list[float]]] = {"bid": [], "play": []}
    end: float = time.time() + seconds
    while time.time() < end:
        players: int = random.choice(TABLES)
        doc: Any = {
            "seats": [{"kind": "human"}] * players,
            "games_played": 0,
            "held": [],
            "errors": [0],
        }
        blob.begin_game(doc)
        notes: list[tuple[str, int, float, list[float]]] = []
        while doc["phase"] != "game_over":
            if doc["phase"] in blob.BETWEEN_HANDS:
                blob.advance(doc, {"hand_number": doc["hand_number"], "phase": doc["phase"]})
                continue
            seat, kind = doc["turn"], doc["phase"]
            options = blob.bid_options(doc, seat) if kind == "bid" else blob.play_options(doc, seat)
            blobs_for = blob.judge(kind, options)
            allowed: list[Any] = blob.allowed_bids(doc, seat) if kind == "bid" else list(options)
            choice = min(allowed, key=lambda c: blobs_for[c] + random.gauss(0, wander))
            notes.append((kind, seat, *options[choice]))
            if kind == "bid":
                blob.make_bid(doc, seat, choice)
            else:
                blob.play_card(doc, seat, choice)
            if doc["phase"] in ("hand_over", "game_over"):
                result: list[int] = blob.blobs(doc["rounds"][-1])
                for name, who, guess, seen in notes:
                    rows[name].append([*seen, result[who] - guess])
                notes = []
    return {name: np.array(row, dtype=np.float32) for name, row in rows.items()}


def learn(samples: np.ndarray, seconds: float) -> tuple[list[Any], str]:
    """Fit a small network, and return its layers ready for the agent to read."""
    torch.manual_seed(0)
    np.random.default_rng(0).shuffle(samples)
    seen, wrong = torch.from_numpy(samples[:, :-1]), torch.from_numpy(samples[:, -1:])
    mean, spread = seen.mean(0), seen.std(0).clamp(min=1e-3)
    seen = (seen - mean) / spread
    held_back: int = len(seen) // 20
    net = nn.Sequential(
        nn.Linear(seen.shape[1], HIDDEN[0]),
        nn.ReLU(),
        nn.Linear(HIDDEN[0], HIDDEN[1]),
        nn.ReLU(),
        nn.Linear(HIDDEN[1], 1),
    )
    optimiser = torch.optim.Adam(net.parameters(), lr=3e-3)
    start: float = time.time()
    while (spent := time.time() - start) < seconds:
        for group in optimiser.param_groups:
            group["lr"] = 3e-3 * (1 - spent / seconds) + 1e-5
        for _ in range(50):
            batch = torch.randint(held_back, len(seen), (4096,))
            loss = nn.functional.mse_loss(net(seen[batch]), wrong[batch])
            optimiser.zero_grad()
            loss.backward()
            optimiser.step()

    with torch.no_grad():
        after: float = nn.functional.mse_loss(net(seen[:held_back]), wrong[:held_back]).item()
        before: float = (wrong[:held_back] ** 2).mean().item()
        # Fold the scaling into the first layer, so the agent can use its numbers as they are
        first = net[0]
        first.bias -= (first.weight * (mean / spread)).sum(1)
        first.weight /= spread
    layers: list[Any] = [
        [
            [[float(f"{w:.4g}") for w in row] for row in layer.weight.tolist()],
            [float(f"{b:.4g}") for b in layer.bias.tolist()],
        ]
        for layer in net
        if isinstance(layer, nn.Linear)
    ]
    return layers, f"{len(samples):,} choices, squared error {before:.3f} to {after:.3f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--play-seconds", type=float, default=25)
    parser.add_argument("--learn-seconds", type=float, default=20)
    parser.add_argument("--wander", type=float, default=0.25, help="misjudgement while playing")
    parser.add_argument("--processes", type=int, default=9)
    parser.add_argument("--fresh", action="store_true", help="forget the current network")
    args = parser.parse_args()

    torch.set_num_threads(args.processes)
    network: dict[str, Any] = {} if args.fresh else blob.NETWORK
    with Pool(args.processes) as pool:
        for number in range(1, args.rounds + 1):
            jobs = [
                (1000 * number + worker, args.play_seconds, network, args.wander)
                for worker in range(args.processes)
            ]
            parts: list[Samples] = pool.map(play, jobs)
            network = {}
            for kind in ("bid", "play"):
                samples = np.concatenate([part[kind] for part in parts])
                network[kind], report = learn(samples, args.learn_seconds)
                print(f"round {number}, {kind}: {report}", flush=True)
            blob.NETWORK_FILE.write_text(json.dumps(network, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
