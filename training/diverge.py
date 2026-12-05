"""Where does the trained network play differently from the rules agent?

    uv run python training/diverge.py record --seconds 90      # network plays, both are asked
    uv run python training/diverge.py parts  --seconds 60      # which decisions earn the gain

`record` saves every decision the network met with what each player would do, to
training/data/diverge.npz. `parts` plays agents that use the network for only one kind of decision
(draw, discard or stop) and the rules for the rest.
"""

import argparse
import logging
import random
import time
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np
from wide import (
    CARD_INFO,
    DISCARD,
    DRAW,
    STOP,
    NetAgent,
    Policy,
    RulesAgent,
    features,
    load_net,
    play_game,  # fmt: skip
    state_arrays,
    use_quick_rules_agent,
)

from stop_the_bus.Card import Card
from stop_the_bus.Game import View
from stop_the_bus.Hand import flush_value, hand_value, is_prile
from stop_the_bus.SimpleAgent import STOP_THE_BUS_MINIMUM_FLUSH_VALUE, DiscardUse, SimpleAgent

OUT = Path("training/data/diverge.npz")
USES: list[DiscardUse] = list(DiscardUse)
COLUMNS: list[str] = [
    "phase", "net", "rules", "c0", "c1", "c2", "c3", "top", "value", "kept_net", "kept_rules",
    "turn", "players", "lives", "lowest_other", "bus", "use", "gain",
    "feed_net", "feed_rules", "next_known", "safe_net", "safe_rules",
]  # fmt: skip


class Both(NetAgent):
    """Asks the network and the rules what they would do, then follows whichever `follow` says."""

    def __init__(
        self, policy: Policy, follow: dict[int, bool], rows: list[list[int]] | None
    ) -> None:
        super().__init__(policy)
        self.follow = follow  # phase -> True to follow the network
        self.rows = rows

    def note(self, view: View, phase: int, net: int, rules: int, extra: dict[str, int]) -> None:
        if self.rows is None:
            return
        round = view.round
        cards = [CARD_INFO[card][0] for card in view.hand] + [-1]
        lives = round.game.lives
        me = view.player_index
        others = [lives[p] for i, p in enumerate(round.players) if i != me]
        row = dict.fromkeys(COLUMNS, -1)
        row.update(
            phase=phase, net=net, rules=rules, c0=cards[0], c1=cards[1], c2=cards[2], c3=cards[3],
            top=CARD_INFO[round.discard_pile[-1]][0] if round.discard_pile else -1,
            value=hand_value(view.hand), turn=round.turn, players=len(round.players),
            lives=lives[round.players[me]], lowest_other=min(others),
            bus=int(round.turns_remaining is not None), **extra,
        )  # fmt: skip
        self.rows.append([row[name] for name in COLUMNS])

    def net_choice(self, view: View, phase: int, allowed: list[int]) -> int:
        scores = self.policy.scores(features(view, phase, self.thrown_by), phase)[allowed]
        return allowed[int(np.argmax(scores))]

    def draw(self, view: View) -> tuple[Card, bool]:
        net = self.net_choice(view, DRAW, [0, 1])
        rules = 0 if SimpleAgent.draw_default(view) else 1
        use, gain = SimpleAgent.classify_discard(view.hand, view.discard_pile[-1])
        self.note(view, DRAW, net, rules, {"use": USES.index(use), "gain": gain})
        if (net if self.follow[DRAW] else rules) == 0:
            return view.round.draw_from_deck(), True
        return view.round.draw_from_discard(), False

    def discard(self, view: View) -> Card:
        hand = view.hand
        held = [CARD_INFO[card][0] for card in hand]
        net = self.net_choice(view, DISCARD, held)
        rules_index, _ = SimpleAgent.compute_discard_index(hand)
        rules = held[rules_index]
        round = view.round
        next_index = (view.player_index + 1) % len(round.players)
        wanted = {CARD_INFO[card][1] for card in round.certain_holds[next_index]}
        unwanted = {index // 13 for index in self.thrown_by.get(round.players[next_index], ())}

        def kept(thrown: int) -> int:
            return hand_value([card for card in hand if CARD_INFO[card][0] != thrown])

        self.note(view, DISCARD, net, rules, {
            "kept_net": kept(net), "kept_rules": kept(rules), "next_known": int(bool(wanted)),
            "feed_net": int(net // 13 in wanted), "feed_rules": int(rules // 13 in wanted),
            "safe_net": int(net // 13 in unwanted), "safe_rules": int(rules // 13 in unwanted),
        })  # fmt: skip
        return round.discard(held.index(net if self.follow[DISCARD] else rules))

    def stop_the_bus(self, view: View) -> bool:
        if not view.can_stop_the_bus:
            return False
        net = self.net_choice(view, STOP, [0, 1])
        hand = view.hand
        rules = 0 if is_prile(hand) or flush_value(hand) >= STOP_THE_BUS_MINIMUM_FLUSH_VALUE else 1
        self.note(view, STOP, net, rules, {})
        return (net if self.follow[STOP] else rules) == 0 and view.round.stop_the_bus()


def play(job: tuple[dict[str, Any], dict[int, bool], float, int, bool]) -> dict[str, Any]:
    weights, follow, seconds, seed, keep = job
    logging.disable(logging.CRITICAL)
    use_quick_rules_agent()
    random.seed(seed)
    policy = Policy(weights)
    rows: list[list[int]] | None = [] if keep else None
    wins = games = 0
    results: list[float] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        seat = random.randrange(4)
        agents: list[Any] = [RulesAgent() for _ in range(4)]
        agents[seat] = Both(policy, follow, rows)
        wins += play_game(agents) == seat
        games += 1
        results.extend(agents[seat].round_results)
    return {"rows": np.array(rows or [[0] * len(COLUMNS)], dtype=np.int32), "wins": wins,
            "games": games, "results": results}  # fmt: skip


def load_weights(path: str) -> dict[str, Any]:
    return state_arrays(load_net(path))


def run(
    weights: dict[str, Any], follow: dict[int, bool], seconds: float, seed: int, keep: bool
) -> list[dict[str, Any]]:
    with get_context("spawn").Pool(2) as pool:
        return pool.map(play, [(weights, follow, seconds, seed + w, keep) for w in range(2)])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["record", "parts"])
    parser.add_argument("--net", default="training/runs/selfplay-v1/net-0032.pt")
    parser.add_argument("--seconds", type=float, default=90)
    args = parser.parse_args()
    weights = load_weights(args.net)
    everything = {DRAW: True, DISCARD: True, STOP: True}

    if args.command == "record":
        parts = run(weights, everything, args.seconds, 100, True)
        rows = np.concatenate([p["rows"] for p in parts])
        np.savez_compressed(OUT, rows=rows, columns=np.array(COLUMNS))
        print(f"{len(rows):,} decisions from {sum(p['games'] for p in parts):,} games -> {OUT}")
        return

    options = {
        "rules for everything": dict.fromkeys(everything, False),
        "network draws only": {DRAW: True, DISCARD: False, STOP: False},
        "network discards only": {DRAW: False, DISCARD: True, STOP: False},
        "network stops only": {DRAW: False, DISCARD: False, STOP: True},
        "network for everything": everything,
    }
    for number, (label, follow) in enumerate(options.items()):
        parts = run(weights, follow, args.seconds, 1000 * (number + 1), False)
        games = sum(p["games"] for p in parts)
        rate = sum(p["wins"] for p in parts) / games
        scores = np.array([value for p in parts for value in p["results"]])
        print(
            f"{label:<24} wins {100 * rate:.1f}% +/- {196 * (rate * (1 - rate) / games) ** 0.5:.1f}"
            f" | round score {scores.mean():+.4f}"
            f" +/- {1.96 * scores.std() / len(scores) ** 0.5:.4f}"
            f" | {games:,} games", flush=True,
        )  # fmt: skip


if __name__ == "__main__":
    main()
