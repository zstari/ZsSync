#!/usr/bin/env python3
"""Generate ZsSync's PNG icons from the SVG sources in assets/.

A git clone contains no binary files, so the PNG icons are generated
locally. The first available renderer is used:

  1. rsvg-convert (librsvg)
  2. inkscape
  3. resvg
  4. cairosvg (Python)
  5. PyQt6 QtSvg (ZsSync's own system dependency, so this is the
     fallback that exists wherever ZsSync itself can run)

Existing PNG files are kept unless --force is given. If no renderer
is available the script stops honestly with a non-zero exit code and
says what to install; it never installs anything itself and never
runs a system update.

A ZsSync git-klónja nem tartalmaz bináris fájlokat, ezért a PNG
ikonok helyben készülnek az assets/ mappában lévő SVG forrásokból.
A szkript az első elérhető renderelőt használja (rsvg-convert,
inkscape, resvg, cairosvg, végül a PyQt6 QtSvg modulja, amely a
ZsSync saját rendszerfüggősége). Meglévő PNG-t --force nélkül nem ír
felül. Ha nincs renderelő, őszintén megáll nem nulla kilépési kóddal,
és megmondja, mit kell telepíteni; maga semmit nem telepít és
rendszerfrissítést nem futtat.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

# (svg stem, png sizes, also write unsuffixed <stem>.png at 256)
ICONS = [
    ("zssync", [16, 22, 24, 32, 48, 64, 128, 256], True),
    ("zssync-drive", [16, 22, 24, 32, 48, 64, 128, 256], False),
    ("zssync-onedrive", [16, 22, 24, 32, 48, 64, 128, 256], False),
    ("zssync-mega", [16, 22, 24, 32, 48, 64, 128, 256], False),
    ("zssync-box", [16, 22, 24, 32, 48, 64, 128, 256], False),
    ("zssync-crypt", [16, 22, 24, 32, 48, 64, 128, 256], False),
    ("zssync-nas", [16, 22, 24, 32, 48, 64, 128, 256], False),
    ("emblem-zssync-ok", [16, 22, 24, 32, 48, 64], False),
    ("emblem-zssync-cloud", [16, 22, 24, 32, 48, 64], False),
    ("emblem-zssync-sync", [16, 22, 24, 32, 48, 64], False),
    ("emblem-zssync-error", [16, 22, 24, 32, 48, 64], False),
    ("emblem-zssync-shared", [16, 22, 24, 32, 48, 64], False),
]

HU = os.environ.get("LC_ALL", os.environ.get("LANG", "")).startswith("hu")


def msg(hu: str, en: str) -> None:
    print(hu if HU else en)


def render_rsvg(svg: Path, png: Path, size: int) -> bool:
    return subprocess.run(
        ["rsvg-convert", "-w", str(size), "-h", str(size),
         "-o", str(png), str(svg)],
        capture_output=True).returncode == 0


def render_inkscape(svg: Path, png: Path, size: int) -> bool:
    return subprocess.run(
        ["inkscape", str(svg), f"--export-filename={png}",
         "-w", str(size), "-h", str(size)],
        capture_output=True).returncode == 0


def render_resvg(svg: Path, png: Path, size: int) -> bool:
    return subprocess.run(
        ["resvg", "-w", str(size), "-h", str(size), str(svg), str(png)],
        capture_output=True).returncode == 0


def render_cairosvg(svg: Path, png: Path, size: int) -> bool:
    import cairosvg  # noqa: PLC0415 - optional renderer
    cairosvg.svg2png(url=str(svg), write_to=str(png),
                     output_width=size, output_height=size)
    return png.is_file()


_QT_APP = None


def render_pyqt6(svg: Path, png: Path, size: int) -> bool:
    global _QT_APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QSize  # noqa: PLC0415
    from PyQt6.QtGui import QGuiApplication, QImage, QPainter  # noqa: PLC0415
    from PyQt6.QtSvg import QSvgRenderer  # noqa: PLC0415
    if _QT_APP is None:
        _QT_APP = QGuiApplication([])
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        return False
    image = QImage(QSize(size, size), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    return bool(image.save(str(png), "PNG"))


def pick_renderer():
    if shutil.which("rsvg-convert"):
        return "rsvg-convert", render_rsvg
    if shutil.which("inkscape"):
        return "inkscape", render_inkscape
    if shutil.which("resvg"):
        return "resvg", render_resvg
    try:
        import cairosvg  # noqa: F401, PLC0415
        return "cairosvg", render_cairosvg
    except Exception:
        pass
    try:
        import PyQt6.QtSvg  # noqa: F401, PLC0415
        return "PyQt6 QtSvg", render_pyqt6
    except Exception:
        pass
    return None, None


def main(argv: list[str]) -> int:
    force = "--force" in argv
    if "--help" in argv or "-h" in argv:
        msg("Használat: python3 tools/make-icons.py [--force]",
            "Usage: python3 tools/make-icons.py [--force]")
        return 0
    name, render = pick_renderer()
    if render is None:
        msg("Hiba: nincs SVG-renderelő (rsvg-convert, inkscape, resvg, "
            "cairosvg vagy PyQt6 QtSvg), ezért a PNG ikonokat nem tudom "
            "előállítani. Telepítsd például a python3-pyqt6 csomagot "
            "(a ZsSyncnek amúgy is kell) vagy a librsvg2-bin csomagot a "
            "szokásos módon, majd futtasd újra. Ez a szkript semmit nem "
            "telepít és rendszerfrissítést nem futtat.",
            "Error: no SVG renderer found (rsvg-convert, inkscape, resvg, "
            "cairosvg or PyQt6 QtSvg), so I cannot generate the PNG icons. "
            "Install e.g. python3-pyqt6 (ZsSync needs it anyway) or "
            "librsvg2-bin the usual way, then re-run. This script installs "
            "nothing and never runs a system update.")
        return 1
    made = skipped = 0
    for stem, sizes, unsuffixed in ICONS:
        svg = ASSETS / f"{stem}.svg"
        if not svg.is_file():
            msg(f"Hiba: hiányzik az SVG forrás: {svg}",
                f"Error: missing SVG source: {svg}")
            return 1
        targets = [(ASSETS / f"{stem}-{size}.png", size) for size in sizes]
        if unsuffixed:
            targets.append((ASSETS / f"{stem}.png", 256))
        for png, size in targets:
            if png.is_file() and not force:
                skipped += 1
                continue
            tmp = png.with_suffix(".png.tmp")
            try:
                ok = render(svg, tmp, size)
            except Exception as exc:  # renderer blew up: honest stop
                ok = False
                msg(f"Hiba: a renderelés elszállt ({stem}, {size}px): {exc}",
                    f"Error: rendering failed ({stem}, {size}px): {exc}")
            if not ok or not tmp.is_file() or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                msg(f"Hiba: nem sikerült előállítani: {png.name} "
                    f"(renderelő: {name})",
                    f"Error: failed to generate: {png.name} "
                    f"(renderer: {name})")
                return 1
            os.replace(tmp, png)
            made += 1
    msg(f"Kész: {made} PNG ikon előállítva, {skipped} meglévő kihagyva "
        f"(renderelő: {name}).",
        f"Done: {made} PNG icons generated, {skipped} existing skipped "
        f"(renderer: {name}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
