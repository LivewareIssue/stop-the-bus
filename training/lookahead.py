"""How much of Stop the Bus is luck? Agents that look ahead, with and without cheating.

    uv run python training/lookahead.py check                    # the simulator matches the engine
    uv run python training/lookahead.py play --who cheat --seconds 240

One seat looks ahead by playing the rest of the round out in its head; the other three are
ordinary rules agents. What it is allowed to know sets the level:

  cheat   every hand and the order of the deck: it knows exactly how each choice turns out
  hands   every hand, but not the deck: it tries each choice against shuffles of the deck
  fair    only what a player at the table can see: it deals the unseen cards at random to the
          other players and the deck, many times, and picks what does best on average
  rules   no looking ahead (the ordinary agent), for comparison

All of them assume the other players follow the rules agent, which here they do.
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
    CARDS,
    V3,
    NetAgent,
    RulesAgent,
    play_game,
    use_quick_rules_agent,
    win_chance,
)

from stop_the_bus.Card import Card, Rank
from stop_the_bus.Game import Round, View
from stop_the_bus.SimpleAgent import SimpleAgent

MAX_TURNS = 100
THREE = Rank.Three.index


class State:
    """Everything about a round in progress, cheap to copy."""

    __slots__ = ("hands", "deck", "pile", "holds", "turn", "remaining", "n")

    def __init__(self, hands: list[list[Card]], deck: list[Card], pile: list[Card],
                 holds: list[list[Card]], turn: int, remaining: int | None) -> None:  # fmt: skip
        self.hands, self.deck, self.pile, self.holds = hands, deck, pile, holds
        self.turn, self.remaining, self.n = turn, remaining, len(hands)

    @staticmethod
    def of(round: Round) -> "State":
        return State(
            [list(hand) for hand in round.hands], list(round.deck), list(round.discard_pile),
            [list(held) for held in round.certain_holds], round.turn, round.turns_remaining,
        )  # fmt: skip

    def copy(self) -> "State":
        return State(
            [hand[:] for hand in self.hands], self.deck[:], self.pile[:],
            [held[:] for held in self.holds], self.turn, self.remaining,
        )  # fmt: skip


def value3(hand: list[Card]) -> int:
    a, b, c = hand
    return int(V3[CARD_INFO[a][0], CARD_INFO[b][0], CARD_INFO[c][0]])


def can_stop(hand: list[Card]) -> bool:
    (_, s1, r1, p1), (_, s2, r2, p2), (_, s3, r3, p3) = (CARD_INFO[card] for card in hand)
    return (r1 == r2 == r3) or (s1 == s2 == s3 and p1 + p2 + p3 >= 21)


_take_cache: dict[tuple[frozenset[Card], Card], bool] = {}


def rules_take(s: State, i: int) -> bool:
    """Would the rules agent take the top of the pile?"""
    hand, top = s.hands[i], s.pile[-1]
    if s.remaining is not None:
        seen = [*s.pile, *(card for j, held in enumerate(s.holds) if j != i for card in held)]
        return SimpleAgent.should_take_discard_on_last_turn(hand, top, seen)
    key = (frozenset(hand), top)
    found = _take_cache.get(key)
    if found is None:
        found = _take_cache[key] = SimpleAgent.should_take_discard(hand, top)
    return found


def rules_discard(s: State, i: int) -> int:
    hand = s.hands[i]
    if s.remaining is not None:
        return SimpleAgent.last_turn_discard_index(hand)
    return SimpleAgent.compute_discard_index(hand)[0]


def do_draw(s: State, i: int, take: bool) -> bool:
    if take:
        card = s.pile.pop()
        s.hands[i].append(card)
        s.holds[i].append(card)
        return True
    if not s.deck:
        return False  # the engine would reshuffle the pile here, which cannot be foreseen
    s.hands[i].append(s.deck.pop())
    return True


def do_discard(s: State, i: int, index: int) -> None:
    card = s.hands[i].pop(index)
    s.pile.append(card)
    if card in s.holds[i]:
        s.holds[i].remove(card)


def end_turn(s: State, stop: bool) -> None:
    if stop:
        s.remaining = s.n
    s.turn += 1
    if s.remaining is not None:
        s.remaining -= 1


def rules_turn(s: State) -> bool:
    """Play the current player's whole turn by the rules. False if the deck ran out."""
    i = s.turn % s.n
    if s.turn > 0 and not do_draw(s, i, rules_take(s, i)):
        return False
    do_discard(s, i, rules_discard(s, i))
    end_turn(s, s.remaining is None and can_stop(s.hands[i]))
    return True


def lives_lost(s: State) -> list[int]:
    """The engine's end of round: a lone winning prile costs everyone else, otherwise the lowest
    hand (or hands) lose a life."""
    values = [value3(hand) for hand in s.hands]
    high = max(values)
    if values.count(high) == 1:
        winner = values.index(high)
        ranks = {CARD_INFO[card][2] for card in s.hands[winner]}
        if len(ranks) == 1:
            penalty = 2 if ranks == {THREE} else 1
            return [0 if i == winner else penalty for i in range(s.n)]
    low = min(values)
    return [1 if value == low else 0 for value in values]


class Table:
    """What does not change during a round: who sits where and the lives they started with."""

    def __init__(self, players: list[int], lives: list[int], me: int) -> None:
        self.players, self.lives, self.me = players, lives, me
        self.chance = win_chance(lives, players[me])

    def score(self, s: State) -> float:
        after = list(self.lives)
        for i, lost in enumerate(lives_lost(s)):
            after[self.players[i]] -= lost
        return win_chance(after, self.players[self.me]) - self.chance


def play_out(s: State, table: Table, depth: int) -> float:
    """Play the round on from the start of someone's turn. My own later turns are searched while
    `depth` lasts and follow the rules after that. Returns the change in my chance of winning."""
    me = table.me
    while True:
        if s.remaining == 0:
            return table.score(s)
        if s.turn > MAX_TURNS:
            return -table.chance  # the engine abandons the game: nobody wins
        if depth > 0 and s.turn % s.n == me:
            return max(after_draw(s, table, depth, take) for take in draw_options(s))
        if not rules_turn(s):
            return 0.0


def draw_options(s: State) -> list[bool | None]:
    if s.turn == 0:
        return [None]  # the opener is dealt four cards and only throws one
    return [False, True] if s.pile else [False]


def after_draw(s: State, table: Table, depth: int, take: bool | None) -> float:
    s = s.copy()
    if take is not None and not do_draw(s, table.me, take):
        return 0.0
    return max(after_discard(s, table, depth, index) for index in range(len(s.hands[table.me])))


def after_discard(s: State, table: Table, depth: int, index: int) -> float:
    s = s.copy()
    do_discard(s, table.me, index)
    if s.remaining is None and can_stop(s.hands[table.me]):
        return max(after_stop(s.copy(), table, depth, True), after_stop(s, table, depth, False))
    return after_stop(s, table, depth, False)


def after_stop(s: State, table: Table, depth: int, stop: bool) -> float:
    end_turn(s, stop)
    return play_out(s, table, depth - 1)


class Lookahead(NetAgent):
    """Chooses by playing the round out in its head, in one or many imagined worlds."""

    def __init__(self, who: str, depth: int, worlds: int, margin: float) -> None:
        super().__init__(None)  # type: ignore[arg-type]
        self.who, self.depth, self.worlds, self.margin = who, depth, worlds, margin
        self.decisions = self.changed = 0

    def imagine(self, view: View) -> list[State]:
        true = State.of(view.round)
        if self.who == "cheat":
            return [true]
        me = view.player_index
        made: list[State] = []
        # The card I would draw matters most, so every card it could be gets the same number of
        # worlds (worlds = 0 means exactly one world per possible card)
        for number in range(self.worlds or len(true.deck)):
            s = true.copy()
            if self.who == "hands":
                random.shuffle(s.deck)
                if number % len(s.deck) == 0:
                    tops = random.sample(s.deck, len(s.deck))
                top = tops[number % len(s.deck)]
                s.deck.remove(top)
                s.deck.append(top)
            else:
                # Deal everything I cannot see at random: the others keep only the cards I have
                # watched them pick up, and the deck is whatever is left
                unseen = list(s.deck)
                for i in range(s.n):
                    if i != me:
                        known = s.holds[i]
                        unseen.extend(card for card in s.hands[i] if card not in known)
                random.shuffle(unseen)
                for i in range(s.n):
                    if i != me:
                        need = len(s.hands[i]) - len(s.holds[i])
                        s.hands[i] = [*s.holds[i], *unseen[:need]]
                        del unseen[:need]
                s.deck = unseen
            made.append(s)
        return made

    def choose_by_lookahead(self, view: View, options: list[Any], usual: Any, evaluate: Any) -> Any:
        """The option with the best average result over the imagined worlds. The rules agent's
        own choice is kept unless something else is better by more than the margin."""
        round = view.round
        table = Table(round.players, list(round.game.lives), view.player_index)
        totals = dict.fromkeys(options, 0.0)
        worlds = self.imagine(view)
        for s in worlds:
            for option in options:
                totals[option] += evaluate(s, table, self.depth, option)
        best = max(options, key=lambda option: totals[option])
        self.decisions += 1
        if best != usual and totals[best] - totals[usual] > self.margin * len(worlds) + 1e-12:
            self.changed += 1
            return best
        return usual

    def draw(self, view: View) -> tuple[Card, bool]:
        s = State.of(view.round)
        usual = rules_take(s, view.player_index)
        options = [False, True] if s.deck else [True]
        if self.choose_by_lookahead(view, options, usual, after_draw):
            return view.round.draw_from_discard(), False
        return view.round.draw_from_deck(), True

    def discard(self, view: View) -> Card:
        s = State.of(view.round)
        usual = rules_discard(s, view.player_index)
        return view.round.discard(
            self.choose_by_lookahead(view, [0, 1, 2, 3], usual, after_discard)
        )

    def stop_the_bus(self, view: View) -> bool:
        if not view.can_stop_the_bus:
            return False
        stop = self.choose_by_lookahead(
            view, [True, False], True, lambda s, t, d, o: after_stop(s.copy(), t, d, o)
        )
        return stop and view.round.stop_the_bus()


class Probe(RulesAgent):
    """For `check`: at every turn, predict how the round will end, then compare with the lives
    the engine actually took."""

    shared: dict[str, Any]

    def settle_previous(self, lives: list[int]) -> None:
        shared = self.shared
        if shared["predictions"]:
            before, players = shared["before"], shared["players"]
            actual = [before[player] - lives[player] for player in players]
            shared["turns"] += len(shared["predictions"])
            shared["right"] += sum(prediction == actual for prediction in shared["predictions"])
        shared["predictions"] = []

    def predict(self, view: View) -> None:
        s = State.of(view.round)
        while s.remaining != 0 and s.turn <= MAX_TURNS:
            if not rules_turn(s):
                return
        if s.remaining == 0:
            self.shared["predictions"].append(lives_lost(s))

    def draw(self, view: View) -> tuple[Card, bool]:
        self.predict(view)
        return super().draw(view)

    def discard(self, view: View) -> Card:
        if view.round.turn == 0:
            lives = view.round.game.lives
            self.settle_previous(lives)
            self.shared.update(
                before=list(lives), players=list(view.round.players), game=view.round.game
            )
            self.predict(view)
        return super().discard(view)


def check() -> None:
    logging.disable(logging.CRITICAL)
    use_quick_rules_agent()
    random.seed(8)
    turns = right = 0
    for _ in range(400):
        shared: dict[str, Any] = {"predictions": [], "turns": 0, "right": 0}
        agents = [Probe() for _ in range(random.choice([2, 3, 4, 4, 5, 6]))]
        for agent in agents:
            agent.shared = shared
        play_game(agents)
        agents[0].settle_previous(shared["game"].lives)
        turns += shared["turns"]
        right += shared["right"]
    print(f"simulator predicted the lives lost correctly from {right:,} of {turns:,} turns")
    from stop_the_bus.Hand import flush_value, hand_value, is_flush, is_prile

    for _ in range(20000):
        hand = random.sample(CARDS, 3)
        assert value3(hand) == hand_value(hand)
        assert can_stop(hand) == (is_prile(hand) or (is_flush(hand) and flush_value(hand) >= 21))
    print("hand values and the stop test match the engine on 20,000 random hands")


def work(job: tuple[str, int, int, float, float, int]) -> dict[str, Any]:
    who, depth, worlds, margin, seconds, seed = job
    logging.disable(logging.CRITICAL)
    use_quick_rules_agent()
    random.seed(seed)
    np.random.seed(seed)
    out: dict[str, Any] = {
        "wins": 0,
        "games": 0,
        "rounds": [],
        "lost": [],
        "decisions": 0,
        "changed": 0,
    }
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        seat = random.randrange(4)
        agents: list[Any] = [RulesAgent() for _ in range(4)]
        tested = agents[seat] = Lookahead(who, depth, worlds, margin)
        if who == "rules":
            tested.choose_by_lookahead = lambda view, options, usual, evaluate: usual  # type: ignore[method-assign]
        out["wins"] += play_game(agents) == seat
        out["games"] += 1
        out["rounds"].extend(tested.round_results)
        out["lost"].extend(tested.lives_lost)
        out["decisions"] += tested.decisions
        out["changed"] += tested.changed
    return out


def play(args: argparse.Namespace) -> None:
    with get_context("spawn").Pool(args.workers) as pool:
        jobs = [
            (args.who, args.depth, args.worlds, args.margin, args.seconds, args.seed + w)
            for w in range(args.workers)
        ]
        parts = pool.map(work, jobs)
    games = sum(p["games"] for p in parts)
    rate = sum(p["wins"] for p in parts) / games
    rounds = np.array([value for p in parts for value in p["rounds"]])
    lost = np.array([value for p in parts for value in p["lost"]])
    label = {
        "cheat": f"sees everything (depth {args.depth})",
        "hands": f"sees all hands ({args.worlds} shuffles)",
        "fair": f"fair lookahead ({args.worlds} deals, margin {args.margin})",
        "rules": "rules agent",
    }[args.who]
    changed = sum(p["changed"] for p in parts) / max(sum(p["decisions"] for p in parts), 1)
    print(
        f"{label:<38} wins {100 * rate:.1f}%"
        f" +/- {196 * (rate * (1 - rate) / games) ** 0.5:.1f} of {games:,} games"
        f" | loses a life in {100 * (lost > 0).mean():.1f}% of {len(lost):,} rounds"
        f" | round score {rounds.mean():+.4f} +/- {1.96 * rounds.std() / len(rounds) ** 0.5:.4f}"
        f" | changed {100 * changed:.1f}% of choices"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check", "play"])
    parser.add_argument("--who", choices=["cheat", "hands", "fair", "rules"], default="cheat")
    parser.add_argument(
        "--depth", type=int, default=1, help="how many of its own turns it searches"
    )
    parser.add_argument("--worlds", type=int, default=8)
    parser.add_argument("--margin", type=float, default=0.0)
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    check() if args.command == "check" else play(args)


if __name__ == "__main__":
    main()
