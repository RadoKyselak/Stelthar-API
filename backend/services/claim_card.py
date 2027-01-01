"""The picture for a shared claim: the claim, TRUE and FALSE, and no answer.

A link preview is a fixed picture at an address, so every claim needs its own.
It is put together from letters drawn ahead of time (claim_card.bin, built by
tools/build_claim_card.py) and written with the standard library: no drawing
package on the server, and a few milliseconds a picture.

A claim is never cut short to fit. Losing its end can turn it into a
different claim ("... but only in Ohio"), and this picture asks whether it is
true. One that will not fit, or that uses a letter the font lacks, has no
picture of its own (`fits` is False) and its page uses another.
"""
import functools
import json
import pathlib
import struct
import unicodedata
import zlib
from typing import List, NamedTuple, Optional, Tuple

_FILE = pathlib.Path(__file__).with_suffix(".bin")
LEFT, RIGHT, TOP, GAP = 60, 60, 146, 18       # the space the claim may use
LINE = 1.1


class _Kit(NamedTuple):
    width: int
    height: int
    band: int
    palette: bytes
    blank: bytes
    sizes: dict          # size -> character -> [w, h, x, y, advance, offset]
    letters: bytes


@functools.lru_cache(maxsize=1)
def _kit() -> _Kit:
    raw = zlib.decompress(_FILE.read_bytes())
    n = struct.unpack(">I", raw[:4])[0]
    head = json.loads(raw[4:4 + n])
    area = head["width"] * head["height"]
    return _Kit(head["width"], head["height"], head["band"],
                bytes(v for rgb in head["palette"] for v in rgb), raw[4 + n:4 + n + area],
                {int(k): v for k, v in head["sizes"].items()}, raw[4 + n + area:])


def _spell(text: str) -> Optional[str]:
    """The text in letters the font has (š as s), or None if it cannot be."""
    have = next(iter(_kit().sizes.values()))
    out = []
    for ch in " ".join(text.split()):
        if ch not in have:
            ch = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
            if not ch or any(c not in have for c in ch):
                return None
        out.append(ch)
    return "".join(out)


def _wrap(words: List[str], glyphs: dict, room: float) -> Optional[List[str]]:
    lines, line = [], ""
    for word in words:
        longer = f"{line} {word}".strip()
        if sum(glyphs[c][4] for c in longer) <= room:
            line = longer
            continue
        if not line or sum(glyphs[c][4] for c in word) > room:
            return None
        lines.append(line)
        line = word
    return lines + [line]


@functools.lru_cache(maxsize=256)
def _layout(claim: str) -> Optional[Tuple[int, Tuple[str, ...]]]:
    """The largest size the whole claim fits at, and its lines."""
    text = _spell(f"“{claim.strip().strip('“”\"')}”")
    if not text or len(text) < 3:
        return None
    kit = _kit()
    tall = kit.height - kit.band - TOP - GAP
    for size in sorted(kit.sizes, reverse=True):
        lines = _wrap(text.split(" "), kit.sizes[size], kit.width - LEFT - RIGHT)
        if lines and len(lines) * size * LINE <= tall:
            return size, tuple(lines)
    return None


def fits(claim: str) -> bool:
    return _layout(claim) is not None


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def draw(claim: str) -> Optional[bytes]:
    """The claim's picture as a PNG, or None if the claim does not fit."""
    found = _layout(claim)
    if not found:
        return None
    size, lines = found
    kit = _kit()
    glyphs, width = kit.sizes[size], kit.width
    px = bytearray(kit.blank)
    step = size * LINE
    tall = kit.height - kit.band - TOP - GAP
    base = TOP + (tall - step * len(lines)) / 2 + size * .87
    for i, line in enumerate(lines):
        x, y = float(LEFT), round(base + i * step)
        for ch in line:
            w, h, dx, dy, advance, at = glyphs[ch]
            left = round(x) + dx
            for row in range(h):
                start = (y + dy + row) * width + left
                src = kit.letters[at + row * w:at + row * w + w]
                under = px[start:start + w]
                # Neighbours can overlap by a pixel: keep the brighter.
                px[start:start + w] = bytes(map(max, src, under)) if any(under) else src
            x += advance
    rows = b"".join(b"\0" + px[r * width:(r + 1) * width] for r in range(kit.height))
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, kit.height, 8, 3, 0, 0, 0))
            + _chunk(b"PLTE", kit.palette) + _chunk(b"IDAT", zlib.compress(rows, 6)) + _chunk(b"IEND", b""))
