"""Builds services/claim_card.bin, the letters and the blank card that
services/claim_card.py assembles each shared claim's picture from.

Run by hand when the card's design changes; the server never runs it, so the
server needs no drawing library. Needs Pillow here, and the Inter Bold font
(SIL Open Font License; the license is kept next to the output).

    python -m tools.build_claim_card <Inter-Bold.ttf> <white logo.png>
"""
import json
import pathlib
import struct
import sys
import unicodedata
import zlib

W, H, BAND = 1200, 630, 220
SIZES = (96, 75, 60, 48, 40)
GREYS, TINTS = 32, 32                      # levels of edge smoothing
BLACK, WHITE, GREEN, RED = (17, 17, 17), (255, 255, 255), (18, 183, 106), (240, 50, 44)
OUT = pathlib.Path(__file__).resolve().parent.parent / "services" / "claim_card.bin"


def _blend(a, b, n):
    return [tuple(round(a[c] + (b[c] - a[c]) * i / (n - 1)) for c in range(3)) for i in range(n)]


def main(font_path: str, logo_path: str) -> None:
    from PIL import Image, ImageDraw, ImageFont

    # One byte per pixel: 0-31 black to white, 32-63 green to white, 64-95 red to white.
    palette = _blend(BLACK, WHITE, GREYS) + _blend(GREEN, WHITE, TINTS) + _blend(RED, WHITE, TINTS)

    ink = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(ink)
    logo = Image.open(logo_path).convert("RGBA").getchannel("A")
    logo = logo.crop(logo.getbbox())
    logo = logo.resize((round(logo.width * 66 / logo.height), 66), Image.LANCZOS)
    ink.paste(logo, (60, 44))
    draw.text((60 + logo.width + 16, 78), "Mirador", font=ImageFont.truetype(font_path, 46), fill=255, anchor="lm")
    big = ImageFont.truetype(font_path, 104)
    for x, word in ((W // 4, "TRUE"), (W * 3 // 4, "FALSE")):
        draw.text((x, H - BAND // 2), word, font=big, fill=255, anchor="mm")
    px = bytearray(round(v * (GREYS - 1) / 255) for v in ink.tobytes())
    for y in range(H - BAND, H):
        for x in range(W):
            px[y * W + x] += GREYS if x < W // 2 else GREYS + TINTS

    from fontTools.ttLib import TTFont
    chars = [chr(c) for c in sorted(TTFont(font_path).getBestCmap())
             if c >= 32 and unicodedata.category(chr(c))[0] not in "CM"]
    blob, sizes = bytearray(), {}
    for size in SIZES:
        font = ImageFont.truetype(font_path, size)
        glyphs = {}
        for ch in chars:
            x0, y0, x1, y1 = font.getbbox(ch, anchor="ls")       # from the baseline
            x0, y0, x1, y1 = int(x0) - 1, int(y0) - 1, int(x1) + 2, int(y1) + 2
            w, h = (x1 - x0, y1 - y0) if ch.strip() else (0, 0)
            glyphs[ch] = [w, h, x0, y0, round(font.getlength(ch), 2), len(blob)]
            if w:
                g = Image.new("L", (w, h), 0)
                ImageDraw.Draw(g).text((-x0, -y0), ch, font=font, fill=255, anchor="ls")
                blob += bytes(round(v * (GREYS - 1) / 255) for v in g.tobytes())
        sizes[size] = glyphs
    head = json.dumps({"width": W, "height": H, "band": BAND, "palette": palette, "sizes": sizes},
                      ensure_ascii=False).encode()
    OUT.write_bytes(zlib.compress(struct.pack(">I", len(head)) + head + bytes(px) + bytes(blob), 9))
    print(OUT, OUT.stat().st_size, "bytes,", len(chars), "characters")


if __name__ == "__main__":
    main(*sys.argv[1:3])
