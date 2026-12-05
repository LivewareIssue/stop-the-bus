import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum, auto
from typing import cast

from stop_the_bus.Card import Card, Rank, Suit
from stop_the_bus.Datalog import Atom, Database, Inequality, Rule, query
from stop_the_bus.Deck import standard_deck
from stop_the_bus.Game import STOP_THE_BUS_HAND_VALUE_THRESHOLD, View
from stop_the_bus.Hand import (
    Hand,
    compute_distinct_rank_count,
    compute_distinct_ranks,
    compute_distinct_suit_count,
    compute_distinct_suits,
    compute_least_common_ranks,
    compute_lowest_scoring_card_and_index,
    compute_rank_to_card_indices,
    compute_ranks_with_single_cards,
    database_from_hand,
    flush_value,
    hand_value,
    is_flush,
    is_prile,
)

log: logging.Logger = logging.getLogger(__name__)

PRILE_SIZE: int = 3

# The lowest flush the agent will stop the bus on. A prile always stops the bus.
# This is the lowest flush the rules allow: against three agents that waited for 23, an agent
# stopping on 21 won 27.4% of four-player games instead of 25% (about 9,900 games).
STOP_THE_BUS_MINIMUM_FLUSH_VALUE: int = STOP_THE_BUS_HAND_VALUE_THRESHOLD


class DiscardUse(Enum):
    """What the top card of the discard pile would do for a hand if it was picked up."""

    THROWN_BACK = auto()  # The discard logic would discard it again straight away
    PRILE = auto()  # It completes a prile
    FLUSH_UPGRADE = auto()  # It replaces a lower card in a flush we already hold
    FLUSH_MADE = auto()  # It turns two suited cards into a flush
    PAIR = auto()  # It pairs a card that we keep
    SUITED = auto()  # It joins a card of the same suit that we keep
    SINGLE = auto()  # It is kept, but shares no rank or suit with the rest of the hand


@dataclass(frozen=True)
class DrawThresholds:
    """What the top card of the discard pile has to do for a hand before the agent picks it up
    rather than drawing blind from the deck.

    A card that completes a prile is always picked up. A card that the discard logic would
    throw straight back never is.

    The defaults are fitted to one player's answers to 35 context-free questions, so treat
    them as provisional.
    """

    # Minimum gain in hand value when the card replaces a lower card in a flush we hold
    flush_upgrade_gain: int = 2
    # Minimum value of the flush the card completes. By default, a flush that can stop the bus
    flush_made_value: int = STOP_THE_BUS_HAND_VALUE_THRESHOLD
    # Minimum gain in hand value when the card makes a pair
    pair_gain: int = 3
    # Ranks that are always worth pairing, whatever the gain
    always_pair_ranks: frozenset[Rank] = frozenset({Rank.Ace})
    # Minimum gain in hand value when the card joins one card of the same suit
    suited_gain: int = 7
    # Minimum gain in hand value when the card shares no rank or suit with the rest of the hand
    single_gain: int = 5


DEFAULT_DRAW_THRESHOLDS: DrawThresholds = DrawThresholds()

PAIR_IN_SHORT_SUITS: Rule = Rule(
    head=Atom(
        "pair_in_short_suits",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_c_of_y",
            "index_of_c_of_z",
            "suit_x",
            "suit_y",
            "suit_z",
            "rank_a",
            "rank_b",
            "rank_c",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_c_of_y", "suit_y", "rank_c")),
        Atom("card", ("index_of_c_of_z", "suit_z", "rank_c")),
        Inequality("suit_x", "suit_y"),
        Inequality("suit_x", "suit_z"),
        Inequality("suit_y", "suit_z"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
        Inequality("index_of_a_of_x", "index_of_c_of_y"),
        Inequality("index_of_a_of_x", "index_of_c_of_z"),
        Inequality("index_of_b_of_x", "index_of_c_of_y"),
        Inequality("index_of_b_of_x", "index_of_c_of_z"),
        Inequality("index_of_c_of_y", "index_of_c_of_z"),
    ),
)

ONE_OF_PAIR_IN_LONG_SUIT: Rule = Rule(
    head=Atom(
        "one_of_pair_in_long_suit",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_a_of_y",
            "index_of_c_of_z",
            "suit_x",
            "suit_y",
            "suit_z",
            "rank_a",
            "rank_b",
            "rank_c",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_a_of_y", "suit_y", "rank_a")),
        Atom("card", ("index_of_c_of_z", "suit_z", "rank_c")),
        Inequality("suit_x", "suit_y"),
        Inequality("suit_x", "suit_z"),
        Inequality("suit_y", "suit_z"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
        Inequality("index_of_a_of_x", "index_of_a_of_y"),
        Inequality("index_of_a_of_x", "index_of_c_of_z"),
        Inequality("index_of_b_of_x", "index_of_a_of_y"),
        Inequality("index_of_b_of_x", "index_of_c_of_z"),
        Inequality("index_of_a_of_y", "index_of_c_of_z"),
    ),
)

TWO_IN_LONG_SUIT_TWO_SINGLETONS: Rule = Rule(
    head=Atom(
        "two_in_long_suit_two_singletons",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_c_of_y",
            "index_of_d_of_z",
            "suit_x",
            "suit_y",
            "suit_z",
            "rank_a",
            "rank_b",
            "rank_c",
            "rank_d",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_c_of_y", "suit_y", "rank_c")),
        Atom("card", ("index_of_d_of_z", "suit_z", "rank_d")),
        Inequality("suit_x", "suit_y"),
        Inequality("suit_x", "suit_z"),
        Inequality("suit_y", "suit_z"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
    ),
)

THREE_IN_LONG_SUIT_ONE_SINGLETON: Rule = Rule(
    head=Atom(
        "three_in_long_suit_one_singleton",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_c_of_x",
            "index_of_d_of_y",
            "suit_x",
            "suit_y",
            "rank_a",
            "rank_b",
            "rank_c",
            "rank_d",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_c_of_x", "suit_x", "rank_c")),
        Atom("card", ("index_of_d_of_y", "suit_y", "rank_d")),
        Inequality("suit_x", "suit_y"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
        Inequality("index_of_a_of_x", "index_of_c_of_x"),
        Inequality("index_of_b_of_x", "index_of_c_of_x"),
    ),
)

TWO_IN_EACH_SUIT: Rule = Rule(
    head=Atom(
        "two_in_each_suit",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_c_of_y",
            "index_of_d_of_y",
            "suit_x",
            "suit_y",
            "rank_a",
            "rank_b",
            "rank_c",
            "rank_d",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_c_of_y", "suit_y", "rank_c")),
        Atom("card", ("index_of_d_of_y", "suit_y", "rank_d")),
        Inequality("suit_x", "suit_y"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
        Inequality("index_of_c_of_y", "index_of_d_of_y"),
    ),
)

PAIR_WITH_THREE_IN_LONG_SUIT: Rule = Rule(
    head=Atom(
        "pair_with_three_in_long_suit",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_c_of_x",
            "index_of_a_of_y",
            "suit_x",
            "suit_y",
            "rank_a",
            "rank_b",
            "rank_c",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_c_of_x", "suit_x", "rank_c")),
        Atom("card", ("index_of_a_of_y", "suit_y", "rank_a")),
        Inequality("suit_x", "suit_y"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
        Inequality("index_of_a_of_x", "index_of_c_of_x"),
        Inequality("index_of_b_of_x", "index_of_c_of_x"),
    ),
)

PAIR_WITH_TWO_IN_EACH_SUIT: Rule = Rule(
    head=Atom(
        "pair_with_two_in_each_suit",
        (
            "index_of_a_of_x",
            "index_of_b_of_x",
            "index_of_a_of_y",
            "index_of_c_of_y",
            "suit_x",
            "suit_y",
            "rank_a",
            "rank_b",
            "rank_c",
        ),
    ),
    body=(
        Atom("card", ("index_of_a_of_x", "suit_x", "rank_a")),
        Atom("card", ("index_of_b_of_x", "suit_x", "rank_b")),
        Atom("card", ("index_of_a_of_y", "suit_y", "rank_a")),
        Atom("card", ("index_of_c_of_y", "suit_y", "rank_c")),
        Inequality("suit_x", "suit_y"),
        Inequality("index_of_a_of_x", "index_of_b_of_x"),
        Inequality("index_of_a_of_y", "index_of_c_of_y"),
    ),
)

DrawFunction = Callable[[View], bool]


class SimpleAgent:
    next_draw_function: DrawFunction | None = None

    def draw(self, view: View) -> tuple[Card, bool]:
        # A draw function returns True to draw from the deck, False to take the top discard
        draw_function: DrawFunction = self.next_draw_function or SimpleAgent.draw_default

        if draw_function(view):
            return (view.round.draw_from_deck(), True)

        return (view.round.draw_from_discard(), False)

    @staticmethod
    def classify_discard(hand: Hand, top_discard: Card) -> tuple[DiscardUse, int]:
        """Work out what picking up the top discard would do for the hand, and how much it
        would add to the hand's value once the discard logic has thrown a card away."""
        candidate_hand: Hand = [*hand, top_discard]
        discard_index, _ = SimpleAgent.compute_discard_index(candidate_hand)

        if discard_index == len(hand):
            return (DiscardUse.THROWN_BACK, 0)

        kept_from_hand: Hand = [card for i, card in enumerate(hand) if i != discard_index]
        kept_hand: Hand = [*kept_from_hand, top_discard]
        gain: int = hand_value(kept_hand) - hand_value(hand)

        if is_prile(kept_hand):
            return (DiscardUse.PRILE, gain)

        if is_flush(kept_hand):
            return (DiscardUse.FLUSH_UPGRADE if is_flush(hand) else DiscardUse.FLUSH_MADE, gain)

        if any(card.rank == top_discard.rank for card in kept_from_hand):
            return (DiscardUse.PAIR, gain)

        if any(card.suit == top_discard.suit for card in kept_from_hand):
            return (DiscardUse.SUITED, gain)

        return (DiscardUse.SINGLE, gain)

    @staticmethod
    def should_take_discard(
        hand: Hand, top_discard: Card, thresholds: DrawThresholds = DEFAULT_DRAW_THRESHOLDS
    ) -> bool:
        use, gain = SimpleAgent.classify_discard(hand, top_discard)

        match use:
            # e.g. [5S, 5D, KC] + 5H
            case DiscardUse.PRILE:
                return True

            # e.g. [4S, 9S, KS] + 7S -> gain of 3
            case DiscardUse.FLUSH_UPGRADE:
                return gain >= thresholds.flush_upgrade_gain

            # e.g. [9S, KS, 4D] + 6S -> a flush worth 25
            case DiscardUse.FLUSH_MADE:
                return hand_value(hand) + gain >= thresholds.flush_made_value

            # e.g. [7S, 3D, 6C] + 7D -> gain of 3, or [AS, 7D, 4C] + AH -> a pair of aces
            case DiscardUse.PAIR:
                return (
                    top_discard.rank in thresholds.always_pair_ranks or gain >= thresholds.pair_gain
                )

            # e.g. [9S, 6D, 4C] + KS -> gain of 10
            case DiscardUse.SUITED:
                return gain >= thresholds.suited_gain

            # e.g. [2S, 4D, 6C] + AH -> gain of 5
            case DiscardUse.SINGLE:
                return gain >= thresholds.single_gain

            case DiscardUse.THROWN_BACK:
                return False

    @staticmethod
    def best_kept_value(hand: Hand) -> int:
        """The value of the best hand left after throwing one card away."""
        return max(hand_value(hand[:i] + hand[i + 1 :]) for i in range(len(hand)))

    @staticmethod
    def last_turn_discard_index(hand: Hand) -> int:
        """Once the bus is stopped this is the last turn, so only the final hand counts:
        keep the three cards worth the most, whatever they might have become later.
        e.g. [JS, 4S, 6S, 6D] -> discard 6D to hold 20 in spades, not the pair of sixes
        """
        values: list[int] = [hand_value(hand[:i] + hand[i + 1 :]) for i in range(len(hand))]
        best: int = max(values)
        usual_index, _ = SimpleAgent.compute_discard_index(hand)
        return usual_index if values[usual_index] == best else values.index(best)

    @staticmethod
    def expected_blind_gain(hand: Hand, seen: Iterable[Card] = ()) -> float:
        """How much one card off the deck adds to the hand on average, keeping the best three
        cards afterwards. Cards the player has seen elsewhere cannot be in the deck."""
        gone: set[Card] = {*hand, *seen}
        value: int = hand_value(hand)
        gains: list[int] = [
            max(0, SimpleAgent.best_kept_value([*hand, card]) - value)
            for card in standard_deck()
            if card not in gone
        ]
        return sum(gains) / len(gains) if gains else 0.0

    @staticmethod
    def last_turn_gain(hand: Hand, top_discard: Card) -> int:
        """What picking up the top discard adds to the final hand."""
        return SimpleAgent.best_kept_value([*hand, top_discard]) - hand_value(hand)

    @staticmethod
    def should_take_discard_on_last_turn(
        hand: Hand, top_discard: Card, seen: Iterable[Card] = ()
    ) -> bool:
        """On the last turn, take the top discard when the certain gain is at least what a blind
        card is worth on average. The usual thresholds look ahead to turns that will not come."""
        gain: int = SimpleAgent.last_turn_gain(hand, top_discard)
        blind: float = SimpleAgent.expected_blind_gain(hand, [top_discard, *seen])
        return gain > 0 and gain >= blind

    @staticmethod
    def draw_default(view: View) -> bool:
        if not view.discard_pile:
            return True

        top_discard: Card = view.discard_pile[-1]
        if view.bus_is_stopped:
            seen: list[Card] = [
                *view.discard_pile,
                *(card for held in view.certain_holds.values() for card in held),
            ]
            return not SimpleAgent.should_take_discard_on_last_turn(view.hand, top_discard, seen)

        return not SimpleAgent.should_take_discard(view.hand, top_discard)

    @staticmethod
    def draw_flush(view: View) -> bool:
        # Holding a flush, the only discard worth taking is a higher card of the same suit,
        # which the default draw logic already handles as a flush upgrade
        return SimpleAgent.draw_default(view)

    @staticmethod
    def compute_discard_index(hand: Hand) -> tuple[int, DrawFunction | None]:
        ARBITRARY: int = 0

        rank_to_card_indices: dict[Rank, list[int]] = compute_rank_to_card_indices(hand)

        rank_to_counts: dict[Rank, int] = {
            rank: len(indices) for rank, indices in rank_to_card_indices.items()
        }

        distinct_ranks: set[Rank] = compute_distinct_ranks(hand)
        distinct_suits: set[Suit] = compute_distinct_suits(hand)

        distinct_rank_count: int = compute_distinct_rank_count(distinct_ranks)
        distinct_suit_count: int = compute_distinct_suit_count(distinct_suits)

        single_card_ranks: list[Rank] = compute_ranks_with_single_cards(rank_to_counts)

        lowest_card_index, lowest_card = compute_lowest_scoring_card_and_index(hand)

        hand_database: Database = database_from_hand(hand)

        if distinct_suit_count == 4:
            # If all cards are the same rank, discard an arbitrary card
            # e.g. [4D, 4H, 4S, 4C]
            if distinct_rank_count == 1:
                return (ARBITRARY, None)

            if distinct_rank_count == 2:
                # If we have a prile, discard the (guaranteed single) card from the least common
                # rank (i.e. the card that isn't part of the prile)
                # e.g. [4D, 4H, 4S, 7C] -> discard 7C
                if PRILE_SIZE in rank_to_counts.values():
                    [least_common_rank] = compute_least_common_ranks(rank_to_counts)
                    [card_index] = rank_to_card_indices[least_common_rank]
                    return (card_index, None)

                # Otherwise, we have two pairs, so arbitrarily discard one of the
                # cards from the pair with the lowest rank
                # e.g. [4D, 4H, 7S, 7C] -> discard 4D or 4H
                lowest_rank_card_indices: list[int] = rank_to_card_indices[lowest_card.rank]
                return (lowest_rank_card_indices[ARBITRARY], None)

            # If we have 3 different ranks, we must have a pair and two singletons,
            # keep the pair and discard the lowest scoring card from either singleton suits
            # e.g. [3D, 3H, 5S, 7C] -> discard 5S, [3D, 3H, AS, 7C] -> discard 7C
            if distinct_rank_count == 3:
                lowest_rank_singleton: Rank = min(single_card_ranks, key=lambda rank: rank.score)
                [card_index] = rank_to_card_indices[lowest_rank_singleton]
                return (card_index, None)

            # Otherwise, we have 4 ranks across 4 suits, so discard the lowest scoring card
            # regardless of suit
            # e.g. [2D, 4H, 3S, 5C] -> discard 2D
            return (lowest_card_index, None)

        if distinct_suit_count == 3:
            # With 4 ranks across 3 suits, we have no pair. We must have one long suit holding
            # two cards, and two singletons
            # e.g. [A of X, B of X, C of Y, D of Z]
            if distinct_rank_count == 4:
                return SimpleAgent._discard_3_suits_4_ranks(hand_database)

            # With 3 ranks across 3 suits, we must have a pair. We must also have one long suit
            # and two singletons
            if distinct_rank_count == 3:
                match query(hand_database, ONE_OF_PAIR_IN_LONG_SUIT):
                    case [result, *_rest]:
                        # We have a pair of rank A across suits X and Y, the long suit is X
                        # e.g. [A of X, B of X, A of Y, C of Z]

                        a: Rank = cast(Rank, result["rank_a"])
                        b: Rank = cast(Rank, result["rank_b"])
                        c: Rank = cast(Rank, result["rank_c"])

                        index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
                        index_of_c_of_z: int = cast(int, result["index_of_c_of_z"])

                        if a == Rank.Three:
                            if b.score >= Rank.Seven.score:
                                return (index_of_c_of_z, None)

                            if c.score >= Rank.Seven.score:
                                return (index_of_b_of_x, None)

                            return (index_of_c_of_z, None)

                        if (a.score + b.score) < 11 and c.score > 6:
                            return (index_of_b_of_x, None)

                        return (index_of_c_of_z, None)

                    case _:
                        pass

                match query(hand_database, PAIR_IN_SHORT_SUITS):
                    case [result, *_rest]:
                        # We have a pair of rank C across two singleton suits Y and Z
                        # e.g. [A of X, B of X, C of Y, C of Z]

                        a: Rank = cast(Rank, result["rank_a"])
                        b: Rank = cast(Rank, result["rank_b"])
                        c: Rank = cast(Rank, result["rank_c"])

                        index_of_a_of_x: int = cast(int, result["index_of_a_of_x"])
                        index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
                        index_of_c_of_z: int = cast(int, result["index_of_c_of_z"])

                        if c == Rank.Three:
                            # Discard the lowest value card in the long suit (X)
                            return (index_of_a_of_x if a.score < b.score else index_of_b_of_x, None)

                        if (a.score + b.score) > 16:
                            return (index_of_c_of_z, None)

                        return (index_of_b_of_x if b.score < a.score else index_of_a_of_x, None)

                    case _:
                        raise Exception("Invalid hand")

            if distinct_rank_count == 2:
                # If we have a prile, discard the (guaranteed single) card that isn't part of it
                # e.g. [4D, 4H, 4S, 7D] -> discard 7D
                if PRILE_SIZE in rank_to_counts.values():
                    [least_common_rank] = compute_least_common_ranks(rank_to_counts)
                    [card_index] = rank_to_card_indices[least_common_rank]
                    return (card_index, None)

                # Otherwise, we must have 2 pairs.
                # Arbitrarily discard one of the cards from the pair with the lowest rank
                # e.g. [3C, 5C, 3D ,5S] -> discard 3C or 3D
                lowest_rank_card_indices: list[int] = rank_to_card_indices[lowest_card.rank]
                return (lowest_rank_card_indices[ARBITRARY], None)

            raise Exception("Invalid hand: 4 cards of the same rank across 3 suits")

        if distinct_suit_count == 2:
            # With 4 ranks across 2 suits, we have no pair. The suits split either 3-1 or 2-2
            if distinct_rank_count == 4:
                return SimpleAgent._discard_2_suits_4_ranks(hand_database, lowest_card_index)

            # With 3 ranks across 2 suits, we must have a pair split across both suits.
            # The suits split either 3-1 or 2-2
            if distinct_rank_count == 3:
                return SimpleAgent._discard_2_suits_3_ranks(hand_database)

            if distinct_rank_count == 2:
                # We have two pairs of the same rank across two suits
                # Arbitrarily discard one of the cards from the pair with the lowest rank
                # e.g. [3D, 3H, 7D, 7H] -> discard 3D or 3H
                lowest_rank_card_indices: list[int] = rank_to_card_indices[lowest_card.rank]
                return (lowest_rank_card_indices[ARBITRARY], None)

            if distinct_rank_count == 1:
                raise Exception("Invalid hand: 4 cards of the same rank across 2 suits")

        # We have a flush, so discard the lowest scoring card
        # e.g. [2D, 4D, 3D, 5D] -> discard 2D
        return (lowest_card_index, SimpleAgent.draw_flush)

    @staticmethod
    def _discard_3_suits_4_ranks(hand_database: Database) -> tuple[int, DrawFunction | None]:
        match query(hand_database, TWO_IN_LONG_SUIT_TWO_SINGLETONS):
            case [result, *_rest]:
                # We have two cards in the long suit X and singletons in suits Y and Z
                # e.g. [A of X, B of X, C of Y, D of Z]

                a: Rank = cast(Rank, result["rank_a"])
                b: Rank = cast(Rank, result["rank_b"])
                c: Rank = cast(Rank, result["rank_c"])
                d: Rank = cast(Rank, result["rank_d"])

                index_of_a_of_x: int = cast(int, result["index_of_a_of_x"])
                index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
                index_of_c_of_y: int = cast(int, result["index_of_c_of_y"])
                index_of_d_of_z: int = cast(int, result["index_of_d_of_z"])

                lowest_singleton: Rank = c if c.score < d.score else d

                # If the long suit is weak and both singletons are strong, break the
                # long suit and keep three high cards
                # e.g. [2S, 5S, 9D, KC] -> discard 2S
                if (a.score + b.score) < 11 and lowest_singleton.score > 6:
                    return (index_of_a_of_x if a.score < b.score else index_of_b_of_x, None)

                # Otherwise, keep the long suit and discard the lowest singleton
                # e.g. [6S, 8S, 4D, KC] -> discard 4D
                return (index_of_c_of_y if c.score < d.score else index_of_d_of_z, None)

            case _:
                raise Exception("Invalid hand")

    @staticmethod
    def _discard_2_suits_4_ranks(
        hand_database: Database, lowest_card_index: int
    ) -> tuple[int, DrawFunction | None]:
        match query(hand_database, THREE_IN_LONG_SUIT_ONE_SINGLETON):
            case [result, *_rest]:
                # We have three cards in the long suit X and a singleton in suit Y
                # e.g. [A of X, B of X, C of X, D of Y]

                a: Rank = cast(Rank, result["rank_a"])
                b: Rank = cast(Rank, result["rank_b"])
                c: Rank = cast(Rank, result["rank_c"])
                d: Rank = cast(Rank, result["rank_d"])

                index_of_d_of_y: int = cast(int, result["index_of_d_of_y"])

                # If the long suit is weak and the singleton is strong, discard the
                # lowest card in the long suit
                # e.g. [2S, 3S, 6S, KD] -> discard 2S
                if (a.score + b.score + c.score) < 14 and d.score > 6:
                    lowest_long_suit_index: int = min(
                        (
                            (a.score, cast(int, result["index_of_a_of_x"])),
                            (b.score, cast(int, result["index_of_b_of_x"])),
                            (c.score, cast(int, result["index_of_c_of_x"])),
                        )
                    )[1]
                    return (lowest_long_suit_index, None)

                # Otherwise, discard the singleton and keep the flush
                # e.g. [5S, 8S, QS, KD] -> discard KD
                return (index_of_d_of_y, SimpleAgent.draw_flush)

            case _:
                pass

        match query(hand_database, TWO_IN_EACH_SUIT):
            case [result, *_rest]:
                # We have two cards in each of the suits X and Y
                # e.g. [A of X, B of X, C of Y, D of Y]

                a = cast(Rank, result["rank_a"])
                b = cast(Rank, result["rank_b"])
                c = cast(Rank, result["rank_c"])
                d = cast(Rank, result["rank_d"])

                index_of_a_of_x: int = cast(int, result["index_of_a_of_x"])
                index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
                index_of_c_of_y: int = cast(int, result["index_of_c_of_y"])
                index_of_d_of_y = cast(int, result["index_of_d_of_y"])

                # If the suits are equally strong, discard the lowest scoring card
                # e.g. [2S, AS, 6D, 7D] -> discard 2S
                if (a.score + b.score) == (c.score + d.score):
                    return (lowest_card_index, None)

                # Otherwise, keep the strongest suit and discard the lowest card
                # from the weakest suit
                # e.g. [9S, KS, 4D, 7D] -> discard 4D
                if (a.score + b.score) < (c.score + d.score):
                    return (index_of_a_of_x if a.score < b.score else index_of_b_of_x, None)

                return (index_of_c_of_y if c.score < d.score else index_of_d_of_y, None)

            case _:
                raise Exception("Invalid hand")

    @staticmethod
    def _discard_2_suits_3_ranks(hand_database: Database) -> tuple[int, DrawFunction | None]:
        match query(hand_database, PAIR_WITH_THREE_IN_LONG_SUIT):
            case [result, *_rest]:
                # We have a pair of rank A across suits X and Y, the long suit is X
                # e.g. [A of X, B of X, C of X, A of Y]

                a: Rank = cast(Rank, result["rank_a"])
                b: Rank = cast(Rank, result["rank_b"])
                c: Rank = cast(Rank, result["rank_c"])

                index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
                index_of_c_of_x: int = cast(int, result["index_of_c_of_x"])
                index_of_a_of_y: int = cast(int, result["index_of_a_of_y"])

                # If the flush is strong enough to stop the bus, break the pair and
                # keep the flush
                # e.g. [5S, 7S, KS, 5D] -> discard 5D
                if (a.score + b.score + c.score) >= STOP_THE_BUS_HAND_VALUE_THRESHOLD:
                    return (index_of_a_of_y, SimpleAgent.draw_flush)

                # Otherwise, keep the pair and discard the lowest of the other two
                # cards in the long suit
                # e.g. [5S, 4S, 9S, 5D] -> discard 4S
                return (index_of_b_of_x if b.score < c.score else index_of_c_of_x, None)

            case _:
                pass

        match query(hand_database, PAIR_WITH_TWO_IN_EACH_SUIT):
            case [result, *_rest]:
                # We have a pair of rank A across suits X and Y, each suit also holds
                # one other card
                # e.g. [A of X, B of X, A of Y, C of Y]

                b = cast(Rank, result["rank_b"])
                c = cast(Rank, result["rank_c"])

                index_of_b_of_x = cast(int, result["index_of_b_of_x"])
                index_of_c_of_y: int = cast(int, result["index_of_c_of_y"])

                # Keep the pair and discard the lowest of the other two cards
                # e.g. [5S, 4S, 5D, 9D] -> discard 4S
                return (index_of_b_of_x if b.score < c.score else index_of_c_of_y, None)

            case _:
                raise Exception("Invalid hand")

    def discard(self, view: View) -> Card:
        if view.bus_is_stopped:
            self.next_draw_function = None
            return view.round.discard(SimpleAgent.last_turn_discard_index(view.hand))

        discard_index, self.next_draw_function = SimpleAgent.compute_discard_index(view.hand)
        return view.round.discard(discard_index)

    def stop_the_bus(self, view: View) -> bool:
        if not view.can_stop_the_bus:
            return False

        hand: Hand = view.hand
        if is_prile(hand) or flush_value(hand) >= STOP_THE_BUS_MINIMUM_FLUSH_VALUE:
            return view.round.stop_the_bus()

        return False
