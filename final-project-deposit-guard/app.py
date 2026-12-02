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

st.set_page_config(page_title="자취도우미", page_icon="🏠", layout="centered",
                   initial_sidebar_state="collapsed")

st.markdown("""
<style>
.block-container {padding-top: 1.2rem; padding-bottom: 4rem; max-width: 720px;}
[class*="st-key-warn_"] {background: #FFF6D5; border-left: 5px solid #E0A800;
  border-radius: 8px; padding: 10px 12px 4px 12px;}
[class*="st-key-ok_"] {border-left: 5px solid #D0D7DE; border-radius: 8px; padding: 6px 12px 2px 12px;}
.src {font-size: 0.78rem; color: #57606A; font-family: ui-monospace, Menlo, Consolas, monospace;
  word-break: break-all; margin: -4px 0 10px 0;}
.warnbadge {font-size: 0.85rem; color: #7A5300; font-weight: 600; margin-bottom: 2px;}
.grade {border-radius: 14px; padding: 18px 18px 14px 18px; margin: 4px 0 14px 0; color: #fff;}
.grade .g {font-size: 2.1rem; font-weight: 800; line-height: 1.2;}
.grade .r {font-size: 1.15rem; font-weight: 600; margin-top: 6px; line-height: 1.45;}
.grade .s {font-size: 0.85rem; opacity: 0.9; margin-top: 6px;}
.g-danger {background: #C62828;} .g-caution {background: #B26A00;}
.g-safe {background: #2E7D32;} .g-pending {background: #546E7A;}
.quote {border-left: 3px solid #AAB4BE; padding: 2px 10px; margin: 2px 0 8px 4px;
  font-size: 0.8rem; color: #444; font-family: ui-monospace, Menlo, Consolas, monospace; word-break: break-all;}
.est {background: #EEF2FF; color: #3730A3; border-radius: 6px; padding: 0 6px; font-size: 0.75rem;}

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


def src_line(text: str | None):
    if text:
        st.markdown(f'<div class="src">원문: {esc(text)}</div>', unsafe_allow_html=True)


def go(step: int):
    st.session_state.step = step


def reset_all():
    for k in list(st.session_state.keys()):
        del st.session_state[k]


def load_labels() -> dict:
    return {p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((ROOT / "labels").glob("S*.json"))}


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
    with st.spinner("등기부를 읽는 중입니다… (사진은 장당 5초 정도)"):
        try:
            res, previews = read_documents(docs)
        except Exception as exc:   # show, don't crash
            st.error(f"파일을 읽지 못했습니다: {exc}")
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
    st.title("🏠 자취도우미")
    st.caption("월세 계약 전에 등기부를 보고 보증금을 돌려받을 수 있을지 계산해 봅니다.")
    st.info("🔒 업로드한 파일은 저장되지 않습니다. 이 화면을 닫으면 메모리에서도 사라집니다.")

    ocr = ocr_status()
    st.subheader("1. 등기부 올리기")
    st.caption("등기사항전부증명서 2~4장. PDF가 가장 정확하고, 사진은 한 장씩 가까이서 찍어 주세요.")
    tab_cam, tab_file, tab_demo = st.tabs(["📷 바로 찍기", "🖼️ 사진·PDF 올리기", "🧪 예시로 체험"])

    with tab_cam:
        if not ocr["available"]:
            st.warning("이 PC에 사진 인식(OCR)이 설치되어 있지 않아 사진은 읽을 수 없습니다. PDF를 올려 주세요.")
        shot = st.camera_input("한 장씩 찍고 '이 장 추가'를 누르세요", key="cam")
        shots = st.session_state.setdefault("shots", [])
        if st.button("이 장 추가", disabled=shot is None, width="stretch"):
            shots.append(shot.getvalue())
            st.toast(f"{len(shots)}장째 추가했습니다")
        if shots:
            st.write(f"찍은 장: **{len(shots)}장**")
            if st.button("찍은 사진 모두 지우기", width="stretch"):
                shots.clear()
                st.rerun()
        st.caption("카메라가 안 켜지면 '사진·PDF 올리기' 탭에서 사진 찍기를 고르세요. "
                   "폰 브라우저는 https 주소에서만 카메라를 허용합니다.")

    with tab_file:
        files = st.file_uploader("PNG·JPG·PDF, 여러 장 가능 (올린 순서 = 페이지 순서)",
                                 type=["png", "jpg", "jpeg", "pdf"], accept_multiple_files=True,
                                 key="uploads")

    with tab_demo:
        labels = load_labels()
        st.caption("합성 예시 등기부(가상 인물·가상 주소)로 전체 흐름을 체험합니다.")
        sid = st.selectbox("예시", list(labels),
                           format_func=lambda s: f"{s} · {labels[s]['scenario']}", key="demo_sid")
        has_photo = (ROOT / "samples_photo" / f"{sid}_p1.png").exists() and ocr["available"]
        mode = st.radio("어떤 파일로?", ["사진(OCR)", "PDF"] if has_photo else ["PDF"],
                        horizontal=True, key="demo_mode",
                        help="사진을 고르면 촬영본을 올린 것과 똑같이 OCR로 읽습니다.")
        st.button("이 예시로 체험하기", type="primary", width="stretch",
                  on_click=prefill_demo, args=(sid, mode))

    st.subheader("2. 계약 정보")
    st.caption("금액은 만원 단위로 입력하세요.")
    st.number_input("내 보증금 (만원)", min_value=0, step=100, key="in_deposit")
    st.number_input("월세 (만원)", min_value=0, step=1, key="in_rent")
    st.selectbox("지역", REGIONS, format_func=lambda r: REGION_KO[r], key="in_region",
                 help="소액임차인 기준이 지역마다 다릅니다 (주택임대차보호법 시행령).")
    st.number_input("시세 (만원)", min_value=0, step=500, key="in_market",
                    help="이 집(다가구는 건물 전체)의 매매 시세. 국토부 실거래가·KB시세 등을 참고하세요.")
    st.number_input("건물 전체 세대 수 (모르면 0)", min_value=0, step=1, key="in_households",
                    help="다가구·다중주택이면 건물 전체 세대 수. 오피스텔·아파트는 0으로 두세요.")
    st.slider("낙찰률 (%)", 50, 100, step=1, key="in_rate",
              help="경매에서 시세의 몇 %에 팔릴지 가정합니다. 기본 70%.")
    with st.expander("계약일 (기본: 오늘)"):
        st.date_input("계약일", key="in_contract")

    docs = [(f"camera_{i + 1}.jpg", b) for i, b in enumerate(st.session_state.get("shots", []))]
    docs += [(f.name, f.getvalue()) for f in (files or [])]

    if st.session_state.pop("demo_pending", None):
        start_reading(st.session_state.pop("demo_docs"))
    if not docs and st.session_state.get("last_docs"):
        st.caption(f"방금 읽은 파일 {len(st.session_state.last_docs)}개를 다시 씁니다 (메모리에만 있음). "
                   "다른 등기부를 보려면 새로 올리세요.")
        docs = st.session_state.last_docs

    if st.button("등기부 읽기 →", type="primary", width="stretch"):
        problems = []
        if not docs:
            problems.append("등기부 사진이나 PDF를 올려 주세요.")
        if not ocr["available"] and any(not n.lower().endswith(".pdf") for n, _ in docs):
            problems.append("사진 인식(OCR)이 없어 사진은 읽을 수 없습니다. PDF만 올려 주세요.")
        if st.session_state.in_deposit <= 0:
            problems.append("보증금을 입력해 주세요.")
        if st.session_state.in_market <= 0:
            problems.append("시세를 입력해 주세요.")
        for p in problems:
            st.error(p)
        if not problems:
            start_reading(docs)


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
    """Bordered box; yellow with a badge when any field is uncertain or unread."""
    warn = any(f is None or f.value is None or f.needs_check for f in fields)
    c = st.container(key=("warn_" if warn else "ok_") + key)
    if warn:
        c.markdown('<div class="warnbadge">⚠️ 확인 필요: 원본과 대조해 고쳐 주세요</div>',
                   unsafe_allow_html=True)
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
    st.title("추출 결과 확인")
    kind = "사진(OCR)" if res.source_kind == "ocr" else "PDF"
    st.caption(f"{kind}에서 읽은 값입니다. 노란 칸은 확실하지 않거나 못 읽은 값이니 원본과 대조해 고쳐 주세요. "
               "여기서 고친 값으로 진단합니다.")
    if ss.get("previews"):
        with st.expander(f"📄 원본 보기 ({len(ss.previews)}장)"):
            for i, img in enumerate(ss.previews, 1):
                st.image(img, caption=f"{i}쪽", width="stretch")
    for w in res.warnings:
        st.warning(w)

    st.subheader("건물")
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
                st.caption(f"1단계에서 입력한 세대 수 {ss.in_households}세대를 우선 사용합니다.")

    st.subheader("갑구 · 소유권")
    if not res.gapgu_found:
        st.error("갑구를 찾지 못했습니다. 원본을 보고 직접 입력해 주세요.")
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

    st.subheader("을구 · 근저당과 전세권")
    if not res.eulgu_found:
        st.error("을구를 찾지 못했습니다. 원본에 을구가 없거나 근저당이 정말 없다면 아래를 체크하세요. "
                 "체크하지 않으면 판정을 보류합니다.")
        st.checkbox("을구를 확인했고, 아래 목록이 전부입니다", key="e_eul_ok")
    for i, m in enumerate(ss.morts):
        with box(f"m{i}", [m["amount"], m["date"]]):
            title = f"근저당 {m['rank']}번" if m["rank"] else "근저당 (순위번호 미확인)"
            st.markdown(f"**{title}**" + (" · 직접 추가" if m["added"] else ""))
            st.number_input("채권최고액 (원)", min_value=0, step=1_000_000, key=f"m_amt_{i}",
                            placeholder="못 읽음: 원본 보고 입력")
            if ss.get(f"m_amt_{i}"):
                st.caption(f"= {ss[f'm_amt_{i}']:,}원")
            src_line(m["amount"].source)
            st.date_input("설정일 (접수일)", key=f"m_date_{i}", min_value=dt.date(1950, 1, 1),
                          max_value=dt.date(2100, 1, 1), format="YYYY-MM-DD")
            if m["date"].source != m["amount"].source:
                src_line(m["date"].source)
            st.checkbox("공동담보 표기 있음", key=f"m_joint_{i}")
            st.checkbox("이 항목 빼기 (말소된 것이거나 잘못 읽은 것)", key=f"m_del_{i}")
    st.button("+ 근저당 추가", on_click=add_row, args=("m",), width="stretch")
    for i, j in enumerate(ss.jeons):
        with box(f"j{i}", [j["amount"], j["date"]]):
            st.markdown(f"**전세권 {j['rank'] or '(순위번호 미확인)'}번**")
            st.number_input("전세금 (원)", min_value=0, step=1_000_000, key=f"j_amt_{i}",
                            placeholder="못 읽음: 원본 보고 입력")
            if ss.get(f"j_amt_{i}"):
                st.caption(f"= {ss[f'j_amt_{i}']:,}원")
            src_line(j["amount"].source)
            st.date_input("설정일 (접수일)", key=f"j_date_{i}", min_value=dt.date(1950, 1, 1),
                          max_value=dt.date(2100, 1, 1), format="YYYY-MM-DD")
            st.checkbox("이 항목 빼기", key=f"j_del_{i}")
    st.button("+ 전세권 추가", on_click=add_row, args=("j",), width="stretch")

    if res.excluded:
        with st.expander(f"말소되어 계산에서 뺀 항목 {len(res.excluded)}건"):
            for x in res.excluded:
                st.markdown(f"- {x.section} {x.rank or '?'}번 {esc(x.purpose)} ({x.reason})")
                src_line(x.source)

    st.button("진단하기 →", type="primary", width="stretch", on_click=go, args=(3,))
    st.button("← 다시 올리기", width="stretch", on_click=go, args=(1,))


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

GRADE_CLASS = {DANGER: "g-danger", CAUTION: "g-caution", SAFE: "g-safe", PENDING: "g-pending"}
GRADE_ICON = {DANGER: "🔴", CAUTION: "🟠", SAFE: "🟢", PENDING: "⚪"}


def fmt_num(n) -> str:
    def one(v):
        if v is None:
            return "미상"
        if isinstance(v, float) and v <= 1.5:
            return f"{v:.0%}" if n.name in ("회수율", "낙찰률") else f"{v}"
        return f"{v:,}원" if isinstance(v, int) and v >= 1000 else f"{v:,}"
    return f"{one(n.value)} ~ {one(n.max_value)}" if n.is_range else one(n.value)


def step_report():
    ss = st.session_state
    reg = edited_registry()
    inp = user_inputs()
    d = diagnose(reg, inp)

    # 1. grade + recovery
    rec, rate = d.recovery, d.recovery_rate
    if rec.value is None:
        line = "읽지 못한 값이 있어 회수액을 계산하지 않았습니다"
    elif rec.is_range:
        line = (f"보증금 {man(inp.deposit)} 중 {man(rec.value)}~{man(rec.max_value)} 회수 예상 "
                f"({rate.value:.0%}~{rate.max_value:.0%})")
    else:
        line = f"보증금 {man(inp.deposit)} 중 {man(rec.value)} 회수 예상 ({rate.value:.0%})"
    sub = (f"낙찰률 {ss.in_rate}% 가정 · 추정값이며 확정 금액이 아닙니다"
           if rec.value is not None else "확인할 값: " + ", ".join(d.missing))
    st.markdown(f'<div class="grade {GRADE_CLASS[d.grade]}"><div class="g">{GRADE_ICON[d.grade]} {d.grade}</div>'
                f'<div class="r">{esc(line)}</div><div class="s">{esc(sub)}</div></div>',
                unsafe_allow_html=True)

    # 2. reasons
    st.subheader("왜 이 등급인가요?")
    for h in d.rules:
        icon = "⚠️" if h.rule.startswith("W_") else GRADE_ICON[h.grade]
        st.markdown(f"{icon} **{esc(h.message)}**")
        for ev in h.evidence:
            if ev:
                st.markdown(f'<div class="quote">{esc(ev)}</div>', unsafe_allow_html=True)
    other_warn = [w for w in d.warnings if "최초 담보 설정일" not in w]
    for w in other_warn:
        st.caption(f"참고: {w}")

    # 3. calculation
    with st.expander("🧮 계산 과정 펼치기"):
        st.markdown("**공식**  \n"
                    "주택가액 = 시세 × 낙찰률  \n"
                    "최우선변제: 소액임차인마다 min(한도, 보증금). 합계가 주택가액의 1/2을 넘으면 "
                    "그 1/2을 각자 금액 비율로 나눔  \n"
                    "선순위 총액 = 근저당 채권최고액 + 선순위 전세금 + (다른 세대 보증금 − 그 최우선변제분)  \n"
                    "회수 예상액 = 내 최우선변제 + min(남은 보증금, max(0, 주택가액 − 최우선변제 합산 − 선순위 총액))")
        st.divider()
        for n in d.numbers + [rec, rate]:
            tag = ' <span class="est">추정</span>' if n.estimated else ""
            st.markdown(f"**{esc(n.name)}**: {esc(fmt_num(n))}{tag}", unsafe_allow_html=True)
            if n.source:
                st.markdown(f'<div class="src">{esc(n.source)}</div>', unsafe_allow_html=True)
            if n.assumption:
                st.markdown(f'<div class="src">가정: {esc(n.assumption)}</div>', unsafe_allow_html=True)

    # 4. households chart
    households_chart(reg, inp, d)

    # 5. negotiation
    negotiation_card(reg, inp, d)

    # 6. questions / clauses
    st.subheader("📝 중개사에게 물어볼 것 · 특약 문구")
    adv = advice_for(d, reg)
    if not adv:
        st.write("감지된 위험이 없어 따로 제안할 특약이 없습니다. 잔금 전에 등기부를 한 번 더 떼어 보세요.")
    for a in adv:
        st.markdown(f"**{esc(a.topic)}**")
        if a.questions:
            st.caption("질문")
            st.code("\n".join(f"- {q}" for q in a.questions), language=None, wrap_lines=True)
        if a.clauses:
            st.caption("특약 문구 (오른쪽 위 아이콘으로 복사)")
            st.code("\n".join(a.clauses), language=None, wrap_lines=True)

    # 7. disclaimer
    st.divider()
    st.caption(
        "⚖️ 이 결과는 법적 효력이 없는 추정값입니다. 시세·낙찰률·다른 세입자 보증금 같은 가정과 "
        "등기부에서 읽은 값에 따라 달라지며, 경매비용·세금 등은 반영하지 않았습니다. "
        "위험이나 주의가 나왔다면 계약 전에 HUG(주택도시보증공사) 전세보증금반환보증 가입 가능 여부를 "
        "확인하거나, 대한법률구조공단(국번 없이 132)에 상담하세요.")

    st.button("← 추출 결과로", width="stretch", on_click=go, args=(2,))
    st.button("처음부터", width="stretch", on_click=reset_all)


def households_chart(reg: ExtractionResult, inp: UserInputs, d):
    st.subheader("👥 세대가 많을수록 내가 먼저 받는 돈은 줄어듭니다")
    st.caption("소액임차인은 경매에서 근저당보다 먼저 '최우선변제금'을 받습니다. 하지만 그 합계는 "
               "주택가액의 절반까지만이라, 소액임차인 세대가 많으면 그 절반을 나눠 가집니다.")
    if reg.building_kind.value == "집합건물":
        st.info("오피스텔·아파트는 호실마다 따로 등기되어 다른 호실 세대 수와 무관합니다. "
                "아래는 같은 조건의 다가구였다면 어떻게 되는지 보여 주는 비교입니다.")
    threshold, limit = SMALL_TENANT[inp.region]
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

    st.metric(f"{n_sel}세대일 때 내가 먼저 받는 돈", man(sel.my_priority),
              delta=f"{(sel.my_priority - one.my_priority) / MAN:,.0f}만원 (1세대 대비)",
              delta_color="normal")
    if mort is not None:
        st.metric("회수 예상액", man(sel.recovery), delta=f"회수율 {sel.recovery / inp.deposit:.0%}",
                  delta_color="off")

    color = alt.Scale(domain=["내 최우선변제", "회수 예상액"], range=["#D9480F", "#1C7ED6"])
    base = alt.Chart(df).encode(
        x=alt.X("세대 수:Q", scale=alt.Scale(domain=[1, top]), axis=alt.Axis(tickMinStep=1),
                title="건물 전체 세대 수"),
        y=alt.Y("금액(만원):Q", scale=alt.Scale(domain=[0, inp.deposit / MAN * 1.1]),
                title="금액 (만원)"),
        color=alt.Color("구분:N", scale=color, legend=alt.Legend(orient="bottom", title=None, symbolOpacity=1)))
    # recovery drawn wide and pale underneath, priority thin on top: both stay
    # visible even where they coincide (e.g. nothing left after the mortgage)
    rec_line = base.transform_filter(alt.datum["구분"] == "회수 예상액").mark_line(
        strokeWidth=7, opacity=0.35, interpolate="step-after")
    pri_line = base.transform_filter(alt.datum["구분"] == "내 최우선변제").mark_line(
        strokeWidth=2.5, interpolate="step-after")
    lines = rec_line + pri_line
    pts = base.transform_filter(alt.datum["세대 수"] == n_sel).mark_point(size=120, filled=True)
    deposit_rule = alt.Chart(pd.DataFrame({"y": [inp.deposit / MAN], "t": ["내 보증금"]})).mark_rule(
        strokeDash=[6, 4], color="#868E96").encode(y=alt.Y("y:Q", title="금액 (만원)"))
    deposit_txt = alt.Chart(pd.DataFrame({"y": [inp.deposit / MAN], "t": ["내 보증금"], "x": [top]})).mark_text(
        align="right", dy=-7, color="#868E96").encode(x=alt.X("x:Q", title="건물 전체 세대 수"),
                                                      y=alt.Y("y:Q", title="금액 (만원)"), text="t:N")
    sel_rule = alt.Chart(pd.DataFrame({"x": [n_sel]})).mark_rule(color="#495057").encode(x=alt.X("x:Q", title="건물 전체 세대 수"))
    st.altair_chart((lines + pts + deposit_rule + deposit_txt + sel_rule).properties(height=300),
                    width="stretch")
    if inp.deposit > threshold:
        st.caption(f"내 보증금이 소액임차인 기준({man(threshold)})을 넘어 최우선변제는 0원입니다.")
    elif avg_won > threshold:
        st.caption("다른 세대 보증금이 소액 기준을 넘는다고 가정해 그 세대들은 최우선변제를 나누지 않습니다.")
    elif cap_from:
        st.caption(f"이 조건에서는 **{cap_from}세대**부터 주택가액의 1/2 한도({man(house // 2)})에 걸려 "
                   "내 몫이 줄어들기 시작합니다.")
    st.caption(f"가정: 낙찰률 {st.session_state.in_rate}%, 다른 세대 평균 보증금 {avg:,}만원, "
               "다른 세대 모두 소액임차인 기준 이하이면 최우선변제 대상.")


def negotiation_card(reg: ExtractionResult, inp: UserInputs, d):
    st.subheader("🤝 협상 카드")
    if d.grade == PENDING:
        st.write("읽지 못한 값이 있어 안전한 보증금을 계산하지 않았습니다.")
        return
    if any(h.rule in ("R_TRUST", "R_SEIZURE") for h in d.rules):
        st.write("신탁·압류 같은 위험은 보증금을 낮춰도 해결되지 않습니다. 등기 정리(해제·동의서)가 먼저입니다.")
        return
    cap = safe_deposit_cap(reg, inp)
    target = 1.0
    if cap is None:
        st.write("계산할 수 없습니다.")
        return
    if cap >= inp.deposit:
        st.success(f"지금 보증금 {man(inp.deposit)}도 계산상 전액 회수 범위입니다 "
                   f"(안전 상한 약 {man(cap)}).")
        return
    if cap == 0:
        cap, target = safe_deposit_cap(reg, inp, target=0.8), 0.8
        if not cap:
            st.error("이 집은 보증금을 얼마로 낮춰도 계산상 80% 이상 돌려받기 어렵습니다. 계약을 다시 생각해 보세요.")
            return
        st.warning("보증금을 낮춰도 전액 회수는 어렵습니다. 아래는 **80% 이상** 돌려받는 조합입니다.")
    else:
        st.write(f"계산상 전액 돌려받을 수 있는 보증금 상한은 **{man(cap)}** 입니다.")
    # cap, 80%, 60% of it, each floored to 100만원
    options = sorted({cap * f // 10 // 1_000_000 * 1_000_000 for f in (10, 8, 6)} - {0}, reverse=True)
    base_rent = inp.monthly_rent or 0
    for dep in options:
        add = (inp.deposit - dep) * CONVERSION_PER_10M // 10_000_000
        r = diagnose(reg, replace(inp, deposit=dep)).recovery
        st.markdown(
            f"- 보증금 **{man(dep)}** · 월세 **{man(base_rent + add, 1)}** "
            f"(+{man(add, 1)}) → 회수 예상 {man(r.value)} ({r.value / dep:.0%})")
    st.caption(f"가정: 전월세 전환율 보증금 1,000만원 = 월세 4만원(연 4.8%). 실제 법정 상한"
               f"(주택임대차보호법 시행령 제9조)이나 시장 관행과 다를 수 있습니다. 회수율 목표 {target:.0%}, "
               "추정 범위가 있으면 나쁜 쪽 기준.")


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
    steps = ["입력", "추출 결과 확인", "진단 리포트"]
    st.progress(ss.step / 3, text=f"{ss.step}/3 · {steps[ss.step - 1]}")
    {1: step_input, 2: step_review, 3: step_report}[ss.step]()


main()
