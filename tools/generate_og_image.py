"""Generate assets/og-image.png for social share previews (offline, no network calls).

Run with: py tools/generate_og_image.py
"""
import os

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1200, 630
BG = "#0d0d0d"
WHITE = "#ececec"
BLUE = "#4f8ef7"
MUTED = "#9a9aa5"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(REPO_ROOT, "assets", "og-image.png")
FONTS_DIR = r"C:\Windows\Fonts"


def load_font(name, size):
    return ImageFont.truetype(os.path.join(FONTS_DIR, name), size)


def main():
    img = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(img)

    wordmark_font = load_font("segoeuib.ttf", 92)
    tagline_font = load_font("segoeui.ttf", 32)

    neet = "NEET"
    ai = "-AI"
    neet_w = draw.textlength(neet, font=wordmark_font)
    ai_w = draw.textlength(ai, font=wordmark_font)
    total_w = neet_w + ai_w

    wordmark_bbox = draw.textbbox((0, 0), neet + ai, font=wordmark_font)
    tagline = "NCERT-grounded doubt solving for NEET"
    tagline_bbox = draw.textbbox((0, 0), tagline, font=tagline_font)

    gap = 34
    wordmark_h = wordmark_bbox[3] - wordmark_bbox[1]
    tagline_h = tagline_bbox[3] - tagline_bbox[1]
    block_h = wordmark_h + gap + tagline_h

    wordmark_y = (HEIGHT - block_h) / 2 - wordmark_bbox[1]
    tagline_y = wordmark_y + wordmark_bbox[1] + wordmark_h + gap - tagline_bbox[1]

    start_x = (WIDTH - total_w) / 2
    draw.text((start_x, wordmark_y), neet, font=wordmark_font, fill=WHITE)
    draw.text((start_x + neet_w, wordmark_y), ai, font=wordmark_font, fill=BLUE)

    tagline_w = draw.textlength(tagline, font=tagline_font)
    draw.text(((WIDTH - tagline_w) / 2, tagline_y), tagline, font=tagline_font, fill=MUTED)

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    img.save(OUT_PATH, format="PNG", optimize=True)

    size_kb = os.path.getsize(OUT_PATH) / 1024
    print(f"Wrote {OUT_PATH} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
