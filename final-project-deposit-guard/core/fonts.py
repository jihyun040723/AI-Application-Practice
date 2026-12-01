"""Find a Korean system font and register it with reportlab.

Used by tools/make_samples.py now and by the report PDF export later.
Order: Windows -> macOS -> Linux -> reportlab's built-in CID font.
"""
from __future__ import annotations

import os
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# (regular, bold, subfontIndex for .ttc)
_CANDIDATES = [
    (r"C:\Windows\Fonts\malgun.ttf", r"C:\Windows\Fonts\malgunbd.ttf", 0),
    ("/Library/Fonts/NanumGothic.ttf", "/Library/Fonts/NanumGothicBold.ttf", 0),
    ("/System/Library/Fonts/AppleSDGothicNeo.ttc", None, 0),
    ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
     "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
     "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 1),  # 1 = KR face
]

FONT = "KR"
FONT_BOLD = "KR-Bold"
_registered: str | None = None


def register_korean_font() -> str:
    """Register FONT / FONT_BOLD and return the source used (path or 'CID')."""
    global _registered
    if _registered:
        return _registered

    env = os.environ.get("JACHWI_FONT")  # manual override
    candidates = [(env, None, 0)] + _CANDIDATES if env else _CANDIDATES

    for regular, bold, idx in candidates:
        if regular and Path(regular).exists():
            pdfmetrics.registerFont(TTFont(FONT, regular, subfontIndex=idx))
            bold_path = bold if bold and Path(bold).exists() else regular
            pdfmetrics.registerFont(TTFont(FONT_BOLD, bold_path, subfontIndex=idx))
            _registered = regular
            return regular

    # Last resort: Adobe CID font bundled with reportlab (no file needed).
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont("HYGothic-Medium"))
    pdfmetrics.registerFontFamily("HYGothic-Medium")
    globals()["FONT"] = globals()["FONT_BOLD"] = "HYGothic-Medium"
    _registered = "CID:HYGothic-Medium"
    return _registered
