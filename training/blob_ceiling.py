"""How few blobs could the best possible player get at a table of ordinary Blob agents?

    uv run python training/blob_ceiling.py --players 4 --seconds 60

One seat is played by an agent that thinks each decision through; the others are the agents
people meet in the online game. For every bid or card it could choose, it plays the rest of the
hand out many times and takes whichever gave the fewest blobs. There are two versions:

- `expert` only knows what a person in its seat could work out. It imagines hands for the others
  that fit the cards played, the suits they have shown out of, and the bids they made.
- `all-seeing` is shown every hand, which no real player can be. It is the ceiling: blobs it
  still gets come from the other agents' judgement being unpredictable, and from bad luck.

Every ordinary agent has its own level of judgement. `sharpest` and `sloppiest` put the two ends
of that range in the seat instead, to check how many blobs they get.
"""

import argparse
import random
import sys
import time
from math import exp, sqrt
from multiprocessing import Pool
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import blob  # noqa: E402
from trumps import clockwise_from, full_pack, legal_cards, suit  # noqa: E402

type Doc = dict[str, Any]
type Hands = list[list[str]]

PLAYERS: tuple[str, ...] = ("ordinary", "sharpest", "sloppiest", "expert", "all-seeing")


def imagine(doc: Doc, me: int, plays: list[tuple[int, str, str]]) -> Hands:
    """Hands the others could be holding, given everything `me` has seen this hand."""
    on_head: bool = doc["hand_size"] == blob.HEAD_SIZE
    unknown: list[int] = [me] if on_head else [s for s in range(len(doc["seats"])) if s != me]
    if blob.hidden(doc, me) == "blind":
        unknown.append(me)
    known: list[str] = [c for s, hand in enumerate(doc["hands"]) if s not in unknown for c in hand]
    pack: list[str] = [c for c in full_pack() if c not in known and c not in doc["played"]]
    out_of: dict[int, set[str]] = {s: set() for s in unknown}
    for seat, card, led in plays:
        if seat in out_of and suit(card) != led:
            out_of[seat].add(led)

    # Deal to whoever is out of most suits first, so that a deal rarely has to be thrown away
    unknown.sort(key=lambda s: -len(out_of[s]))
    while True:
        random.shuffle(pack)
        left: list[str] = list(pack)
        hands: Hands = [list(hand) for hand in doc["hands"]]
        for seat in unknown:
            fits = [c for c in left if suit(c) not in out_of[seat]][: len(doc["hands"][seat])]
            if len(fits) < len(doc["hands"][seat]):
                break
            hands[seat] = fits
            left = [c for c in left if c not in fits]
        else:
            return hands


def believable(doc: Doc, me: int, hands: Hands, plays: list[tuple[int, str, str]]) -> float:
    """How well imagined hands explain the bids that have been made."""
    before: Doc = doc | {"hands": [list(hand) for hand in hands], "bids": [None] * len(hands)}
    before["tricks_won"] = [0] * len(hands)
    for seat, card, _ in plays:
        before["hands"][seat].append(card)
    likely: float = 1
    for seat in clockwise_from(doc, doc["dealer"] + 1):
        bid: int | None = doc["bids"][seat]
        if bid is None:
            break
        if seat != me:
            blobs_for = blob.judge("bid", blob.bid_options(before, seat))
            likely *= exp(-(blobs_for[bid] - min(blobs_for.values())) / 0.4) + 0.02
        before["bids"][seat] = bid
    return likely


def play_out(doc: Doc, hands: Hands, me: int, choice: int | str, error: float) -> int:
    """The blobs `me` gets from this choice if everyone then plays like an ordinary agent."""
    trial: Doc = doc | {"hands": [list(hand) for hand in hands], "rounds": []}
    for name in ("bids", "tricks_won", "trick", "played"):
        trial[name] = list(doc[name])
    move(trial, me, choice)
    while trial["phase"] in ("bid", "play"):
        seat: int = trial["turn"]
        move(trial, seat, ordinary(trial, seat, 0 if seat == me else error))
    return abs(trial["bids"][me] - trial["tricks_won"][me])


def move(doc: Doc, seat: int, choice: int | str) -> None:
    if isinstance(choice, int):
        blob.make_bid(doc, seat, choice)
    else:
        blob.play_card(doc, seat, choice)


def ordinary(doc: Doc, seat: int, error: float) -> int | str:
    if doc["phase"] == "bid":
        return blob.agent_bid(doc, seat, error)
    return blob.agent_play(doc, seat, error)


def think(
    doc: Doc, me: int, plays: list[tuple[int, str, str]], error: float, sees_all: bool, trials: int
) -> int | str:
    bidding: bool = doc["phase"] == "bid"
    choices: list[Any] = blob.allowed_bids(doc, me) if bidding else legal_cards(doc, me)
    if len(choices) == 1:
        return choices[0]
    if sees_all:
        deals: list[Hands] = [doc["hands"]] * (trials if error else 1)
    else:
        ideas: list[Hands] = [imagine(doc, me, plays) for _ in range(3 * trials)]
        weights: list[float] = [believable(doc, me, hands, plays) for hands in ideas]
        deals = random.choices(ideas, weights, k=trials)
    return min(choices, key=lambda c: sum(play_out(doc, hands, me, c, error) for hands in deals))


def play_game(kind: str, players: int, me: int, trials: int) -> tuple[list[int], list[Doc]]:
    doc: Doc = {"seats": [{"kind": "human"}] * players, "games_played": 0, "held": [], "errors": []}
    blob.begin_game(doc)
    sharpest, typical, sloppiest = blob.JUDGEMENT_ERRORS[players]
    if kind in ("sharpest", "sloppiest"):
        doc["errors"][me] = sharpest if kind == "sharpest" else sloppiest
    plays: list[tuple[int, str, str]] = []
    while doc["phase"] != "game_over":
        if doc["phase"] in blob.BETWEEN_HANDS:
            blob.advance(doc, {"hand_number": doc["hand_number"], "phase": doc["phase"]})
            plays = []
            continue
        seat: int = doc["turn"]
        if seat == me and kind in ("expert", "all-seeing"):
            # It does not know how good each of the others is, so it takes them all as average
            choice = think(doc, seat, plays, typical, kind == "all-seeing", trials)
        else:
            choice = ordinary(doc, seat, doc["errors"][seat])
        if isinstance(choice, str):
            led: str = suit(doc["trick"][0]["card"]) if doc["trick"] else suit(choice)
            plays.append((seat, choice, led))
        move(doc, seat, choice)
    return blob.total_blobs(doc), doc["rounds"]


def measure(job: tuple[str, int, int, float, int]) -> list[tuple[int, float, float, list[int]]]:
    kind, players, trials, seconds, seed = job
    random.seed(seed)
    end: float = time.time() + seconds
    results: list[tuple[int, float, float, list[int]]] = []
    while time.time() < end:
        me: int = random.randrange(players)
        totals, rounds = play_game(kind, players, me, trials)
        winners: list[int] = [s for s, total in enumerate(totals) if total == min(totals)]
        others: float = (sum(totals) - totals[me]) / (players - 1)
        by_hand: list[int] = [abs(r["bids"][me] - r["won"][me]) for r in rounds]
        results.append((totals[me], others, (me in winners) / len(winners), by_hand))
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--players", type=int, nargs="+", default=[4])
    parser.add_argument("--kinds", nargs="+", choices=PLAYERS, default=list(PLAYERS))
    parser.add_argument("--seconds", type=float, default=60, help="for each kind and table size")
    parser.add_argument("--trials", type=int, default=40, help="imagined deals for each decision")
    parser.add_argument("--processes", type=int, default=8)
    args = parser.parse_args()

    tables = [(kind, players) for players in args.players for kind in args.kinds]
    each: int = max(1, args.processes // len(tables))
    jobs = [(k, n, args.trials, args.seconds, seed) for k, n in tables for seed in range(each)]
    with Pool(args.processes) as pool:
        answers = pool.map(measure, jobs, chunksize=1)

    for index, (kind, players) in enumerate(tables):
        games = [g for answer in answers[index * each : (index + 1) * each] for g in answer]
        mine: list[int] = [g[0] for g in games]
        mean: float = sum(mine) / len(mine)
        margin: float = 2 * sqrt(sum((m - mean) ** 2 for m in mine)) / len(mine)
        in_range: float = sum(6 <= m <= 10 for m in mine) / len(mine)
        others: float = sum(g[1] for g in games) / len(games)
        wins: float = sum(g[2] for g in games) / len(games)
        print(
            f"{players} players, {kind:10}: {mean:4.1f} blobs a game (+/- {margin:.1f}), "
            f"others {others:4.1f}, wins {wins:3.0%} (even {1 / players:.0%}), "
            f"6 to 10 blobs in {in_range:.0%} of {len(games)} games"
        )


if __name__ == "__main__":
    main()
