"""
Makes every icon ELIOR Studio needs from ONE file: assets/logo.png

  - Put your own logo at assets/logo.png (a square PNG, 1024x1024 or larger, transparent background is fine)
  - Run this script (the build does it for you automatically)
  - It writes assets/elior.png (used by the web pages) and assets/elior.ico (the app's icon)

If assets/logo.png does not exist yet, a simple ELIOR mark is drawn and saved there as a placeholder.
"""
import os
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")


def placeholder(size=1024):
    k = 4                                   # draw big, then shrink, for smooth edges
    s = size * k
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.22), fill=(15, 17, 21, 255))
    c = s // 2
    r = int(s * 0.26)
    d.ellipse((c - r, c - r, c + r, c + r), outline=(255, 255, 255, 255), width=int(s * 0.055))
    r2 = int(s * 0.105)
    d.ellipse((c - r2, c - r2, c + r2, c + r2), fill=(255, 59, 48, 255))
    return img.resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(ASSETS, exist_ok=True)
    path = os.path.join(ASSETS, "logo.png")
    if os.path.exists(path):
        img = Image.open(path).convert("RGBA")
    else:
        img = placeholder()
        img.save(path)
        print("No logo found, drew a placeholder at", path)
    side = max(img.size)                    # centre on a square canvas so nothing is stretched
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    square.resize((256, 256), Image.LANCZOS).save(os.path.join(ASSETS, "elior.png"))
    square.save(os.path.join(ASSETS, "elior.ico"),
                sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("Icons written to", ASSETS)


if __name__ == "__main__":
    main()
