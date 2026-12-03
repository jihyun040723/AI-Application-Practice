"""Generate 12 synthetic registry PDFs (samples/) and their answer JSON (labels/).

Each sample is first built as a RegistryRecord (core/schema.py). The PDF is
rendered from that object and the label is dumped from the same object, so the
answer key exists before any extractor is written and cannot drift toward it.

All names, numbers and lot addresses are fictitious.

    python tools/make_samples.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import fonts  # noqa: E402
from core.schema import (EulguEntry, FloorArea, GapguEntry,  # noqa: E402
                         PropertyInfo, RegistryRecord)

BASE_DATE = "2026-12-01"   # fixed "today" so labels are reproducible
CANCEL = "[말소]"

# ---------------------------------------------------------------- helpers


def kdate(iso: str) -> str:
    y, m, d = (int(x) for x in iso.split("-"))
    return f"{y}년{m}월{d}일"


def won(n: int) -> str:
    return f"금{n:,}원"


def _h(s: str) -> int:
    return int(hashlib.md5(s.encode()).hexdigest(), 16)


_ADDRS = [
    "서울특별시 관악구 남부순환로 1820", "서울특별시 동작구 상도로 55",
    "경기도 성남시 분당구 정자일로 95", "서울특별시 송파구 올림픽로 300",
    "인천광역시 연수구 컨벤시아대로 165", "서울특별시 은평구 통일로 684",
]


def ident(name: str) -> tuple[str, str]:
    """Fake (registration no., address) for a holder, stable per name."""
    h = _h(name)
    if name == "국":
        return "", ""
    if any(k in name for k in ("주식회사", "신탁", "은행")):
        return f"110111-{h % 10_000_000:07d}", "서울특별시 중구 세종대로 " + str(h % 200 + 1)
    yy, mm_, dd = 70 + h % 30, 1 + h % 12, 1 + h % 28
    return f"{yy:02d}{mm_:02d}{dd:02d}-*******", _ADDRS[h % len(_ADDRS)]


def gen_floors(n: int, first: float, typical: float, seed: str) -> list[FloorArea]:
    h = _h(seed)
    out = [FloorArea("1층", first)]
    for i in range(2, n + 1):
        out.append(FloorArea(f"{i}층", round(typical + ((h >> i) % 900) / 100, 2)))
    return out


def officetel(unique_no, address, name, unit, n_floors, excl, seed):
    return PropertyInfo(
        building_kind="집합건물", unique_no=unique_no, address=address,
        building_name=name, structure="철근콘크리트구조", usage="오피스텔",
        floors=gen_floors(n_floors, 312.45, 298.0, seed),
        unit=unit, exclusive_area_m2=excl)


def dagagu(unique_no, address, n_floors, households, seed):
    return PropertyInfo(
        building_kind="건물", unique_no=unique_no, address=address,
        building_name=None, structure="철근콘크리트구조", usage="다가구주택",
        floors=gen_floors(n_floors, 118.2, 121.0, seed),
        household_count=households)

# gapgu / eulgu row builders ---------------------------------------------


def preserve(rank, rdate, no, holder):
    return GapguEntry(rank, "소유권보존", rdate, no, holder_role="소유자", holder=holder)


def transfer(rank, rdate, no, cdate, holder, price=None, cause="매매", role="소유자"):
    return GapguEntry(rank, "소유권이전", rdate, no, cdate, cause,
                      holder_role=role, holder=holder, price=price)


def trust(rank, rdate, no, cdate, trustee, trust_no):
    return [transfer(rank, rdate, no, cdate, trustee, cause="신탁", role="수탁자"),
            GapguEntry(rank, "신탁", rdate, no, trust_no=trust_no)]


def seizure(rank, rdate, no, cdate, authority, holder="국"):
    return GapguEntry(rank, "압류", rdate, no, cdate, "압류",
                      holder_role="권리자", holder=holder, authority=authority)


def mortgage(rank, rdate, no, max_claim, debtor, creditor="주식회사한빛은행",
             cdate=None, joint=None, cancelled=False):
    return EulguEntry(rank, "근저당권설정", rdate, no, cdate or rdate, "설정계약",
                      max_claim=max_claim, debtor=debtor, creditor_role="근저당권자",
                      creditor=creditor, joint_collateral=joint, cancelled=cancelled)


def mortgage_release(rank, rdate, no, target):
    return EulguEntry(rank, f"{target}번근저당권설정등기말소", rdate, no, rdate, "해지",
                      target_rank=target)


def jeonse(rank, rdate, no, cdate, deposit, holder):
    return EulguEntry(rank, "전세권설정", rdate, no, cdate, "설정계약",
                      jeonse_deposit=deposit, creditor_role="전세권자", creditor=holder)

# ---------------------------------------------------------------- samples


@dataclass
class Sample:
    sid: str
    scenario: str
    record: RegistryRecord
    inputs: dict            # what the tenant would type in the app (not on the registry)
    grade: str              # 상대적 안전 / 주의 / 위험
    flags: list[str]
    reason: str
    court: str = "서울중앙지방법원 등기국"
    extra: dict = field(default_factory=dict)


def inputs(market, deposit, rent, other_tenants=None):
    return {"market_price": market, "deposit": deposit, "monthly_rent": rent,
            "contract_date": BASE_DATE, "other_tenants": other_tenants}


def build_samples() -> list[Sample]:
    S = []

    S.append(Sample("S01", "근저당 없는 깨끗한 오피스텔", RegistryRecord(
        officetel("1102-2019-003841", "서울특별시 관악구 봉천동 1601-3", "한빛오피스텔",
                  "제5층 제502호", 10, 25.12, "S01"),
        [preserve("1", "2019-03-05", "제11021호", "주식회사한빛건설"),
         transfer("2", "2019-05-12", "제15873호", "2019-04-30", "김민수", 182_000_000)],
        [], BASE_DATE),
        inputs(200_000_000, 10_000_000, 550_000), "상대적 안전", ["NO_MORTGAGE"],
        "을구 기록 없음, 갑구에 소유권 외 권리 없음"))

    S.append(Sample("S02", "채권최고액이 시세의 20%인 소액 근저당", RegistryRecord(
        officetel("1102-2020-007712", "서울특별시 동작구 상도동 512-7", "상도스카이오피스텔",
                  "제8층 제805호", 12, 23.80, "S02"),
        [preserve("1", "2020-02-17", "제6630호", "주식회사상도개발"),
         transfer("2", "2021-06-10", "제21455호", "2021-05-20", "이서연", 195_000_000)],
        [mortgage("1", "2022-09-01", "제30217호", 44_000_000, "이서연")], BASE_DATE),
        inputs(220_000_000, 10_000_000, 600_000), "상대적 안전", ["MORTGAGE_LOW"],
        "근저당 44,000,000 / 시세 220,000,000 = 20%"))

    S.append(Sample("S03", "채권최고액이 시세의 70%인 과다 근저당", RegistryRecord(
        officetel("1102-2018-011520", "서울특별시 관악구 신림동 1422-15", "신림센트럴오피스텔",
                  "제12층 제1203호", 15, 27.45, "S03"),
        [preserve("1", "2018-07-02", "제24410호", "주식회사신림종합건설"),
         transfer("2", "2022-11-03", "제40558호", "2022-10-14", "박준호", 198_000_000)],
        [mortgage("1", "2023-02-14", "제5521호", 140_000_000, "박준호")], BASE_DATE),
        inputs(200_000_000, 70_000_000, 300_000), "위험", ["MORTGAGE_RATIO_HIGH"],
        "근저당 1억4천 / 시세 2억 = 70%. 낙찰가 1억4천이 근저당에 다 가고, 반전세 보증금 7천만원 중 "
        "최우선변제(2023-02-14 설정 -> 2021-05-11 기준, 한도 5천만원)만 돌아옴"))

    S.append(Sample("S04", "소유자가 신탁회사인 신탁등기", RegistryRecord(
        officetel("1101-2017-009934", "서울특별시 마포구 서교동 395-12", "서교드림오피스텔",
                  "제6층 제607호", 11, 24.66, "S04"),
        [preserve("1", "2017-09-11", "제38820호", "주식회사서교디앤씨"),
         transfer("2", "2020-03-27", "제11206호", "2020-03-02", "정하늘", 210_000_000),
         *trust("3", "2024-04-22", "제17733호", "2024-04-22", "한빛자산신탁주식회사",
                "제2024-1187호")],
        [], BASE_DATE),
        inputs(230_000_000, 10_000_000, 650_000), "위험", ["TRUST"],
        "현재 소유자가 수탁자(신탁회사): 위탁자와 맺은 임대차는 신탁회사 동의 없으면 대항 불가",
        court="서울서부지방법원 등기국"))

    S.append(Sample("S05", "갑구에 권리자가 국인 압류", RegistryRecord(
        officetel("1144-2016-004418", "서울특별시 성북구 안암동5가 102-34", "안암하우스오피스텔",
                  "제3층 제301호", 8, 19.83, "S05"),
        [preserve("1", "2016-05-19", "제18802호", "주식회사안암건설"),
         transfer("2", "2018-08-08", "제29931호", "2018-07-20", "최지훈", 152_000_000),
         seizure("3", "2025-08-20", "제31244호", "2025-08-18", "성북세무서")],
        [], BASE_DATE),
        inputs(180_000_000, 10_000_000, 480_000), "위험", ["SEIZURE"],
        "국세 압류: 체납 세금이 보증금보다 먼저 배당될 수 있음",
        court="서울북부지방법원 등기국"))

    S.append(Sample("S06", "2개월 전 소유권 이전과 같은 날 근저당 설정", RegistryRecord(
        officetel("1105-2017-002267", "서울특별시 광진구 화양동 11-28", "화양스테이오피스텔",
                  "제9층 제903호", 13, 22.14, "S06"),
        [preserve("1", "2017-01-23", "제2981호", "주식회사화양개발"),
         transfer("2", "2017-04-14", "제14402호", "2017-03-30", "윤도윤", 158_000_000),
         transfer("3", "2026-10-02", "제40112호", "2026-09-15", "강다은", 205_000_000)],
        [mortgage("1", "2026-10-02", "제40113호", 63_000_000, "강다은")], BASE_DATE),
        inputs(210_000_000, 10_000_000, 600_000), "주의", ["RECENT_OWNER_SAME_DAY_MORTGAGE"],
        "기준일 2개월 전 소유권 이전과 같은 날 근저당(접수번호 연속). 등급표상 '소유권 변경 6개월 내'는 주의",
        court="서울동부지방법원 등기국"))

    S.append(Sample("S07", "다가구 12세대, 선순위 보증금 미상", RegistryRecord(
        dagagu("1146-2014-012205", "서울특별시 관악구 신림동 1532-8", 4, 12, "S07"),
        [preserve("1", "2014-10-06", "제40215호", "한상우")],
        [mortgage("1", "2019-07-01", "제27788호", 360_000_000, "한상우")], BASE_DATE),
        inputs(1_200_000_000, 30_000_000, 500_000,
               {"count": 11, "deposit_total": None, "all_small_tenants": None}),
        "주의", ["MULTI_HOUSEHOLD_UNKNOWN_SENIOR_DEPOSIT"],
        "다가구는 다른 세대 보증금이 등기부에 안 나옴: 선순위 보증금 확인 전까지 판정 보류"))

    S.append(Sample("S08", "다가구 15세대, 전원 소액임차인", RegistryRecord(
        dagagu("1147-2012-008831", "서울특별시 동작구 흑석동 220-45", 5, 15, "S08"),
        [preserve("1", "2012-06-25", "제25510호", "주식회사흑석주택"),
         transfer("2", "2013-02-04", "제4471호", "2013-01-15", "오세진", 780_000_000)],
        [mortgage("1", "2020-03-16", "제11092호", 400_000_000, "오세진")], BASE_DATE),
        inputs(1_000_000_000, 50_000_000, 400_000,
               {"count": 14, "deposit_total": 700_000_000, "all_small_tenants": True}),
        "위험", ["SMALL_TENANT_PRIORITY_EXCEEDS"],
        "근저당 4억 + 다른 14세대 보증금 7억 > 시세 10억: 최우선변제 총액도 낙찰가 1/2 한도에 걸림"))

    S.append(Sample("S09", "근저당 설정일이 2008년(소액임차인 기준 시점)", RegistryRecord(
        officetel("1111-2006-001907", "서울특별시 노원구 공릉동 670-3", "공릉파크오피스텔",
                  "제4층 제402호", 9, 26.30, "S09"),
        [preserve("1", "2006-04-10", "제15530호", "주식회사공릉건설"),
         transfer("2", "2007-11-26", "제52210호", "2007-11-02", "서민재", 98_000_000)],
        [mortgage("1", "2008-03-14", "제10433호", 90_000_000, "서민재")], BASE_DATE),
        inputs(160_000_000, 50_000_000, 300_000), "위험", ["OLD_BASE_DATE"],
        "소액임차인 판단은 최선순위 담보물권 설정일(2008-03-14) 기준: 당시 서울 4천만원 이하만 해당. "
        "보증금 5천만원은 지금 기준(1억6,500만원)으론 소액이라 전액 최우선변제처럼 보이지만, 실제로는 "
        "낙찰가 1억1,200만원에서 근저당 9천만원을 뺀 2,200만원만 남음",
        court="서울북부지방법원 등기국"))

    S.append(Sample("S10", "근저당 2건 전부 말소(실제로는 무담보)", RegistryRecord(
        officetel("1156-2015-006120", "서울특별시 영등포구 당산동3가 385", "당산리버오피스텔",
                  "제7층 제710호", 14, 24.02, "S10"),
        [preserve("1", "2015-12-14", "제52201호", "주식회사당산개발"),
         transfer("2", "2016-08-01", "제31140호", "2016-07-11", "임수빈", 170_000_000)],
        [mortgage("1", "2016-08-01", "제31141호", 120_000_000, "임수빈", cancelled=True),
         mortgage_release("2", "2018-12-05", "제50322호", "1"),
         mortgage("3", "2019-02-20", "제7718호", 36_000_000, "임수빈", cancelled=True),
         mortgage_release("4", "2023-06-30", "제28815호", "3")], BASE_DATE),
        inputs(210_000_000, 10_000_000, 620_000), "상대적 안전", ["ALL_MORTGAGES_CANCELLED"],
        "을구 1·3번 근저당 모두 말소됨: 살아있는 담보 없음",
        court="서울남부지방법원 등기국"))

    S.append(Sample("S11", "다른 부동산과 공동담보", RegistryRecord(
        officetel("1150-2019-010448", "서울특별시 강서구 화곡동 1043-2", "화곡그린오피스텔",
                  "제5층 제503호", 10, 21.95, "S11"),
        [preserve("1", "2019-10-21", "제44120호", "주식회사화곡건설"),
         transfer("2", "2020-05-18", "제19982호", "2020-04-29", "노경민", 176_000_000)],
        [mortgage("1", "2021-09-08", "제36650호", 57_000_000, "노경민", joint="제2021-873호")],
        BASE_DATE),
        inputs(190_000_000, 10_000_000, 520_000), "주의", ["JOINT_COLLATERAL"],
        "공동담보목록 제2021-873호: 다른 부동산과 묶여 있어 이 호실에 배분될 채권액이 불확실",
        court="서울남부지방법원 등기국"))

    S.append(Sample("S12", "을구에 선순위 전세권", RegistryRecord(
        officetel("1141-2019-005573", "서울특별시 서대문구 창천동 18-40", "신촌아트오피스텔",
                  "제10층 제1004호", 12, 28.70, "S12"),
        [preserve("1", "2019-01-28", "제3304호", "주식회사신촌디앤씨"),
         transfer("2", "2019-06-03", "제20871호", "2019-05-17", "배유나", 188_000_000)],
        [jeonse("1", "2025-01-15", "제2298호", "2025-01-10", 150_000_000, "문가영")],
        BASE_DATE),
        inputs(200_000_000, 80_000_000, 300_000), "위험", ["SENIOR_JEONSE"],
        "전세권 1억5천이 먼저 배당되어 낙찰가 1억4천에서 남는 돈 없음. 반전세 보증금 8천만원 중 "
        "최우선변제 한도 5,500만원만 돌아옴",
        court="서울서부지방법원 등기국"))
    return S

# ---------------------------------------------------------------- rendering


def styles():
    f, fb = fonts.FONT, fonts.FONT_BOLD
    return {
        "title": ParagraphStyle("title", fontName=fb, fontSize=15, leading=20, alignment=TA_CENTER),
        "sec": ParagraphStyle("sec", fontName=fb, fontSize=10, leading=14, spaceBefore=8, spaceAfter=3),
        "cell": ParagraphStyle("cell", fontName=f, fontSize=7.8, leading=10),
        "head": ParagraphStyle("head", fontName=fb, fontSize=7.8, leading=10, alignment=TA_CENTER),
        "small": ParagraphStyle("small", fontName=f, fontSize=8, leading=11),
        "center": ParagraphStyle("center", fontName=f, fontSize=9, leading=12, alignment=TA_CENTER),
    }


def cells(lines: list[str], cancelled: bool) -> str:
    lines = [ln for ln in lines if ln]
    if cancelled:
        lines = [f"{CANCEL} {ln}" for ln in lines]
    return "<br/>".join(lines)


def table(header, rows, widths, st):
    data = [[Paragraph(h, st["head"]) for h in header]]
    data += [[Paragraph(c, st["cell"]) for c in r] for r in rows]
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EDEDED")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def holder_lines(role, name):
    rid, addr = ident(name)
    return [f"{role}  {name}  {rid}".rstrip(), addr]


def gapgu_row(e: GapguEntry) -> list[str]:
    if e.purpose == "신탁":
        detail = [f"신탁원부 {e.trust_no}"]
    elif e.purpose == "압류":
        detail = [f"{e.holder_role}  {e.holder}", f"처분청  {e.authority}"]
    else:
        detail = holder_lines(e.holder_role, e.holder)
        if e.price:
            detail.append(f"거래가액 {won(e.price)}")
    cause = [kdate(e.cause_date), e.cause] if e.cause_date else []
    receipt = [] if e.purpose == "신탁" else [kdate(e.receipt_date), e.receipt_no]
    c = e.cancelled
    return [cells([e.rank], c), cells([e.purpose], c), cells(receipt, c),
            cells(cause, c), cells(detail, c)]


def eulgu_row(e: EulguEntry) -> list[str]:
    if e.purpose == "근저당권설정":
        detail = [f"채권최고액  {won(e.max_claim)}", f"채무자  {e.debtor}", ident(e.debtor)[1],
                  *holder_lines(e.creditor_role, e.creditor)]
        if e.joint_collateral:
            detail.append(f"공동담보목록 {e.joint_collateral}")
    elif e.purpose == "전세권설정":
        y, m, d = (int(x) for x in e.receipt_date.split("-"))
        detail = [f"전세금  {won(e.jeonse_deposit)}", "범  위  건물의 전부",
                  f"존속기간  {y}년{m}월{d}일부터 {y + 2}년{m}월{d - 1 or 1}일까지",
                  *holder_lines(e.creditor_role, e.creditor)]
    else:
        detail = []
    c = e.cancelled
    return [cells([e.rank], c), cells([e.purpose], c),
            cells([kdate(e.receipt_date), e.receipt_no], c),
            cells([kdate(e.cause_date), e.cause], c), cells(detail, c)]


def title_rows(p: PropertyInfo, rec: RegistryRecord, st):
    floor_lines = [f"{f.floor}  {f.area_m2:,.2f}㎡" for f in p.floors]
    usage = f"{p.usage}({p.household_count}가구)" if p.household_count else p.usage
    building = "<br/>".join([p.structure, f"(철근)콘크리트지붕 {len(p.floors)}층", usage,
                             *floor_lines])
    first = rec.gapgu[0]
    loc = p.address + (f"<br/>{p.building_name}" if p.building_name else "")
    out = []
    if p.building_kind == "집합건물":
        out.append(Paragraph("【 표 제 부 】 ( 1동의 건물의 표시 )", st["sec"]))
        out.append(table(["표시번호", "접 수", "소재지번,건물명칭 및 번호", "건 물 내 역", "등기원인 및 기타사항"],
                         [["1", kdate(first.receipt_date), loc, building, "도면편철장 제3책 제112호"]],
                         [16, 26, 49, 49, 40], st))
        out.append(Paragraph("( 대지권의 목적인 토지의 표시 )", st["sec"]))
        out.append(table(["표시번호", "소 재 지 번", "지 목", "면 적", "등기원인 및 기타사항"],
                         [["1", f"1. {p.address}", "대", "1,284.6㎡", kdate(first.receipt_date)]],
                         [16, 74, 20, 30, 40], st))
        out.append(Paragraph("【 표 제 부 】 ( 전유부분의 건물의 표시 )", st["sec"]))
        out.append(table(["표시번호", "접 수", "건 물 번 호", "건 물 내 역", "등기원인 및 기타사항"],
                         [["1", kdate(first.receipt_date), p.unit,
                           f"{p.structure} {p.exclusive_area_m2:.2f}㎡", "도면편철장 제3책 제112호"]],
                         [16, 26, 49, 49, 40], st))
        # land share of this unit (fictitious ratio, roughly proportional to its floor area)
        out.append(Paragraph("( 대지권의 표시 )", st["sec"]))
        out.append(table(["표시번호", "대지권종류", "대 지 권 비 율", "등기원인 및 기타사항"],
                         [["1", "1 소유권대지권", f"1284.6분의 {p.exclusive_area_m2 * 0.62:.3f}",
                           f"{kdate(first.receipt_date)} 대지권<br/>{kdate(first.receipt_date)} 등기"]],
                         [16, 40, 54, 70], st))
    else:
        out.append(Paragraph("【 표 제 부 】 ( 건물의 표시 )", st["sec"]))
        out.append(table(["표시번호", "접 수", "소재지번 및 건물번호", "건 물 내 역", "등기원인 및 기타사항"],
                         [["1", kdate(first.receipt_date), loc, building, "건축물대장 전산이기"]],
                         [16, 26, 49, 49, 40], st))
    return out


def render_pdf(s: Sample, path: Path):
    st = styles()
    p = s.record.property
    head_addr = f"[{p.building_kind}] {p.address}" + (
        f" {p.building_name} {p.unit}" if p.unit else "")

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(fonts.FONT, 8)
        w, h = A4
        canvas.drawString(15 * mm, h - 12 * mm, head_addr)
        canvas.drawRightString(w - 15 * mm, h - 12 * mm, f"고유번호 {p.unique_no}")
        canvas.drawString(15 * mm, 10 * mm, f"열람일시 : {kdate(BASE_DATE)} 10시00분")
        canvas.drawCentredString(w / 2, 10 * mm, f"- {doc.page} -")
        canvas.drawRightString(w - 15 * mm, 10 * mm, "※ 테스트용 합성 문서 (실제 등기부 아님)")
        canvas.restoreState()

    story = [Paragraph(f"등기사항전부증명서(말소사항 포함) - {p.building_kind}", st["title"]),
             Spacer(1, 4 * mm)]
    story += title_rows(p, s.record, st)

    cols = ["순위번호", "등 기 목 적", "접 수", "등 기 원 인", "권리자 및 기타사항"]
    widths = [15, 30, 33, 33, 69]
    story.append(KeepTogether([
        Paragraph("【 갑 구 】 ( 소유권에 관한 사항 )", st["sec"]),
        table(cols, [gapgu_row(e) for e in s.record.gapgu], widths, st)]))
    story.append(Paragraph("【 을 구 】 ( 소유권 이외의 권리에 관한 사항 )", st["sec"]))
    if s.record.eulgu:
        story.append(table(cols, [eulgu_row(e) for e in s.record.eulgu], widths, st))
    else:
        story.append(Paragraph("기록사항 없음", st["small"]))

    story += [Spacer(1, 6 * mm), Paragraph("-- 이 하 여 백 --", st["center"]),
              Spacer(1, 4 * mm), Paragraph(f"관할등기소 {s.court}", st["small"])]

    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=18 * mm, bottomMargin=18 * mm,
                            title=f"{s.sid} 합성 등기사항전부증명서", author="jachwi_helper")
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)

# ---------------------------------------------------------------- labels


def summary(s: Sample) -> dict:
    r = s.record
    active = r.active_mortgages()
    total = sum(e.max_claim for e in active)
    live_jeonse = [e for e in r.eulgu if e.purpose == "전세권설정" and not e.cancelled]
    return {
        "current_owner": r.current_owner(),
        "owner_is_trustee": any(e.purpose == "신탁" and not e.cancelled for e in r.gapgu),
        "has_seizure": any(e.purpose in ("압류", "가압류") and not e.cancelled for e in r.gapgu),
        "active_mortgage_count": len(active),
        "active_mortgage_total": total,
        "mortgage_to_market_ratio": round(total / s.inputs["market_price"], 4),
        "cancelled_entry_count": sum(e.cancelled for e in r.gapgu + r.eulgu),
        "joint_collateral": any(e.joint_collateral for e in active),
        "senior_jeonse_total": sum(e.jeonse_deposit for e in live_jeonse),
        "earliest_active_mortgage_date": min((e.receipt_date for e in active), default=None),
    }


def label(s: Sample) -> dict:
    return {
        "sample_id": s.sid,
        "scenario": s.scenario,
        "pdf": f"samples/{s.sid}.pdf",
        "base_date": BASE_DATE,
        "record": s.record.to_dict(),
        "summary": summary(s),
        "user_inputs": s.inputs,
        "expected_grade": s.grade,
        "expected_flags": s.flags,
        "reason": s.reason,
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console defaults to cp949
    font_src = fonts.register_korean_font()
    print(f"font: {font_src}")
    (ROOT / "samples").mkdir(exist_ok=True)
    (ROOT / "labels").mkdir(exist_ok=True)
    for s in build_samples():
        render_pdf(s, ROOT / "samples" / f"{s.sid}.pdf")
        with open(ROOT / "labels" / f"{s.sid}.json", "w", encoding="utf-8") as f:
            json.dump(label(s), f, ensure_ascii=False, indent=2)
        print(f"{s.sid}  {s.grade:<6}  {s.scenario}")


if __name__ == "__main__":
    main()
