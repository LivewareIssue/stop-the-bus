"""Teach the network to copy the rules agent, then measure how well it does.

    uv run python training/pretrain.py train --head card
    uv run python training/pretrain.py play --head card --seconds 60

--head position  the network as it is in Encoding.py: the discard head picks a hand position
--head card      the discard head picks one of the 52 cards (limited to cards in the hand)
"""

import argparse
import functools
import logging
import random
import time
from multiprocessing import get_context
from pathlib import Path

import numpy as np
import torch
from torch import nn

import stop_the_bus.Encoding as Encoding
from stop_the_bus.Card import Card
from stop_the_bus.Deck import DECK_SIZE, standard_deck
from stop_the_bus.Driver import Driver
from stop_the_bus.Encoding import Phase, ViewModule, encode_card, encode_view
from stop_the_bus.Game import View
from stop_the_bus.NeuralAgent import NeuralAgent
from stop_the_bus.SimpleAgent import SimpleAgent

DRAW, DISCARD, STOP = 0, 1, 2
PHASES: dict[int, Phase] = {DRAW: Phase.DRAW, DISCARD: Phase.DISCARD, STOP: Phase.STOP}
CHECKPOINTS = Path("training/checkpoints")

# encode_view rebuilds these constant matrices on every call; build them once instead
Encoding.feature_matrices = functools.cache(Encoding.feature_matrices)  # type: ignore[assignment]


class CardNet(ViewModule):
    """The same network with one more head: which card to throw, out of all 52."""

    def __init__(self, hidden_dim: int = 128) -> None:
        super().__init__(hidden_dim)
        self.card_head = nn.Linear(hidden_dim, DECK_SIZE)


class CardAgent(NeuralAgent):
    def discard(self, view: View) -> Card:
        net: CardNet = self.net  # type: ignore[assignment]
        with torch.no_grad():
            logits = net.card_head(net.backbone(encode_view(view, Phase.DISCARD).unsqueeze(0)))[0]
        held: list[int] = [card.index for card in view.hand]
        return view.round.discard(int(torch.argmax(logits[held]).item()))


def make_net(head: str) -> ViewModule:
    return CardNet() if head == "card" else ViewModule()


def encode_rows(rows: np.ndarray) -> torch.Tensor:
    """The network inputs for saved decisions; the same numbers encode_view gives for a view."""
    count: int = len(rows)
    cards = torch.from_numpy(rows[:, 0:4]).long()
    hand = torch.zeros((count, DECK_SIZE + 1))
    hand.scatter_(1, torch.where(cards < 0, DECK_SIZE, cards), 1.0)
    hand = hand[:, :DECK_SIZE]
    rank_count, suit_count, rank_sum = Encoding.feature_matrices()
    card_codes = torch.stack(
        [encode_card(card) for card in sorted(standard_deck(), key=lambda c: c.index)]
    )
    card_codes = torch.cat((card_codes, torch.zeros((1, card_codes.shape[1]))))
    top = torch.from_numpy(rows[:, 4]).long()
    phase = torch.from_numpy(rows[:, 5]).long()
    flags = torch.zeros((count, 4))
    flags[torch.arange(count), phase] = 1.0
    flags[:, 3] = torch.from_numpy(rows[:, 6]).float()
    return torch.cat(
        (hand, hand @ rank_count, hand @ suit_count, hand @ rank_sum, card_codes[top], flags), dim=1
    )


def check_encoding(games: int = 3) -> int:
    """Play a few games and confirm encode_rows matches encode_view on every decision."""
    from expert_data import RecordingAgent

    checked: int = 0

    class Checking(RecordingAgent):
        def compare(self, view: View, phase: int) -> None:
            nonlocal checked
            from expert_data import snapshot

            row = np.array([[*snapshot(view, phase), 0, 0, 0, 0, 0]], dtype=np.int32)
            assert torch.allclose(encode_rows(row)[0], encode_view(view, PHASES[phase]), atol=1e-6)
            checked += 1

        def draw(self, view: View) -> tuple[Card, bool]:
            self.compare(view, DRAW)
            return super().draw(view)

        def discard(self, view: View) -> Card:
            self.compare(view, DISCARD)
            return super().discard(view)

        def stop_the_bus(self, view: View) -> bool:
            self.compare(view, STOP)
            return super().stop_the_bus(view)

    for game in range(games):
        Driver([Checking([], game, 4) for _ in range(4)]).drive()
    return checked


def logits_and_targets(
    net: ViewModule, head: str, x: torch.Tensor, rows: torch.Tensor
) -> list[tuple[str, torch.Tensor, torch.Tensor]]:
    """(name, logits, targets) for each kind of decision present in the batch."""
    hidden = net.backbone(x)
    phase = rows[:, 5]
    out: list[tuple[str, torch.Tensor, torch.Tensor]] = []
    draw = phase == DRAW
    out.append(("draw", net.draw_head(hidden[draw]), rows[draw, 8]))
    discard = phase == DISCARD
    if head == "card":
        logits = net.card_head(hidden[discard])  # type: ignore[operator]
        logits = logits.masked_fill(x[discard, :DECK_SIZE] == 0, float("-inf"))
        out.append(("discard", logits, rows[discard, 9]))
    else:
        out.append(("discard", net.discard_head(hidden[discard]), rows[discard, 8]))
    stop = (phase == STOP) & (rows[:, 7] == 1)  # only when stopping is allowed
    out.append(("stop", net.stop_head(hidden[stop]), rows[stop, 8]))
    return out


def train(args: argparse.Namespace) -> None:
    torch.manual_seed(0)
    torch.set_num_threads(2)
    started: float = time.monotonic()
    print(f"encoding check: {check_encoding():,} live decisions match encode_view")

    rows_np: np.ndarray = np.load(args.data)["rows"]
    games = np.unique(rows_np[:, 11])
    held_games = set(np.random.default_rng(0).choice(games, size=len(games) // 10, replace=False))
    held = np.isin(rows_np[:, 11], list(held_games))
    x_all = encode_rows(rows_np)
    rows_all = torch.from_numpy(rows_np).long()
    x_train, rows_train = x_all[~held], rows_all[~held]
    x_held, rows_held = x_all[held], rows_all[held]
    print(f"{len(x_train):,} decisions to learn from, {len(x_held):,} held back for testing")

    net = make_net(args.head)
    optim = torch.optim.Adam(net.parameters(), lr=args.lr)
    steps: int = args.epochs * (len(x_train) // args.batch)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optim, steps)
    loss_fn = nn.CrossEntropyLoss()

    for epoch in range(args.epochs):
        if time.monotonic() - started > args.max_seconds:
            print("time limit reached, stopping early")
            break
        net.train()
        order = torch.randperm(len(x_train))
        for start in range(0, len(order) - args.batch + 1, args.batch):
            batch = order[start : start + args.batch]
            parts = logits_and_targets(net, args.head, x_train[batch], rows_train[batch])
            loss = sum(loss_fn(logits, target) for _, logits, target in parts if len(target))
            optim.zero_grad()
            loss.backward()  # type: ignore[union-attr]
            optim.step()
            schedule.step()
        if epoch % 5 == 4 or epoch == args.epochs - 1:
            print(f"epoch {epoch + 1:>2}: " + report(net, args.head, x_held, rows_held, short=True))

    print(report(net, args.head, x_held, rows_held, short=False))
    CHECKPOINTS.mkdir(parents=True, exist_ok=True)
    path = CHECKPOINTS / f"pretrained_{args.head}.pt"
    torch.save(net.state_dict(), path)
    print(f"saved {path} after {time.monotonic() - started:.0f}s")


def report(net: ViewModule, head: str, x: torch.Tensor, rows: torch.Tensor, short: bool) -> str:
    net.eval()
    lines: list[str] = []
    with torch.no_grad():
        for name, logits, target in logits_and_targets(net, head, x, rows):
            right = logits.argmax(dim=1) == target
            if short:
                lines.append(f"{name} {100 * right.float().mean():.2f}%")
                continue
            line = f"  {name:<8} agrees {100 * right.float().mean():.2f}% of {len(target):,}"
            if name != "discard":
                names = ("deck", "pile") if name == "draw" else ("stop", "carry on")
                for value, label in enumerate(names):
                    chosen = target == value
                    agreed = 100 * right[chosen].float().mean()
                    line += f" | expert says {label}: {agreed:.2f}% of {int(chosen.sum()):,}"
            lines.append(line)
    return "  ".join(lines) if short else "held-back test:\n" + "\n".join(lines)


def play_worker(job: tuple[str, int, float]) -> tuple[int, int, int]:
    head, worker, seconds = job
    logging.disable(logging.CRITICAL)
    torch.set_num_threads(1)
    random.seed(500 + worker)
    net = make_net(head)
    net.load_state_dict(torch.load(CHECKPOINTS / f"pretrained_{head}.pt"))
    agent_type = CardAgent if head == "card" else NeuralAgent
    wins = games = unfinished = 0
    deadline: float = time.monotonic() + seconds
    while time.monotonic() < deadline:
        seat: int = random.randrange(4)
        agents = [agent_type(net) if i == seat else SimpleAgent() for i in range(4)]
        winner: int = Driver(agents).drive()  # type: ignore[arg-type]
        games += 1
        wins += winner == seat
        unfinished += winner < 0
    return wins, games, unfinished


def play(args: argparse.Namespace) -> None:
    with get_context("spawn").Pool(args.workers) as pool:
        results = pool.map(play_worker, [(args.head, w, args.seconds) for w in range(args.workers)])
    wins, games, unfinished = (sum(column) for column in zip(*results, strict=True))
    rate: float = wins / games
    error: float = 1.96 * (rate * (1 - rate) / games) ** 0.5
    print(
        f"{args.head}: network won {wins} of {games} four-player games against three rules agents"
        f" = {100 * rate:.1f}% +/- {100 * error:.1f} (an equal player wins 25%);"
        f" {unfinished} unfinished"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["train", "play"])
    parser.add_argument("--head", choices=["position", "card"], default="card")
    parser.add_argument("--data", type=Path, default=Path("training/data/expert.npz"))
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--batch", type=int, default=1024)
    parser.add_argument("--lr", type=float, default=2e-3)
    parser.add_argument("--max-seconds", type=float, default=240)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    {"train": train, "play": play}[args.command](args)


if __name__ == "__main__":
    main()
