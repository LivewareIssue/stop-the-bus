"""Boil a large table of word meanings down to what the Codenames agents need.

    uv run python training/codenames_vectors.py

Every word in GloVe (Stanford, public domain) has 300 numbers, and words used in the same places
have similar ones. This keeps the commonest words, and the 120 combinations of numbers that tell
them apart best, each rounded to one of 15 steps. The result is `tracker/codenames_vectors.bin`: a
line of words, then 60 bytes for each, with two numbers to a byte. The agent reads it with plain
Python, so the site does not need numpy.

Only the start of the download is read, because its words are in order of how common they are.
"""

import argparse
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
# Each number is rounded to a step from -7 to 7. Hardly any are far enough out to be cut short
STEP: float = 0.04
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
    parser.add_argument("--read", type=int, default=100_000, help="how many words to look through")
    parser.add_argument("--size", type=int, default=120, help="how many numbers for each word")
    options = parser.parse_args()

    words, rows = commonest(options.read)
    kept: list[int] = [index for index, word in enumerate(words) if keep(word)]
    names: list[str] = [words[index] for index in kept]
    needed: set[str] = set(" ".join(codenames.ORIGINAL["words"]).lower().split())
    missing: list[str] = sorted((needed | set(codenames.AGENT_CLUES)) - set(names))
    if missing:
        raise SystemExit(f"Not in the table: {' '.join(missing)}")

    small = boil_down(rows[kept], options.size)
    steps = (np.clip(np.rint(small / STEP), -7, 7) + 8).astype(np.uint8)
    numbers = steps[:, 0::2] << 4 | steps[:, 1::2]

    output: Path = ROOT / "tracker" / "codenames_vectors.bin"
    output.write_bytes(" ".join(names).encode() + b"\n" + numbers.tobytes())
    print(f"{len(names)} words, {output.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
