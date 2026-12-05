import random
from collections import deque
from collections.abc import Sequence
from typing import cast

import hypothesis.strategies as st
import pytest
import torch
import trueskill  # type: ignore
from hypothesis import given, settings
from hypothesis.strategies import from_type

from stop_the_bus.Card import Card, Rank, Suit
from stop_the_bus.Datalog import Database, query
from stop_the_bus.Deck import Deck, deal, standard_deck
from stop_the_bus.Driver import NO_WINNER, Driver
from stop_the_bus.Encoding import (
    MAX_RANK_SUM,
    decode_card,
    decode_hand,
    encode_card,
    encode_hand,
    feature_matrices,
)
from stop_the_bus.Game import Game, Round, View
from stop_the_bus.Hand import (
    MAX_HAND_SIZE,
    Hand,
    compute_distinct_suit_count,
    compute_distinct_suits,
    database_from_hand,
    flush_value,
    hand_value,
    is_flush,
    is_prile,
    single_high,
)
from stop_the_bus.Rating import trial
from stop_the_bus.SimpleAgent import (
    ONE_OF_PAIR_IN_LONG_SUIT,
    PAIR_IN_SHORT_SUITS,
    STOP_THE_BUS_MINIMUM_FLUSH_VALUE,
    DiscardUse,
    DrawThresholds,
    SimpleAgent,
)

# from stop_the_bus.SimpleAgent import SimpleAgent


@st.composite
def card_of_suit(draw: st.DrawFn, suit: Suit) -> Card:
    rank: Rank = draw(from_type(Rank))
    card: Card = Card(suit, rank)

    assert card.suit == suit

    return card


@st.composite
def not_greater_rank_card(draw: st.DrawFn, than: Card) -> Card:
    lower_ranks: list[Rank] = [rank for rank in Rank if rank.score <= than.rank.score]
    rank: Rank = draw(st.sampled_from(lower_ranks))
    suit: Suit = draw(
        from_type(Suit)
        if rank != than.rank
        else st.sampled_from([s for s in Suit if s != than.suit])
    )
    card: Card = Card(suit, rank)

    assert card != than
    assert card.score <= than.score

    return card


@st.composite
def known_high_card_hand(draw: st.DrawFn) -> tuple[Hand, Card]:
    high_card: Card = draw(from_type(Card))
    other_cards: list[Card] = draw(
        st.lists(
            not_greater_rank_card(than=high_card),
            min_size=2,
            max_size=3,
            unique=True,
        )
    )
    hand: Hand = other_cards + [high_card]

    assert len(hand) == 3 or len(hand) == 4
    assert high_card in hand
    assert all(card.score <= high_card.score for card in hand)
    assert len(set(hand)) == len(hand)

    return hand, high_card


@st.composite
def fixed_suit_count_hand(draw: st.DrawFn, suit_count: int) -> Hand:
    suits: deque[Suit] = deque(
        draw(st.lists(from_type(Suit), min_size=suit_count, max_size=suit_count, unique=True))
    )
    hand: Hand = []
    hand_size: int = draw(st.integers(min_value=max(suit_count, 3), max_value=4))
    while len(hand) < hand_size:
        suit: Suit = suits.pop()
        cards: list[Card] = draw(
            st.lists(
                card_of_suit(suit=suit),
                min_size=1 if len(suits) > 0 else hand_size - len(hand),
                max_size=hand_size - len(hand) - len(suits),
                unique=True,
            )
        )
        hand.extend(cards)

    assert len(hand) == hand_size
    assert len({card.suit for card in hand}) == suit_count
    assert len(set(hand)) == len(hand)

    return hand


@st.composite
def known_suit_count_hand(draw: st.DrawFn) -> tuple[Hand, int]:
    suit_count: int = draw(st.integers(min_value=1, max_value=4))
    hand: Hand = draw(fixed_suit_count_hand(suit_count))

    assert len(hand) == 3 or len(hand) == 4
    assert len({card.suit for card in hand}) == suit_count
    assert len(set(hand)) == len(hand)

    return hand, suit_count


@st.composite
def known_flush_hand(draw: st.DrawFn) -> Hand:
    suit: Suit = draw(from_type(Suit))
    hand: list[Card] = draw(st.lists(card_of_suit(suit=suit), min_size=3, max_size=4, unique=True))

    assert len(hand) == 3 or len(hand) == 4
    assert len({card.suit for card in hand}) == 1
    assert len(set(hand)) == len(hand)

    return hand


@st.composite
def known_not_flush_hand(draw: st.DrawFn) -> Hand:
    suit_count: int = draw(st.integers(min_value=2, max_value=4))
    hand: Hand = draw(fixed_suit_count_hand(suit_count))

    assert len(hand) == 3 or len(hand) == 4
    assert len({card.suit for card in hand}) > 1
    assert len(set(hand)) == len(hand)

    return hand


@st.composite
def known_prile_hand(draw: st.DrawFn) -> Hand:
    rank: Rank = draw(from_type(Rank))
    suit_count: int = draw(st.integers(min_value=3, max_value=4))
    suits: list[Suit] = draw(
        st.lists(from_type(Suit), min_size=suit_count, max_size=suit_count, unique=True)
    )
    hand: Hand = [Card(s, rank) for s in suits]

    assert len(hand) == 3 or len(hand) == 4
    assert len({card.rank for card in hand}) == 1
    assert len(set(hand)) == len(hand)

    return hand


@st.composite
def known_not_prile_hand(draw: st.DrawFn, hand_size: int | None = None) -> Hand:
    hand_size = hand_size or draw(st.sampled_from([3, 4]))
    patterns: list[tuple[int, ...]] = (
        [(2, 1), (1, 1, 1)] if hand_size == 3 else [(3, 1), (2, 2), (2, 1, 1), (1, 1, 1, 1)]
    )
    counts: tuple[int, ...] = draw(st.sampled_from(patterns))
    ranks: list[Rank] = draw(
        st.lists(from_type(Rank), min_size=len(counts), max_size=len(counts), unique=True)
    )

    hand: list[Card] = []
    for r, k in zip(ranks, counts, strict=True):
        suits: list[Suit] = draw(st.lists(from_type(Suit), min_size=k, max_size=k, unique=True))
        hand.extend(Card(s, r) for s in suits)

    assert len(hand) == hand_size
    assert len({card.rank for card in hand}) > 1
    assert len(set(hand)) == hand_size

    return hand


@st.composite
def known_prile_of_threes(draw: st.DrawFn) -> Hand:
    suits: list[Suit] = draw(st.lists(from_type(Suit), min_size=3, max_size=4, unique=True))
    hand: Hand = [Card(s, Rank.Three) for s in suits]

    assert len(hand) == 3 or len(hand) == 4
    assert len({card.rank for card in hand}) == 1
    assert len(set(hand)) == len(hand)

    [rank] = {card.rank for card in hand}
    assert rank == Rank.Three

    return hand


@st.composite
def known_prile_of_not_threes(draw: st.DrawFn, hand_size: int | None = None) -> Hand:
    suits: list[Suit] = draw(
        st.lists(from_type(Suit), min_size=hand_size or 3, max_size=4, unique=True)
    )
    rank: Rank = draw(st.sampled_from([r for r in Rank if r != Rank.Three]))
    hand: Hand = [Card(s, rank) for s in suits]

    assert len(hand) == 3 or len(hand) == 4
    assert len({card.rank for card in hand}) == 1
    [hand_rank] = {card.rank for card in hand}
    assert hand_rank == rank
    assert hand_rank != Rank.Three
    assert len(set(hand)) == len(hand)

    return hand


@st.composite
def deck(draw: st.DrawFn, min_size: int = 0, max_size: int = 52) -> Deck:
    return deque(draw(st.lists(from_type(Card), min_size=min_size, max_size=max_size, unique=True)))


@st.composite
def hand(draw: st.DrawFn) -> Hand:
    return draw(st.lists(from_type(Card), min_size=0, max_size=4, unique=True))


@st.composite
def lives(draw: st.DrawFn, player_count: int, min_lives: int = 0) -> list[int]:
    return draw(
        st.lists(
            st.integers(min_value=min_lives, max_value=5),
            min_size=player_count,
            max_size=player_count,
        )
    )


@given(from_type(Card))
def test_card_value(card: Card) -> None:
    match card.rank:
        case Rank.Ace:
            assert card.score == 11
        case Rank.King | Rank.Queen | Rank.Jack:
            assert card.score == 10
        case _:
            assert card.score == card.rank.score


@given(known_high_card_hand())
def test_single_high(data: tuple[Hand, Card]) -> None:
    hand, expected_high_card = data
    assert single_high(hand) == expected_high_card.score


@given(known_suit_count_hand())
def test_suit_count(data: tuple[Hand, int]) -> None:
    hand, expected_suit_count = data
    distinct_suits: set[Suit] = compute_distinct_suits(hand)
    assert compute_distinct_suit_count(distinct_suits) == expected_suit_count


@given(known_flush_hand())
def test_is_flush_when_flush(hand: Hand) -> None:
    assert is_flush(hand)


@given(known_not_flush_hand())
def test_is_flush_when_not_flush(hand: Hand) -> None:
    assert not is_flush(hand)


@given(known_prile_hand())
def test_is_prile_when_prile(hand: Hand) -> None:
    assert is_prile(hand)


@given(known_not_prile_hand())
def test_is_prile_when_not_prile(hand: Hand) -> None:
    assert not is_prile(hand)


@given(known_prile_hand(), known_not_prile_hand(hand_size=3))
def test_is_prile_beats_non_prile(prile_hand: Hand, not_prile_hand: Hand) -> None:
    assert hand_value(prile_hand) > hand_value(not_prile_hand)


def is_prile_of_threes(hand: Hand) -> bool:
    return is_prile(hand) and all(card.rank == Rank.Three for card in hand)


@given(
    known_prile_of_threes(),
    st.lists(from_type(Card), min_size=3, max_size=4, unique=True).filter(
        lambda h: not is_prile_of_threes(h)
    ),
)
def test_prile_of_threes_beats_everything(prile_of_threes: Hand, other_hand: Hand) -> None:
    assert hand_value(prile_of_threes) > hand_value(other_hand)


@given(known_prile_of_not_threes(), known_not_prile_hand(hand_size=3))
def test_prile_of_not_threes_beats_non_prile(
    prile_of_not_threes: Hand, not_prile_hand: Hand
) -> None:
    assert hand_value(prile_of_not_threes) > hand_value(not_prile_hand)


def test_standard_deck() -> None:
    deck: Deck = standard_deck()

    assert len(deck) == 52
    assert len(set(deck)) == 52


@given(deck(min_size=1), hand())
def test_deal(deck: Deck, hand: Hand) -> None:
    deck_size: int = len(deck)
    hand_size: int = len(hand)
    card: Card = deal(deck, hand)

    assert card not in deck
    assert card in hand
    assert len(deck) == deck_size - 1
    assert len(hand) == hand_size + 1


EXPECTED_FIRST_PLAYER_HAND_COUNT: int = 4
EXPECTED_OTHER_PLAYER_HAND_COUNT: int = 3


@given(st.integers(min_value=2, max_value=6))
def test_round_initialisation(player_count: int) -> None:
    game: Game = Game(player_count)
    round: Round = game.start_round()

    # Ensure the round has the expected number of players
    assert len(round.players) == player_count

    # Ensure there are the same number of hands as players
    assert len(round.hands) == player_count

    # Ensure the first player has 4 cards, and the rest have 3
    assert len(round.hands[0]) == EXPECTED_FIRST_PLAYER_HAND_COUNT
    for i in range(1, player_count):
        assert len(round.hands[i]) == EXPECTED_OTHER_PLAYER_HAND_COUNT

    # Ensure the discard pile is empty
    assert len(round.discard_pile) == 0

    # Ensure the deck has the expected number of cards
    expected_hand_count: int = EXPECTED_FIRST_PLAYER_HAND_COUNT + (
        EXPECTED_OTHER_PLAYER_HAND_COUNT * (player_count - 1)
    )
    assert len(round.deck) == len(standard_deck()) - expected_hand_count

    # Ensure the turn is set to 0
    assert round.turn == 0

    # Ensure the current player is the first player
    assert round.current_player == round.players[0]

    # Ensure all dealt cards are unique
    dealt_cards: set[Card] = {card for hand in round.hands for card in hand}
    assert len(dealt_cards) == expected_hand_count

    # Ensure the cards remaining in the deck are unique
    assert len(set(round.deck)) == len(round.deck)

    # Ensure no cards are duplicated between hands and the deck
    assert len(dealt_cards.intersection(set(round.deck))) == 0


@given(st.integers(min_value=2, max_value=6), st.integers(min_value=0, max_value=3))
def test_discard_moves_card(player_count: int, card_index: int) -> None:
    game: Game = Game(player_count)
    round: Round = game.start_round()
    card: Card = round.discard(card_index)

    assert card not in round.current_hand
    assert card in round.discard_pile
    assert len(round.discard_pile) == 1
    assert len(round.current_hand) == EXPECTED_FIRST_PLAYER_HAND_COUNT - 1


@given(st.integers(min_value=2, max_value=6))
def test_draw_from_deck(player_count: int) -> None:
    game: Game = Game(player_count)
    round: Round = game.start_round()
    deck_size: int = len(round.deck)
    hand_size: int = len(round.current_hand)
    card: Card = round.draw_from_deck()

    assert card in round.current_hand
    assert len(round.deck) == deck_size - 1
    assert len(round.current_hand) == hand_size + 1


@given(st.integers(min_value=2, max_value=6), st.integers(min_value=0, max_value=3))
def test_draw_from_discard_adds_certain_hold(player_count: int, card_index: int) -> None:
    game: Game = Game(player_count)
    round: Round = game.start_round()
    card: Card = round.discard(card_index)
    round.advance_turn()
    drawn_card: Card = round.draw_from_discard()

    assert drawn_card == card
    assert drawn_card in round.current_hand
    assert drawn_card in round.certain_holds[round.current_index]
    assert len(round.discard_pile) == 0


@given(st.integers(min_value=2, max_value=6), st.integers(min_value=0, max_value=3))
def test_discard_removes_certain_hold(player_count: int, card_index: int) -> None:
    game: Game = Game(player_count)
    round: Round = game.start_round()
    round.discard(card_index)
    round.advance_turn()

    drawn_card: Card = round.draw_from_discard()

    # Ensure the card drawn from the discard pile is in certain holds
    assert drawn_card in round.certain_holds[round.current_index]

    drawn_card_index: int = round.current_hand.index(drawn_card)
    round.discard(drawn_card_index)

    # Ensure the discarded card is no longer in certain holds
    assert drawn_card not in round.certain_holds[round.current_index]


@given(known_flush_hand().filter(lambda h: flush_value(h) >= 21))
def test_can_stop_bus_with_high_flush(hand: Hand) -> None:
    game: Game = Game(1)
    round: Round = game.start_round()
    round.hands[0] = hand
    assert round.can_stop_the_bus()


@given(known_flush_hand().filter(lambda h: flush_value(h) < 21))
def test_can_stop_bus_with_low_flush(hand: Hand) -> None:
    game: Game = Game(1)
    round: Round = game.start_round()
    round.hands[0] = hand
    assert not round.can_stop_the_bus()


@given(known_prile_hand())
def test_can_stop_bus_with_prile(hand: Hand) -> None:
    game: Game = Game(1)
    round: Round = game.start_round()
    round.hands[0] = hand
    assert round.can_stop_the_bus()


@given(known_not_flush_hand().filter(lambda h: not is_prile(h)))
def test_cannot_stop_bus_without_flush_or_prile(hand: Hand) -> None:
    game: Game = Game(1)
    round: Round = game.start_round()
    round.hands[0] = hand
    assert not round.can_stop_the_bus()


PRILE_OF_THREES_PENALTY: int = 2


@given(
    known_prile_of_threes(),
    known_not_prile_hand(hand_size=3),
    known_not_prile_hand(hand_size=3),
    lives(3, min_lives=1),
)
def test_end_round_prile_of_threes_penalty(
    winner_hand: Hand, hand1: Hand, hand2: Hand, lives: list[int]
) -> None:
    player_count: int = 3
    expected_lives: list[int] = lives.copy()

    game: Game = Game(player_count)
    game.lives = lives

    round: Round = game.start_round()
    round.hands = [winner_hand, hand1, hand2]

    round.end_round()
    winner: int = round.players[0]

    for player_index in range(player_count):
        if player_index != winner:
            expected_lives[player_index] -= PRILE_OF_THREES_PENALTY

    assert game.lives == expected_lives


PRILE_PENALTY: int = 1


@given(
    known_prile_of_not_threes(hand_size=3),
    known_not_prile_hand(hand_size=3),
    known_not_prile_hand(hand_size=3),
    lives(3, min_lives=1),
)
def test_end_round_prile_of_not_threes_penalty(
    winner_hand: Hand, hand1: Hand, hand2: Hand, lives: list[int]
) -> None:
    player_count: int = 3
    expected_lives: list[int] = lives.copy()

    game: Game = Game(player_count)
    game.lives = lives

    round: Round = game.start_round()
    round.hands = [winner_hand, hand1, hand2]

    round.end_round()
    winner: int = round.players[0]

    for player_index in range(player_count):
        if player_index != winner:
            expected_lives[player_index] -= PRILE_PENALTY

    assert game.lives == expected_lives


@given(st.integers(min_value=2, max_value=6))
def test_view_reports_certain_holds(player_count: int) -> None:
    game: Game = Game(player_count)
    round: Round = game.start_round()
    card: Card = round.current_hand[0]
    round.discard(0)
    round.draw_from_discard()
    view: View = View(round, 1)
    assert view.certain_holds == {round.players[0]: [card]}
    assert view.player == round.players[1]
    assert view.hand == round.hands[1]
    assert view.turn == round.turn


def test_end_round_handles_tie_without_prile() -> None:
    player_count: int = 3
    game: Game = Game(player_count)
    game.lives = [3, 3, 3]

    round: Round = game.start_round()

    hand_a: Hand = [
        Card(Suit.Spades, Rank.Ace),
        Card(Suit.Spades, Rank.King),
        Card(Suit.Spades, Rank.Queen),
    ]
    hand_b: Hand = [
        Card(Suit.Hearts, Rank.Ace),
        Card(Suit.Hearts, Rank.King),
        Card(Suit.Hearts, Rank.Queen),
    ]
    hand_c: Hand = [
        Card(Suit.Spades, Rank.Five),
        Card(Suit.Spades, Rank.Seven),
        Card(Suit.Spades, Rank.Nine),
    ]

    assert hand_value(hand_a) == hand_value(hand_b)
    assert hand_value(hand_a) > hand_value(hand_c)

    round.hands = [hand_a, hand_b, hand_c]
    round.end_round()

    expected_lives: list[int] = [3, 3, 3]
    loser: int = round.players[2]
    expected_lives[loser] -= 1

    assert game.lives == expected_lives


# As above: the first torch call in a cold process can exceed the 200ms deadline
@settings(deadline=None)
@given(hand())
def test_hand_encoding_roundtrip(hand: Hand) -> None:
    tensor: torch.Tensor = encode_hand(hand)
    decoded_hand: Hand = decode_hand(tensor)
    assert set(hand) == set(decoded_hand)


@given(from_type(Card))
def test_card_encoding_roundtrip(card: Card) -> None:
    tensor: torch.Tensor = encode_card(card)
    decoded_card: Card = decode_card(tensor)
    assert card == decoded_card


def _compute_rank_feature(hand: Hand) -> torch.Tensor:
    rank_feature: torch.Tensor = torch.zeros(13, dtype=torch.float32)
    for card in hand:
        rank_feature[card.rank.index] += 1
    return rank_feature / MAX_HAND_SIZE


def _compute_suit_feature(hand: Hand) -> torch.Tensor:
    suit_feature: torch.Tensor = torch.zeros(4, dtype=torch.float32)
    for card in hand:
        suit_feature[card.suit.index] += 1
    return suit_feature / MAX_HAND_SIZE


def _compute_suit_rank_sum_feature(hand: Hand) -> torch.Tensor:
    suit_rank_sum_feature: torch.Tensor = torch.zeros(4, dtype=torch.float32)
    for card in hand:
        suit_rank_sum_feature[card.suit.index] += float(card.score)
    return suit_rank_sum_feature / MAX_RANK_SUM


# The first torch call in a cold process can take longer than Hypothesis's 200ms deadline
@settings(deadline=None)
@given(hand())
def test_hand_features(hand: Hand) -> None:
    rank_matrix, suit_matrix, suit_rank_sum_matrix = feature_matrices()
    hand_tensor: torch.Tensor = encode_hand(hand, dtype=torch.float32)

    rank_features: torch.Tensor = hand_tensor @ rank_matrix
    expected_rank_features: torch.Tensor = _compute_rank_feature(hand)
    torch.testing.assert_close(rank_features, expected_rank_features)

    suit_features: torch.Tensor = hand_tensor @ suit_matrix
    expected_suit_features: torch.Tensor = _compute_suit_feature(hand)
    torch.testing.assert_close(suit_features, expected_suit_features)

    suit_rank_sum_features: torch.Tensor = hand_tensor @ suit_rank_sum_matrix
    expected_suit_rank_sum_features: torch.Tensor = _compute_suit_rank_sum_feature(hand)
    torch.testing.assert_close(suit_rank_sum_features, expected_suit_rank_sum_features)


@st.composite
def distinct_suits(draw: st.DrawFn, count: int) -> list[Suit]:
    return draw(st.lists(from_type(Suit), min_size=count, max_size=count, unique=True))


@st.composite
def rank_except(draw: st.DrawFn, exclude: Sequence[Rank]) -> Rank:
    return draw(st.sampled_from([r for r in Rank if r not in exclude]))


@st.composite
def hand_3_suits_3_ranks_one_of_pair_in_long_suit(
    draw: st.DrawFn,
) -> list[tuple[int, Card]]:
    [suit1, suit2, suit3] = draw(distinct_suits(3))

    [rank1, rank2, rank3] = draw(st.lists(from_type(Rank), min_size=3, max_size=3, unique=True))

    cards: list[Card] = [
        Card(suit1, rank1),
        Card(suit1, rank2),
        Card(suit2, rank1),
        Card(suit3, rank3),
    ]

    return draw(st.permutations(list(enumerate(cards))))


@given(hand_3_suits_3_ranks_one_of_pair_in_long_suit())
def test_match_3_suits_3_ranks_one_of_pair_in_long_suit(
    indexed_hand: list[tuple[int, Card]],
) -> None:
    shuffled_hand: Hand = [card for _, card in indexed_hand]
    database: Database = database_from_hand(shuffled_hand)
    results = query(database, ONE_OF_PAIR_IN_LONG_SUIT)
    assert len(results) == 1

    inverse_permutation: list[int] = [0] * len(indexed_hand)
    for new_index, (original_index, _) in enumerate(indexed_hand):
        inverse_permutation[original_index] = new_index

    [result] = results

    a: Rank = cast(Rank, result["rank_a"])
    b: Rank = cast(Rank, result["rank_b"])
    c: Rank = cast(Rank, result["rank_c"])

    suit_x: Suit = cast(Suit, result["suit_x"])
    suit_y: Suit = cast(Suit, result["suit_y"])
    suit_z: Suit = cast(Suit, result["suit_z"])

    card_0: Card = Card(suit_x, a)
    card_1: Card = Card(suit_x, b)
    card_2: Card = Card(suit_y, a)
    card_3: Card = Card(suit_z, c)

    assert shuffled_hand[inverse_permutation[0]] == card_0
    assert shuffled_hand[inverse_permutation[1]] == card_1
    assert shuffled_hand[inverse_permutation[2]] == card_2
    assert shuffled_hand[inverse_permutation[3]] == card_3

    index_of_a_of_x: int = cast(int, result["index_of_a_of_x"])
    index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
    index_of_a_of_y: int = cast(int, result["index_of_a_of_y"])
    index_of_c_of_z: int = cast(int, result["index_of_c_of_z"])

    assert index_of_a_of_x == inverse_permutation[0]
    assert index_of_b_of_x == inverse_permutation[1]
    assert index_of_a_of_y == inverse_permutation[2]
    assert index_of_c_of_z == inverse_permutation[3]


@st.composite
def hand_3_suits_3_ranks_pair_in_short_suits(
    draw: st.DrawFn,
) -> list[tuple[int, Card]]:
    [suit1, suit2, suit3] = draw(distinct_suits(3))

    [rank1, rank2, rank3] = draw(st.lists(from_type(Rank), min_size=3, max_size=3, unique=True))

    cards: list[Card] = [
        Card(suit1, rank1),
        Card(suit1, rank2),
        Card(suit2, rank3),
        Card(suit3, rank3),
    ]

    return draw(st.permutations(list(enumerate(cards))))


@given(hand_3_suits_3_ranks_pair_in_short_suits())
def test_match_3_suits_3_ranks_pair_in_short_suits(
    indexed_hand: list[tuple[int, Card]],
) -> None:
    shuffled_hand: Hand = [card for _, card in indexed_hand]
    database: Database = database_from_hand(shuffled_hand)
    results = query(database, PAIR_IN_SHORT_SUITS)
    assert len(results) == 4

    inverse_permutation: list[int] = [0] * len(indexed_hand)
    for new_index, (original_index, _) in enumerate(indexed_hand):
        inverse_permutation[original_index] = new_index

    for result in results:
        a: Rank = cast(Rank, result["rank_a"])
        b: Rank = cast(Rank, result["rank_b"])
        c: Rank = cast(Rank, result["rank_c"])

        suit_x: Suit = cast(Suit, result["suit_x"])
        suit_y: Suit = cast(Suit, result["suit_y"])
        suit_z: Suit = cast(Suit, result["suit_z"])

        card_0: Card = Card(suit_x, a)
        card_1: Card = Card(suit_x, b)
        card_2: Card = Card(suit_y, c)
        card_3: Card = Card(suit_z, c)

        assert (
            shuffled_hand[inverse_permutation[0]] == card_0
            and shuffled_hand[inverse_permutation[1]] == card_1
        ) or (
            shuffled_hand[inverse_permutation[0]] == card_1
            and shuffled_hand[inverse_permutation[1]] == card_0
        )

        assert (
            shuffled_hand[inverse_permutation[2]] == card_2
            and shuffled_hand[inverse_permutation[3]] == card_3
        ) or (
            shuffled_hand[inverse_permutation[2]] == card_3
            and shuffled_hand[inverse_permutation[3]] == card_2
        )

        index_of_a_of_x: int = cast(int, result["index_of_a_of_x"])
        index_of_b_of_x: int = cast(int, result["index_of_b_of_x"])
        index_of_c_of_y: int = cast(int, result["index_of_c_of_y"])
        index_of_c_of_z: int = cast(int, result["index_of_c_of_z"])

        assert (
            index_of_a_of_x == inverse_permutation[0] and index_of_b_of_x == inverse_permutation[1]
        ) or (
            index_of_a_of_x == inverse_permutation[1] and index_of_b_of_x == inverse_permutation[0]
        )

        assert (
            index_of_c_of_y == inverse_permutation[2] and index_of_c_of_z == inverse_permutation[3]
        ) or (
            index_of_c_of_y == inverse_permutation[3] and index_of_c_of_z == inverse_permutation[2]
        )


@given(distinct_suits(3))
def test_simple_agent_3_suits_3_ranks_one_of_pair_in_long_suit(suits: list[Suit]) -> None:
    [suit1, suit2, suit3] = suits

    test_cases: list[tuple[Rank, Rank, Rank, Rank, int]] = [
        (Rank.Three, Rank.Two, Rank.Three, Rank.Four, 3),
        (Rank.Three, Rank.Two, Rank.Three, Rank.Six, 3),
        (Rank.Three, Rank.Two, Rank.Three, Rank.Seven, 1),
        (Rank.Three, Rank.Two, Rank.Three, Rank.Ace, 1),
        (Rank.Three, Rank.Six, Rank.Three, Rank.Two, 3),
        (Rank.Three, Rank.Six, Rank.Three, Rank.Five, 3),
        (Rank.Three, Rank.Six, Rank.Three, Rank.Seven, 1),
        (Rank.Three, Rank.Six, Rank.Three, Rank.Ace, 1),
        (Rank.Three, Rank.Seven, Rank.Three, Rank.Two, 3),
        (Rank.Three, Rank.Seven, Rank.Three, Rank.Six, 3),
        (Rank.Three, Rank.Seven, Rank.Three, Rank.Eight, 3),
        (Rank.Three, Rank.Seven, Rank.Three, Rank.Ace, 3),
        (Rank.Three, Rank.Ace, Rank.Three, Rank.Two, 3),
        (Rank.Three, Rank.Ace, Rank.Three, Rank.Six, 3),
        (Rank.Three, Rank.Ace, Rank.Three, Rank.Seven, 3),
        (Rank.Three, Rank.Ace, Rank.Three, Rank.King, 3),
        (Rank.Six, Rank.Two, Rank.Six, Rank.Three, 3),
        (Rank.Six, Rank.Two, Rank.Six, Rank.Five, 3),
        (Rank.Six, Rank.Two, Rank.Six, Rank.Seven, 1),
        (Rank.Six, Rank.Two, Rank.Six, Rank.Ace, 1),
        (Rank.Six, Rank.Five, Rank.Six, Rank.Two, 3),
        (Rank.Six, Rank.Five, Rank.Six, Rank.Four, 3),
        (Rank.Six, Rank.Five, Rank.Six, Rank.Seven, 3),
        (Rank.Six, Rank.Five, Rank.Six, Rank.Ace, 3),
        (Rank.Six, Rank.Seven, Rank.Six, Rank.Two, 3),
        (Rank.Six, Rank.Seven, Rank.Six, Rank.Five, 3),
        (Rank.Six, Rank.Seven, Rank.Six, Rank.Eight, 3),
        (Rank.Six, Rank.Seven, Rank.Six, Rank.Ace, 3),
        (Rank.Six, Rank.Ace, Rank.Six, Rank.Two, 3),
        (Rank.Six, Rank.Ace, Rank.Six, Rank.Five, 3),
        (Rank.Six, Rank.Ace, Rank.Six, Rank.Seven, 3),
        (Rank.Six, Rank.Ace, Rank.Six, Rank.King, 3),
    ]

    for rank_a, rank_b, rank_c, rank_d, expected_discard_index in test_cases:
        hand: Hand = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit2, rank_c),
            Card(suit3, rank_d),
        ]
        discard_index, _ = SimpleAgent.compute_discard_index(hand)
        assert discard_index == expected_discard_index


@given(distinct_suits(3))
def test_simple_agent_3_suits_3_ranks_pair_in_short_suits(suits: list[Suit]) -> None:
    [suit1, suit2, suit3] = suits

    test_cases: list[tuple[Rank, Rank, Rank, Rank, int | list[int]]] = [
        (Rank.Two, Rank.Four, Rank.Three, Rank.Three, 0),
        (Rank.Two, Rank.Six, Rank.Three, Rank.Three, 0),
        (Rank.Two, Rank.Seven, Rank.Three, Rank.Three, 0),
        (Rank.Two, Rank.Ace, Rank.Three, Rank.Three, 0),
        (Rank.Six, Rank.Two, Rank.Three, Rank.Three, 1),
        (Rank.Six, Rank.Five, Rank.Three, Rank.Three, 1),
        (Rank.Six, Rank.Seven, Rank.Three, Rank.Three, 0),
        (Rank.Six, Rank.Ace, Rank.Three, Rank.Three, 0),
        (Rank.Seven, Rank.Two, Rank.Three, Rank.Three, 1),
        (Rank.Seven, Rank.Six, Rank.Three, Rank.Three, 1),
        (Rank.Seven, Rank.Eight, Rank.Three, Rank.Three, 0),
        (Rank.Seven, Rank.Ace, Rank.Three, Rank.Three, 0),
        (Rank.Ace, Rank.Two, Rank.Three, Rank.Three, 1),
        (Rank.Ace, Rank.Six, Rank.Three, Rank.Three, 1),
        (Rank.Ace, Rank.Seven, Rank.Three, Rank.Three, 1),
        (Rank.Ace, Rank.King, Rank.Three, Rank.Three, 1),
        (Rank.Two, Rank.Three, Rank.Six, Rank.Six, 0),
        (Rank.Two, Rank.Five, Rank.Six, Rank.Six, 0),
        (Rank.Two, Rank.Seven, Rank.Six, Rank.Six, 0),
        (Rank.Two, Rank.Ace, Rank.Six, Rank.Six, 0),
        (Rank.Five, Rank.Two, Rank.Six, Rank.Six, 1),
        (Rank.Five, Rank.Four, Rank.Six, Rank.Six, 1),
        (Rank.Five, Rank.Seven, Rank.Six, Rank.Six, 0),
        (Rank.Five, Rank.Ace, Rank.Six, Rank.Six, 0),
        (Rank.Seven, Rank.Two, Rank.Six, Rank.Six, 1),
        (Rank.Seven, Rank.Five, Rank.Six, Rank.Six, 1),
        (Rank.Seven, Rank.Eight, Rank.Six, Rank.Six, 0),
        (Rank.Seven, Rank.Ace, Rank.Six, Rank.Six, [2, 3]),
        (Rank.Ace, Rank.Two, Rank.Six, Rank.Six, 1),
        (Rank.Ace, Rank.Five, Rank.Six, Rank.Six, 1),
        (Rank.Ace, Rank.Seven, Rank.Six, Rank.Six, [2, 3]),
        (Rank.Ace, Rank.King, Rank.Six, Rank.Six, [2, 3]),
    ]

    for rank_a, rank_b, rank_c, rank_d, expected_discard_index in test_cases:
        hand: Hand = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit2, rank_c),
            Card(suit3, rank_d),
        ]
        discard_index, _ = SimpleAgent.compute_discard_index(hand)
        if isinstance(expected_discard_index, int):
            assert discard_index == expected_discard_index
        else:
            assert discard_index in expected_discard_index


def _assert_discards(
    cards: list[Card],
    expected_discard_index: int | list[int],
    permutation: list[int],
    expects_flush_draw: bool = False,
) -> None:
    """Shuffle the cards with the given permutation and check that the agent discards one of the
    expected cards, whatever position it ends up in."""
    expected_indices: list[int] = (
        [expected_discard_index]
        if isinstance(expected_discard_index, int)
        else expected_discard_index
    )
    expected_cards: list[Card] = [cards[i] for i in expected_indices]
    hand: Hand = [cards[i] for i in permutation]

    discard_index, draw_function = SimpleAgent.compute_discard_index(hand)

    assert hand[discard_index] in expected_cards, f"{hand} discarded {hand[discard_index]}"
    if expects_flush_draw:
        assert draw_function == SimpleAgent.draw_flush
    else:
        assert draw_function is None


HAND_PERMUTATION = st.permutations(list(range(MAX_HAND_SIZE)))


@given(st.lists(from_type(Card), min_size=MAX_HAND_SIZE, max_size=MAX_HAND_SIZE, unique=True))
def test_simple_agent_discards_from_any_hand(hand: Hand) -> None:
    discard_index, _ = SimpleAgent.compute_discard_index(hand)
    assert discard_index in range(len(hand))


@given(
    distinct_suits(4),
    st.lists(from_type(Rank), min_size=2, max_size=2, unique=True),
    st.integers(min_value=0, max_value=3),
    HAND_PERMUTATION,
)
def test_simple_agent_keeps_prile(
    suits: list[Suit], ranks: list[Rank], odd_card_suit_index: int, permutation: list[int]
) -> None:
    [prile_rank, odd_rank] = ranks

    # The odd card either shares a suit with one of the prile cards (3 suits) or sits in the
    # fourth suit (4 suits)
    cards: list[Card] = [
        Card(suits[0], prile_rank),
        Card(suits[1], prile_rank),
        Card(suits[2], prile_rank),
        Card(suits[odd_card_suit_index], odd_rank),
    ]

    _assert_discards(cards, 3, permutation)


@given(distinct_suits(4), HAND_PERMUTATION)
def test_simple_agent_4_suits_3_ranks(suits: list[Suit], permutation: list[int]) -> None:
    [suit1, suit2, suit3, suit4] = suits

    test_cases: list[tuple[Rank, Rank, Rank, Rank, int | list[int]]] = [
        (Rank.Three, Rank.Three, Rank.Five, Rank.Seven, 2),
        (Rank.Three, Rank.Three, Rank.Ace, Rank.Seven, 3),
        (Rank.Five, Rank.Five, Rank.Ace, Rank.King, 3),
        (Rank.Five, Rank.Five, Rank.Two, Rank.Ace, 2),
        (Rank.Ace, Rank.Ace, Rank.Two, Rank.King, 2),
        (Rank.Nine, Rank.Nine, Rank.Queen, Rank.King, [2, 3]),
    ]

    for rank_a, rank_b, rank_c, rank_d, expected_discard_index in test_cases:
        cards: list[Card] = [
            Card(suit1, rank_a),
            Card(suit2, rank_b),
            Card(suit3, rank_c),
            Card(suit4, rank_d),
        ]
        _assert_discards(cards, expected_discard_index, permutation)


@given(distinct_suits(3), HAND_PERMUTATION)
def test_simple_agent_3_suits_4_ranks(suits: list[Suit], permutation: list[int]) -> None:
    [suit1, suit2, suit3] = suits

    test_cases: list[tuple[Rank, Rank, Rank, Rank, int | list[int]]] = [
        # Weak long suit and two strong singletons: break the long suit
        (Rank.Two, Rank.Five, Rank.Nine, Rank.King, 0),
        (Rank.Five, Rank.Two, Rank.Nine, Rank.King, 1),
        (Rank.Two, Rank.Three, Rank.Ace, Rank.Seven, 0),
        (Rank.Four, Rank.Six, Rank.Seven, Rank.Eight, 0),
        (Rank.Four, Rank.Six, Rank.Eight, Rank.Seven, 0),
        # Weak long suit but a weak singleton: discard the lowest singleton
        (Rank.Two, Rank.Five, Rank.Six, Rank.King, 2),
        (Rank.Two, Rank.Five, Rank.King, Rank.Six, 3),
        (Rank.Two, Rank.Three, Rank.Ace, Rank.Six, 3),
        # Strong enough long suit: discard the lowest singleton
        (Rank.Four, Rank.Seven, Rank.Eight, Rank.Nine, 2),
        (Rank.Four, Rank.Seven, Rank.Nine, Rank.Eight, 3),
        (Rank.Six, Rank.Eight, Rank.Four, Rank.King, 2),
        (Rank.Ace, Rank.King, Rank.Queen, Rank.Two, 3),
        (Rank.Two, Rank.Nine, Rank.Queen, Rank.King, [2, 3]),
    ]

    for rank_a, rank_b, rank_c, rank_d, expected_discard_index in test_cases:
        cards: list[Card] = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit2, rank_c),
            Card(suit3, rank_d),
        ]
        _assert_discards(cards, expected_discard_index, permutation)


@given(distinct_suits(2), HAND_PERMUTATION)
def test_simple_agent_2_suits_4_ranks_three_in_long_suit(
    suits: list[Suit], permutation: list[int]
) -> None:
    [suit1, suit2] = suits

    test_cases: list[tuple[Rank, Rank, Rank, Rank, int]] = [
        # Weak long suit and a strong singleton: discard the lowest card in the long suit
        (Rank.Two, Rank.Three, Rank.Six, Rank.King, 0),
        (Rank.Six, Rank.Three, Rank.Two, Rank.King, 2),
        (Rank.Three, Rank.Two, Rank.Four, Rank.Seven, 1),
        (Rank.Two, Rank.Four, Rank.Seven, Rank.Ace, 0),
        # Otherwise: discard the singleton and keep the flush
        (Rank.Two, Rank.Three, Rank.Six, Rank.Five, 3),
        (Rank.Two, Rank.Four, Rank.Eight, Rank.King, 3),
        (Rank.Five, Rank.Eight, Rank.Queen, Rank.King, 3),
        (Rank.Ace, Rank.King, Rank.Queen, Rank.Two, 3),
        (Rank.Two, Rank.Three, Rank.Four, Rank.Ace, 0),
    ]

    for rank_a, rank_b, rank_c, rank_d, expected_discard_index in test_cases:
        cards: list[Card] = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit1, rank_c),
            Card(suit2, rank_d),
        ]
        _assert_discards(
            cards,
            expected_discard_index,
            permutation,
            expects_flush_draw=expected_discard_index == 3,
        )


@given(distinct_suits(2), HAND_PERMUTATION)
def test_simple_agent_2_suits_4_ranks_two_in_each_suit(
    suits: list[Suit], permutation: list[int]
) -> None:
    [suit1, suit2] = suits

    test_cases: list[tuple[Rank, Rank, Rank, Rank, int | list[int]]] = [
        # Discard the lowest card from the weakest suit
        (Rank.Nine, Rank.King, Rank.Four, Rank.Seven, 2),
        (Rank.Nine, Rank.King, Rank.Seven, Rank.Four, 3),
        (Rank.Four, Rank.Seven, Rank.Nine, Rank.King, 0),
        (Rank.Seven, Rank.Four, Rank.King, Rank.Nine, 1),
        (Rank.Two, Rank.Ace, Rank.Six, Rank.Eight, 0),
        (Rank.Three, Rank.Ace, Rank.Six, Rank.Seven, 2),
        (Rank.Two, Rank.King, Rank.Six, Rank.Five, 3),
        # Equally strong suits: discard the lowest card
        (Rank.Two, Rank.Ace, Rank.Six, Rank.Seven, 0),
        (Rank.Six, Rank.Seven, Rank.Ace, Rank.Two, 3),
        (Rank.Ten, Rank.Jack, Rank.Queen, Rank.King, [0, 1, 2, 3]),
    ]

    for rank_a, rank_b, rank_c, rank_d, expected_discard_index in test_cases:
        cards: list[Card] = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit2, rank_c),
            Card(suit2, rank_d),
        ]
        _assert_discards(cards, expected_discard_index, permutation)


@given(distinct_suits(2), HAND_PERMUTATION)
def test_simple_agent_2_suits_3_ranks_three_in_long_suit(
    suits: list[Suit], permutation: list[int]
) -> None:
    [suit1, suit2] = suits

    # (rank of the pair, other two ranks in the long suit, expected discard)
    test_cases: list[tuple[Rank, Rank, Rank, int | list[int]]] = [
        # The flush can stop the bus: break the pair and keep the flush
        (Rank.Five, Rank.Seven, Rank.King, 3),
        (Rank.Three, Rank.Eight, Rank.Ten, 3),
        (Rank.Ace, Rank.Two, Rank.Eight, 3),
        (Rank.Ace, Rank.King, Rank.Queen, 3),
        # Otherwise: keep the pair and discard the lowest other card in the long suit
        (Rank.Five, Rank.Four, Rank.Nine, 1),
        (Rank.Five, Rank.Nine, Rank.Four, 2),
        (Rank.Three, Rank.Seven, Rank.Ten, 1),
        (Rank.Ace, Rank.Two, Rank.Seven, 1),
        (Rank.Two, Rank.Eight, Rank.Ten, 1),
        (Rank.Six, Rank.Four, Rank.Ten, 1),
    ]

    for rank_a, rank_b, rank_c, expected_discard_index in test_cases:
        cards: list[Card] = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit1, rank_c),
            Card(suit2, rank_a),
        ]
        _assert_discards(
            cards,
            expected_discard_index,
            permutation,
            expects_flush_draw=expected_discard_index == 3,
        )


@given(distinct_suits(2), HAND_PERMUTATION)
def test_simple_agent_2_suits_3_ranks_two_in_each_suit(
    suits: list[Suit], permutation: list[int]
) -> None:
    [suit1, suit2] = suits

    # (rank of the pair, other rank in each suit, expected discard)
    test_cases: list[tuple[Rank, Rank, Rank, int | list[int]]] = [
        (Rank.Five, Rank.Four, Rank.Nine, 1),
        (Rank.Five, Rank.Nine, Rank.Four, 3),
        (Rank.Three, Rank.King, Rank.Ace, 1),
        (Rank.Ace, Rank.Seven, Rank.Two, 3),
        (Rank.Two, Rank.Queen, Rank.King, [1, 3]),
    ]

    for rank_a, rank_b, rank_c, expected_discard_index in test_cases:
        cards: list[Card] = [
            Card(suit1, rank_a),
            Card(suit1, rank_b),
            Card(suit2, rank_a),
            Card(suit2, rank_c),
        ]
        _assert_discards(cards, expected_discard_index, permutation)


def test_driver_reports_no_winner_when_last_players_are_knocked_out_together() -> None:
    driver: Driver = Driver([SimpleAgent(), SimpleAgent()], lives=1)
    round: Round = driver.game.start_round()

    # Both players tie for the lowest score, so both lose their last life
    round.hands = [
        [Card(Suit.Spades, Rank.Two), Card(Suit.Diamonds, Rank.Five), Card(Suit.Clubs, Rank.Nine)],
        [Card(Suit.Hearts, Rank.Two), Card(Suit.Spades, Rank.Five), Card(Suit.Diamonds, Rank.Nine)],
    ]
    round.end_round()

    assert driver.game.lives == [0, 0]
    assert driver.drive() == NO_WINNER


@pytest.mark.parametrize("winner", [0, 1, 2, 3])
def test_rating_trial_rewards_winner(winner: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Driver, "drive", lambda self: winner)

    env = trueskill.TrueSkill()
    ratings: list[trueskill.Rating] = [env.create_rating() for _ in range(4)]
    initial_mu: float = ratings[0].mu

    trial(env, [SimpleAgent() for _ in range(4)], ratings)

    for player, rating in enumerate(ratings):
        if player == winner:
            assert rating.mu > initial_mu
        else:
            assert rating.mu < initial_mu


def test_rating_trial_ignores_games_without_winner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Driver, "drive", lambda self: NO_WINNER)

    env = trueskill.TrueSkill()
    ratings: list[trueskill.Rating] = [env.create_rating() for _ in range(4)]
    expected: list[trueskill.Rating] = list(ratings)

    trial(env, [SimpleAgent() for _ in range(4)], ratings)

    assert ratings == expected


@given(distinct_suits(4), st.permutations(list(range(3))))
def test_simple_agent_classify_discard(suits: list[Suit], permutation: list[int]) -> None:
    [suit1, suit2, suit3, suit4] = suits

    # (hand, top discard, expected use, expected gain, expected to take it)
    test_cases: list[tuple[list[Card], Card, DiscardUse, int, bool]] = [
        # Completing a prile is always worth taking
        (
            [Card(suit1, Rank.Five), Card(suit2, Rank.Five), Card(suit3, Rank.King)],
            Card(suit4, Rank.Five),
            DiscardUse.PRILE,
            24,
            True,
        ),
        # Upgrading a flush we already hold
        (
            [Card(suit1, Rank.Four), Card(suit1, Rank.Nine), Card(suit1, Rank.King)],
            Card(suit1, Rank.Seven),
            DiscardUse.FLUSH_UPGRADE,
            3,
            True,
        ),
        (
            [Card(suit1, Rank.Six), Card(suit1, Rank.Nine), Card(suit1, Rank.King)],
            Card(suit1, Rank.Seven),
            DiscardUse.FLUSH_UPGRADE,
            1,
            False,
        ),
        (
            [Card(suit1, Rank.Seven), Card(suit1, Rank.Nine), Card(suit1, Rank.King)],
            Card(suit1, Rank.Four),
            DiscardUse.THROWN_BACK,
            0,
            False,
        ),
        # Turning two suited cards into a flush
        (
            [Card(suit1, Rank.Nine), Card(suit1, Rank.King), Card(suit2, Rank.Four)],
            Card(suit1, Rank.Six),
            DiscardUse.FLUSH_MADE,
            6,
            True,
        ),
        (
            [Card(suit1, Rank.Queen), Card(suit1, Rank.King), Card(suit2, Rank.Nine)],
            Card(suit1, Rank.Two),
            DiscardUse.FLUSH_MADE,
            2,
            True,
        ),
        # A completed flush that cannot stop the bus is not worth taking
        (
            [Card(suit1, Rank.Four), Card(suit1, Rank.Nine), Card(suit2, Rank.King)],
            Card(suit1, Rank.Five),
            DiscardUse.FLUSH_MADE,
            5,
            False,
        ),
        # Making a pair
        (
            [Card(suit1, Rank.Five), Card(suit2, Rank.Two), Card(suit3, Rank.Three)],
            Card(suit4, Rank.Five),
            DiscardUse.PAIR,
            0,
            False,
        ),
        (
            [Card(suit1, Rank.Two), Card(suit2, Rank.Three), Card(suit3, Rank.Four)],
            Card(suit1, Rank.Four),
            DiscardUse.PAIR,
            2,
            False,
        ),
        (
            [Card(suit1, Rank.Three), Card(suit2, Rank.Six), Card(suit3, Rank.Seven)],
            Card(suit1, Rank.Seven),
            DiscardUse.PAIR,
            3,
            True,
        ),
        # A pair of aces is always worth taking
        (
            [Card(suit1, Rank.Ace), Card(suit2, Rank.Seven), Card(suit3, Rank.Four)],
            Card(suit4, Rank.Ace),
            DiscardUse.PAIR,
            0,
            True,
        ),
        (
            [Card(suit1, Rank.Three), Card(suit2, Rank.Nine), Card(suit3, Rank.King)],
            Card(suit4, Rank.Three),
            DiscardUse.PAIR,
            0,
            False,
        ),
        # Joining a card of the same suit
        (
            [Card(suit1, Rank.Nine), Card(suit2, Rank.Six), Card(suit3, Rank.Four)],
            Card(suit1, Rank.King),
            DiscardUse.SUITED,
            10,
            True,
        ),
        (
            [Card(suit1, Rank.Nine), Card(suit2, Rank.Eight), Card(suit3, Rank.Seven)],
            Card(suit1, Rank.Three),
            DiscardUse.SUITED,
            3,
            False,
        ),
        (
            [Card(suit1, Rank.Eight), Card(suit2, Rank.Seven), Card(suit3, Rank.Five)],
            Card(suit1, Rank.Six),
            DiscardUse.SUITED,
            6,
            False,
        ),
        (
            [Card(suit1, Rank.Queen), Card(suit2, Rank.Nine), Card(suit3, Rank.Four)],
            Card(suit1, Rank.Seven),
            DiscardUse.SUITED,
            7,
            True,
        ),
        # A high card that matches nothing is only worth taking over a very weak hand
        (
            [Card(suit1, Rank.Two), Card(suit2, Rank.Four), Card(suit3, Rank.Six)],
            Card(suit4, Rank.Ace),
            DiscardUse.SINGLE,
            5,
            True,
        ),
        (
            [Card(suit1, Rank.Two), Card(suit2, Rank.Four), Card(suit3, Rank.Eight)],
            Card(suit4, Rank.Ace),
            DiscardUse.SINGLE,
            3,
            False,
        ),
        # A low card that matches nothing is thrown straight back
        (
            [Card(suit1, Rank.Nine), Card(suit2, Rank.Ten), Card(suit3, Rank.King)],
            Card(suit4, Rank.Two),
            DiscardUse.THROWN_BACK,
            0,
            False,
        ),
    ]

    for cards, top_discard, expected_use, expected_gain, expected_take in test_cases:
        hand: Hand = [cards[i] for i in permutation]

        assert SimpleAgent.classify_discard(hand, top_discard) == (expected_use, expected_gain), (
            f"{hand} + {top_discard}"
        )
        assert SimpleAgent.should_take_discard(hand, top_discard) == expected_take, (
            f"{hand} + {top_discard}"
        )
        assert len(hand) == 3, "classifying a discard must not change the hand"


def test_simple_agent_draw_thresholds_are_adjustable() -> None:
    hand: Hand = [
        Card(Suit.Spades, Rank.Five),
        Card(Suit.Diamonds, Rank.Two),
        Card(Suit.Clubs, Rank.Three),
    ]
    top_discard: Card = Card(Suit.Hearts, Rank.Five)

    assert not SimpleAgent.should_take_discard(hand, top_discard)
    assert SimpleAgent.should_take_discard(hand, top_discard, DrawThresholds(pair_gain=0))


@given(st.lists(from_type(Card), min_size=4, max_size=4, unique=True))
def test_simple_agent_never_takes_a_discard_it_would_throw_back(cards: list[Card]) -> None:
    hand, top_discard = cards[:3], cards[3]

    if SimpleAgent.should_take_discard(hand, top_discard):
        discard_index, _ = SimpleAgent.compute_discard_index([*hand, top_discard])
        assert discard_index != len(hand)


def _round_with_current_hand(hand: Hand, discard_pile: list[Card]) -> Round:
    game: Game = Game(2)
    round: Round = game.start_round()
    round.hands[round.current_index] = hand
    round.discard_pile = deque(discard_pile)
    return round


def test_simple_agent_draw_takes_useful_discard() -> None:
    hand: Hand = [
        Card(Suit.Spades, Rank.Nine),
        Card(Suit.Spades, Rank.King),
        Card(Suit.Diamonds, Rank.Four),
    ]
    top_discard: Card = Card(Suit.Spades, Rank.Six)
    round: Round = _round_with_current_hand(hand, [Card(Suit.Hearts, Rank.Two), top_discard])

    card, from_deck = SimpleAgent().draw(round.current_view())

    assert (card, from_deck) == (top_discard, False)
    assert top_discard in round.current_hand


def test_simple_agent_draw_falls_back_to_deck() -> None:
    hand: Hand = [
        Card(Suit.Spades, Rank.Nine),
        Card(Suit.Diamonds, Rank.Ten),
        Card(Suit.Clubs, Rank.King),
    ]
    top_discard: Card = Card(Suit.Hearts, Rank.Two)

    for discard_pile in ([top_discard], []):
        round: Round = _round_with_current_hand(list(hand), list(discard_pile))

        _, from_deck = SimpleAgent().draw(round.current_view())

        assert from_deck
        assert list(round.discard_pile) == discard_pile


def test_simple_agent_last_turn_discard_keeps_the_highest_hand() -> None:
    hand: Hand = [
        Card(Suit.Spades, Rank.Jack),
        Card(Suit.Spades, Rank.Four),
        Card(Suit.Spades, Rank.Six),
        Card(Suit.Diamonds, Rank.Six),
    ]

    # With turns to come the agent keeps the pair; on the last turn it keeps 20 in spades
    usual: Round = _round_with_current_hand(list(hand), [])
    assert SimpleAgent().discard(usual.current_view()) == Card(Suit.Spades, Rank.Four)

    last: Round = _round_with_current_hand(list(hand), [])
    last.turns_remaining = 1
    assert SimpleAgent().discard(last.current_view()) == Card(Suit.Diamonds, Rank.Six)
    assert hand_value(last.current_hand) == 20


def test_simple_agent_last_turn_discard_is_never_beaten() -> None:
    rng = random.Random(0)
    deck: list[Card] = list(standard_deck())

    for _ in range(300):
        hand: Hand = rng.sample(deck, 4)
        index: int = SimpleAgent.last_turn_discard_index(hand)
        kept: Hand = [card for i, card in enumerate(hand) if i != index]
        assert hand_value(kept) == SimpleAgent.best_kept_value(hand), hand

        # Where the usual discard already keeps the best hand, it is left alone
        usual_index, _ = SimpleAgent.compute_discard_index(hand)
        usual_kept: Hand = [card for i, card in enumerate(hand) if i != usual_index]
        if hand_value(usual_kept) == hand_value(kept):
            assert index == usual_index, hand


def test_simple_agent_last_turn_draw_weighs_a_certain_gain_against_a_blind_card() -> None:
    hand: Hand = [
        Card(Suit.Spades, Rank.King),
        Card(Suit.Diamonds, Rank.Five),
        Card(Suit.Clubs, Rank.Three),
    ]
    six_of_spades: Card = Card(Suit.Spades, Rank.Six)
    six_of_diamonds: Card = Card(Suit.Diamonds, Rank.Six)

    # 48 unseen cards add 135 between them: 79 from spades, 36 diamonds, 19 clubs, 1 heart
    assert SimpleAgent.expected_blind_gain(hand, [six_of_spades]) == pytest.approx(135 / 48)

    # Worth 6 for certain: not enough for the usual rule, plenty on the last turn
    assert not SimpleAgent.should_take_discard(hand, six_of_spades)
    assert SimpleAgent.should_take_discard_on_last_turn(hand, six_of_spades)
    # Worth 1 for certain, less than a blind card is worth
    assert not SimpleAgent.should_take_discard_on_last_turn(hand, six_of_diamonds)

    for top_discard, expected_from_deck in ((six_of_spades, False), (six_of_diamonds, True)):
        round: Round = _round_with_current_hand(list(hand), [top_discard])
        round.turns_remaining = 1
        _, from_deck = SimpleAgent().draw(round.current_view())
        assert from_deck == expected_from_deck

    # With turns to come the usual thresholds still apply
    round = _round_with_current_hand(list(hand), [six_of_spades])
    _, from_deck = SimpleAgent().draw(round.current_view())
    assert from_deck


def test_simple_agent_blind_gain_ignores_cards_that_cannot_be_in_the_deck() -> None:
    hand: Hand = [
        Card(Suit.Spades, Rank.King),
        Card(Suit.Diamonds, Rank.Five),
        Card(Suit.Clubs, Rank.Three),
    ]
    spades: list[Card] = [card for card in standard_deck() if card.suit == Suit.Spades]

    # With every other spade seen, only 36 + 19 + 1 is left to gain from 37 cards
    assert SimpleAgent.expected_blind_gain(hand, spades) == pytest.approx(56 / 37)


@given(known_flush_hand())
def test_simple_agent_stops_the_bus_on_strong_flush(hand: Hand) -> None:
    round: Round = _round_with_current_hand(hand, [])

    stopped: bool = SimpleAgent().stop_the_bus(round.current_view())

    assert stopped == (flush_value(hand) >= STOP_THE_BUS_MINIMUM_FLUSH_VALUE)
    assert round.bus_is_stopped == stopped


@given(known_prile_hand())
def test_simple_agent_stops_the_bus_on_prile(hand: Hand) -> None:
    round: Round = _round_with_current_hand(hand, [])

    assert SimpleAgent().stop_the_bus(round.current_view())
    assert round.bus_is_stopped


@given(known_not_flush_hand().filter(lambda h: not is_prile(h)))
def test_simple_agent_does_not_stop_the_bus_without_flush_or_prile(hand: Hand) -> None:
    round: Round = _round_with_current_hand(hand, [])

    assert not SimpleAgent().stop_the_bus(round.current_view())
    assert not round.bus_is_stopped


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_simple_agents_play_a_full_game(seed: int) -> None:
    import random

    random.seed(seed)
    agents: list[SimpleAgent] = [SimpleAgent() for _ in range(4)]

    winner: int = Driver(agents).drive()

    assert winner == NO_WINNER or winner in range(len(agents))
