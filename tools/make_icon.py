"""Draw Brackfast's icon (assets/logo.svg's shapes) at every size it is needed:

	uv run --no-project --with pillow tools/make_icon.py

-> assets/brackfast.ico (the icon file; the window's icon is icon_data.py), assets/logo-256.png, and brackfast_orders/icon_data.py:
the window icon's pixels (RGBA, zlib + base64), so the running program needs neither an image file nor Pillow.
Drawn 4x larger, then scaled down (smooth edges). Run again after changing the logo.
"""
from __future__ import annotations

import base64
import zlib
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
DARK, BLUE, GREEN = "#0C0E15", "#3B6EF5", "#22AB94"          # tile, brackets, candle (take profit teal)
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]
WINDOW_SIZES = [16, 32, 48, 64, 128]          # glfwSetWindowIcon: the system picks the best fit


def draw(size: int) -> Image.Image:
	"""The logo at ``size`` px: the SVG's 256-unit drawing, drawn 4x and scaled down."""
	big = size * 4
	s = big / 256
	img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
	d = ImageDraw.Draw(img)
	d.rounded_rectangle((0, 0, big - 1, big - 1), radius=52 * s, fill=DARK)              # the dark tile

	def stroke(points: list[tuple[float, float]], width: float, color: str) -> None:
		pts = [(x * s, y * s) for x, y in points]
		d.line(pts, fill=color, width=round(width * s), joint="curve")
		r = width * s / 2
		for x, y in (pts[0], pts[-1]):                  # round line caps
			d.ellipse((x - r, y - r, x + r, y + r), fill=color)

	stroke([(88, 36), (42, 36), (42, 220), (88, 220)], 34, BLUE)                        # [
	stroke([(168, 36), (214, 36), (214, 220), (168, 220)], 34, BLUE)                    # ]
	stroke([(128, 50), (128, 206)], 18, GREEN)                                          # the candle's wick
	d.rounded_rectangle((98 * s, 82 * s, 158 * s, 174 * s), radius=8 * s, fill=GREEN)   # and body
	return img.resize((size, size), Image.LANCZOS)


def main() -> None:
	assets = ROOT / "assets"
	images = {n: draw(n) for n in sorted(set(ICO_SIZES + WINDOW_SIZES))}
	images[256].save(assets / "brackfast.ico", sizes=[(n, n) for n in ICO_SIZES],
		append_images=[images[n] for n in ICO_SIZES if n != 256])
	images[256].save(assets / "logo-256.png")
	lines = ['"""Brackfast\'s window icon: (size, RGBA pixels zlib-compressed, base64), made by tools/make_icon.py from',
		'the logo (assets/logo.svg). Do not edit: run the tool."""', "", "ICONS = ["]
	for n in WINDOW_SIZES:
		data = base64.b64encode(zlib.compress(images[n].tobytes(), 9)).decode()
		chunks = [data[i:i + 100] for i in range(0, len(data), 100)]
		lines.append(f"\t({n}, (")
		lines += [f'\t\t"{c}"' for c in chunks]
		lines.append("\t)),")
	lines.append("]")
	(ROOT / "brackfast_orders" / "icon_data.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
	print("assets/brackfast.ico, assets/logo-256.png, brackfast_orders/icon_data.py")


if __name__ == "__main__":
	main()
