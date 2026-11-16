"""Derive the dark-UI logo and icons from the black-and-grey-on-white wordmark.

    ../backend/.venv/bin/python scripts/derive_logo.py "../../Risk Node.png"      # from frontend/

"Risk" is black and "Node." grey in the source. Each tone becomes light ink on transparency,
keeping the two-tone design: alpha follows the source's darkness, so the anti-aliased edges
survive. The icons use the "Rí" monogram from the wordmark, because the whole word is
unreadable at favicon sizes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

PUBLIC = Path(__file__).resolve().parents[1] / "public"
BACKGROUND = 245                 # lighter than this is paper (the source paper is 254/255, not pure white)
LEFT_INK, RIGHT_INK = 0, 115     # the darkest value of each word in the source
LEFT_RGB, RIGHT_RGB = (0xF2, 0xF0, 0xEB), (0x8B, 0x90, 0x99)
CANVAS = (0x0B, 0x0D, 0x10)
PAD = 0.04


def runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """[start, end) column runs where any pixel is ink."""
    cols = mask.any(axis=0)
    out, start = [], None
    for x, ink in enumerate(cols):
        if ink and start is None:
            start = x
        elif not ink and start is not None:
            out.append((start, x))
            start = None
    if start is not None:
        out.append((start, len(cols)))
    return out


def tone(lum: np.ndarray, ink: int, rgb: tuple[int, int, int]) -> np.ndarray:
    alpha = np.clip((BACKGROUND - lum) / (BACKGROUND - ink), 0, 1)
    out = np.zeros((*lum.shape, 4), dtype=np.uint8)
    out[..., :3] = rgb
    out[..., 3] = (alpha * 255).round().astype(np.uint8)
    return out


def main(source: str) -> None:
    lum = np.asarray(Image.open(source).convert("L"), dtype=np.float32)
    mask = lum < BACKGROUND
    ys, xs = np.nonzero(mask)
    top, bottom, left, right = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    lum, mask = lum[top:bottom, left:right], mask[top:bottom, left:right]

    letters = runs(mask)
    gaps = [(letters[i + 1][0] - letters[i][1], i) for i in range(len(letters) - 1)]
    split = letters[max(gaps)[1]][1] + max(gaps)[0] // 2          # middle of the word space

    rgba = np.concatenate([tone(lum[:, :split], LEFT_INK, LEFT_RGB), tone(lum[:, split:], RIGHT_INK, RIGHT_RGB)], axis=1)
    wordmark = Image.fromarray(rgba, "RGBA")
    pad = int(wordmark.width * PAD)
    padded = Image.new("RGBA", (wordmark.width + 2 * pad, wordmark.height + 2 * pad), (0, 0, 0, 0))
    padded.paste(wordmark, (pad, pad))
    for width, name in ((600, "logo.png"), (1200, "logo@2x.png")):
        padded.resize((width, round(padded.height * width / padded.width)), Image.LANCZOS).save(PUBLIC / name, optimize=True)

    # Monogram: the first two letters ("R" and the accented "i").
    mono = wordmark.crop((letters[0][0], 0, letters[1][1], wordmark.height))
    for size, name in ((512, "icon.png"), (180, "apple-touch-icon.png")):
        tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        square = Image.new("RGBA", (size, size), (*CANVAS, 255))
        radius = Image.new("L", (size, size), 0)
        from PIL import ImageDraw

        ImageDraw.Draw(radius).rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 5, fill=255)
        tile.paste(square, (0, 0), radius)
        inner = int(size * 0.62)
        scale = inner / max(mono.width, mono.height)
        glyph = mono.resize((max(1, round(mono.width * scale)), max(1, round(mono.height * scale))), Image.LANCZOS)
        tile.alpha_composite(glyph, ((size - glyph.width) // 2, (size - glyph.height) // 2))
        tile.save(PUBLIC / name, optimize=True)
    Image.open(PUBLIC / "icon.png").save(PUBLIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    print(f"letters={len(letters)} split={split} wordmark={padded.size} monogram={mono.size}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parents[3] / "Risk Node.png"))
