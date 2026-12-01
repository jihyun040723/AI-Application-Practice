"""Compare extraction results with labels/ for samples/ (PDF), samples_photo/ and
samples_photo_medium/, samples_photo_hard/ (OCR).

Each field is scored as
  정확   value equals the label
  미인식 value left as None (safe: the app will ask the user)
  오답   a wrong value (dangerous) - also records whether it was flagged needs_check

Writes docs/accuracy.md and dumps OCR text to <photo dir>/_ocr/ for debugging.

    python tools/check_extract.py            # PDF + photos
    python tools/check_extract.py --pdf-only
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.extract import extract_from_lines, extract_pdf  # noqa: E402
from core.schema import ExtractionResult  # noqa: E402

FIELDS = ["owner", "owner_since", "trust", "seizure", "mortgage_count",
          "mortgage_amounts", "mortgage_dates", "jeonse", "joint_collateral", "excluded_count"]
FIELD_KO = {"owner": "소유자", "owner_since": "소유권 취득일", "trust": "신탁",
            "seizure": "압류·가압류·경매", "mortgage_count": "근저당 건수",
            "mortgage_amounts": "채권최고액", "mortgage_dates": "근저당 설정일",
            "jeonse": "전세권(금액·일자)", "joint_collateral": "공동담보",
            "excluded_count": "말소 제외 건수"}
OK, UNREAD, WRONG = "정확", "미인식", "오답"
PHOTO_DIRS = {"ocr": "samples_photo", "ocr_medium": "samples_photo_medium",
              "ocr_hard": "samples_photo_hard"}
KIND_NAME = {"pdf": "PDF", "ocr": "사진(보통)", "ocr_medium": "사진(중간)",
             "ocr_hard": "사진(어려움)"}


# ---------------------------------------------------------------- expected / got

def expected(label: dict) -> dict:
    gap, eul = label["record"]["gapgu"], label["record"]["eulgu"]
    live_gap = [e for e in gap if not e["cancelled"]]
    owners = [e for e in live_gap if e["purpose"] in ("소유권보존", "소유권이전")]
    morts = [e for e in eul if e["purpose"] == "근저당권설정" and not e["cancelled"]]
    jeon = [e for e in eul if e["purpose"] == "전세권설정" and not e["cancelled"]]
    return {
        "owner": owners[-1]["holder"],
        "owner_since": owners[-1]["receipt_date"],
        "trust": any(e["purpose"] == "신탁" for e in live_gap),
        "seizure": any(e["purpose"] in ("압류", "가압류") or "경매개시결정" in e["purpose"]
                       for e in live_gap),
        "mortgage_count": len(morts),
        "mortgage_amounts": sorted(e["max_claim"] for e in morts),
        "mortgage_dates": sorted(e["receipt_date"] for e in morts),
        "jeonse": sorted((e["jeonse_deposit"], e["receipt_date"]) for e in jeon),
        "joint_collateral": any(e["joint_collateral"] for e in morts),
        "excluded_count": sum(e["cancelled"] for e in gap + eul),
    }


def got(r: ExtractionResult) -> dict:
    """field -> (value, flagged, evidence). value None = 미인식; lists may hold None."""
    m, j = r.mortgages, r.jeonse
    return {
        "owner": (r.owner.value, r.owner.needs_check, r.owner.source),
        "owner_since": (r.owner_since.value, r.owner_since.needs_check, r.owner_since.source),
        "trust": (r.trust.value, r.trust.needs_check, r.trust.source),
        "seizure": (r.has_seizure.value, r.has_seizure.needs_check, r.has_seizure.source),
        "mortgage_count": (None if m is None else len(m), False, None),
        "mortgage_amounts": (None if m is None else [x.max_claim.value for x in m],
                             m is not None and any(x.max_claim.needs_check for x in m),
                             " / ".join(x.max_claim.source or "" for x in m or [])),
        "mortgage_dates": (None if m is None else [x.date.value for x in m],
                           m is not None and any(x.date.needs_check for x in m),
                           " / ".join(x.date.source or "" for x in m or [])),
        "jeonse": (None if j is None else
                   [None if x.deposit.value is None or x.date.value is None
                    else (x.deposit.value, x.date.value) for x in j],
                   j is not None and any(x.deposit.needs_check or x.date.needs_check for x in j),
                   " / ".join(x.deposit.source or "" for x in j or [])),
        "joint_collateral": (r.joint_collateral.value if r.eulgu_found else None,
                             r.joint_collateral.needs_check, r.joint_collateral.source),
        # with a section unread we cannot claim "nothing was cancelled"
        "excluded_count": (len(r.excluded) if r.gapgu_found and r.eulgu_found else None,
                           False, "; ".join(x.source for x in r.excluded)),
    }


def score(exp, val) -> str:
    if val is None:
        return UNREAD
    if isinstance(exp, list):
        if None in val:
            known = [v for v in val if v is not None]
            pool = list(exp)
            for v in known:
                if v not in pool:
                    return WRONG
                pool.remove(v)
            return UNREAD if len(val) == len(exp) else WRONG
        return OK if sorted(val) == exp else WRONG
    return OK if val == exp else WRONG


# ---------------------------------------------------------------- runs

def run(kind: str, labels: dict[str, dict]) -> list[dict]:
    rows = []
    if kind != "pdf":
        from core.ocr import ocr_files, ocr_status
        st = ocr_status()
        if not st["available"]:
            print(f"[skip] OCR unavailable: {st['reason']}")
            return rows
        photo_dir = ROOT / PHOTO_DIRS[kind]
        dump = photo_dir / "_ocr"
        dump.mkdir(parents=True, exist_ok=True)
    for sid, lab in labels.items():
        t0 = time.time()
        if kind == "pdf":
            res = extract_pdf(ROOT / lab["pdf"])
        else:
            pages = sorted(photo_dir.glob(f"{sid}_p*.png"))
            if not pages:
                print(f"[skip] no photos for {sid} (run tools/make_photos.py)")
                continue
            lines = ocr_files(pages)
            (dump / f"{sid}.txt").write_text(
                "\n".join(f"{min((c for *_, c in l.spans), default=0):.2f}  {l.text}"
                          for l in lines), encoding="utf-8")
            res = extract_from_lines(lines, "ocr")
        exp, g = expected(lab), got(res)
        for f in FIELDS:
            val, flagged, src = g[f]
            rows.append({"kind": kind, "sid": sid, "field": f, "expected": exp[f],
                         "got": val, "result": score(exp[f], val), "flagged": flagged,
                         "source": src})
        n_ok = sum(r["result"] == OK for r in rows if r["sid"] == sid)
        print(f"  {kind.upper():8} {sid}  {n_ok}/{len(FIELDS)}  ({time.time() - t0:.1f}s)")
    return rows


# ---------------------------------------------------------------- report

def fmt(v) -> str:
    if v is None:
        return "미인식"
    if isinstance(v, bool):
        return "있음" if v else "없음"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(fmt(x) for x in v) + "]"
    return str(v)


def pct(n, d) -> str:
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "-"


def report(rows: list[dict], n_samples: int) -> str:
    kinds = [k for k in KIND_NAME if any(r["kind"] == k for r in rows)]
    name = KIND_NAME
    out = [f"# 추출 정확도", "",
           f"- 생성: {dt.datetime.now():%Y-%m-%d %H:%M} · `python tools/check_extract.py`",
           f"- 샘플 {n_samples}개 × 필드 {len(FIELDS)}개. 정답은 labels/ (샘플 생성 때 함께 만든 것)",
           "- **오답**은 틀린 값이 나온 것(위험), **미인식**은 값을 비워 둔 것(사용자에게 다시 물어봄)", ""]

    out += ["## 요약", "", "| 경로 | 정확 | 미인식 | 오답 | 오답 중 '확인 필요' 표시 | 정확한데 '확인 필요' 표시 | 전 필드 정확한 샘플 |",
            "|---|---|---|---|---|---|---|"]
    for k in kinds:
        rs = [r for r in rows if r["kind"] == k]
        c = Counter(r["result"] for r in rs)
        wrong = [r for r in rs if r["result"] == WRONG]
        right = [r for r in rs if r["result"] == OK]
        perfect = sum(all(r["result"] == OK for r in rs if r["sid"] == s)
                      for s in {r["sid"] for r in rs})
        out.append(f"| {name[k]} | {pct(c[OK], len(rs))} | {pct(c[UNREAD], len(rs))} | "
                   f"{pct(c[WRONG], len(rs))} | {pct(sum(r['flagged'] for r in wrong), len(wrong))} | "
                   f"{pct(sum(r['flagged'] for r in right), len(right))} | "
                   f"{perfect}/{len({r['sid'] for r in rs})} |")

    out += ["", "## 필드별", "", "| 필드 | " + " | ".join(
        f"{name[k]} 정확 | {name[k]} 미인식 | {name[k]} 오답" for k in kinds) + " |",
        "|---|" + "---|" * (3 * len(kinds))]
    for f in FIELDS:
        cells = []
        for k in kinds:
            rs = [r for r in rows if r["kind"] == k and r["field"] == f]
            c = Counter(r["result"] for r in rs)
            cells += [pct(c[OK], len(rs)), str(c[UNREAD]), str(c[WRONG])]
        out.append(f"| {FIELD_KO[f]} | " + " | ".join(cells) + " |")

    for k in [k for k in kinds if k != "pdf"]:
        rs = [r for r in rows if r["kind"] == k and r["result"] != OK]
        rank = Counter(r["field"] for r in rs).most_common()
        out += ["", f"## {name[k]}에서 많이 깨지는 필드 (미인식+오답 순)", ""]
        if rank:
            for i, (f, n) in enumerate(rank, 1):
                w = sum(r["result"] == WRONG for r in rs if r["field"] == f)
                out.append(f"{i}. {FIELD_KO[f]}: {n}/{n_samples} 실패 (오답 {w})")
        else:
            out.append("- 없음")

    out += ["", "## 틀린 건 (정답 vs 읽은 값)", ""]
    bad = [r for r in rows if r["result"] != OK]
    if not bad:
        out.append("- 없음")
    else:
        out += ["| 경로 | 샘플 | 필드 | 결과 | 정답 | 읽은 값 | 확인 표시 | 근거 줄 |",
                "|---|---|---|---|---|---|---|---|"]
        for r in bad:
            src = (r["source"] or "").replace("|", "¦")[:80]
            out.append(f"| {name[r['kind']]} | {r['sid']} | {FIELD_KO[r['field']]} | {r['result']} | "
                       f"{fmt(r['expected'])} | {fmt(r['got'])} | {'O' if r['flagged'] else '-'} | {src} |")
    return "\n".join(out) + "\n"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf-only", action="store_true")
    args = ap.parse_args()
    labels = {p.stem: json.loads(p.read_text(encoding="utf-8"))
              for p in sorted((ROOT / "labels").glob("S*.json"))}
    rows = run("pdf", labels)
    if not args.pdf_only:
        rows += run("ocr", labels)
        rows += run("ocr_medium", labels)
        rows += run("ocr_hard", labels)
    md = report(rows, len(labels))
    (ROOT / "docs" / "accuracy.md").write_text(md, encoding="utf-8")
    print()
    print(md)


if __name__ == "__main__":
    main()
