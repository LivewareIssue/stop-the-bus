"""Boil a large table of word meanings down to what the Codenames agents need.

    uv run python training/codenames_vectors.py

Every word in GloVe (Stanford, public domain) has 300 numbers, and words used in the same places
have similar ones. This keeps the commonest words, the words in `codenames_words.txt`, and the 100
combinations of numbers that tell them apart best, each rounded to one byte. The result is
`tracker/codenames_vectors.bin`: a line of words, then 100 bytes for each. The agent reads it with
plain Python, so the site does not need numpy.

Only the start of the download is read, because its words are in order of how common they are.
"""

import argparse
import json
import struct
import sys
import urllib.request
import zlib
from pathlib import Path
from typing import Any

import numpy as np

ROOT: Path = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tracker"))

import codenames  # noqa: E402

SOURCE: str = "https://huggingface.co/stanfordnlp/glove/resolve/main/glove.6B.zip"
MEMBER: str = "glove.6B.300d.txt"
WIDTH: int = 300
# Where each number is rounded to a whole one from -127 to 127. Hardly any are far enough out to
# be cut short
SCALE: float = 300.0
# These say how common a word is more than what it means
COMMON_DIRECTIONS: int = 2
# Words that nobody should see an agent react to, matched at the start
LEFT_OUT: tuple[str, ...] = (
    "anal", "anus", "bastard", "bitch", "bollock", "boob", "chink", "cock", "coon", "crap", "cum",
    "cunt", "dick", "dildo", "dyke", "fag", "fuck", "genital", "gook", "incest", "jihad", "kike",
    "masturbat", "molest", "nazi", "negro", "nigg", "orgasm", "paedo", "paki", "pedo", "penis",
    "piss", "porn", "prostitut", "pussy", "rape", "raping", "rapist", "retard", "semen", "sex",
    "shit", "slut", "sodom", "spic", "testic", "tits", "tranny", "turd", "vagina", "wank", "whore",
)  # fmt: skip
ALLOWED: tuple[str, ...] = (
    "analog", "analy", "cockpit", "cocktail", "cockroach", "cocker", "crape", "cumb", "cumulative",
    "dickens", "drape", "grape", "rapeseed", "scrape", "sextet", "sextant", "spice", "spicy",
    "sussex",
)  # fmt: skip


def fetch(first: int, last: int) -> Any:
    headers: dict[str, str] = {"Range": f"bytes={first}-{last}", "User-Agent": "python"}
    return urllib.request.urlopen(urllib.request.Request(SOURCE, headers=headers), timeout=60)


def find_member() -> tuple[int, int]:
    """Where the table starts in the zip, and its size there."""
    with fetch(0, 0) as response:
        size: int = int(response.headers["Content-Range"].split("/")[1])
    tail: bytes = fetch(size - 70_000, size - 1).read()
    place: int = 0
    while (place := tail.find(b"PK\x01\x02", place)) >= 0:
        packed: int = struct.unpack("<I", tail[place + 20 : place + 24])[0]
        length: int = struct.unpack("<H", tail[place + 28 : place + 30])[0]
        start: int = struct.unpack("<I", tail[place + 42 : place + 46])[0]
        if tail[place + 46 : place + 46 + length].decode() == MEMBER:
            head: bytes = fetch(start, start + 29).read()
            return start + 30 + sum(struct.unpack("<HH", head[26:30])), packed
        place += 4
    raise RuntimeError(f"{MEMBER} is not in the download")


def commonest(count: int) -> tuple[list[str], np.ndarray]:
    start, packed = find_member()
    unzip = zlib.decompressobj(-15)
    words: list[str] = []
    rows: list[np.ndarray] = []
    left: bytes = b""
    with fetch(start, start + packed - 1) as response:
        while len(words) < count and (block := response.read(1 << 20)):
            *lines, left = (left + unzip.decompress(block)).split(b"\n")
            for line in lines[: count - len(words)]:
                word, _, numbers = line.partition(b" ")
                row = np.array(numbers.split(), dtype=np.float32)
                if len(row) == WIDTH:
                    words.append(word.decode("utf-8"))
                    rows.append(row)
    return words, np.stack(rows)


def unit(rows: np.ndarray) -> np.ndarray:
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def boil_down(rows: np.ndarray, size: int) -> np.ndarray:
    rows = unit(rows)
    rows = rows - rows.mean(axis=0)
    _, directions = np.linalg.eigh(rows.T @ rows)
    directions = directions[:, ::-1]  # The ones that vary most first
    common = directions[:, :COMMON_DIRECTIONS]
    rows = rows - rows @ common @ common.T
    return unit(rows @ directions[:, COMMON_DIRECTIONS : COMMON_DIRECTIONS + size])


def keep(word: str) -> bool:
    if not (word.isascii() and word.isalpha()):
        return False
    return not word.startswith(LEFT_OUT) or word.startswith(ALLOWED)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--read", type=int, default=60_000, help="how many words to look through")
    parser.add_argument("--common", type=int, default=30_000, help="how many of them to keep")
    parser.add_argument("--size", type=int, default=100, help="how many numbers for each word")
    options = parser.parse_args()

    words, rows = commonest(options.read)
    place: dict[str, int] = {word: index for index, word in enumerate(words)}
    needed: set[str] = {word.lower() for pack in codenames.WORDS.values() for word in pack}
    missing: list[str] = sorted(needed - place.keys())
    if missing:
        raise SystemExit(f"Not in the table: {' '.join(missing)}")

    wanted: list[str] = [w for i, w in enumerate(words) if keep(w) and i < options.common]
    wanted += sorted(needed - set(wanted))
    small = boil_down(rows[[place[word] for word in wanted]], options.size)
    numbers = np.clip(np.rint(small * SCALE), -127, 127).astype(np.int8)

    output: Path = ROOT / "tracker" / "codenames_vectors.bin"
    output.write_bytes(json.dumps(" ".join(wanted)).encode() + b"\n" + numbers.tobytes())
    print(f"{len(wanted)} words, {output.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
