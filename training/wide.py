"""The wider network: what it sees, the network itself, and the agents that play with it.

Besides its own hand and the top discard (all the first network saw), it is told about lives,
the turn, the number of players, every card thrown this round, the cards other players are known
to hold (picked up from the pile) and what the next player has thrown away.

Round 2 adds, after those: what the player before has thrown, what each card in a four-card hand
leaves behind if thrown, how much of each suit is still unseen, what a blind card and the pile
card are worth right now, and how many players are still to play once the bus is stopped. The
round 1 inputs keep their places, so a round 1 network still plays (it reads the first 317).
"""

import itertools
import pickle
import random
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

from stop_the_bus.Card import Card
from stop_the_bus.Deck import DECK_SIZE, standard_deck
from stop_the_bus.Game import Game, View
from stop_the_bus.Hand import hand_value
from stop_the_bus.SimpleAgent import SimpleAgent

DRAW, DISCARD, STOP = 0, 1, 2

# (card number, suit number, rank number, score) for every card, looked up instead of recomputed
CARD_INFO: dict[Card, tuple[int, int, int, int]] = {
    card: (card.index, card.suit.index, card.rank.index, card.score) for card in standard_deck()
}

HAND = 0  # 52: cards held
SUIT_SUM = 52  # 4: points held in each suit
SUIT_COUNT = 56  # 4
RANK_COUNT = 60  # 13
VALUE = 73  # 1: value of the hand
TOP_RANK = 74  # 13: top of the discard pile
TOP_SUIT = 87  # 4
PHASE = 91  # 3: draw / discard / stop
BUS_STOPPED = 94
CAN_STOP = 95
TURN = 96
DECK_LEFT = 97
PLAYERS = 98  # 7: two to eight players in the round
OWN_LIVES = 105
LOWEST_OTHER_LIVES = 106
MEAN_OTHER_LIVES = 107
NEXT_LIVES = 108
THROWN = 109  # 52: every card in the discard pile
NEXT_HOLDS = 161  # 52: cards the next player is known to hold
OTHERS_HOLD = 213  # 52: cards any other player is known to hold
NEXT_THREW = 265  # 52: cards the next player has thrown away this round
DIM_ROUND_1 = 317
PREVIOUS_THREW = 317  # 52: cards the player before me has thrown away this round
KEEP_VALUE = 369  # 52: for each card of a four-card hand, the value left if it is thrown
UNSEEN_COUNT = 421  # 4: cards of each suit not yet seen anywhere
UNSEEN_POINTS = 425  # 4: their points
BLIND_GAIN = 429  # when drawing: what a card off the deck adds on average
PILE_GAIN = 430  # when drawing: what the top of the pile adds
STILL_TO_PLAY = 431  # bus stopped: players who play after me this round
LAST_TO_PLAY = 432  # bus stopped and nobody plays after me
DIM = 433

MAX_VALUE = 44.0
MAX_SUIT_SUM = 31.0
MAX_TURN = 40.0
MAX_LIVES = 5.0
SUIT_POINTS = 95.0
MAX_GAIN = 10.0

# How lives turn into the chance of winning the game: lives^2.4, shared out between the players.
# Fitted on 55,000 round starts from games between rules agents, where it is well calibrated.
CHANCE_EXPONENT = 2.4


def win_chance(lives: list[int], seat: int) -> float:
    weights = [max(value, 0) ** CHANCE_EXPONENT for value in lives]
    total = sum(weights)
    return weights[seat] / total if total > 0 else 0.0


CARDS: list[Card] = [Card.from_index(index) for index in range(DECK_SIZE)]
SCORES = np.array([card.score for card in CARDS], dtype=np.float32)
SUIT_OF = np.array([card.suit.index for card in CARDS])


def _three_card_values() -> np.ndarray:
    """The value of every three-card hand, by card number in any order."""
    table = np.zeros((DECK_SIZE, DECK_SIZE, DECK_SIZE), dtype=np.int16)
    for a, b, c in itertools.combinations(range(DECK_SIZE), 3):
        value = hand_value([CARDS[a], CARDS[b], CARDS[c]])
        for i, j, k in itertools.permutations((a, b, c)):
            table[i, j, k] = value
    return table


V3: np.ndarray = _three_card_values()


PICKUP = 4  # position of the "did the next player pick it up" answer in a recorded decision


class Tracker:
    """Remembers what each player has thrown away this round (anyone at the table can see it),
    and whether the next player picked up what this player threw."""

    thrown_by: dict[int, list[int]]
    waiting: bool = False  # I have thrown a card and the next player has not drawn yet
    waiting_row: list[Any] | None = None  # the recorded discard decision to label
    offered: int = 0  # discards the next player had the chance to pick up
    picked_up: int = 0  # ... and did

    def on_round_start(self) -> None:
        self.thrown_by = {}
        self.waiting, self.waiting_row = False, None

    def on_discard(self, agent: int, actor: int, card: Card) -> None:
        self.thrown_by.setdefault(actor, []).append(CARD_INFO[card][0])
        if actor == agent:
            self.waiting = True

    def on_draw(self, agent: int, actor: int, card: Card, from_deck: bool) -> None:
        if self.waiting and actor != agent:
            self.offered += 1
            self.picked_up += not from_deck
            if self.waiting_row is not None:
                self.waiting_row[PICKUP] = 0 if from_deck else 1
            self.waiting, self.waiting_row = False, None

    def on_stop_the_bus(self, agent: int, actor: int) -> None:
        pass

    def on_turn_start(self, view: View) -> None:
        pass

    def on_turn_end(self, view: View) -> None:
        pass


def features(view: View, phase: int, thrown_by: dict[int, list[int]]) -> np.ndarray:
    x = np.zeros(DIM, dtype=np.float32)
    hand = view.hand
    for card in hand:
        index, suit, rank, score = CARD_INFO[card]
        x[HAND + index] = 1.0
        x[SUIT_SUM + suit] += score / MAX_SUIT_SUM
        x[SUIT_COUNT + suit] += 0.25
        x[RANK_COUNT + rank] += 0.25
    x[VALUE] = hand_value(hand) / MAX_VALUE

    round = view.round
    pile = round.discard_pile
    if pile:
        _, suit, rank, _ = CARD_INFO[pile[-1]]
        x[TOP_RANK + rank] = 1.0
        x[TOP_SUIT + suit] = 1.0
        for card in pile:
            x[THROWN + CARD_INFO[card][0]] = 1.0

    x[PHASE + phase] = 1.0
    x[BUS_STOPPED] = float(round.turns_remaining is not None)
    x[CAN_STOP] = float(phase == STOP and view.can_stop_the_bus)
    x[TURN] = min(round.turn, MAX_TURN) / MAX_TURN
    x[DECK_LEFT] = len(round.deck) / DECK_SIZE

    players = round.players
    count = len(players)
    x[PLAYERS + min(count, 8) - 2] = 1.0
    lives = round.game.lives
    me = view.player_index
    others = [lives[player] for i, player in enumerate(players) if i != me]
    next_index = (me + 1) % count
    next_player = players[next_index]
    x[OWN_LIVES] = lives[players[me]] / MAX_LIVES
    x[LOWEST_OTHER_LIVES] = min(others) / MAX_LIVES
    x[MEAN_OTHER_LIVES] = sum(others) / len(others) / MAX_LIVES
    x[NEXT_LIVES] = lives[next_player] / MAX_LIVES

    for i, held in enumerate(round.certain_holds):
        if i == me:
            continue
        for card in held:
            index = CARD_INFO[card][0]
            x[OTHERS_HOLD + index] = 1.0
            if i == next_index:
                x[NEXT_HOLDS + index] = 1.0
    for index in thrown_by.get(next_player, ()):
        x[NEXT_THREW + index] = 1.0

    # --- round 2 inputs ---
    for index in thrown_by.get(players[(me - 1) % count], ()):
        x[PREVIOUS_THREW + index] = 1.0
    numbers = [CARD_INFO[card][0] for card in hand]
    if len(numbers) == 4:
        a, b, c, d = numbers
        x[KEEP_VALUE + a] = V3[b, c, d] / MAX_VALUE
        x[KEEP_VALUE + b] = V3[a, c, d] / MAX_VALUE
        x[KEEP_VALUE + c] = V3[a, b, d] / MAX_VALUE
        x[KEEP_VALUE + d] = V3[a, b, c] / MAX_VALUE
    unseen = 1.0 - np.maximum(
        np.maximum(x[HAND:SUIT_SUM], x[THROWN:NEXT_HOLDS]), x[OTHERS_HOLD:NEXT_THREW]
    )
    for suit in range(4):
        part = unseen[suit * 13 : suit * 13 + 13]
        x[UNSEEN_COUNT + suit] = part.sum() / 13.0
        x[UNSEEN_POINTS + suit] = (part * SCORES[suit * 13 : suit * 13 + 13]).sum() / SUIT_POINTS
    if phase == DRAW and len(numbers) == 3:
        a, b, c = numbers
        now = V3[a, b, c]
        with_card = np.maximum(np.maximum(V3[a, b], V3[a, c]), V3[b, c])
        gains = np.maximum(with_card - now, 0)
        left = unseen.sum()
        x[BLIND_GAIN] = float((gains * unseen).sum() / left) / MAX_GAIN if left else 0.0
        if pile:
            x[PILE_GAIN] = float(gains[CARD_INFO[pile[-1]][0]]) / MAX_GAIN
    if round.turns_remaining is not None:
        x[STILL_TO_PLAY] = (round.turns_remaining - 1) / 7.0
        x[LAST_TO_PLAY] = float(round.turns_remaining == 1)
    return x


class WideNet(nn.Module):
    def __init__(self, hidden: int = 256, dim: int = DIM) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.dim = dim
        self.backbone = nn.Sequential(
            nn.Linear(dim, hidden),
            nn.ReLU(),
            nn.LayerNorm(hidden),
            nn.Linear(hidden, hidden),
            nn.ReLU(),
        )
        # For each card: if I throw it, will the next player pick it up? Never used to choose a
        # move. Learning to answer it makes the shared layers pay attention to the other players.
        self.pickup_head = nn.Linear(hidden, DECK_SIZE)
        self.draw_head = nn.Linear(hidden, 2)  # 0 = deck, 1 = discard pile
        self.card_head = nn.Linear(hidden, DECK_SIZE)  # which card to throw
        self.stop_head = nn.Linear(hidden, 2)  # 0 = stop the bus, 1 = carry on
        # A separate small network that estimates how the round will go. It shares nothing with
        # the playing network, so learning to predict cannot disturb how the agent plays.
        self.critic = nn.Sequential(
            nn.Linear(dim, 128), nn.ReLU(), nn.Linear(128, 128), nn.ReLU(), nn.Linear(128, 1)
        )

    def value(self, x: torch.Tensor) -> torch.Tensor:
        return self.critic(x).squeeze(1)  # type: ignore[no-any-return]

    def logits(self, x: torch.Tensor, phase: torch.Tensor) -> torch.Tensor:
        return self.logits_and_pickup(x, phase)[0]

    def logits_and_pickup(
        self, x: torch.Tensor, phase: torch.Tensor
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """Scores for all 52 slots (only the allowed choices are finite), and for each card the
        score for "the next player would pick this up"."""
        hidden = self.backbone(x)
        out = torch.full((len(x), DECK_SIZE), float("-inf"))
        draw, discard, stop = phase == DRAW, phase == DISCARD, phase == STOP
        out[draw, :2] = self.draw_head(hidden[draw])
        cards = self.card_head(hidden[discard])
        out[discard] = cards.masked_fill(x[discard, HAND : HAND + DECK_SIZE] == 0, float("-inf"))
        out[stop, :2] = self.stop_head(hidden[stop])
        return out, self.pickup_head(hidden)


def load_net(path: str | Path) -> WideNet:
    """Load a saved network of either round (round 1 files have 317 inputs and no pickup head)."""
    state = torch.load(path)
    net = WideNet(dim=state["backbone.0.weight"].shape[1])
    net.load_state_dict(state, strict=False)
    return net


class Policy:
    """The network's weights as plain arrays: much quicker than torch for one decision at a time."""

    def __init__(self, state: dict[str, Any]) -> None:
        w = {name: np.asarray(value, dtype=np.float32) for name, value in state.items()}
        self.w1, self.b1 = w["backbone.0.weight"].T.copy(), w["backbone.0.bias"]
        self.dim: int = self.w1.shape[0]
        self.gain, self.shift = w["backbone.2.weight"], w["backbone.2.bias"]
        self.w2, self.b2 = w["backbone.3.weight"].T.copy(), w["backbone.3.bias"]
        self.heads = {
            DRAW: (w["draw_head.weight"].T.copy(), w["draw_head.bias"]),
            DISCARD: (w["card_head.weight"].T.copy(), w["card_head.bias"]),
            STOP: (w["stop_head.weight"].T.copy(), w["stop_head.bias"]),
        }

    def scores(self, x: np.ndarray, phase: int) -> np.ndarray:
        h = np.maximum(x[: self.dim] @ self.w1 + self.b1, 0.0)
        h = (h - h.mean()) / np.sqrt(h.var() + 1e-5) * self.gain + self.shift
        h = np.maximum(h @ self.w2 + self.b2, 0.0)
        weight, bias = self.heads[phase]
        return h @ weight + bias  # type: ignore[no-any-return]


def state_arrays(net: WideNet) -> dict[str, np.ndarray]:
    return {name: value.detach().numpy().copy() for name, value in net.state_dict().items()}


Decision = list[Any]  # what it saw, phase, choice, log-probability, picked up by next (-1 unknown)


class NetAgent(Tracker):
    """Plays from a Policy. With explore=True it samples its choices and keeps a record of them
    with how each round turned out, which is what the self-play run learns from."""

    def __init__(self, policy: Policy, explore: bool = False, record: bool = False) -> None:
        self.policy: Policy = policy
        self.explore: bool = explore
        self.record: bool = record
        self.thrown_by = {}
        self.game: Game | None = None
        self.seat: int = 0
        self.pending: list[Decision] = []
        self.lives_at_start: list[int] | None = None
        self.finished: list[tuple[Decision, float]] = []
        self.round_results: list[float] = []
        self.lives_lost: list[int] = []

    def choose(self, view: View, phase: int, allowed: list[int]) -> int:
        x = features(view, phase, self.thrown_by)
        scores = self.policy.scores(x, phase)[allowed]
        if not self.explore:
            return allowed[int(np.argmax(scores))]
        scores = scores - scores.max()
        p = np.exp(scores)
        p /= p.sum()
        pick = int(np.searchsorted(np.cumsum(p), random.random()))
        pick = min(pick, len(allowed) - 1)
        if self.record:
            row: Decision = [x, phase, allowed[pick], float(np.log(p[pick])), -1]
            self.pending.append(row)
            if phase == DISCARD:
                self.waiting_row = row
        return allowed[pick]

    def draw(self, view: View) -> tuple[Card, bool]:
        if not view.discard_pile or self.choose(view, DRAW, [0, 1]) == 0:
            return view.round.draw_from_deck(), True
        return view.round.draw_from_discard(), False

    def discard(self, view: View) -> Card:
        held = [CARD_INFO[card][0] for card in view.hand]
        return view.round.discard(held.index(self.choose(view, DISCARD, held)))

    def stop_the_bus(self, view: View) -> bool:
        if not view.can_stop_the_bus:
            return False
        return self.choose(view, STOP, [0, 1]) == 0 and view.round.stop_the_bus()

    # --- how each round turned out -------------------------------------------------------

    def on_round_start(self) -> None:
        self.settle()
        super().on_round_start()
        assert self.game is not None
        self.lives_at_start = list(self.game.lives)

    def settle(self) -> None:
        """Score the round just finished."""
        before = self.lives_at_start
        self.lives_at_start = None
        if before is None or self.game is None or before[self.seat] <= 0:
            self.pending = []
            return
        after = self.game.lives
        lost = {
            p: min(before[p], before[p] - after[p]) for p in range(len(before)) if before[p] > 0
        }
        others = [value for player, value in lost.items() if player != self.seat]
        self.round_results.append(sum(others) / len(others) - lost[self.seat])
        self.lives_lost.append(lost[self.seat])
        # What the learner is scored on: how far the round moved its chance of winning the game
        result = win_chance(after, self.seat) - win_chance(before, self.seat)
        self.finished.extend((decision, result) for decision in self.pending)
        self.pending = []


class RulesAgent(Tracker, SimpleAgent):
    """The rules agent, also scoring its rounds the same way so the two can be compared."""


def play_game(agents: list[Any], lives: int = 5) -> int:
    """Play one game, telling each network agent where it sits and settling its last round."""
    from stop_the_bus.Driver import Driver

    driver = Driver(agents, lives=lives)
    for seat, agent in enumerate(agents):
        if isinstance(agent, NetAgent):
            agent.game, agent.seat = driver.game, seat
    winner: int = driver.drive()
    abandoned: bool = driver.game.live_player_count > 1
    for agent in agents:
        if isinstance(agent, NetAgent):
            if abandoned:
                agent.pending, agent.lives_at_start = [], None
            agent.settle()
    return winner


# --- a quicker rules agent ---------------------------------------------------------------------

_original_discard = SimpleAgent.compute_discard_index
_discard_table: dict[tuple[int, ...], int] = {}
DISCARD_TABLE = Path("training/data/discard_table.pkl")


def _tabulated_discard(hand: list[Card]) -> tuple[int, Any]:
    """The rules agent's discard, looked up in the table built by discard_table.py."""
    numbers = [CARD_INFO[card][0] for card in hand]
    return numbers.index(_discard_table[tuple(sorted(numbers))]), None


def _quick_best_kept_value(hand: list[Card]) -> int:
    a, b, c, d = (CARD_INFO[card][0] for card in hand)
    return int(max(V3[a, b, c], V3[a, b, d], V3[a, c, d], V3[b, c, d]))


def _quick_expected_blind_gain(hand: list[Card], seen: Any = ()) -> float:
    a, b, c = (CARD_INFO[card][0] for card in hand)
    unseen = np.ones(DECK_SIZE)
    unseen[[a, b, c]] = 0.0
    for card in seen:
        unseen[CARD_INFO[card][0]] = 0.0
    with_card = np.maximum(np.maximum(V3[a, b], V3[a, c]), V3[b, c])
    left = unseen.sum()
    return float((np.maximum(with_card - V3[a, b, c], 0) * unseen).sum() / left) if left else 0.0


_original_best_kept_value = SimpleAgent.best_kept_value
_original_expected_blind_gain = SimpleAgent.expected_blind_gain


def use_quick_rules_agent() -> None:
    """Swap the Datalog query (90% of the rules agent's running time) for a table lookup. The
    table presents the cards in card-number order, so about 2% of hands get a different card
    than the original would pick from the order they happened to be held in."""
    if not _discard_table:
        _discard_table.update(pickle.loads(DISCARD_TABLE.read_bytes()))
    SimpleAgent.compute_discard_index = staticmethod(_tabulated_discard)  # type: ignore[method-assign]
    SimpleAgent.best_kept_value = staticmethod(_quick_best_kept_value)  # type: ignore[method-assign]
    SimpleAgent.expected_blind_gain = staticmethod(_quick_expected_blind_gain)  # type: ignore[method-assign]


def use_original_rules_agent() -> None:
    SimpleAgent.compute_discard_index = staticmethod(_original_discard)  # type: ignore[method-assign]
    SimpleAgent.best_kept_value = staticmethod(_original_best_kept_value)  # type: ignore[method-assign]
    SimpleAgent.expected_blind_gain = staticmethod(_original_expected_blind_gain)  # type: ignore[method-assign]
