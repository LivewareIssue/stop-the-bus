"""Play games between rules agents and save every decision they make.

    uv run python training/expert_data.py --seconds 150 --workers 2 --out training/data/expert.npz

Each decision is stored compactly (card numbers, not network inputs) so the same file can be used
with different network inputs later. The run is limited by wall-clock time, not by game count.
"""

import argparse
import logging
import random
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np

from stop_the_bus.Card import Card
from stop_the_bus.Driver import Driver
from stop_the_bus.Game import View
from stop_the_bus.SimpleAgent import SimpleAgent

DRAW, DISCARD, STOP = 0, 1, 2
NO_CARD = -1
MIN_PLAYERS, MAX_PLAYERS = 2, 6

Row = tuple[int, int, int, int, int, int, int, int, int, int, int, int, int]


def snapshot(view: View, phase: int) -> list[int]:
    hand: list[int] = [card.index for card in view.hand]
    hand += [NO_CARD] * (4 - len(hand))
    top: int = view.discard_pile[-1].index if view.discard_pile else NO_CARD
    return [*hand, top, phase, int(view.bus_is_stopped), int(view.can_stop_the_bus)]


class RecordingAgent(SimpleAgent):
    """A rules agent that writes down what it saw and what it chose."""

    def __init__(self, rows: list[list[int]], game: int, players: int) -> None:
        super().__init__()
        self.rows: list[list[int]] = rows
        self.tail: list[int] = [game, players]

    def draw(self, view: View) -> tuple[Card, bool]:
        seen: list[int] = snapshot(view, DRAW)
        card, from_deck = super().draw(view)
        # target 0 = deck, 1 = discard pile (as NeuralAgent); no card target
        self.rows.append([*seen, 0 if from_deck else 1, NO_CARD, view.turn, *self.tail])
        return card, from_deck

    def discard(self, view: View) -> Card:
        seen: list[int] = snapshot(view, DISCARD)
        hand_before: list[Card] = list(view.hand)
        card: Card = super().discard(view)
        self.rows.append([*seen, hand_before.index(card), card.index, view.turn, *self.tail])
        return card

    def stop_the_bus(self, view: View) -> bool:
        seen: list[int] = snapshot(view, STOP)
        stop: bool = super().stop_the_bus(view)
        # target 0 = stop, 1 = carry on (as NeuralAgent)
        self.rows.append([*seen, 0 if stop else 1, NO_CARD, view.turn, *self.tail])
        return stop


COLUMNS: list[str] = [
    "card0", "card1", "card2", "card3", "top", "phase", "bus_stopped", "can_stop",
    "target", "target_card", "turn", "game", "players",
]  # fmt: skip


def work(job: tuple[int, float]) -> np.ndarray:
    worker, seconds = job
    logging.disable(logging.CRITICAL)
    random.seed(1000 + worker)
    rows: list[list[int]] = []
    deadline: float = time.monotonic() + seconds
    game: int = worker * 10_000_000
    while time.monotonic() < deadline:
        players: int = random.randint(MIN_PLAYERS, MAX_PLAYERS)
        Driver([RecordingAgent(rows, game, players) for _ in range(players)]).drive()
        game += 1
    return np.array(rows, dtype=np.int32)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=150)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--out", type=Path, default=Path("training/data/expert.npz"))
    args = parser.parse_args()

    started: float = time.monotonic()
    with Pool(args.workers) as pool:
        parts: list[np.ndarray] = pool.map(work, [(w, args.seconds) for w in range(args.workers)])
    rows: np.ndarray = np.concatenate(parts)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.out, rows=rows, columns=np.array(COLUMNS))
    games: int = len(np.unique(rows[:, COLUMNS.index("game")]))
    took: float = time.monotonic() - started
    print(f"{len(rows):,} decisions from {games:,} games in {took:.0f}s -> {args.out}")
    print(f"file size {args.out.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
