"""Edge cases for the safety rules in core/extract.py (no pytest needed).

    python tools/test_extract_rules.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.extract import extract_text, parse_amount  # noqa: E402

GAP = """【 갑 구 】 ( 소유권에 관한 사항 )
순위번호 등 기 목 적 접 수 등 기 원 인 권리자 및 기타사항
1 소유권보존 2015년12월14일 소유자 주식회사당산개발 110111-4836309
제52201호 서울특별시 중구 세종대로 110
2 소유권이전 2016년8월1일 2016년7월11일 소유자 임수빈 700121-*******
제31140호 매매 서울특별시 관악구 남부순환로 1820
"""
EUL = "【 을 구 】 ( 소유권 이외의 권리에 관한 사항 )\n"
MORT = """{rank} 근저당권설정 {date} {date} 채권최고액 금{amount}원
제31141호 설정계약 채무자 임수빈
근저당권자 주식회사한빛은행 110111-7417911
"""
END = "-- 이 하 여 백 --\n"

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    failures += not cond


# 1. Real PDFs have no "[말소]" text: only the "N번...말소" entry tells us.
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="120,000,000")
                 + "2 1번근저당권설정등기말소 2018년12월5일 2018년12월5일\n제50322호 해지\n" + END)
check("말소등기만 있어도 근저당 제외", r.mortgages == [], r.mortgages)
check("제외 목록에 남김", len(r.excluded) == 1 and "말소등기" in r.excluded[0].reason, r.excluded)

# 2. Marker only (release entry not read) -> still dropped, but warn.
r = extract_text(GAP + EUL + "[말소] " + MORT.format(rank=1, date="2016년8월1일",
                                                    amount="120,000,000").replace("\n", "\n[말소] ", 2) + END)
check("[말소] 표시만 있어도 제외", r.mortgages == [], r.mortgages)
check("말소등기 못 찾음 경고", any("말소등기 항목을 못 찾" in w for w in r.warnings), r.warnings)

# 3. OCR variants of the marker.
for variant in ("(말소)", "【말 소】", "[ 말 소 ]", "말소]"):
    r = extract_text(GAP + EUL + f"{variant} 1 {variant} 근저당권설정 2016년8월1일 채권최고액 금1,000,000원\n" + END)
    check(f"마커 변형 {variant}", r.mortgages == [], r.mortgages)

# 4. Purpose wrapped in its cell: "1번근저당권설정등" / "기말소".
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="120,000,000")
                 + "2 1번근저당권설정등 2018년12월5일 2018년12월5일\n기말소 제50322호 해지\n" + END)
check("꺾인 말소 등기목적", r.mortgages == [], r.mortgages)

# 5. 을구 missing -> unknown, not "no mortgage".
r = extract_text(GAP + END)
check("을구 없으면 미인식(None)", r.mortgages is None and r.joint_collateral.value is None,
      (r.mortgages, r.joint_collateral))
r = extract_text("아무 내용 없음")
check("갑구 없으면 소유자·신탁 미인식", r.owner.value is None and r.trust.value is None, r.owner)

# 6. Money is never repaired.
check("정상 금액", parse_amount("123,000,000") == (123000000, False))
check("O(영문)가 섞이면 미인식", parse_amount("12O,000,000")[0] is None)
check("l(영문)이 섞이면 미인식", parse_amount("l20,000,000")[0] is None)
check("콤마 대신 점: 숫자 그대로 + 확인 필요", parse_amount("120.000,000") == (120000000, True))
check("콤마 자리 틀림은 미인식", parse_amount("1,20,000")[0] is None)
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="12O,000,000") + END)
m = r.mortgages[0]
check("깨진 채권최고액은 None + 확인 필요 + 원문 보존",
      m.max_claim.value is None and m.max_claim.needs_check and "12O,000,000" in m.max_claim.source,
      m.max_claim)

# 7. Dates with spaces / impossible dates.
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2019 년 5 월 12 일", amount="1,000,000") + END)
check("공백 있는 날짜", r.mortgages[0].date.value == "2019-05-12", r.mortgages[0].date)
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2019년2월30일", amount="1,000,000") + END)
check("없는 날짜는 미인식", r.mortgages[0].date.value is None, r.mortgages[0].date)

# 8. 근저당권변경 -> amount not used automatically.
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="120,000,000")
                 + "1-1 1번근저당권변경 2018년1월2일 2018년1월2일 채권최고액 금240,000,000원\n" + END)
check("변경등기 있으면 채권최고액 미인식", r.mortgages[0].max_claim.value is None, r.mortgages[0].max_claim)

# 9. OCR lost a mortgage's first line -> its lines glue onto the entry above.
#    Must not become "no mortgage".
r = extract_text(GAP + EUL + "제31141호 설정계약 채무자 임수빈\n채권최고액 금44,000,000원\n" + END)
check("시작 줄 놓친 근저당: '확인 필요' 1건", len(r.mortgages) == 1
      and r.mortgages[0].max_claim.value is None and r.mortgages[0].max_claim.needs_check,
      r.mortgages)
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="120,000,000")
                 + "제30217호 설정계약 채권최고액 금44,000,000원\n" + END)
check("앞 근저당에 붙은 둘째 근저당: 2건으로 셈", len(r.mortgages) == 2, r.mortgages)
r = extract_text(GAP + EUL + "[말소] " + MORT.format(rank=1, date="2016년8월1일", amount="1,000,000")
                 .replace("\n", "\n[말소] ", 2) + "채권최고액 금44,000,000원\n" + END)
check("말소 항목에 붙은 살아있는 근저당 흔적", len(r.mortgages) == 1, r.mortgages)

# 10. Garbled receipt date -> 미인식, never the next date (등기원인일).
r = extract_text(GAP.replace("2 소유권이전 2016년8월1일", "2 소유권이전 2016년8뭘1일") + EUL + END)
check("깨진 접수일은 등기원인일로 대체하지 않음", r.owner_since.value is None, r.owner_since)

# 11. Misread markers and purposes from photos.
for variant in ("[왕소]", "(알소]", "{ 말소 |"):
    r = extract_text(GAP + EUL + f"{variant} 1 {variant} 근저당권설정 2016년8월1일 {variant} 채권최고액 금1,000,000원\n" + END)
    check(f"오독 마커 {variant}", r.mortgages == [], r.mortgages)
r = extract_text(GAP.replace("2 소유권이전", ": 、 소유권어전") + EUL + END)
check("순위번호 없고 등기목적 오독(소유권어전)", r.owner.value == "임수빈", r.owner)
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="1,000,000") + END)
check("근저당권자 줄을 새 항목으로 오인 안 함", len(r.mortgages) == 1, r.mortgages)

# 12. Evidence line is kept.
r = extract_text(GAP + EUL + MORT.format(rank=1, date="2016년8월1일", amount="120,000,000") + END)
check("근거 줄 보존", "채권최고액 금120,000,000원" in r.mortgages[0].max_claim.source)

print(f"\n{'ALL PASS' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
