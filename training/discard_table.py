"""Work out the rules agent's discard for every possible set of four cards, once.

    uv run python training/discard_table.py

The Datalog query behind the discard rule is about 90% of the rules agent's running time. There
are only 270,725 four-card hands, so the answers fit in a small file that training loads.
The cards are always presented in card-number order.
"""

import itertools
import pickle
import time
from multiprocessing import get_context
from pathlib import Path

from stop_the_bus.Card import Card
from stop_the_bus.SimpleAgent import SimpleAgent

TABLE = Path("training/data/discard_table.pkl")


def solve(keys: list[tuple[int, ...]]) -> list[int]:
    answers: list[int] = []
    for key in keys:
        hand = [Card.from_index(index) for index in key]
        index, _ = SimpleAgent.compute_discard_index(hand)
        answers.append(key[index])
    return answers


def main() -> None:
    started = time.monotonic()
    keys = list(itertools.combinations(range(52), 4))
    chunks = [keys[i : i + 2000] for i in range(0, len(keys), 2000)]
    with get_context("spawn").Pool(2) as pool:
        answers = [card for part in pool.map(solve, chunks) for card in part]
    TABLE.parent.mkdir(parents=True, exist_ok=True)
    TABLE.write_bytes(pickle.dumps(dict(zip(keys, answers, strict=True))))
    print(
        f"{len(keys):,} hands in {time.monotonic() - started:.0f}s -> {TABLE} "
        f"({TABLE.stat().st_size / 1e6:.1f} MB)"
    )


if __name__ == "__main__":
    main()
