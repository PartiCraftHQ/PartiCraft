"""Regression coverage for the offline OAuth page and desktop icon formats."""

import base64
from io import BytesIO
from pathlib import Path
import re
import struct
import subprocess
import sys
from xml.etree import ElementTree

from PIL import Image
import pytest

from particraft_agent._brand import FAVICON_SVG
from particraft_agent.codex_subscription import _render_callback_html


@pytest.mark.parametrize("ok", [True, False])
def test_offline_vector_branding(ok):
    page = _render_callback_html(ok=ok, headline_en="Callback").decode()
    light, dark = page.split("@media (prefers-color-scheme: dark)")
    assert "--logo-ink: #212D39" in light and "--logo-blue: #126AF0" in light
    assert "--logo-ink: #F2F5FA" in dark and "--logo-blue: #267BFF" in dark
    assert "invert(" not in page and "brightness(" not in page
    logo = ElementTree.fromstring(re.search(r"<svg .*?</svg>", page).group())
    assert logo.get("viewBox") == "0 0 1485 381"
    assert [path.get("fill") for path in logo] == ["var(--logo-ink)", "var(--logo-blue)", "var(--logo-ink)"]
    assert all(path.tag.endswith("}path") and "C" in path.get("d") for path in logo)
    icon = re.search(r'<link rel="icon" type="image/svg\+xml" href="data:image/svg\+xml;base64,([^"]+)"', page)
    assert base64.b64decode(icon.group(1), validate=True) == FAVICON_SVG
    assert_sticker(FAVICON_SVG)


def assert_sticker(data):
    icon = ElementTree.fromstring(data)
    assert icon.get("viewBox") == "-11 -19 420 420"
    rim, main, blue = icon
    assert all(path.tag.endswith("}path") and "C" in path.get("d") for path in icon)
    assert rim.get("stroke") == "white" and rim.get("stroke-linejoin") == "round"
    assert main.get("fill") == "#212D39" and blue.get("fill") == "#126AF0"
    assert rim.get("d") == main.get("d") + blue.get("d")


def test_export_brand_icons(tmp_path):
    script = Path(__file__).resolve().parents[3] / "scripts/export-brand-icons.py"
    output = tmp_path / "brand icons"
    subprocess.run([sys.executable, str(script), "--output-root", str(output)], cwd=tmp_path, check=True)
    data = (output / "particraft.ico").read_bytes()
    assert data == (output / "icon.ico").read_bytes() == (output / "tianix.ico").read_bytes()
    assert struct.unpack_from("<HHH", data) == (0, 1, 7)
    for i, n in enumerate((16, 24, 32, 48, 64, 128, 256)):
        w, h, _, _, _, depth, length, offset = struct.unpack_from("<4B2H2I", data, 6 + i * 16)
        assert (w or 256, h or 256, depth) == (n, n, 32)
        raw = data[offset:offset + length]
        assert raw.startswith(b"\x89PNG\r\n\x1a\n")
        with Image.open(BytesIO(raw)) as frame, Image.open(output / f"particraft-{n}.png") as png:
            assert frame.mode == "RGBA" and frame.size == (n, n)
            assert frame.tobytes() == png.tobytes()
            assert all(frame.getpixel((x, y))[3] == 0 for x in (0, n - 1) for y in (0, n - 1))
            pixels = list(frame.getdata())
            assert (33, 45, 57, 255) in pixels and (18, 106, 240, 255) in pixels
            assert sum(min(r, g, b) > 210 and a > 60 for r, g, b, a in pixels) > 2 * n
            # Integrate white coverage above the blue wing using the red channel.
            if n <= 32:
                column = [frame.getpixel((n // 2, y)) for y in range(n // 5)]
                thickness = sum((r - 18) / (255 - 18) * a / 255 for r, _, _, a in column)
                assert abs(thickness - {16: 0.70, 24: 0.80, 32: 0.95}[n]) < 0.08

    for name in ("iconTemplate", "iconTemplateUpdate"):
        for suffix, n in (("", 32), ("@2x", 64)):
            with Image.open(output / f"{name}{suffix}.png") as tray:
                assert tray.size == (n, n)
    for name, n in (("icon.icns", 1024), ("setup.gif", 256), ("particraft-512.png", 512)):
        with Image.open(output / name) as image:
            assert image.size == (n, n)
            image.load()
    for name in ("icon.svg", "particraft.svg", "tianix.svg", "glyph.svg"):
        assert_sticker((output / name).read_bytes())
