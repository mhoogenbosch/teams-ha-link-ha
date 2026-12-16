#!/usr/bin/env python3
"""Render the brand images in custom_components/teams_ha_link/brand/.

Source: the app's SVGs (mhoogenbosch/teams-ha-link, assets/icon/app.svg and
assets/logo/logo.svg). Needs rsvg-convert (librsvg2-bin), the Inter font, Pillow and
oxipng. Run from the repository root:

    python3 scripts/render_brand.py <path to the teams-ha-link checkout>

The PNGs are committed; Home Assistant does not need these tools.
Rules (Home Assistant brand images): trimmed, transparent, lossless optimised PNG;
icon 256 and 512 px; logo with its shortest side 256 (1x) and 512 (2x) px. The logo's
dark text is unreadable on a dark background, so there are dark_logo variants too.
"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

from PIL import Image

OUT = Path("custom_components/teams_ha_link/brand")

# Light colours for the dark-background logo: text and the "Link" gradient.
DARK_REPLACEMENTS = {
    'fill="#1C2733"': 'fill="#E6EDF3"',
    'fill="#5B6B7A"': 'fill="#A9B6C2"',
    '<stop offset="0" stop-color="#0E8F86"/>': '<stop offset="0" stop-color="#19C3A8"/>',
    '<stop offset="1" stop-color="#0B5C8C"/>\n    </linearGradient>\n  </defs>': (
        '<stop offset="1" stop-color="#4FB3E8"/>\n    </linearGradient>\n  </defs>'
    ),
}


def render(
    svg: str, out: Path, *, width: int | None = None, height: int | None = None
) -> None:
    """Render an SVG string to a PNG file with rsvg-convert."""
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.svg"
        src.write_text(svg, encoding="utf-8")
        args = ["rsvg-convert", "--keep-aspect-ratio"]
        if width:
            args += ["-w", str(width)]
        if height:
            args += ["-h", str(height)]
        subprocess.run([*args, "-o", str(out), str(src)], check=True)


def with_viewbox(svg: str, x: float, y: float, w: float, h: float) -> str:
    """Crop the drawing to a box (in SVG units), so the output is trimmed exactly."""
    svg = re.sub(r'viewBox="[^"]*"', f'viewBox="{x} {y} {w} {h}"', svg, count=1)
    svg = re.sub(r'width="\d+"', f'width="{w}"', svg, count=1)
    return re.sub(r'height="\d+"', f'height="{h}"', svg, count=1)


def content_box(
    svg: str, view_w: int, view_h: int
) -> tuple[float, float, float, float]:
    """Return the bounding box of the non-transparent pixels, in SVG units."""
    scale = 8
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "probe.png"
        render(svg, png, width=view_w * scale, height=view_h * scale)
        left, top, right, bottom = Image.open(png).getchannel("A").getbbox()
    return (left / scale, top / scale, (right - left) / scale, (bottom - top) / scale)


def main(app_repo: Path) -> None:
    """Render all brand images from the app's SVG sources."""
    OUT.mkdir(parents=True, exist_ok=True)
    icon_svg = (app_repo / "assets/icon/app.svg").read_text(encoding="utf-8")
    logo_svg = (app_repo / "assets/logo/logo.svg").read_text(encoding="utf-8")

    # Icon: the rounded tile spans 8..248 of the 256 view box.
    icon = with_viewbox(icon_svg, 8, 8, 240, 240)
    render(icon, OUT / "icon.png", width=256, height=256)
    render(icon, OUT / "icon@2x.png", width=512, height=512)

    dark_logo_svg = logo_svg
    for old, new in DARK_REPLACEMENTS.items():
        if old not in dark_logo_svg:
            sys.exit(f"logo.svg changed: cannot find {old!r}")
        dark_logo_svg = dark_logo_svg.replace(old, new)

    box = content_box(logo_svg, 1130, 256)
    for name, svg in (("logo", logo_svg), ("dark_logo", dark_logo_svg)):
        cropped = with_viewbox(svg, *box)
        render(cropped, OUT / f"{name}.png", height=256)
        render(cropped, OUT / f"{name}@2x.png", height=512)

    pngs = sorted(str(p) for p in OUT.glob("*.png"))
    subprocess.run(
        ["oxipng", "-q", "-o", "max", "--strip", "safe", "-i", "1", *pngs], check=True
    )
    for png in pngs:
        with Image.open(png) as img:
            print(f"{png}: {img.size[0]}x{img.size[1]} {img.mode}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
