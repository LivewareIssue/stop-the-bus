"""The agent that plays German whist.

It is given every card that has been in sight for a person in its seat (`Seen`), and nothing else.
It never looks at the game itself. How much of that it remembers, and how hard it thinks, is its
difficulty (`LEVELS`).

**The first 13 tricks** are about the cards in the pile. The agent deals itself some guesses at
the cards it can't see, keeping to what the other player has shown. In each guess it tries every
card it could play, plays quickly on to the end of the pile with both sides trying to get good
cards cheaply, and judges the hands that leaves. It plays the card that wins most often.

**The last 13 tricks** hold no secrets from an agent that remembers everything. Every card has been
seen or is in its hand, except for the ones the other player must be holding, so it works out the
best play exactly. An agent that has forgotten some cards does that for guesses at the other hand,
and plays the card that wins most tricks on average.

Inside this module a card is a number from 0 to 51: 13 for each suit, from the 2 up, with trumps
first. A hand is a whole number with one bit for each card.
"""

import math
import random
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

HAND_SIZE: int = 13
SUIT_SIZE: int = 13
SUIT_LETTERS: str = "SHDC"
RANKS: tuple[str, ...] = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
RANK_NUMBERS: dict[str, int] = {rank: number for number, rank in enumerate(RANKS)}
SUIT_BITS: tuple[int, ...] = tuple(0x1FFF << (SUIT_SIZE * suit) for suit in range(4))
TRUMP_BITS: int = SUIT_BITS[0]
WHOLE_PACK: int = (1 << 52) - 1

# fmt: off
# How many of the last 13 tricks a card is worth to whoever holds it, from the 2 up to the ace,
# rather than the other player holding it: first for trumps, then for the other suits. These
# numbers come from `training/whist_worth.py`, which solves thousands of hands exactly
TRUMP_WORTH: tuple[float, ...] = (
    0.11, 0.11, 0.11, 0.12, 0.12, 0.13, 0.15, 0.20, 0.29, 0.37, 0.48, 0.59, 0.75
)
SIDE_WORTH: tuple[float, ...] = (
    -0.47, -0.46, -0.45, -0.44, -0.42, -0.40, -0.38, -0.32, -0.25, -0.16, -0.06, 0.04, 0.23
)
# The same, for judging a whole hand. That also counts two things about how its cards fit together:
# tricks in the other suits that can't be beaten, and cards that are left there once the other
# player has none, if they run out of trumps first
TRUMP_HELD: tuple[float, ...] = (
    0.08, 0.08, 0.08, 0.08, 0.09, 0.10, 0.12, 0.17, 0.24, 0.33, 0.43, 0.54, 0.70
)
SIDE_HELD: tuple[float, ...] = (
    -0.34, -0.34, -0.32, -0.32, -0.30, -0.28, -0.26, -0.21, -0.15, -0.09, -0.06, -0.11, -0.25
)
# fmt: on
WORTH: list[float] = [*TRUMP_WORTH, *SIDE_WORTH, *SIDE_WORTH, *SIDE_WORTH]
HELD: list[float] = [*TRUMP_HELD, *SIDE_HELD, *SIDE_HELD, *SIDE_HELD]
SURE_TRICK: float = 0.37
LONG_CARD: float = 0.30
# How many of them the player who leads can expect with cards as good as the other player's
LEADER_EXPECTS: float = 6.6

# The most guesses to make at the cards the agent can't see, and when to stop making more
GUESSES: int = 60
SECONDS: float = 0.35
# How far a judgement of the last 13 tricks can be out, in tricks. The higher this is, the more a
# likely win by a lot counts for against a likely win by one
DOUBT: float = 2.0


@dataclass(frozen=True)
class Level:
    """How good an agent is: what it remembers, and how hard it thinks. It always knows its own
    hand and what is on the table."""

    # How many of the latest tricks it remembers everything about
    turns: int
    # How many of the highest trumps it never forgets once it has seen them
    trumps: int = 0
    # The same for each of the other suits, so 1 is the aces
    tops: int = 0
    # How many guesses it makes at the cards it can't see. With only a few it often gets them wrong
    guesses: int = GUESSES

    def keeps(self, card: int) -> bool:
        """Whether it remembers a card however long ago it was."""
        return card % SUIT_SIZE >= SUIT_SIZE - (self.trumps if card < SUIT_SIZE else self.tops)


EVERYTHING: Level = Level(turns=26)
# From the easiest agent to beat to the hardest. `whist.html` tells people what each remembers.
# Memory alone makes a small difference, so the first two also think less. Against a simple player
# they win about 3, 4, 6, 6 and 7 games out of 10
LEVELS: tuple[Level, ...] = (
    Level(turns=1, guesses=1),
    Level(turns=3, trumps=3, guesses=4),
    Level(turns=5, trumps=5, tops=1),
    Level(turns=11, trumps=8, tops=2),
    EVERYTHING,
)


@dataclass(frozen=True)
class Seen:
    """Everything that has been in sight for one player."""

    seat: int
    hand: list[str]
    # The card they have to follow, or None if they lead
    led: str | None
    # The face-up card on the pile, or None once the pile has gone
    up: str | None
    trumps: str
    # Every finished trick: who led, the card they led, the reply, and the face-up card it was for
    history: list[tuple[int, str, str, str | None]]
    # How many of the 26 tricks count, from the end
    count: int


def number_of(card: str, trumps: str) -> int:
    """A card's number, with trumps as the first suit."""
    order: str = trumps + SUIT_LETTERS.replace(trumps, "")
    return SUIT_SIZE * order.index(card[-1]) + RANK_NUMBERS[card[:-1]]


def takes(card: int, led: int) -> bool:
    """Whether a reply wins the trick from the card that was led."""
    if card // SUIT_SIZE == led // SUIT_SIZE:
        return card > led
    return card < SUIT_SIZE


def lowest(cards: int) -> int:
    return (cards & -cards).bit_length() - 1


def each(cards: int) -> Iterator[int]:
    while cards:
        yield lowest(cards)
        cards &= cards - 1


# --- working out what the other player holds ---


@dataclass
class Table:
    """The game from the agent's side, worked out from what it remembers."""

    mine: int = 0
    # Cards the other player took from the top of the pile and still has
    theirs: int = 0
    # Cards that could be in the other player's hand or in the pile. Ones that have gone are here
    # too if the agent has forgotten them
    unseen: int = 0
    # How many of the unseen cards the other player holds, and how many are face down in the pile
    unknown: int = 0
    face_down: int = 0
    # The most of those that can be from each suit. A player who couldn't follow a suit had none
    # of it then, so any they have now they drew since
    most: list[int] = field(default_factory=lambda: [HAND_SIZE] * 4)
    up: int | None = None
    led: int | None = None
    # Tricks that count which the agent has won so far
    won: int = 0


def work_out(seen: Seen, level: Level = EVERYTHING) -> Table:
    table = Table()
    table.mine = sum(1 << number_of(card, seen.trumps) for card in seen.hand)
    gone: int = 0
    for index, (leader, first, second, prize) in enumerate(seen.history):
        recent: bool = index >= len(seen.history) - level.turns
        led, reply = number_of(first, seen.trumps), number_of(second, seen.trumps)
        for card in (led, reply):
            if recent or level.keeps(card):
                gone |= 1 << card
        winner: int = 1 - leader if takes(reply, led) else leader
        if winner == seen.seat and index >= 26 - seen.count:
            table.won += 1  # The score is on the screen, so nobody has to remember it
        if recent and leader == seen.seat and led // SUIT_SIZE != reply // SUIT_SIZE:
            table.most[led // SUIT_SIZE] = 0
        if prize is not None:
            card = number_of(prize, seen.trumps)
            if winner == seen.seat:
                table.most = [most + 1 for most in table.most]  # They drew a card nobody saw
            elif recent or level.keeps(card):
                table.theirs |= 1 << card
    table.theirs &= ~gone
    hidden: int = gone | table.mine | table.theirs
    if seen.up is not None:
        table.up = number_of(seen.up, seen.trumps)
        hidden |= 1 << table.up
    holds: int = len(seen.hand)
    if seen.led is not None:
        table.led = number_of(seen.led, seen.trumps)
        hidden |= 1 << table.led
        table.theirs &= ~(1 << table.led)
        holds -= 1
    table.unseen = WHOLE_PACK & ~hidden
    table.unknown = holds - table.theirs.bit_count()
    table.face_down = max(0, 25 - 2 * len(seen.history))
    return table


def guess(table: Table, unseen: list[int], rng: random.Random) -> tuple[int, list[int]]:
    """A hand the other player could have, and an order for the cards face down in the pile."""
    rng.shuffle(unseen)
    room: list[int] = list(table.most)
    hand, wanted, pile = table.theirs, table.unknown, []
    for card in unseen:
        if wanted and room[card // SUIT_SIZE]:
            room[card // SUIT_SIZE] -= 1
            wanted -= 1
            hand |= 1 << card
        else:
            pile.append(card)
    return hand, pile[: table.face_down]  # Any others have gone, and the agent forgot them


# --- playing quickly to the end of the pile ---


def quick_reply(led: int, hand: int, prize: float) -> tuple[int, bool, float]:
    """A sensible reply to a card, whether it wins, and what the trick is worth to the player who
    makes it. `prize` is what winning gains them, and losing costs them."""
    following: int = hand & SUIT_BITS[led // SUIT_SIZE]
    if following:
        low: int = lowest(following)
        if low > led:
            return low, True, prize - WORTH[low]
        higher: int = following >> (led + 1)
        if higher:
            winner: int = lowest(higher) + led + 1
            if prize - WORTH[winner] > -prize - WORTH[low]:
                return winner, True, prize - WORTH[winner]
        return low, False, -prize - WORTH[low]

    worst, cheapest = 99.0, -1
    for bits in SUIT_BITS[1:]:
        if hand & bits:
            card: int = lowest(hand & bits)
            if WORTH[card] < worst:
                worst, cheapest = WORTH[card], card
    trumps: int = hand & TRUMP_BITS
    if trumps:
        card = lowest(trumps)
        if cheapest < 0 or prize - WORTH[card] > -prize - worst:
            return card, True, prize - WORTH[card]
    return cheapest, False, -prize - worst


def quick_lead(hand: int, other: int, prize: float) -> tuple[int, int, bool]:
    """A sensible card to lead, the reply to it, and whether the reply wins."""
    best, chosen = -99.0, (-1, -1, False)
    for bits in SUIT_BITS:
        held: int = hand & bits
        if not held:
            continue
        low, high = lowest(held), held.bit_length() - 1
        for card in (low, high) if low != high else (low,):
            reply, wins, gain = quick_reply(card, other, prize)
            if -gain - WORTH[card] > best:
                best, chosen = -gain - WORTH[card], (card, reply, wins)
    return chosen


def play_out(
    hands: list[int], leader: int, first: int | None, up: int, pile: list[int], bonus: float
) -> tuple[list[int], int, int]:
    """Play on until the pile has gone. `first` is the card the leader has already chosen, if they
    have. `bonus` is what winning a trick is worth in itself. Returns both hands, who leads next,
    and how many tricks player 0 won."""
    left: float = sum(WORTH[card] for card in pile)
    cards: list[int] = [*pile, up]
    won: int = 0
    while cards:
        up, down = cards.pop(), cards.pop()
        prize: float = WORTH[up] - left / (len(cards) + 1) + bonus
        left -= WORTH[down] + (WORTH[cards[-1]] if cards else 0)
        if first is None:
            card, reply, wins = quick_lead(hands[leader], hands[1 - leader], prize)
        else:
            card, first = first, None
            reply, wins, _ = quick_reply(card, hands[1 - leader], prize)
        hands[leader] ^= 1 << card
        hands[1 - leader] ^= 1 << reply
        if wins:
            leader = 1 - leader
        won += leader == 0
        hands[leader] |= 1 << up
        hands[1 - leader] |= 1 << down
    return hands, leader, won


def standing(mine: int, theirs: int) -> float:
    """How good a hand is for the second half against another."""
    total: float = 0.0
    for bits in SUIT_BITS:
        cards: int = mine & bits
        while cards:
            total += HELD[(cards & -cards).bit_length() - 1]
            cards &= cards - 1
    more_trumps: bool = (mine & TRUMP_BITS).bit_count() > (theirs & TRUMP_BITS).bit_count()
    for bits in SUIT_BITS[1:]:
        cards, against = mine & bits, theirs & bits
        if cards > against:  # The top card of the suit
            length: int = against.bit_count()
            total += SURE_TRICK * min((cards >> against.bit_length()).bit_count(), length)
            if more_trumps:
                total += LONG_CARD * max(0, cards.bit_count() - length)
    return total


def judge(hands: list[int], leader: int) -> float:
    """About how many of the last 13 tricks player 0 will win."""
    edge: float = standing(hands[0], hands[1]) - standing(hands[1], hands[0])
    return edge + (LEADER_EXPECTS if leader == 0 else HAND_SIZE - LEADER_EXPECTS)


def distinct(options: list[int], table: Table) -> list[int]:
    """The cards worth telling apart. With nothing left between two of its cards the agent only
    looks at the lower one."""
    left: int = table.mine | table.theirs | table.unseen
    for card in (table.up, table.led):
        left |= 0 if card is None else 1 << card
    chosen: list[int] = []
    for card in options:
        below: int = left & SUIT_BITS[card // SUIT_SIZE] & ((1 << card) - 1)
        if not below or not table.mine >> (below.bit_length() - 1) & 1:
            chosen.append(card)
    return chosen


def first_half(
    table: Table, options: list[int], count: int, guesses: int, rng: random.Random
) -> int:
    """The card to play while there is a pile. The agent is player 0."""
    assert table.up is not None
    options = distinct(options, table)
    unseen: list[int] = list(each(table.unseen))
    bonus: float = 0.5 if count > HAND_SIZE else 0.0
    scores: dict[int, float] = dict.fromkeys(options, 0.0)
    until: float = time.monotonic() + SECONDS
    for number in range(guesses):
        if number and time.monotonic() > until:
            break
        theirs, pile = guess(table, unseen, rng)
        for card in options:
            hands: list[int] = [table.mine, theirs]
            if table.led is None:
                hands, leader, won = play_out(hands, 0, card, table.up, pile, bonus)
            else:
                # Finish this trick, then play on
                leader = 0 if takes(card, table.led) else 1
                hands[0] ^= 1 << card
                hands[leader] |= 1 << table.up
                hands[1 - leader] |= 1 << pile[-1]
                won = int(leader == 0)
                if len(pile) > 1:
                    hands, leader, more = play_out(hands, leader, None, pile[-2], pile[:-2], bonus)
                    won += more
            taken: float = judge(hands, leader)
            if count > HAND_SIZE:
                taken += table.won + won
            scores[card] += 1 / (1 + math.exp((count / 2 - taken) / DOUBT))
    return max(options, key=lambda card: (scores[card], -WORTH[card]))


# --- working out the second half exactly ---

# A suit is written as a number whose binary digits are its remaining cards from the highest down,
# after a 1 that marks the start: 1 for each card the leader holds, and 0 for the other player's.
# Only the order of the cards that are left matters, so this treats equal positions as the same.
type State = tuple[int, int, int, int]
# The fewest and most tricks the leader can take from a position, as far as is known
type Known = dict[int, tuple[int, int]]
EMPTY: int = 1


@dataclass(frozen=True, slots=True)
class Suit:
    """What can happen in a suit, from the leader's side."""

    leads: int
    others: int
    # Tricks the leader can take here straight away: if the other player will have no trumps left,
    # and if they will
    sure: int
    safe: int
    # Whether the leader's top cards take away everything the other player has here
    clears: bool
    # Tricks the other player is sure of if this is trumps
    against: int
    # The same suit from the other player's side
    turned: int
    # The suit after the other player throws their lowest card from it
    thrown: int
    # For each card worth leading, the suit after each sensible reply and whether the leader won
    plays: tuple[tuple[tuple[int, bool], ...], ...]


SUITS: dict[int, Suit] = {}


def suit_of(code: int) -> Suit:
    found: Suit | None = SUITS.get(code)
    if found is None:
        found = SUITS[code] = work_out_suit(bin(code)[3:])
    return found


def encode(held: str) -> int:
    return int("1" + held, 2)


def work_out_suit(held: str) -> Suit:
    leads, others = held.count("1"), held.count("0")
    top: int = len(held) - len(held.lstrip("1"))
    lowest_other: int = held.rfind("0")
    plays: list[tuple[tuple[int, bool], ...]] = []
    if others:
        for place, holder in enumerate(held):
            # Cards next to each other are worth the same, so only the lowest of them is tried
            if holder == "0" or held[place + 1 : place + 2] == "1":
                continue
            replies: list[tuple[int, bool]] = []
            above: int = held.rfind("0", 0, place)
            for reply, wins in ((above, False), (lowest_other, True)):
                # The other player either wins as cheaply as they can or plays their lowest
                if reply >= 0 and (reply > place) == wins:
                    first, second = sorted((place, reply))
                    after: str = held[:first] + held[first + 1 : second] + held[second + 1 :]
                    replies.append((encode(after), wins))
            plays.append(tuple(replies))
    return Suit(
        leads=leads,
        others=others,
        sure=leads if top >= others else top,
        safe=min(top, others),
        clears=top >= others,
        against=len(held) - len(held.lstrip("0")),
        turned=encode(held.translate({48: 49, 49: 48})),
        thrown=encode(held[:lowest_other] + held[lowest_other + 1 :]) if others else 0,
        plays=tuple(plays),
    )


def position(leader: int, other: int) -> State:
    """Two hands, as the four suits seen by the player who leads."""
    codes: list[int] = []
    for bits in SUIT_BITS:
        held: str = "".join(
            "1" if leader >> card & 1 else "0"
            for card in reversed(list(each((leader | other) & bits)))
        )
        codes.append(encode(held))
    return codes[0], codes[1], codes[2], codes[3]


def can_take(state: State, left: int, need: int, known: Known) -> bool:
    """Whether the leader can be sure of at least `need` of the tricks left."""
    if need <= 0 or need > left:
        return need <= 0
    trumps, *others = state
    a, b, c = sorted(others)  # The other three suits are all alike
    key: int = ((trumps << 14 | a) << 14 | b) << 14 | c
    t, sides = suit_of(trumps), ((suit_of(a), b, c), (suit_of(b), a, c), (suit_of(c), a, b))
    bounds: tuple[int, int] | None = known.get(key)
    if bounds is None:
        if t.clears:
            fewest: int = t.sure + sum(side.sure for side, _, _ in sides)
        else:
            fewest = t.sure + sum(side.safe for side, _, _ in sides)
        bounds = fewest, max(fewest, left - t.against)
    if need <= bounds[0] or need > bounds[1]:
        return need <= bounds[0]

    can: bool = any(
        all(
            can_take((trumps, after, x, y), left - 1, need - 1, known)
            if won
            else not can_take(turn((trumps, after, x, y)), left - 1, left - need, known)
            for after, won in replies
        )
        for side, x, y in sides
        for replies in side.plays
    )
    can = can or any(
        all(
            can_take((after, a, b, c), left - 1, need - 1, known)
            if won
            else not can_take(turn((after, a, b, c)), left - 1, left - need, known)
            for after, won in replies
        )
        for replies in t.plays
    )
    can = can or any(
        side.leads > 0
        and side.others == 0
        and not (
            t.others and can_take(turn((t.thrown, code >> 1, x, y)), left - 1, left - need, known)
        )
        and throws_do_not_help((trumps, code >> 1, x, y), left - 1, need - 1, known)
        for code, (side, x, y) in zip((a, b, c), sides, strict=True)
    )
    can = can or (
        t.leads > 0
        and t.others == 0
        and throws_do_not_help((trumps >> 1, a, b, c), left - 1, need - 1, known)
    )
    known[key] = (need, bounds[1]) if can else (bounds[0], need - 1)
    return can


def throws_do_not_help(state: State, left: int, need: int, known: Known) -> bool:
    """Whether the leader still can, whatever the other player throws away on a card they can't
    follow. They throw the lowest card of a suit."""
    trumps, a, b, c = state
    return all(
        can_take(after, left, need, known)
        for code, after in (
            (a, (trumps, suit_of(a).thrown, b, c)),
            (b, (trumps, a, suit_of(b).thrown, c)),
            (c, (trumps, a, b, suit_of(c).thrown)),
        )
        if suit_of(code).others
    )


def turn(state: State) -> State:
    trumps, a, b, c = state
    return suit_of(trumps).turned, suit_of(a).turned, suit_of(b).turned, suit_of(c).turned


def most_tricks(state: State, left: int, known: Known) -> int:
    """How many of the tricks left the leader wins if both sides play as well as they can."""
    low, high = 0, left
    while low < high:
        middle: int = (low + high + 1) // 2
        if can_take(state, left, middle, known):
            low = middle
        else:
            high = middle - 1
    return low


def second_half(table: Table, options: list[int], guesses: int, rng: random.Random) -> int:
    """The card that wins most tricks from here, once the pile has gone. Of cards that do equally
    well, it plays the one worth least."""
    unseen: list[int] = list(each(table.unseen))
    # An agent that remembers everything knows the other hand, so it has nothing to guess
    if len(unseen) == table.unknown:
        guesses = 1
    scores: dict[int, int] = dict.fromkeys(options, 0)
    known: Known = {}
    until: float = time.monotonic() + SECONDS
    for number in range(guesses):
        if number and time.monotonic() > until:
            break
        theirs, _ = guess(table, unseen, rng)
        for card, tricks in tricks_from(table, options, theirs, known).items():
            scores[card] += tricks
    return max(options, key=lambda card: (scores[card], -WORTH[card], -card))


def tricks_from(table: Table, options: list[int], theirs: int, known: Known) -> dict[int, int]:
    """How many of the tricks left the agent wins after playing each card, if the other player
    holds `theirs` and both sides play as well as they can."""
    left: int = table.mine.bit_count()

    def after_reply(reply: int, card: int, mine: int, theirs: int, i_lead: bool) -> int:
        """Tricks for the agent from a finished trick on, counting that trick."""
        i_win: bool = takes(reply, card) != i_lead
        state: State = position(mine, theirs) if i_win else position(theirs, mine)
        tricks: int = most_tricks(state, left - 1, known)
        return 1 + tricks if i_win else left - 1 - tricks

    scores: dict[int, int] = {}
    for card in options:
        mine: int = table.mine ^ 1 << card
        if table.led is not None:
            scores[card] = after_reply(card, table.led, mine, theirs, False)
        else:
            following: int = theirs & SUIT_BITS[card // SUIT_SIZE]
            scores[card] = min(
                after_reply(reply, card, mine, theirs ^ 1 << reply, True)
                for reply in each(following or theirs)
            )
    return scores


# --- choosing a card ---


def choose(seen: Seen, legal: list[str], level: Level = EVERYTHING) -> str:
    """The card the agent plays. What it remembers decides that, so the same cards always get the
    same answer."""
    table: Table = work_out(seen, level)
    options: dict[int, str] = {number_of(card, seen.trumps): card for card in legal}
    guesses: int = min(level.guesses, GUESSES)
    rng = random.Random(repr(table))
    if table.up is None:
        return options[second_half(table, list(options), guesses, rng)]
    return options[first_half(table, list(options), seen.count, guesses, rng)]
