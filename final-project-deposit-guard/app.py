"""자취도우미 - 월세 계약 전 등기부로 보증금 회수 가능성 진단 (phone-first Streamlit app).

Flow: 1 입력 -> 2 추출 결과 확인/수정 -> 3 진단 리포트 (st.session_state["step"]).
Uploaded files are processed in memory only and never written to disk.
"""
from __future__ import annotations

import datetime as dt
import html
import io
import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st
from PIL import Image

from core.advice import advice_for
from core.extract import extract_from_lines, read_pdf_lines
from core.ocr import ocr_lines, ocr_status
from core.rules import (AVG_DEPOSIT_RANGE, CAUTION, DANGER, MULTI_UNIT_USAGES, PENDING,
                        REGION_KO, SAFE, SMALL_TENANT, UserInputs, _scenario, diagnose,
                        safe_deposit_cap)
from core.schema import ExtractionResult, Field, JeonseItem, MortgageItem

ROOT = Path(__file__).resolve().parent
MAN = 10_000
CONVERSION_PER_10M = 40_000        # ASSUMPTION: 보증금 1,000만원 = 월세 4만원
USAGES = ["오피스텔", "다가구주택", "다중주택", "단독주택", "아파트", "다세대주택", "연립주택", "모름"]
REGIONS = list(SMALL_TENANT)
STEPS = ["입력", "확인", "리포트"]
CHART_FONT = "Pretendard Variable, Pretendard, Malgun Gothic, Apple SD Gothic Neo, sans-serif"

st.set_page_config(page_title="자취도우미", page_icon="🏠", layout="centered",
                   initial_sidebar_state="collapsed")

# ---------------------------------------------------------------- look & feel

ICON_HOUSE = ('<svg width="22" height="22" viewBox="0 0 24 24" fill="none"><path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1v-9.5Z" '
              'fill="#3182F6"/></svg>')
ICON_LOCK = ('<svg width="14" height="14" viewBox="0 0 24 24" fill="none"><rect x="5" y="10" width="14" height="11" rx="2.5" fill="#4E5968"/>'
             '<path d="M8 10V7a4 4 0 0 1 8 0v3" stroke="#4E5968" stroke-width="2.2"/></svg>')

st.markdown("""
<style>
@import url("https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css");
:root {
  --bg: #F2F4F6; --card: #FFFFFF; --text: #191F28; --sub: #4E5968; --muted: #8B95A1; --line: #E5E8EB;
  --field: #F7F8FA; --primary: #3182F6; --primary-d: #1B64DA;
  --danger: #F04452; --caution: #F59E0B; --safe: #12B76A; --pending: #8B95A1;
  --font: "Pretendard Variable", Pretendard, -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
}
.stApp, .stApp p, .stApp label, .stApp li, .stApp input, .stApp textarea, .stApp button,
.stApp h1, .stApp h2, .stApp h3, .stApp [data-testid="stMarkdownContainer"],
.stApp [data-baseweb="select"] div, .stApp [data-baseweb="tab"] p, .stCode code, .stCode pre {
  font-family: var(--font) !important; letter-spacing: -0.01em;
}
/* hide Streamlit chrome: this should feel like an app, not a dashboard */
header[data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"], footer,
#MainMenu, .stDeployButton {display: none !important;}
.stApp {background: var(--bg);}
.block-container, [data-testid="stMainBlockContainer"] {max-width: 480px; padding: 8px 16px 40px 16px;}
[data-testid="stVerticalBlock"] {gap: 12px;}

/* app bar + stepper */
.appbar {display: flex; align-items: center; justify-content: space-between; padding: 10px 2px 6px;}
.brand {display: flex; align-items: center; gap: 8px; font-size: 18px; font-weight: 800; color: var(--text);}
.stepcount {font-size: 13px; font-weight: 600; color: var(--muted);}
.stepper {display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin: 2px 2px 4px;}
.stepper div {font-size: 12px; font-weight: 600; color: var(--muted);}
.stepper div i {display: block; height: 4px; border-radius: 4px; background: var(--line); margin-bottom: 6px;}
.stepper div.done i, .stepper div.on i {background: var(--primary);}
.stepper div.on {color: var(--primary);}

/* cards */
[class*="st-key-card"] {background: var(--card); border-radius: 20px; padding: 22px 18px 18px;
  box-shadow: 0 1px 2px rgba(0, 27, 55, 0.04);}
.hero-title {font-size: 24px; font-weight: 800; line-height: 1.35; color: var(--text); margin: 4px 0 6px;}
.hero-desc {font-size: 15px; color: var(--sub); line-height: 1.55;}
.chip {display: inline-flex; align-items: center; gap: 6px; background: var(--field); color: var(--sub);
  font-size: 13px; font-weight: 500; padding: 7px 11px; border-radius: 999px; margin-top: 12px;}
.sec-t {font-size: 19px; font-weight: 700; color: var(--text); line-height: 1.4;}
.sec-s {font-size: 14px; color: var(--muted); line-height: 1.5; margin-top: 4px;}
.page-t {font-size: 22px; font-weight: 800; color: var(--text); line-height: 1.35; margin: 6px 2px 0;}
.page-s {font-size: 14px; color: var(--sub); line-height: 1.55; margin: 2px 2px 0;}
.note {font-size: 13px; color: var(--muted); line-height: 1.55;}
.note b {color: var(--sub);}
.callout {border-radius: 14px; padding: 12px 14px; font-size: 14px; line-height: 1.55; font-weight: 500;}
.callout.warn {background: #FFF8E6; color: #8A5A00;}
.callout.bad {background: #FFEEF0; color: #C22F3E;}
.callout.good {background: #E8F8F0; color: #0B7A4B;}
.callout.info {background: #EEF4FF; color: #1B64DA;}

.stApp [data-testid="stMarkdownContainer"] {margin-bottom: 0 !important;}
.stApp [data-testid="stMarkdownContainer"] > p:last-child {margin-bottom: 0;}

/* widgets */
[data-testid="stWidgetLabel"] p {font-size: 14px !important; font-weight: 600; color: var(--sub);}
[data-baseweb="input"], [data-baseweb="base-input"], [data-baseweb="select"] > div, [data-baseweb="textarea"] {
  border-radius: 12px !important; border-color: transparent !important; background: var(--field) !important;}
[data-baseweb="input"] input {font-size: 16px; font-weight: 600; color: var(--text);}
.stButton > button {border-radius: 14px; min-height: 52px; font-size: 16px; font-weight: 700; border: none;}
.stButton > button[kind="primary"] {background: var(--primary);}
.stButton > button[kind="primary"]:hover {background: var(--primary-d);}
.stButton > button[kind="secondary"] {background: var(--field); color: var(--sub);}
.stButton > button[kind="tertiary"] {min-height: 32px; font-size: 14px; font-weight: 600; color: var(--sub); padding: 0 2px;}
[role="tablist"] {background: var(--field); border-radius: 12px; padding: 4px; gap: 4px; border: none !important;
  box-shadow: none !important;}
[role="tablist"] > :not([data-testid="stTab"]) {display: none !important;}
[role="tablist"]::after, [role="tablist"]::before, .react-aria-SelectionIndicator {display: none !important;}
[data-testid="stTab"] {flex: 1; justify-content: center; border-radius: 10px; height: 40px; padding: 0 6px;
  background: transparent; border: none !important; color: var(--muted);}
[data-testid="stTab"][aria-selected="true"] {background: #fff; color: var(--text);
  box-shadow: 0 1px 3px rgba(0, 27, 55, 0.08);}
[data-testid="stTab"] p {font-size: 14px !important; font-weight: 700;}
[data-testid="stTabs"] [role="tabpanel"] {padding-top: 14px;}
[data-testid="stExpander"] details {border: none; background: var(--field); border-radius: 14px;}
[data-testid="stExpander"] summary p {font-weight: 600; color: var(--sub);}
.stCode pre {background: var(--field) !important; border-radius: 12px; white-space: pre-wrap;}
.stCode code {font-size: 14px !important; line-height: 1.65 !important; color: var(--text) !important;}
[data-testid="stFileUploaderDropzone"] {background: var(--field); border: 1.5px dashed var(--line); border-radius: 14px;}

/* sticky bottom action */
.st-key-cta {position: sticky; bottom: 0; z-index: 20; padding: 14px 0 10px;
  background: linear-gradient(to top, var(--bg) 72%, rgba(242, 244, 246, 0));}

/* review rows */
[class*="st-key-warn_"] {background: #FFF8E6; border-radius: 14px; padding: 12px 12px 6px;}
[class*="st-key-ok_"] {padding: 2px 2px 0;}
.flag {display: inline-block; background: #FFE7A8; color: #8A5A00; font-size: 12px; font-weight: 700;
  padding: 3px 8px; border-radius: 6px;}
.src {font-size: 12px; color: var(--muted); line-height: 1.5; word-break: break-all; margin: 0 0 4px;
  padding-left: 8px; border-left: 2px solid var(--line);}
.row-t {font-size: 15px; font-weight: 700; color: var(--text);}

/* report */
.hero {border-radius: 22px; padding: 22px 20px 20px; color: #fff; margin-bottom: 4px;}
.hero.danger {background: linear-gradient(150deg, #F04452, #D92D3F);}
.hero.caution {background: linear-gradient(150deg, #FFA51F, #F08C00);}
.hero.safe {background: linear-gradient(150deg, #1BC47D, #0E9F64);}
.hero.pending {background: linear-gradient(150deg, #8B95A1, #6B7684);}
.pill {display: inline-block; background: rgba(255, 255, 255, 0.22); font-size: 14px; font-weight: 700;
  padding: 5px 12px; border-radius: 999px;}
.hero-label {font-size: 14px; opacity: 0.9; margin-top: 16px;}
.hero-amt {font-size: 38px; font-weight: 800; line-height: 1.2; letter-spacing: -0.02em;}
.hero-amt span {font-size: 22px; font-weight: 700; margin-left: 2px;}
.hero-line {font-size: 15px; font-weight: 600; margin-top: 6px; opacity: 0.95;}
.bar {position: relative; height: 8px; border-radius: 8px; background: rgba(255, 255, 255, 0.28); margin: 14px 0 10px; overflow: hidden;}
.bar i {position: absolute; left: 0; top: 0; bottom: 0; border-radius: 8px; background: #fff;}
.bar i.range {background: rgba(255, 255, 255, 0.55);}
.hero-note {font-size: 12px; opacity: 0.85;}
.reason {display: flex; gap: 10px; padding: 12px 0; border-top: 1px solid var(--line);}
.reason:first-of-type {border-top: none;}
.dot {flex: none; width: 10px; height: 10px; border-radius: 50%; margin-top: 6px;}
.d-danger {background: var(--danger);} .d-caution {background: var(--caution);}
.d-safe {background: var(--safe);} .d-pending {background: var(--pending);} .d-warn {background: #FFC53D;}
.d-info {background: var(--primary);}
.reason b {font-size: 15px; color: var(--text); line-height: 1.5; font-weight: 600;}
.ev {font-size: 12px; color: var(--muted); background: var(--field); border-radius: 10px; padding: 8px 10px;
  margin-top: 6px; line-height: 1.5; word-break: break-all;}
.calc {display: flex; justify-content: space-between; gap: 12px; padding: 10px 0; border-top: 1px solid var(--line);}
.calc:first-child {border-top: none;}
.calc .k {font-size: 14px; color: var(--sub); font-weight: 600;}
.calc .v {font-size: 14px; color: var(--text); font-weight: 700; text-align: right;}
.calc .m {font-size: 12px; color: var(--muted); margin-top: 2px; line-height: 1.45;}
.est {display: inline-block; background: #EEF4FF; color: var(--primary); border-radius: 6px; padding: 1px 6px;
  font-size: 11px; font-weight: 700; margin-left: 4px;}
.tiles {display: grid; grid-template-columns: 1fr 1fr; gap: 8px;}
.tile {background: var(--field); border-radius: 16px; padding: 14px;}
.tile .k {font-size: 13px; color: var(--sub); font-weight: 600;}
.tile .v {font-size: 22px; color: var(--text); font-weight: 800; margin-top: 4px; letter-spacing: -0.02em;}
.tile .d {font-size: 12px; font-weight: 700; margin-top: 2px;}
.tile .d.down {color: var(--danger);} .tile .d.flat {color: var(--muted);}
.opt {border: 1.5px solid var(--line); border-radius: 16px; padding: 14px 16px; margin-top: 8px;}
.opt-row {display: flex; justify-content: space-between; font-size: 15px; padding: 3px 0; color: var(--sub);}
.opt-row b {color: var(--text);}
.opt-row em {font-style: normal; color: var(--primary); font-weight: 700; font-size: 13px; margin-left: 4px;}
.opt-foot {font-size: 13px; color: var(--safe); font-weight: 700; margin-top: 6px;}
.topic {display: inline-block; font-size: 13px; font-weight: 700; color: var(--primary); background: #EEF4FF;
  padding: 4px 10px; border-radius: 8px; margin: 6px 0 2px;}
.sub-t {font-size: 13px; font-weight: 600; color: var(--muted); margin: 2px 0 0;}
.legal {font-size: 12px; color: var(--muted); line-height: 1.65; padding: 4px 4px 0;}
</style>
""", unsafe_allow_html=True)


# ---------------------------------------------------------------- helpers

def man(won: int | None, digits: int = 0) -> str:
    if won is None:
        return "미상"
    if won >= 100_000_000 and not digits:          # 350,000,000 -> 3억 5,000만원
        eok, rest = divmod(round(won / MAN), 10_000)
        return f"{eok:,}억 {rest:,}만원" if rest else f"{eok:,}억원"
    v = won / MAN
    return f"{v:,.{digits}f}만원" if digits else f"{round(v):,}만원"


def esc(s: str | None) -> str:
    return html.escape(s or "")


def md(s: str):
    st.markdown(s, unsafe_allow_html=True)


def sec(title: str, sub: str | None = None):
    md(f'<div class="sec-t">{title}</div>' + (f'<div class="sec-s">{sub}</div>' if sub else ""))


def callout(text: str, kind: str = "info"):
    md(f'<div class="callout {kind}">{text}</div>')


def src_line(text: str | None):
    if text:
        md(f'<div class="src">원문 · {esc(text)}</div>')


def go(step: int):
    st.session_state.step = step


def reset_all():
    for k in list(st.session_state.keys()):
        del st.session_state[k]


def load_labels() -> dict:
    return {p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((ROOT / "labels").glob("S*.json"))}


def app_bar(step: int):
    cells = "".join(f'<div class="{"on" if i == step else "done" if i < step else ""}"><i></i>{name}</div>'
                    for i, name in enumerate(STEPS, 1))
    md(f'<div class="appbar"><div class="brand">{ICON_HOUSE}자취도우미</div>'
       f'<div class="stepcount">{step}/3</div></div><div class="stepper">{cells}</div>')


# ---------------------------------------------------------------- reading documents (memory only)

def read_documents(docs: list[tuple[str, bytes]]) -> tuple[ExtractionResult, list[Image.Image]]:
    """docs: (file name, raw bytes) in page order. Nothing touches the disk."""
    import pypdfium2 as pdfium
    lines, previews, used_ocr, page = [], [], False, 0
    for name, data in docs:
        if name.lower().endswith(".pdf"):
            pdf = pdfium.PdfDocument(data)
            pages = [pdf[i].render(scale=1.4).to_pil() for i in range(len(pdf))]
            pdf.close()
            text = read_pdf_lines(io.BytesIO(data))
            if text:
                for ln in text:
                    ln.page += page
                lines += text
            else:   # scanned PDF: OCR the rendered pages
                for img in pages:
                    used_ocr = True
                    lines += ocr_lines(img, page=page + 1 + pages.index(img))
            previews += pages
            page += len(pages)
        else:
            img = Image.open(io.BytesIO(data))
            img.load()
            page += 1
            used_ocr = True
            lines += ocr_lines(img, page=page)
            previews.append(img)
    return extract_from_lines(lines, "ocr" if used_ocr else "pdf"), previews


def start_reading(docs: list[tuple[str, bytes]]):
    with st.spinner("등기부를 읽고 있어요. 사진은 장당 5초 정도 걸려요."):
        try:
            res, previews = read_documents(docs)
        except Exception as exc:   # show, don't crash
            st.error(f"파일을 읽지 못했어요: {exc}")
            return
    st.session_state.extraction = res
    st.session_state.previews = previews
    st.session_state.last_docs = docs
    for k in ("chart_n", "chart_avg"):      # new document -> chart starts from its own values
        st.session_state.pop(k, None)
    init_edit_state(res)
    go(2)
    st.rerun()


# ---------------------------------------------------------------- step 1

def step_input():
    with st.container(key="card_hero"):
        md('<div class="hero-title">월세 계약 전,<br>보증금부터 확인하세요</div>'
           '<div class="hero-desc">등기부등본을 찍어 올리면 경매로 넘어가도 보증금을 얼마나 돌려받을 수 있을지 계산해 드려요.</div>'
           f'<div class="chip">{ICON_LOCK}업로드한 파일은 저장되지 않아요</div>')

    ocr = ocr_status()
    with st.container(key="card_doc"):
        sec("등기부 올리기", "등기사항전부증명서 2~4장. PDF가 가장 정확하고, 사진은 한 장씩 가까이서 찍어 주세요.")
        tab_cam, tab_file, tab_demo = st.tabs(["바로 찍기", "사진·PDF", "예시 체험"])

        with tab_cam:
            if not ocr["available"]:
                callout("이 PC에는 사진 인식(OCR)이 없어 사진을 읽을 수 없어요. PDF를 올려 주세요.", "warn")
            shot = st.camera_input("한 장씩 찍고 '이 장 추가'를 눌러 주세요", key="cam")
            shots = st.session_state.setdefault("shots", [])
            if st.button("이 장 추가", disabled=shot is None, width="stretch"):
                shots.append(shot.getvalue())
                st.toast(f"{len(shots)}장째 추가했어요")
            if shots:
                md(f'<div class="note">찍은 장 <b>{len(shots)}장</b></div>')
                if st.button("찍은 사진 모두 지우기", type="tertiary"):
                    shots.clear()
                    st.rerun()
            md('<div class="note">카메라가 안 켜지면 <b>사진·PDF</b> 탭에서 사진 찍기를 고르세요. '
               '폰 브라우저는 https 주소에서만 카메라를 허용해요.</div>')

        with tab_file:
            files = st.file_uploader("PNG·JPG·PDF, 여러 장 가능 (올린 순서가 페이지 순서)",
                                     type=["png", "jpg", "jpeg", "pdf"], accept_multiple_files=True,
                                     key="uploads")

        with tab_demo:
            labels = load_labels()
            md('<div class="note">가상 인물·가상 주소로 만든 예시 등기부로 전체 흐름을 체험해요.</div>')
            sid = st.selectbox("예시", list(labels),
                               format_func=lambda s: f"{s} · {labels[s]['scenario']}", key="demo_sid")
            has_photo = ocr["available"]
            mode = st.radio("어떤 파일로?", ["사진(OCR)", "PDF"] if has_photo else ["PDF"],
                            horizontal=True, key="demo_mode",
                            help="사진을 고르면 촬영본을 올린 것과 똑같이 OCR로 읽어요.")
            st.button("이 예시로 체험하기", type="primary", width="stretch",
                      on_click=prefill_demo, args=(sid, mode))

    with st.container(key="card_info"):
        sec("계약 정보", "금액은 만원 단위로 입력해 주세요.")
        st.number_input("내 보증금 (만원)", min_value=0, step=100, key="in_deposit")
        st.number_input("월세 (만원)", min_value=0, step=1, key="in_rent")
        st.selectbox("지역", REGIONS, format_func=lambda r: REGION_KO[r], key="in_region",
                     help="소액임차인 기준이 지역마다 달라요 (주택임대차보호법 시행령).")
        st.number_input("시세 (만원)", min_value=0, step=500, key="in_market",
                        help="이 집(다가구는 건물 전체)의 매매 시세. 국토부 실거래가·KB시세 등을 참고하세요.")
        st.number_input("건물 전체 세대 수 (모르면 0)", min_value=0, step=1, key="in_households",
                        help="다가구·다중주택이면 건물 전체 세대 수. 오피스텔·아파트는 0으로 두세요.")
        st.slider("낙찰률 (%)", 50, 100, step=1, key="in_rate",
                  help="경매에서 시세의 몇 %에 팔릴지 가정해요. 기본 70%.")
        with st.expander("계약일 (기본: 오늘)"):
            st.date_input("계약일", key="in_contract")

    docs = [(f"camera_{i + 1}.jpg", b) for i, b in enumerate(st.session_state.get("shots", []))]
    docs += [(f.name, f.getvalue()) for f in (files or [])]

    if st.session_state.pop("demo_pending", None):
        start_reading(st.session_state.pop("demo_docs"))
    if not docs and st.session_state.get("last_docs"):
        md(f'<div class="note">방금 읽은 파일 {len(st.session_state.last_docs)}개를 다시 써요 (메모리에만 있음). '
           '다른 등기부를 보려면 새로 올려 주세요.</div>')
        docs = st.session_state.last_docs

    with st.container(key="cta"):
        clicked = st.button("등기부 읽기", type="primary", width="stretch")
    if clicked:
        problems = []
        if not docs:
            problems.append("등기부 사진이나 PDF를 올려 주세요.")
        if not ocr["available"] and any(not n.lower().endswith(".pdf") for n, _ in docs):
            problems.append("사진 인식(OCR)이 없어 사진은 읽을 수 없어요. PDF만 올려 주세요.")
        if st.session_state.in_deposit <= 0:
            problems.append("보증금을 입력해 주세요.")
        if st.session_state.in_market <= 0:
            problems.append("시세를 입력해 주세요.")
        for p in problems:
            callout(p, "bad")
        if not problems:
            start_reading(docs)


def demo_photos(pdf_path: Path, sid: str) -> list[tuple[str, bytes]]:
    """Photo-like PNGs of a sample PDF, made in memory (same effect as tools/make_photos.py)."""
    import random
    import pypdfium2 as pdfium
    from tools.make_photos import LEVELS, photo_effect
    cfg = LEVELS["mild"]
    pdf = pdfium.PdfDocument(str(pdf_path))
    out = []
    for i in range(len(pdf)):
        page = pdf[i].render(scale=cfg["dpi"] / 72).to_pil()
        buf = io.BytesIO()
        photo_effect(page, random.Random(f"{sid}-{i}-mild"), cfg).save(buf, "PNG")
        out.append((f"{sid}_p{i + 1}.png", buf.getvalue()))
    pdf.close()
    return out


def prefill_demo(sid: str, mode: str):
    lab = load_labels()[sid]
    u = lab["user_inputs"]
    st.session_state.in_deposit = u["deposit"] // MAN
    st.session_state.in_rent = (u.get("monthly_rent") or 0) // MAN
    st.session_state.in_market = u["market_price"] // MAN
    st.session_state.in_region = "seoul" if lab["record"]["property"]["address"].startswith("서울") else "other"
    st.session_state.in_households = lab["record"]["property"].get("household_count") or 0
    st.session_state.pop("chart_avg", None)
    st.session_state.in_contract = dt.date.fromisoformat(u["contract_date"])
    st.session_state.in_rate = 70
    st.session_state.demo_other = u.get("other_tenants")
    if mode == "PDF":
        paths = [ROOT / lab["pdf"]]
    else:
        paths = sorted((ROOT / "samples_photo").glob(f"{sid}_p*.png"))
        if not paths:
            st.session_state.demo_docs = demo_photos(ROOT / lab["pdf"], sid)
            st.session_state.demo_pending = True
            return
    st.session_state.demo_docs = [(p.name, p.read_bytes()) for p in paths]
    st.session_state.demo_pending = True


# ---------------------------------------------------------------- step 2

def init_edit_state(res: ExtractionResult):
    ss = st.session_state
    ss.e_kind = res.building_kind.value or "모름"
    ss.e_usage = res.usage.value if res.usage.value in USAGES else "모름"
    ss.e_house = res.household_count.value or 0
    ss.e_owner = res.owner.value or ""
    ss.e_since = dt.date.fromisoformat(res.owner_since.value) if res.owner_since.value else None
    ss.e_trust = {True: "있음", False: "없음"}.get(res.trust.value, "모름")
    ss.e_seizure = {True: "있음", False: "없음"}.get(res.has_seizure.value, "모름")
    ss.e_eul_ok = res.eulgu_found
    ss.morts = [dict(rank=m.rank, amount=m.max_claim, date=m.date, joint=m.joint_collateral,
                     creditor=m.creditor, added=False) for m in res.mortgages or []]
    ss.jeons = [dict(rank=j.rank, amount=j.deposit, date=j.date, holder=j.holder, added=False)
                for j in res.jeonse or []]
    for i, m in enumerate(ss.morts):
        ss[f"m_amt_{i}"] = m["amount"].value
        ss[f"m_date_{i}"] = dt.date.fromisoformat(m["date"].value) if m["date"].value else None
        ss[f"m_joint_{i}"] = bool(m["joint"].value)
        ss[f"m_del_{i}"] = False
    for i, j in enumerate(ss.jeons):
        ss[f"j_amt_{i}"] = j["amount"].value
        ss[f"j_date_{i}"] = dt.date.fromisoformat(j["date"].value) if j["date"].value else None
        ss[f"j_del_{i}"] = False


def box(key: str, fields: list[Field | None]):
    """Row container; yellow with a flag when any field is uncertain or unread."""
    warn = any(f is None or f.value is None or f.needs_check for f in fields)
    c = st.container(key=("warn_" if warn else "ok_") + key)
    if warn:
        c.markdown('<span class="flag">확인 필요 · 원본과 대조해 주세요</span>', unsafe_allow_html=True)
    return c


def add_row(kind: str):
    ss = st.session_state
    rows = ss.morts if kind == "m" else ss.jeons
    i = len(rows)
    empty = Field(None, None, 0.0, True)
    row = dict(rank=None, amount=empty, date=empty, added=True,
               joint=Field(False), creditor=empty, holder=empty)
    rows.append(row)
    ss[f"{kind}_amt_{i}"] = None
    ss[f"{kind}_date_{i}"] = None
    ss[f"{kind}_del_{i}"] = False
    if kind == "m":
        ss[f"m_joint_{i}"] = False


def step_review():
    ss = st.session_state
    res: ExtractionResult = ss.extraction
    st.button("‹ 다시 올리기", type="tertiary", on_click=go, args=(1,))
    kind = "사진" if res.source_kind == "ocr" else "PDF"
    md(f'<div class="page-t">추출 결과 확인</div>'
       f'<div class="page-s">{kind}에서 읽은 값이에요. 노란 칸은 확실하지 않은 값이니 원본과 대조해 고쳐 주세요. '
       '여기서 고친 값으로 진단해요.</div>')
    if ss.get("previews"):
        with st.expander(f"원본 보기 ({len(ss.previews)}장)"):
            for i, img in enumerate(ss.previews, 1):
                st.image(img, caption=f"{i}쪽", width="stretch")
    for w in res.warnings:
        callout(esc(w), "warn")

    with st.container(key="card_building"):
        sec("건물")
        with box("kind", [res.building_kind, res.usage]):
            st.selectbox("건물 종류", ["집합건물", "건물", "모름"], key="e_kind",
                         help="오피스텔·아파트처럼 호실별 등기면 집합건물, 다가구는 건물")
            src_line(res.building_kind.source)
            st.selectbox("용도", USAGES, key="e_usage")
            src_line(res.usage.source)
        if ss.e_usage in MULTI_UNIT_USAGES:
            with box("house", [res.household_count]):
                st.number_input("등기부상 세대 수 (모르면 0)", min_value=0, step=1, key="e_house")
                src_line(res.household_count.source)
                if ss.in_households:
                    md(f'<div class="note">처음 화면에서 입력한 <b>{ss.in_households}세대</b>를 우선 써요.</div>')

    with st.container(key="card_gapgu"):
        sec("갑구 · 소유권")
        if not res.gapgu_found:
            callout("갑구를 찾지 못했어요. 원본을 보고 직접 입력해 주세요.", "bad")
        with box("owner", [res.owner]):
            st.text_input("현재 소유자", key="e_owner", help="계약서의 임대인과 같은 사람인지 꼭 확인하세요.")
            src_line(res.owner.source)
        with box("since", [res.owner_since]):
            st.date_input("소유권 취득일 (접수일)", key="e_since", min_value=dt.date(1950, 1, 1),
                          max_value=dt.date(2100, 1, 1), format="YYYY-MM-DD")
            src_line(res.owner_since.source)
        with box("trust", [res.trust]):
            st.radio("신탁등기", ["없음", "있음", "모름"], key="e_trust", horizontal=True)
            src_line(res.trust.source)
        with box("seizure", [res.has_seizure]):
            st.radio("압류·가압류·경매개시결정", ["없음", "있음", "모름"], key="e_seizure", horizontal=True)
            src_line(res.has_seizure.source)

    with st.container(key="card_eulgu"):
        sec("을구 · 근저당과 전세권")
        if not res.eulgu_found:
            callout("을구를 찾지 못했어요. 원본에 을구가 없거나 근저당이 정말 없다면 아래를 체크해 주세요. "
                    "체크하지 않으면 판정을 보류해요.", "bad")
            st.checkbox("을구를 확인했고, 아래 목록이 전부예요", key="e_eul_ok")
        for i, m in enumerate(ss.morts):
            with box(f"m{i}", [m["amount"], m["date"]]):
                title = f"근저당 {m['rank']}번" if m["rank"] else "근저당 (순위번호 미확인)"
                md(f'<div class="row-t">{title}{" · 직접 추가" if m["added"] else ""}</div>')
                st.number_input("채권최고액 (원)", min_value=0, step=1_000_000, key=f"m_amt_{i}",
                                placeholder="못 읽음: 원본 보고 입력")
                if ss.get(f"m_amt_{i}"):
                    md(f'<div class="note">= <b>{ss[f"m_amt_{i}"]:,}원</b></div>')
                src_line(m["amount"].source)
                st.date_input("설정일 (접수일)", key=f"m_date_{i}", min_value=dt.date(1950, 1, 1),
                              max_value=dt.date(2100, 1, 1), format="YYYY-MM-DD")
                if m["date"].source != m["amount"].source:
                    src_line(m["date"].source)
                st.checkbox("공동담보 표기 있음", key=f"m_joint_{i}")
                st.checkbox("이 항목 빼기 (말소된 것이거나 잘못 읽은 것)", key=f"m_del_{i}")
        if not ss.morts:
            md('<div class="note">살아 있는 근저당이 없어요.</div>')
        st.button("+ 근저당 추가", on_click=add_row, args=("m",), width="stretch")
        for i, j in enumerate(ss.jeons):
            with box(f"j{i}", [j["amount"], j["date"]]):
                md(f'<div class="row-t">전세권 {j["rank"] or "(순위번호 미확인)"}번</div>')
                st.number_input("전세금 (원)", min_value=0, step=1_000_000, key=f"j_amt_{i}",
                                placeholder="못 읽음: 원본 보고 입력")
                if ss.get(f"j_amt_{i}"):
                    md(f'<div class="note">= <b>{ss[f"j_amt_{i}"]:,}원</b></div>')
                src_line(j["amount"].source)
                st.date_input("설정일 (접수일)", key=f"j_date_{i}", min_value=dt.date(1950, 1, 1),
                              max_value=dt.date(2100, 1, 1), format="YYYY-MM-DD")
                st.checkbox("이 항목 빼기", key=f"j_del_{i}")
        st.button("+ 전세권 추가", on_click=add_row, args=("j",), width="stretch")
        if res.excluded:
            with st.expander(f"말소되어 계산에서 뺀 항목 {len(res.excluded)}건"):
                for x in res.excluded:
                    md(f'<div class="row-t" style="font-size:14px">{x.section} {x.rank or "?"}번 '
                       f'{esc(x.purpose)} · {x.reason}</div>')
                    src_line(x.source)

    with st.container(key="cta"):
        st.button("진단하기", type="primary", width="stretch", on_click=go, args=(3,))


def edited_registry() -> ExtractionResult:
    """ExtractionResult rebuilt from what the user confirmed on step 2."""
    ss = st.session_state
    res: ExtractionResult = ss.extraction

    def fld(orig: Field, new):
        if new == orig.value:
            return Field(new, orig.source, 1.0, False)
        return Field(new, f"[사용자 수정] {orig.source or ''}".strip(), 1.0, False)

    def iso(d):
        return d.isoformat() if d else None

    tri = {"있음": True, "없음": False, "모름": None}
    house = ss.in_households or ss.get("e_house") or None
    morts, jeons = [], []
    for i, m in enumerate(ss.morts):
        if ss[f"m_del_{i}"]:
            continue
        src = "[사용자 추가]" if m["added"] else None
        a, d = m["amount"], m["date"]
        morts.append(MortgageItem(
            m["rank"], fld(Field(a.value, src or a.source), ss[f"m_amt_{i}"]),
            fld(Field(d.value, src or d.source), iso(ss[f"m_date_{i}"])), m["creditor"],
            fld(Field(bool(m["joint"].value), src or m["joint"].source), ss[f"m_joint_{i}"]), []))
    for i, j in enumerate(ss.jeons):
        if ss[f"j_del_{i}"]:
            continue
        src = "[사용자 추가]" if j["added"] else None
        a, d = j["amount"], j["date"]
        jeons.append(JeonseItem(j["rank"], fld(Field(a.value, src or a.source), ss[f"j_amt_{i}"]),
                                fld(Field(d.value, src or d.source), iso(ss[f"j_date_{i}"])),
                                j["holder"], []))
    eul_known = res.eulgu_found or ss.e_eul_ok or morts or jeons
    joint = next((m.joint_collateral for m in morts if m.joint_collateral.value), Field(False))
    return replace(
        res,
        building_kind=fld(res.building_kind, None if ss.e_kind == "모름" else ss.e_kind),
        usage=fld(res.usage, None if ss.e_usage == "모름" else ss.e_usage),
        household_count=Field(house, "사용자 입력" if ss.in_households else res.household_count.source),
        owner=fld(res.owner, ss.e_owner or None),
        owner_since=fld(res.owner_since, iso(ss.e_since)),
        trust=fld(res.trust, tri[ss.e_trust]),
        has_seizure=fld(res.has_seizure, tri[ss.e_seizure]),
        mortgages=morts if eul_known else None,
        jeonse=jeons if eul_known else None,
        joint_collateral=joint if eul_known else Field(None),
        warnings=[],   # already shown on step 2
    )


def user_inputs() -> UserInputs:
    ss = st.session_state
    from core.rules import OtherTenants
    other = ss.get("demo_other")
    return UserInputs(
        market_price=ss.in_market * MAN, deposit=ss.in_deposit * MAN,
        contract_date=ss.in_contract.isoformat(), region=ss.in_region,
        auction_rate=Decimal(ss.in_rate) / 100, monthly_rent=ss.in_rent * MAN,
        other_tenants=OtherTenants(**other) if other else None)


# ---------------------------------------------------------------- step 3

GRADE_CLASS = {DANGER: "danger", CAUTION: "caution", SAFE: "safe", PENDING: "pending"}


def fmt_num(n) -> str:
    def one(v):
        if v is None:
            return "미상"
        if isinstance(v, float) and v <= 1.5:
            return f"{v:.0%}" if n.name in ("회수율", "낙찰률") else f"{v}"
        return f"{v:,}원" if isinstance(v, int) and v >= 1000 else f"{v:,}"
    return f"{one(n.value)} ~ {one(n.max_value)}" if n.is_range else one(n.value)


def big_amount(won: int) -> str:
    """'2,333<span>만원</span>' for the hero number."""
    if won >= 100_000_000:
        return esc(man(won))
    return f"{round(won / MAN):,}<span>만원</span>"


def step_report():
    ss = st.session_state
    reg = edited_registry()
    inp = user_inputs()
    d = diagnose(reg, inp)
    st.button("‹ 추출 결과로", type="tertiary", on_click=go, args=(2,))

    # 1. grade + recovery
    rec, rate = d.recovery, d.recovery_rate
    if rec.value is None:
        amount = "계산 보류"
        line = "읽지 못한 값이 있어 회수액을 계산하지 않았어요"
        bar = ""
        note = "확인할 값: " + ", ".join(d.missing)
    else:
        if rec.is_range:
            amount = f"{round(rec.value / MAN):,}~{round(rec.max_value / MAN):,}<span>만원</span>"
            line = (f"보증금 {man(inp.deposit)} 중 {man(rec.value)}~{man(rec.max_value)} 회수 예상 "
                    f"({rate.value:.0%}~{rate.max_value:.0%})")
            bar = (f'<div class="bar"><i class="range" style="width:{rate.max_value * 100:.0f}%"></i>'
                   f'<i style="width:{rate.value * 100:.0f}%"></i></div>')
        else:
            amount = big_amount(rec.value)
            line = f"보증금 {man(inp.deposit)} 중 {man(rec.value)} 회수 예상 ({rate.value:.0%})"
            bar = f'<div class="bar"><i style="width:{rate.value * 100:.0f}%"></i></div>'
        note = f"낙찰률 {ss.in_rate}% 가정 · 추정값이며 확정 금액이 아니에요"
    md(f'<div class="hero {GRADE_CLASS[d.grade]}"><span class="pill">{d.grade}</span>'
       f'<div class="hero-label">예상 회수액</div><div class="hero-amt">{amount}</div>'
       f'<div class="hero-line">{esc(line)}</div>{bar}<div class="hero-note">{esc(note)}</div></div>')

    # 2. reasons
    with st.container(key="card_reasons"):
        sec("왜 이 등급인가요?")
        items = []
        for h in d.rules:
            dot = ("d-warn" if h.rule.startswith("W_") else "d-info" if h.rule.startswith("I_")
                   else f"d-{GRADE_CLASS[h.grade]}")
            evs = "".join(f'<div class="ev">{esc(ev)}</div>' for ev in h.evidence if ev)
            items.append(f'<div class="reason"><span class="dot {dot}"></span><div><b>{esc(h.message)}</b>{evs}</div></div>')
        md("".join(items))
        other_warn = [w for w in d.warnings if "최초 담보 설정일" not in w]
        for w in other_warn:
            md(f'<div class="note">참고 · {esc(w)}</div>')

        # 3. calculation
        with st.expander("계산 과정 펼치기"):
            md('<div class="note" style="margin-bottom:6px">주택가액 = 시세 × 낙찰률<br>'
               '최우선변제 = 소액임차인마다 min(한도, 보증금). 합계가 주택가액의 1/2을 넘으면 그 1/2을 각자 금액 비율로 나눔<br>'
               '선순위 총액 = 근저당 채권최고액 + 선순위 전세금 + (다른 세대 보증금 − 그 최우선변제분)<br>'
               '회수 예상액 = 내 최우선변제 + min(남은 보증금, max(0, 주택가액 − 최우선변제 합계 − 선순위 총액))</div>')
            rows = []
            for n in d.numbers + [rec, rate]:
                tag = '<span class="est">추정</span>' if n.estimated else ""
                meta = esc(n.source) + (f"<br>가정 · {esc(n.assumption)}" if n.assumption else "")
                rows.append(f'<div class="calc"><div><div class="k">{esc(n.name)}{tag}</div>'
                            f'<div class="m">{meta}</div></div><div class="v">{esc(fmt_num(n))}</div></div>')
            md("".join(rows))

    # 4. households chart
    households_chart(reg, inp, d)

    # 5. negotiation
    negotiation_card(reg, inp, d)

    # 6. questions / clauses
    with st.container(key="card_advice"):
        sec("중개사에게 물어볼 것 · 특약 문구", "코드 칸 오른쪽 위 아이콘을 누르면 복사돼요.")
        adv = advice_for(d, reg)
        if not adv:
            md('<div class="note">감지된 위험이 없어 따로 제안할 특약이 없어요. 잔금 전에 등기부를 한 번 더 떼어 보세요.</div>')
        for a in adv:
            md(f'<span class="topic">{esc(a.topic)}</span>')
            if a.questions:
                md('<div class="sub-t">질문</div>')
                st.code("\n".join(f"- {q}" for q in a.questions), language=None, wrap_lines=True)
            if a.clauses:
                md('<div class="sub-t">특약 문구</div>')
                st.code("\n".join(a.clauses), language=None, wrap_lines=True)

    # 7. disclaimer
    md('<div class="legal">이 결과는 법적 효력이 없는 추정값이에요. 시세·낙찰률·다른 세입자 보증금 같은 가정과 '
       '등기부에서 읽은 값에 따라 달라지며, 경매비용·세금 등은 반영하지 않았어요. '
       '위험이나 주의가 나왔다면 계약 전에 HUG(주택도시보증공사) 전세보증금반환보증 가입 가능 여부를 '
       '확인하거나, 대한법률구조공단(국번 없이 132)에 상담하세요.</div>')
    st.button("처음부터 다시", width="stretch", on_click=reset_all)


def households_chart(reg: ExtractionResult, inp: UserInputs, d):
    with st.container(key="card_chart"):
        sec("세대가 많을수록 먼저 받는 돈이 줄어요",
            "소액임차인은 경매에서 근저당보다 먼저 최우선변제금을 받아요. 하지만 그 합계는 주택가액의 절반까지라, "
            "세대가 많으면 그 절반을 나눠 가져요.")
        if reg.building_kind.value == "집합건물":
            callout("오피스텔·아파트는 호실마다 따로 등기되어 다른 호실 세대 수와 무관해요. "
                    "아래는 같은 조건의 다가구였다면 어떻게 되는지 보여 주는 비교예요.", "info")
        threshold, limit = d.number("소액임차인 기준").value, d.number("최우선변제 한도").value
        house = d.number("주택가액").value
        mort = None if reg.mortgages is None or any(m.max_claim.value is None for m in reg.mortgages) \
            else sum(m.max_claim.value for m in reg.mortgages)
        jeon = sum(j.deposit.value or 0 for j in reg.jeonse or [])
        now = reg.household_count.value or 1
        top = max(40, now * 2)
        st.session_state.setdefault("chart_n", min(now, top))
        n_sel = st.slider("건물 전체 세대 수", 1, top, key="chart_n")
        lo_avg, hi_avg = AVG_DEPOSIT_RANGE[inp.region]
        st.session_state.setdefault("chart_avg", inp.deposit // MAN)
        avg = st.number_input("다른 세대의 평균 보증금 (만원)", min_value=0, step=100, key="chart_avg",
                              help=f"기본값은 내 보증금과 같다고 가정. 참고 범위 {lo_avg // MAN:,}~{hi_avg // MAN:,}만원(가정값)")
        avg_won = avg * MAN

        rows, cap_from = [], None
        for n in range(1, top + 1):
            s = _scenario(house, mort or 0, jeon, inp.deposit, [avg_won] * (n - 1), threshold, limit)
            if s.cap_applied and cap_from is None:
                cap_from = n
            rows.append({"세대 수": n, "구분": "내 최우선변제", "금액(만원)": s.my_priority / MAN})
            if mort is not None:
                rows.append({"세대 수": n, "구분": "회수 예상액", "금액(만원)": s.recovery / MAN})
        df = pd.DataFrame(rows)
        sel = _scenario(house, mort or 0, jeon, inp.deposit, [avg_won] * (n_sel - 1), threshold, limit)
        one = _scenario(house, mort or 0, jeon, inp.deposit, [], threshold, limit)

        diff = (sel.my_priority - one.my_priority) / MAN
        d1 = (f'<div class="d down">1세대보다 {abs(diff):,.0f}만원 적음</div>' if diff < 0
              else '<div class="d flat">1세대와 같음</div>')
        t2 = (f'<div class="tile"><div class="k">회수 예상액</div><div class="v">{man(sel.recovery)}</div>'
              f'<div class="d flat">회수율 {sel.recovery / inp.deposit:.0%}</div></div>' if mort is not None else "")
        md(f'<div class="tiles"><div class="tile"><div class="k">먼저 받는 돈 · {n_sel}세대</div>'
           f'<div class="v">{man(sel.my_priority)}</div>{d1}</div>{t2}</div>')

        color = alt.Scale(domain=["내 최우선변제", "회수 예상액"], range=["#3182F6", "#8B95A1"])
        base = alt.Chart(df).encode(
            x=alt.X("세대 수:Q", scale=alt.Scale(domain=[1, top]), axis=alt.Axis(tickMinStep=1),
                    title="건물 전체 세대 수"),
            y=alt.Y("금액(만원):Q", scale=alt.Scale(domain=[0, inp.deposit / MAN * 1.1]),
                    title="금액 (만원)"),
            color=alt.Color("구분:N", scale=color, legend=alt.Legend(orient="bottom", title=None, symbolOpacity=1)))
        # recovery drawn wide and pale underneath, priority thin on top: both stay
        # visible even where they coincide (e.g. nothing left after the mortgage)
        rec_line = base.transform_filter(alt.datum["구분"] == "회수 예상액").mark_line(
            strokeWidth=8, opacity=0.3, interpolate="step-after")
        pri_line = base.transform_filter(alt.datum["구분"] == "내 최우선변제").mark_line(
            strokeWidth=3, interpolate="step-after")
        pts = base.transform_filter(alt.datum["세대 수"] == n_sel).mark_point(size=130, filled=True, opacity=1)
        deposit_rule = alt.Chart(pd.DataFrame({"y": [inp.deposit / MAN]})).mark_rule(
            strokeDash=[5, 4], color="#B0B8C1").encode(y=alt.Y("y:Q", title="금액 (만원)"))
        deposit_txt = alt.Chart(pd.DataFrame({"y": [inp.deposit / MAN], "t": ["내 보증금"], "x": [top]})).mark_text(
            align="right", dy=-8, color="#8B95A1", fontSize=12).encode(
            x=alt.X("x:Q", title="건물 전체 세대 수"), y=alt.Y("y:Q", title="금액 (만원)"), text="t:N")
        sel_rule = alt.Chart(pd.DataFrame({"x": [n_sel]})).mark_rule(color="#4E5968", strokeWidth=1).encode(
            x=alt.X("x:Q", title="건물 전체 세대 수"))
        chart = ((rec_line + pri_line + pts + deposit_rule + deposit_txt + sel_rule)
                 .properties(height=260)
                 .configure_view(strokeWidth=0)
                 .configure_axis(gridColor="#F2F4F6", domainColor="#E5E8EB", tickColor="#E5E8EB",
                                 labelColor="#8B95A1", titleColor="#8B95A1", labelFontSize=11, titleFontSize=12,
                                 labelFont=CHART_FONT, titleFont=CHART_FONT, titleFontWeight=600)
                 .configure_legend(labelColor="#4E5968", labelFontSize=12, labelFont=CHART_FONT)
                 .configure_text(font=CHART_FONT)
                 .configure(background="#FFFFFF"))
        st.altair_chart(chart, width="stretch")
        if inp.deposit > threshold:
            md(f'<div class="note">내 보증금이 소액임차인 기준({man(threshold)})을 넘어 최우선변제는 0원이에요.</div>')
        elif avg_won > threshold:
            md('<div class="note">다른 세대 보증금이 소액 기준을 넘는다고 가정해 그 세대들은 최우선변제를 나누지 않아요.</div>')
        elif cap_from:
            md(f'<div class="note">이 조건에서는 <b>{cap_from}세대</b>부터 주택가액의 1/2 한도({man(house // 2)})에 걸려 '
               '내 몫이 줄어들기 시작해요.</div>')
        md(f'<div class="note">가정 · 낙찰률 {st.session_state.in_rate}%, 다른 세대 평균 보증금 {avg:,}만원, '
           '다른 세대 모두 소액임차인 기준 이하이면 최우선변제 대상.</div>')


def negotiation_card(reg: ExtractionResult, inp: UserInputs, d):
    with st.container(key="card_nego"):
        sec("협상 카드")
        if d.grade == PENDING:
            md('<div class="note">읽지 못한 값이 있어 안전한 보증금을 계산하지 않았어요.</div>')
            return
        if any(h.rule in ("R_TRUST", "R_SEIZURE") for h in d.rules):
            callout("신탁·압류 같은 위험은 보증금을 낮춰도 해결되지 않아요. 등기 정리(해제·동의서)가 먼저예요.", "bad")
            return
        cap = safe_deposit_cap(reg, inp)
        target = 1.0
        if cap is None:
            md('<div class="note">계산할 수 없어요.</div>')
            return
        if cap >= inp.deposit:
            callout(f"지금 보증금 {man(inp.deposit)}도 계산상 전액 회수 범위예요 (안전 상한 약 {man(cap)}).", "good")
            return
        if cap == 0:
            cap, target = safe_deposit_cap(reg, inp, target=0.8), 0.8
            if not cap:
                callout("이 집은 보증금을 얼마로 낮춰도 계산상 80% 이상 돌려받기 어려워요. 계약을 다시 생각해 보세요.", "bad")
                return
            callout("보증금을 낮춰도 전액 회수는 어려워요. 아래는 <b>80% 이상</b> 돌려받는 조합이에요.", "warn")
        else:
            callout(f"계산상 전액 돌려받을 수 있는 보증금 상한은 <b>{man(cap)}</b>이에요.", "info")
        # cap, 80%, 60% of it, each floored to 100만원
        options = sorted({cap * f // 10 // 1_000_000 * 1_000_000 for f in (10, 8, 6)} - {0}, reverse=True)
        base_rent = inp.monthly_rent or 0
        cards = []
        for dep in options:
            add = (inp.deposit - dep) * CONVERSION_PER_10M // 10_000_000
            r = diagnose(reg, replace(inp, deposit=dep)).recovery
            cards.append(f'<div class="opt"><div class="opt-row"><span>보증금</span><b>{man(dep)}</b></div>'
                         f'<div class="opt-row"><span>월세</span><b>{man(base_rent + add, 1)}<em>+{man(add, 1)}</em></b></div>'
                         f'<div class="opt-foot">회수 예상 {man(r.value)} · {r.value / dep:.0%}</div></div>')
        md("".join(cards))
        md(f'<div class="note" style="margin-top:8px">가정 · 전월세 전환율 보증금 1,000만원 = 월세 4만원(연 4.8%). '
           f'실제 법정 상한(주택임대차보호법 시행령 제9조)이나 시장 관행과 다를 수 있어요. 회수율 목표 {target:.0%}, '
           '추정 범위가 있으면 나쁜 쪽 기준.</div>')


# ---------------------------------------------------------------- main

def main():
    ss = st.session_state
    # Streamlit drops a widget's state when the widget is not drawn in a run;
    # re-assigning keeps inputs alive while the user is on another step.
    for k in list(ss.keys()):
        if k.startswith(("in_", "e_", "m_", "j_", "chart_", "demo_sid", "demo_mode")):
            ss[k] = ss[k]
    ss.setdefault("step", 1)
    ss.setdefault("in_deposit", 0)
    ss.setdefault("in_rent", 0)
    ss.setdefault("in_region", "seoul")
    ss.setdefault("in_market", 0)
    ss.setdefault("in_households", 0)
    ss.setdefault("in_rate", 70)
    ss.setdefault("in_contract", dt.date.today())
    if ss.step >= 2 and "extraction" not in ss:
        ss.step = 1
    app_bar(ss.step)
    {1: step_input, 2: step_review, 3: step_report}[ss.step]()


main()
