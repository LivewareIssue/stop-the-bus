"""How much is "don't feed the next player" worth at most?

    uv run python training/ceiling.py --seconds 60

One seat is a rules agent that changes its discard to avoid one the next player would pick up,
against three ordinary rules agents. In the `peek` versions it is shown the next player's hand
and knows exactly what they would take, which no real player can do: it is the ceiling. The
`known` versions only use what anyone at the table can see (the cards the next player has picked
up from the pile).

`give up N` is how many points of its own hand it will sacrifice to avoid feeding.
"""

import argparse
import logging
import random
import time
from multiprocessing import get_context
from typing import Any

import numpy as np
from wide import (
    CARD_INFO,
    DISCARD,
    Policy,
    RulesAgent,
    features,
    load_net,
    play_game,
    state_arrays,
    use_quick_rules_agent,  # fmt: skip
)

from stop_the_bus.Card import Card
from stop_the_bus.Game import STOP_THE_BUS_HAND_VALUE_THRESHOLD, View
from stop_the_bus.Hand import Hand, flush_value, hand_value, is_flush, is_prile
from stop_the_bus.SimpleAgent import SimpleAgent

NEVER = -1
ALWAYS = 99


class Careful(RulesAgent):
    def __init__(self, mode: str, give_up: int) -> None:
        super().__init__()
        self.equal_only = mode == "peek-equal"
        self.mode, self.give_up = ("peek" if self.equal_only else mode), give_up
        self.blind_first = False
        self.discards = self.changed = self.cost = 0

    def would_take(self, view: View, card: Card, kept: Hand) -> bool:
        round = view.round
        next_index = (view.player_index + 1) % len(round.players)
        if self.mode == "known":
            held = round.certain_holds[next_index]
            return any(card.suit == other.suit or card.rank == other.rank for other in held)
        if self.mode == "thrown":
            # Guess: they want it unless they have thrown that suit away themselves
            thrown = self.thrown_by.get(round.players[next_index], ())
            return CARD_INFO[card][1] not in {index // 13 for index in thrown}
        if self.mode == "blind":
            return self.blind_first  # control: change cards without looking at anything
        next_hand = round.hands[next_index]
        # I stop the bus whenever I can, so the next player may be on their last turn
        i_will_stop = is_prile(kept) or (
            is_flush(kept) and flush_value(kept) >= STOP_THE_BUS_HAND_VALUE_THRESHOLD
        )
        if view.bus_is_stopped or i_will_stop:
            seen = [*round.discard_pile, card]
            return SimpleAgent.should_take_discard_on_last_turn(next_hand, card, seen)
        return SimpleAgent.should_take_discard(next_hand, card)

    def discard(self, view: View) -> Card:
        hand = view.hand
        round = view.round
        if view.bus_is_stopped:
            usual = SimpleAgent.last_turn_discard_index(hand)
        else:
            usual, _ = SimpleAgent.compute_discard_index(hand)
        self.next_draw_function = None
        self.discards += 1
        nobody_after_me = round.turns_remaining == 1
        if self.give_up == NEVER or nobody_after_me:
            return round.discard(usual)

        kept = [[c for j, c in enumerate(hand) if j != i] for i in range(len(hand))]
        usual_value = hand_value(kept[usual])
        if self.mode == "predicted":
            return round.discard(self.least_likely(view, usual, [hand_value(k) for k in kept]))
        self.blind_first = True
        if not self.would_take(view, hand[usual], kept[usual]):
            return round.discard(usual)
        self.blind_first = False
        safe = [
            i for i in range(len(hand))
            if i != usual and not self.would_take(view, hand[i], kept[i])
            and usual_value - hand_value(kept[i]) <= self.give_up
            and (not self.equal_only or hand_value(kept[i]) == usual_value)
        ]  # fmt: skip
        if not safe:
            return round.discard(usual)
        choice = max(safe, key=lambda i: hand_value(kept[i]))
        self.changed += 1
        self.cost += usual_value - hand_value(kept[choice])
        return round.discard(choice)

    def least_likely(self, view: View, usual: int, values: list[int]) -> int:
        """Use the network's own guess (from what anyone can see) at which card will be picked up:
        among cards that cost nothing to throw, throw the one it thinks is least likely to go."""
        x = features(view, DISCARD, self.thrown_by)
        p = PREDICTOR
        h = np.maximum(x @ p.w1 + p.b1, 0.0)
        h = (h - h.mean()) / np.sqrt(h.var() + 1e-5) * p.gain + p.shift
        h = np.maximum(h @ p.w2 + p.b2, 0.0)
        guess = h @ PICKUP_WEIGHTS[0] + PICKUP_WEIGHTS[1]
        numbers = [CARD_INFO[card][0] for card in view.hand]
        options = [i for i in range(len(numbers)) if values[usual] - values[i] <= self.give_up]
        choice = min(options, key=lambda i: guess[numbers[i]])
        if choice == usual or guess[numbers[usual]] - guess[numbers[choice]] < 0.4:
            return usual
        self.changed += 1
        self.cost += values[usual] - values[choice]
        return choice


PREDICTOR: Any = None
PICKUP_WEIGHTS: Any = None


def load_predictor() -> None:
    global PREDICTOR, PICKUP_WEIGHTS
    state = state_arrays(load_net("training/checkpoints/wide2_pretrained.pt"))
    PREDICTOR = Policy(state)
    PICKUP_WEIGHTS = (state["pickup_head.weight"].T.copy(), state["pickup_head.bias"])


def work(job: tuple[str, int, float, int]) -> dict[str, Any]:
    mode, give_up, seconds, seed = job
    logging.disable(logging.CRITICAL)
    use_quick_rules_agent()
    load_predictor()
    random.seed(seed)
    totals = dict.fromkeys(
        ("wins", "games", "offered", "picked_up", "discards", "changed", "cost"), 0
    )
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        seat = random.randrange(4)
        agents: list[Any] = [RulesAgent() for _ in range(4)]
        tested = agents[seat] = Careful(mode, give_up)
        totals["wins"] += play_game(agents) == seat
        totals["games"] += 1
        for name in ("offered", "picked_up", "discards", "changed", "cost"):
            totals[name] += getattr(tested, name)
    return totals


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    variants: list[tuple[str, str, int]] = [
        ("usual rules agent", "peek", NEVER),
        ("peek, give up 0 (ties only)", "peek", 0),
        ("peek, give up 2", "peek", 2),
        ("peek, give up 5", "peek", 5),
        ("peek, give up anything", "peek", ALWAYS),
        ("peek, same-value swaps only", "peek-equal", 0),
        ("no look: swap whenever free", "blind", 0),
        ("guess from suits they threw, 0", "thrown", 0),
        ("network's pickup guess, 0", "predicted", 0),
        ("known cards, give up 0", "known", 0),
        ("known cards, give up 2", "known", 2),
        ("known cards, give up 5", "known", 5),
    ]
    with get_context("spawn").Pool(2) as pool:
        for number, (label, mode, give_up) in enumerate(variants):
            if args.only and args.only not in label:
                continue
            parts = pool.map(
                work, [(mode, give_up, args.seconds, 300 * (number + 1) + w) for w in range(2)]
            )
            t = {name: sum(p[name] for p in parts) for name in parts[0]}
            rate = t["wins"] / t["games"]
            error = 196 * (rate * (1 - rate) / t["games"]) ** 0.5
            print(
                f"{label:<30} wins {100 * rate:.1f}% +/- {error:.1f} of {t['games']:,} | "
                f"fed {100 * t['picked_up'] / max(t['offered'], 1):.1f}% | changed "
                f"{100 * t['changed'] / max(t['discards'], 1):.1f}% of discards, costing "
                f"{t['cost'] / max(t['changed'], 1):.1f} points each",
                flush=True,
            )


if __name__ == "__main__":
    main()
