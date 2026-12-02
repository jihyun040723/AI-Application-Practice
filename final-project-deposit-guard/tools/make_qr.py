"""Make the README QR code that opens the deployed app on a phone.

    python tools/make_qr.py https://<your-app>.streamlit.app   # -> docs/qr.png
"""
from __future__ import annotations

import sys
from pathlib import Path

import qrcode
from qrcode.constants import ERROR_CORRECT_M

ROOT = Path(__file__).resolve().parents[1]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        sys.exit("usage: python tools/make_qr.py https://<app>.streamlit.app")
    url = sys.argv[1]
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_M, box_size=10, border=3)
    qr.add_data(url)
    qr.make(fit=True)
    out = ROOT / "docs" / "qr.png"
    qr.make_image(fill_color="#191F28", back_color="white").save(out)
    print(f"{out.relative_to(ROOT)} -> {url}")


if __name__ == "__main__":
    main()
