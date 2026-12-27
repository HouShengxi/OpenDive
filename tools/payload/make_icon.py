# -*- coding: utf-8 -*-
"""把仓库自带的 OpenDive SVG 图标渲染成多尺寸 Windows ICO。"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt, QRectF, QByteArray  # noqa: E402
from PyQt5.QtGui import QImage, QPainter, QGuiApplication  # noqa: E402
from PyQt5.QtSvg import QSvgRenderer  # noqa: E402
from PIL import Image  # noqa: E402


def main() -> None:
    svg_path, ico_path = Path(sys.argv[1]), Path(sys.argv[2])
    app = QGuiApplication(sys.argv[:1])  # noqa: F841
    renderer = QSvgRenderer(QByteArray(svg_path.read_bytes()))
    if not renderer.isValid():
        raise RuntimeError("SVG 图标解析失败: " + str(svg_path))
    img = QImage(256, 256, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    renderer.render(p, QRectF(0, 0, 256, 256))
    p.end()
    tmp_png = Path(tempfile.gettempdir()) / "opendive_icon_256.png"
    img.save(str(tmp_png), "PNG")
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    base = Image.open(tmp_png).convert("RGBA")
    base.save(
        ico_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
    )
    try:
        tmp_png.unlink()
    except OSError:
        pass
    print("icon written:", ico_path, ico_path.stat().st_size)


if __name__ == "__main__":
    main()
