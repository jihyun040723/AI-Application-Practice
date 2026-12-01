"""Turn samples/*.pdf into phone-photo-like PNGs.

Per page: render -> tilt (+ perspective) on a desk-colored background ->
uneven lighting with a shadow -> blur -> sensor noise -> JPEG round trip.
Seeded per file, so the same photos come out every run.

Three levels:
  mild   -> samples_photo/         200 dpi, 1-3 deg, flat      (careful photo)
  medium -> samples_photo_medium/  200 dpi, 3-5 deg, keystone  (handheld, close)
  hard   -> samples_photo_hard/    130 dpi, 4-7 deg, keystone  (quick shot from afar)

    python tools/make_photos.py            # both
    python tools/make_photos.py --level mild
"""
from __future__ import annotations

import argparse
import io
import random
import sys
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]

LEVELS = {
    "mild": dict(out="samples_photo", dpi=200, angle=(1.0, 3.0), keystone=0.0,
                 shadow=0.25, blur=(0.4, 0.8), noise=7, jpeg=(70, 85)),
    "medium": dict(out="samples_photo_medium", dpi=200, angle=(3.0, 5.0), keystone=0.03,
                   shadow=0.35, blur=(0.7, 1.0), noise=10, jpeg=(55, 70)),
    "hard": dict(out="samples_photo_hard", dpi=130, angle=(4.0, 7.0), keystone=0.05,
                 shadow=0.45, blur=(0.9, 1.3), noise=12, jpeg=(45, 60)),
}


def _perspective_coeffs(src, dst):
    """Coefficients for Image.transform(PERSPECTIVE): maps dst points -> src points."""
    rows = []
    for (x, y), (u, v) in zip(dst, src):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    return np.linalg.solve(np.array(rows, float), np.array(src, float).ravel())


def photo_effect(page: Image.Image, rng: random.Random, cfg: dict) -> Image.Image:
    img = page.convert("RGB")
    desk = tuple(rng.randint(90, 140) for _ in range(3))
    if cfg["keystone"]:
        w, h = img.size
        k = cfg["keystone"]
        src = [(0, 0), (w, 0), (w, h), (0, h)]
        dst = [(rng.uniform(0, k) * w, rng.uniform(0, k) * h),
               (w - rng.uniform(0, k) * w, rng.uniform(0, k) * h),
               (w - rng.uniform(0, k) * w, h - rng.uniform(0, k) * h),
               (rng.uniform(0, k) * w, h - rng.uniform(0, k) * h)]
        img = img.transform(img.size, Image.PERSPECTIVE, _perspective_coeffs(src, dst),
                            Image.BICUBIC, fillcolor=desk)
    angle = rng.uniform(*cfg["angle"]) * rng.choice([-1, 1])
    img = img.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=desk)
    pad = rng.randint(30, 70)
    canvas = Image.new("RGB", (img.width + 2 * pad, img.height + 2 * pad), desk)
    canvas.paste(img, (pad, pad))

    a = np.asarray(canvas, dtype=float)
    h, w = a.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    # light falls off toward one corner, plus a soft diagonal shadow band
    cx, cy = rng.uniform(0, w), rng.uniform(0, h)
    dist = np.hypot(xx - cx, yy - cy) / np.hypot(w, h)
    light = 1.0 - 0.35 * dist
    band = np.abs((xx / w) * 0.8 + (yy / h) - rng.uniform(0.6, 1.2))
    light *= 1.0 - cfg["shadow"] * np.exp(-(band / 0.08) ** 2)
    tint = np.array([1.0, rng.uniform(0.96, 1.0), rng.uniform(0.88, 0.96)])  # warm indoor light
    a = a * light[..., None] * tint * rng.uniform(0.80, 0.92)
    a += np.random.default_rng(rng.randint(0, 2**31)).normal(0, cfg["noise"], a.shape)

    out = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    out = out.filter(ImageFilter.GaussianBlur(rng.uniform(*cfg["blur"])))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=rng.randint(*cfg["jpeg"]))
    return Image.open(io.BytesIO(buf.getvalue())).convert("RGB")


def make(level: str):
    cfg = LEVELS[level]
    out_dir = ROOT / cfg["out"]
    out_dir.mkdir(exist_ok=True)
    for pdf_path in sorted((ROOT / "samples").glob("*.pdf")):
        pdf = pdfium.PdfDocument(str(pdf_path))
        for i in range(len(pdf)):
            page = pdf[i].render(scale=cfg["dpi"] / 72).to_pil()
            rng = random.Random(f"{pdf_path.stem}-{i}-{level}")
            dst = out_dir / f"{pdf_path.stem}_p{i + 1}.png"
            photo_effect(page, rng, cfg).save(dst)
            print(dst.relative_to(ROOT))
        pdf.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", choices=[*LEVELS, "all"], default="all")
    args = ap.parse_args()
    for level in (LEVELS if args.level == "all" else [args.level]):
        make(level)


if __name__ == "__main__":
    main()
