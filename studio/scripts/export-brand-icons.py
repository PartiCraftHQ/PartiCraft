"""Export PartiCraft desktop artwork using Pillow. Pass --output-root for a flat staging directory."""

import argparse
from pathlib import Path
import sys

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/particraft-agent/src"))
from particraft_agent import _brand as brand

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
PNG_SIZES = (*ICO_SIZES, 512)
# Small icons need an optical correction instead of downsampling the large rim.
RIM_PX = {16: 0.70, 24: 0.80, 32: 0.95}


def flatten(contour, scale):
    """Sample each cubic at subpixel accuracy on the supersampled canvas."""
    left, top, _, _ = brand.ICON_VIEWBOX
    x, y = contour[0]
    points = [(x, y)]
    for ax, ay, bx, by, cx, cy in contour[1:]:
        for step in range(1, 65):
            t = step / 64
            u = 1 - t
            points.append((
                u**3*x + 3*u*u*t*ax + 3*u*t*t*bx + t**3*cx,
                u**3*y + 3*u*u*t*ay + 3*u*t*t*by + t**3*cy,
            ))
        x, y = cx, cy
    return [(round((x - left) * scale), round((y - top) * scale)) for x, y in points]


def render(size):
    # Construct the white union first so no stroke crosses the two-tone seam.
    samples = max(4, 1024 // size)
    side = size * samples
    scale = side / brand.ICON_VIEWBOX[2]
    rim = RIM_PX.get(size, brand.RIM * size / brand.ICON_VIEWBOX[2])
    image = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(image)
    paths = [flatten(curve, scale) for curve in (brand.MAIN, brand.REAR, brand.BLUE)]
    for points in paths:
        draw.line([points[-1], *points, points[0], points[1]], fill="white",
                  width=round(2 * rim * samples), joint="curve")
    for points, color in zip(paths, (brand.INK, brand.INK, brand.ACCENT)):
        draw.polygon(points, fill=color)
    # Coverage averaging in premultiplied alpha avoids dark halos and ringing.
    return image.convert("RGBa").resize((size, size), Image.Resampling.BOX).convert("RGBA")


def export(assets, images):
    assets.mkdir(parents=True, exist_ok=True)
    images.mkdir(parents=True, exist_ok=True)
    frames = {size: render(size) for size in PNG_SIZES}
    for size, frame in frames.items():
        frame.save(assets / f"particraft-{size}.png")
        frame.save(assets / f"tianix-{size}.png")

    # Explicit frames preserve the size-specific rims in both containers.
    ico = assets / "particraft.ico"
    frames[256].save(ico, sizes=[(n, n) for n in ICO_SIZES],
                     append_images=[frames[n] for n in ICO_SIZES[:-1]])
    for path in (assets / "tianix.ico", images / "icon.ico", images / "particraft.ico"):
        if path != ico:
            path.write_bytes(ico.read_bytes())
    render(1024).save(images / "icon.icns", append_images=list(frames.values()))

    for name, size in (("icon", 256), ("icon-preview", 256), ("icon@2x", 512), ("icon-512", 512),
                       ("iconTemplate", 32), ("iconTemplate@2x", 64),
                       ("iconTemplateUpdate", 32), ("iconTemplateUpdate@2x", 64)):
        frames[size].save(images / f"{name}.png")
    for path in (assets / "particraft.svg", assets / "tianix.svg", images / "icon.svg", images / "glyph.svg"):
        path.write_text(brand.sticker_svg(), encoding="ascii")

    # GIF has no partial alpha. Composite on the installer's white background.
    setup = Image.new("RGB", (256, 256), "white")
    setup.paste(frames[256], mask=frames[256].getchannel("A"))
    setup.save(assets / "setup.gif")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, help="Write all files here without updating repository assets")
    args = parser.parse_args()
    export(args.output_root or ROOT / "assets/branding",
           args.output_root or ROOT / "apps/studio/src/images")


if __name__ == "__main__":
    main()
