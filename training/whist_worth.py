"""Work out what each card is worth to the German whist agent.

    uv run python training/whist_worth.py

It deals hands, plays the first 13 tricks the quick way the agent does, and solves the 13 that are
left exactly. The worth of a card is how much holding it changes the number of tricks won there,
by least squares. It prints the numbers for `tracker/whist_agent.py`, and takes under a minute.
"""

import argparse
import random
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import whist_agent as agent  # noqa: E402

type Example = tuple[list[float], int]


def features(mine: int, theirs: int) -> list[float]:
    """The cards one player holds less the other's, by rank, and how the hands fit together."""
    counts: list[float] = [0.0] * 26
    for hand, sign in ((mine, 1), (theirs, -1)):
        for card in agent.each(hand):
            counts[card if card < 13 else 13 + card % 13] += sign
    return [*counts, *(a - b for a, b in zip(fit(mine, theirs), fit(theirs, mine), strict=True))]


def fit(mine: int, theirs: int) -> tuple[int, int]:
    """The tricks and long cards that `agent.standing` counts apart from the cards themselves."""
    sure = long = 0
    more: bool = (mine & agent.TRUMP_BITS).bit_count() > (theirs & agent.TRUMP_BITS).bit_count()
    for bits in agent.SUIT_BITS[1:]:
        cards, against = mine & bits, theirs & bits
        if cards > against:
            sure += min((cards >> against.bit_length()).bit_count(), against.bit_count())
            long += more * max(0, cards.bit_count() - against.bit_count())
    return sure, long


def examples(task: tuple[int, int]) -> list[Example]:
    seed, number = task
    rng = random.Random(seed)
    found: list[Example] = []
    for _ in range(number):
        pack: list[int] = list(range(52))
        rng.shuffle(pack)
        while pack[-1] >= 13:  # The card turned up is a trump
            rng.shuffle(pack)
        hands = [sum(1 << card for card in pack[start : start + 13]) for start in (0, 13)]
        hands, leader, _ = agent.play_out(hands, 0, None, pack[-1], pack[26:-1], 0.0)
        mine, theirs = hands[leader], hands[1 - leader]
        tricks: int = agent.most_tricks(agent.position(mine, theirs), 13, {})
        found.append((features(mine, theirs), tricks))
    return found


def solve(inputs: np.ndarray, tricks: np.ndarray) -> np.ndarray:
    """Least squares, with the last number what the leader wins with equal hands."""
    inputs = np.hstack([inputs, np.ones((len(inputs), 1))])
    # Both hands have 13 cards, so only differences between cards matter. This keeps them small
    ridge: np.ndarray = np.eye(inputs.shape[1]) * 3
    return np.linalg.solve(inputs.T @ inputs + ridge, inputs.T @ tricks)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--hands", type=int, default=40_000)
    parser.add_argument("--processes", type=int, default=8)
    options = parser.parse_args()

    tasks = [(seed, 200) for seed in range(options.hands // 200)]
    with Pool(options.processes) as pool:
        found = [example for batch in pool.imap(examples, tasks) for example in batch]
    inputs = np.array([row for row, _ in found])
    tricks = np.array([won for _, won in found], dtype=float)

    for name, columns in (("WORTH", 26), ("HELD", 28)):
        worth = solve(inputs[:, :columns], tricks)
        guessed = inputs[:, :columns] @ worth[:-1] + worth[-1]
        print(f"TRUMP_{name}", worth[:13].round(2).tolist())
        print(f"SIDE_{name}", worth[13:26].round(2).tolist())
        if columns == 28:
            print("SURE_TRICK, LONG_CARD", worth[26:28].round(2).tolist())
        off: float = float(((tricks - guessed) ** 2).mean() ** 0.5)
        print(f"LEADER_EXPECTS {worth[-1]:.2f}; typically {off:.2f} tricks out\n")


if __name__ == "__main__":
    main()
