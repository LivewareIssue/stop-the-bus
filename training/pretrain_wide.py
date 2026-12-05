"""Teach the wider network to copy the rules agent.

    uv run python training/pretrain_wide.py --seconds 120

Plays rules-agent games for a fixed time, saving what the wider network would have seen at each
decision, then trains the network to make the same choices. A little probability is left on the
other choices so that self-play has something to explore from.
"""

import argparse
import logging
import random
import time
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np
import torch
from wide import (
    CARD_INFO,
    DIM,
    DISCARD,
    DRAW,
    STOP,
    RulesAgent,
    WideNet,
    features,
    play_game,
    use_quick_rules_agent,  # fmt: skip
)

from stop_the_bus.Card import Card
from stop_the_bus.Game import View

OUT = "wide2_pretrained.pt"

DATA = Path("training/data")
CHECKPOINTS = Path("training/checkpoints")
MAX_ROWS_PER_WORKER = 300_000


class Recorder(RulesAgent):
    rows: list[list[Any]]

    def draw(self, view: View) -> tuple[Card, bool]:
        x = features(view, DRAW, self.thrown_by)
        card, from_deck = super().draw(view)
        self.rows.append([x, DRAW, 0 if from_deck else 1, 0.0, -1])
        return card, from_deck

    def discard(self, view: View) -> Card:
        x = features(view, DISCARD, self.thrown_by)
        card = super().discard(view)
        row: list[Any] = [x, DISCARD, CARD_INFO[card][0], 0.0, -1]
        self.rows.append(row)
        self.waiting_row = row  # filled in when the next player draws
        return card

    def stop_the_bus(self, view: View) -> bool:
        if not view.can_stop_the_bus:
            return False
        x = features(view, STOP, self.thrown_by)
        stop = super().stop_the_bus(view)
        self.rows.append([x, STOP, 0 if stop else 1, 0.0, -1])
        return stop


def record(job: tuple[int, float]) -> tuple[int, int]:
    worker, seconds = job
    logging.disable(logging.CRITICAL)
    use_quick_rules_agent()
    random.seed(2000 + worker)
    rows: list[list[Any]] = []
    games = 0
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and len(rows) < MAX_ROWS_PER_WORKER:
        agents = [Recorder() for _ in range(random.choice([2, 3, 4, 4, 4, 5, 6]))]
        for agent in agents:
            agent.rows = rows
            agent.thrown_by = {}
        play_game(agents)
        games += 1
    DATA.mkdir(parents=True, exist_ok=True)
    np.savez(
        DATA / f"wide_{worker}.npz",
        x=np.stack([row[0] for row in rows]).astype(np.float16),
        phase=np.array([row[1] for row in rows], dtype=np.int64),
        target=np.array([row[2] for row in rows], dtype=np.int64),
        pickup=np.array([row[4] for row in rows], dtype=np.int64),
        game=np.array([games], dtype=np.int64),
    )
    return len(rows), games


def smoothed_loss(scores: torch.Tensor, target: torch.Tensor, smoothing: float) -> torch.Tensor:
    """Cross-entropy that leaves `smoothing` of the probability spread over the allowed choices."""
    allowed = torch.isfinite(scores)
    log_p = torch.log_softmax(scores, dim=1)
    chosen = log_p.gather(1, target.unsqueeze(1)).squeeze(1)
    spread = torch.where(allowed, log_p, torch.zeros_like(log_p)).sum(1) / allowed.sum(1)
    return -((1 - smoothing) * chosen + smoothing * spread).mean()


def pickup_loss(pickup_scores: torch.Tensor, phase: torch.Tensor, choice: torch.Tensor,
                pickup: torch.Tensor) -> torch.Tensor:  # fmt: skip
    """How well the network predicts whether the next player picked up the card that was thrown."""
    known = (phase == DISCARD) & (pickup >= 0)
    if not known.any():
        return pickup_scores.sum() * 0.0
    score = pickup_scores[known].gather(1, choice[known].unsqueeze(1)).squeeze(1)
    return torch.nn.functional.binary_cross_entropy_with_logits(score, pickup[known].float())


def agreement(net: WideNet, x: torch.Tensor, phase: torch.Tensor, target: torch.Tensor) -> str:
    net.eval()
    with torch.no_grad():
        right = net.logits(x.float(), phase).argmax(1) == target
    parts = []
    for name, value in (("draw", DRAW), ("discard", DISCARD), ("stop", STOP)):
        mask = phase == value
        parts.append(f"{name} {100 * right[mask].float().mean():.2f}% of {int(mask.sum()):,}")
    return " | ".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--epochs", type=int, default=14)
    parser.add_argument("--batch", type=int, default=2048)
    parser.add_argument("--lr", type=float, default=2e-3)
    parser.add_argument("--smoothing", type=float, default=0.05)
    parser.add_argument("--pickup-weight", type=float, default=0.5)
    parser.add_argument("--reuse", action="store_true", help="train on data already recorded")
    args = parser.parse_args()
    started = time.monotonic()

    if not args.reuse:
        with get_context("spawn").Pool(args.workers) as pool:
            counts = pool.map(record, [(w, args.seconds) for w in range(args.workers)])
        print(
            f"recorded {sum(c[0] for c in counts):,} decisions"
            f" from {sum(c[1] for c in counts):,} games"
        )

    parts = [np.load(DATA / f"wide_{w}.npz") for w in range(args.workers)]
    x = torch.from_numpy(np.concatenate([p["x"] for p in parts]))
    phase = torch.from_numpy(np.concatenate([p["phase"] for p in parts]))
    target = torch.from_numpy(np.concatenate([p["target"] for p in parts]))
    pickup = torch.from_numpy(np.concatenate([p["pickup"] for p in parts]))
    assert x.shape[1] == DIM
    order = torch.randperm(len(x), generator=torch.Generator().manual_seed(0))
    held, kept = order[: len(x) // 10], order[len(x) // 10 :]
    print(f"{len(kept):,} decisions to learn from, {len(held):,} held back for testing")

    torch.manual_seed(0)
    torch.set_num_threads(2)
    net = WideNet()
    optim = torch.optim.Adam(net.parameters(), lr=args.lr)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(
        optim, args.epochs * (len(kept) // args.batch)
    )
    for epoch in range(args.epochs):
        net.train()
        shuffled = kept[torch.randperm(len(kept))]
        for start in range(0, len(shuffled) - args.batch + 1, args.batch):
            batch = shuffled[start : start + args.batch]
            scores, pickup_scores = net.logits_and_pickup(x[batch].float(), phase[batch])
            loss = smoothed_loss(scores, target[batch], args.smoothing)
            loss = loss + args.pickup_weight * pickup_loss(
                pickup_scores, phase[batch], target[batch], pickup[batch]
            )
            optim.zero_grad()
            loss.backward()  # type: ignore[no-untyped-call]
            optim.step()
            schedule.step()
        if epoch % 4 == 3 or epoch == args.epochs - 1:
            print(f"epoch {epoch + 1:>2}: {agreement(net, x[held], phase[held], target[held])}")

    net.eval()
    with torch.no_grad():
        known = held[(phase[held] == DISCARD) & (pickup[held] >= 0)]
        _, pickup_scores = net.logits_and_pickup(x[known].float(), phase[known])
        predicted = torch.sigmoid(pickup_scores.gather(1, target[known].unsqueeze(1)).squeeze(1))
        actual = pickup[known].float()
        rate = actual.mean()
        skill = 1 - ((predicted - actual) ** 2).mean() / (rate * (1 - rate))
    print(
        f"pickup prediction: the next player picked up {100 * rate:.1f}%"
        f" of {len(known):,} discards; "
        f"predicted {100 * predicted[actual == 1].mean():.0f}% for those picked up, "
        f"{100 * predicted[actual == 0].mean():.0f}% for those left"
        f" (skill {skill:.2f}, 0 = guessing the average)"
    )
    CHECKPOINTS.mkdir(parents=True, exist_ok=True)
    torch.save(net.state_dict(), CHECKPOINTS / OUT)
    print(f"saved {CHECKPOINTS / OUT} after {time.monotonic() - started:.0f}s")


if __name__ == "__main__":
    main()
