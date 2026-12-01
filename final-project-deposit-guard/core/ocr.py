"""Read text from photos of a registry.

OCR is optional. If tesseract or its Korean data (kor) is missing, the app
still works with text PDFs; callers check `ocr_status()` and hide the photo
upload or show the install hint.

Korean data is looked up in <project>/tessdata first (so the system install
does not need admin rights to add kor.traineddata), then the system tessdata.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from core.schema import TextLine

INSTALL_HINT = (
    "Windows: winget install -e --id UB-Mannheim.TesseractOCR 후 "
    "kor.traineddata를 jachwi_helper/tessdata/에 넣기 / "
    "macOS: brew install tesseract tesseract-lang / "
    "Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-kor"
)

PROJECT_TESSDATA = Path(__file__).resolve().parents[1] / "tessdata"
_WINDOWS_DEFAULTS = [
    Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
    Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
]
LANG = "kor"
TESS_CONFIG = "--psm 6 -c preserve_interword_spaces=1"
TARGET_WIDTH = 2400     # upscale small photos; tesseract likes ~300 dpi text


class OcrUnavailable(RuntimeError):
    pass


def _locate_tesseract() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for p in _WINDOWS_DEFAULTS:
        if p.exists():
            return str(p)
    return None


def _setup():
    import pytesseract
    exe = _locate_tesseract()
    if exe:
        pytesseract.pytesseract.tesseract_cmd = exe
    if (PROJECT_TESSDATA / f"{LANG}.traineddata").exists():
        os.environ["TESSDATA_PREFIX"] = str(PROJECT_TESSDATA)
    return pytesseract, exe


def ocr_status() -> dict:
    """Return {'available': bool, 'version': str|None, 'kor': bool, 'reason': str}."""
    try:
        pytesseract, exe = _setup()
    except ImportError:
        return {"available": False, "version": None, "kor": False,
                "reason": "pytesseract 패키지가 없습니다."}
    if not exe:
        return {"available": False, "version": None, "kor": False,
                "reason": "tesseract 본체가 없습니다. " + INSTALL_HINT}
    try:
        version = str(pytesseract.get_tesseract_version())
        langs = pytesseract.get_languages(config="")
    except Exception as exc:  # broken install
        return {"available": False, "version": None, "kor": False,
                "reason": f"tesseract 실행 실패: {exc}"}
    has_kor = LANG in langs
    return {"available": has_kor, "version": version, "kor": has_kor,
            "reason": "" if has_kor else "한글 데이터(kor)가 없습니다. " + INSTALL_HINT}


# ---------------------------------------------------------------- preprocessing

def _otsu(a: np.ndarray) -> int:
    hist = np.bincount(a.ravel(), minlength=256).astype(float)
    total, cum, cum_mean = a.size, np.cumsum(hist), np.cumsum(hist * np.arange(256))
    w0, w1 = cum, total - cum
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (cum_mean[-1] * w0 - cum_mean * total) ** 2 / (w0 * w1)
    return int(np.nanargmax(between))


def _flatten_light(gray: Image.Image) -> Image.Image:
    """Divide by an estimated background to remove shadows / uneven light."""
    w, h = gray.size
    small = gray.resize((max(1, w // 8), max(1, h // 8)))
    bg = small.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(6))
    bg = np.asarray(bg.resize((w, h), Image.BILINEAR), dtype=float)
    a = np.asarray(gray, dtype=float)
    return Image.fromarray(np.clip(a / np.maximum(bg, 1) * 255, 0, 255).astype(np.uint8))


def _skew_angle(gray: Image.Image, limit=10.0) -> float:
    """Angle that makes text rows sharpest (max variance of row sums).
    Coarse 0.5-degree sweep over +-limit, then 0.1-degree refinement."""
    small = gray.resize((gray.width // 3, gray.height // 3))
    a = np.asarray(small)
    ink = Image.fromarray(((a < _otsu(a)) * 255).astype(np.uint8))

    def score(ang: float) -> float:
        rows = np.asarray(ink.rotate(ang, resample=Image.NEAREST), dtype=float).sum(axis=1)
        return float(np.var(np.diff(rows)))

    coarse = max(np.arange(-limit, limit + 0.25, 0.5), key=score)
    return float(max(np.arange(coarse - 0.5, coarse + 0.55, 0.1), key=score))


def _remove_long_lines(ink: np.ndarray, length: int) -> np.ndarray:
    """Clear straight runs longer than `length` px (table grid) from a bool ink map."""
    out = ink.copy()
    for a, transpose in ((ink, False), (ink.T, True)):
        h, w = a.shape
        if w <= length:
            continue
        c = np.concatenate([np.zeros((h, 1), np.int32), np.cumsum(a, axis=1, dtype=np.int32)], axis=1)
        full = (c[:, length:] - c[:, :-length]) == length   # run of `length` starting at j
        n = full.shape[1]
        p = np.concatenate([np.zeros((h, 1), np.int32), np.cumsum(full, axis=1, dtype=np.int32)], axis=1)
        xs = np.arange(w)
        hi = np.minimum(xs, n - 1) + 1
        lo = np.clip(xs - length + 1, 0, None)
        mask = (p[:, hi] - p[:, lo]) > 0                     # pixel lies inside such a run
        mask = mask | np.roll(mask, 1, 0) | np.roll(mask, -1, 0)  # take anti-aliased edges too
        out &= ~(mask.T if transpose else mask)
    return out


def preprocess(img: Image.Image) -> Image.Image:
    """Grayscale -> light flattening -> contrast -> deskew -> binarize -> remove grid."""
    gray = ImageOps.exif_transpose(img).convert("L")
    if gray.width < TARGET_WIDTH:
        r = TARGET_WIDTH / gray.width
        gray = gray.resize((TARGET_WIDTH, round(gray.height * r)), Image.LANCZOS)
    gray = _flatten_light(gray)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    angle = _skew_angle(gray)
    if abs(angle) > 0.05:
        gray = gray.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
    a = np.asarray(gray)
    ink = a < _otsu(a)
    ink = _remove_long_lines(ink, length=max(60, gray.width // 25))
    return Image.fromarray(np.where(ink, 0, 255).astype(np.uint8))


# ---------------------------------------------------------------- OCR

def _is_hangul(ch: str) -> bool:
    return "가" <= ch <= "힣"


def ocr_lines(img: Image.Image, page: int = 1, do_preprocess: bool = True) -> list[TextLine]:
    """OCR one image into lines with per-word confidence spans."""
    status = ocr_status()
    if not status["available"]:
        raise OcrUnavailable(status["reason"])
    import pytesseract
    src = preprocess(img) if do_preprocess else img
    d = pytesseract.image_to_data(src, lang=LANG, config=TESS_CONFIG,
                                  output_type=pytesseract.Output.DICT)
    groups: dict[tuple, list[tuple[str, float]]] = {}
    for i, word in enumerate(d["text"]):
        conf = float(d["conf"][i])
        if conf < 0 or not word.strip():
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        groups.setdefault(key, []).append((word.strip(), conf / 100))
    lines = []
    for key in sorted(groups):
        text, spans = "", []
        for word, conf in groups[key]:
            # tesseract splits Korean into syllables ("소 유 자"); glue Hangul to Hangul
            if text and not (_is_hangul(text[-1]) and _is_hangul(word[0])):
                text += " "
            spans.append((len(text), len(text) + len(word), conf))
            text += word
        lines.append(TextLine(text, spans, page))
    return lines


def ocr_files(paths) -> list[TextLine]:
    out: list[TextLine] = []
    for no, p in enumerate(paths, 1):
        with Image.open(p) as im:
            out += ocr_lines(im, page=no)
    return out


def image_to_text(img: Image.Image) -> str:
    return "\n".join(l.text for l in ocr_lines(img))
