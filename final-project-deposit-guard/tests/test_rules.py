"""Rules tests.

  * test_grade_matches_label: each sample PDF -> extract -> diagnose, compared
    with the expected grade written into labels/ when the samples were made.
  * the rest: hand-computed numbers for the 1/2 cap, determinism, provenance.

    .venv/Scripts/python -m pytest tests -v
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.extract import extract_pdf, extract_text  # noqa: E402
from core.rules import (CAUTION, DANGER, PENDING, SAFE, UserInputs,  # noqa: E402
                        _scenario, diagnose, region_from_address)

LABELS = {p.stem: json.loads(p.read_text(encoding="utf-8"))
          for p in sorted((ROOT / "labels").glob("S*.json"))}


def run(sid: str, **over):
    lab = LABELS[sid]
    reg = extract_pdf(ROOT / lab["pdf"])
    region = region_from_address(lab["record"]["property"]["address"])
    inp = UserInputs.from_label(dict(lab["user_inputs"], **over), region)
    return diagnose(reg, inp)


@pytest.mark.parametrize("sid", list(LABELS))
def test_grade_matches_label(sid):
    d = run(sid)
    lab = LABELS[sid]
    rules = "; ".join(f"{h.rule}:{h.message}" for h in d.rules)
    assert d.grade == lab["expected_grade"], (
        f"{sid} {lab['scenario']}: 기대 {lab['expected_grade']} / 판정 {d.grade}\n"
        f"  회수율 {d.recovery_rate.value}~{d.recovery_rate.max_value}\n  규칙 {rules}")


# ---------------------------------------------------------------- 1/2 cap

def test_half_cap_equal_claims_s08_by_hand():
    # S08: 시세 10억 x 0.7 = 7억, cap 3.5억. Me 5천 + 14 x 5천, all small (<=1.65억),
    # claims 5천 each (<= 한도 5.5천) -> 7.5억 > 3.5억 -> mine = 3.5억 x 5천 / 7.5억
    d = run("S08")
    assert d.number("주택가액").value == 700_000_000
    assert d.number("최우선변제 합산").value == 15 * 23_333_333   # each share floored
    assert d.number("내 최우선변제").value == 350_000_000 * 50_000_000 // 750_000_000 == 23_333_333
    assert d.recovery.value == 23_333_333        # nothing left after mortgage 4억
    assert d.grade == DANGER


def test_half_cap_unequal_claims_pro_rata():
    # house 1억 -> cap 5천만. me 3천(claim 3천), A 1억(claim 한도 5.5천), B 2억(not small)
    s = _scenario(100_000_000, 0, 0, 30_000_000, [100_000_000, 200_000_000],
                  165_000_000, 55_000_000)
    assert s.cap_applied
    assert s.my_priority == 50_000_000 * 30_000_000 // 85_000_000 == 17_647_058
    assert s.small_count == 2


def test_no_cap_when_under_half():
    s = _scenario(140_000_000, 44_000_000, 0, 10_000_000, [], 165_000_000, 55_000_000)
    assert not s.cap_applied and s.my_priority == 10_000_000 and s.recovery == 10_000_000


def test_not_small_tenant_gets_no_priority():
    s = _scenario(140_000_000, 100_000_000, 0, 200_000_000, [], 165_000_000, 55_000_000)
    assert s.my_priority == 0 and s.recovery == 40_000_000


# ---------------------------------------------------------------- behaviour

def test_deterministic():
    assert run("S07").to_dict() == run("S07").to_dict()


def test_cancelled_mortgages_not_counted():
    d = run("S10")
    assert d.number("선순위 총액").value == 0
    assert not [n for n in d.numbers if n.name.startswith("근저당")]


def test_estimates_are_marked_and_ranged():
    d = run("S07")
    senior = d.number("선순위 임차보증금")
    assert senior.estimated and senior.is_range and senior.value < senior.max_value
    assert "가정" in senior.assumption
    assert d.number("낙찰률").estimated and d.number("낙찰률").assumption
    for n in d.numbers + [d.recovery, d.recovery_rate]:
        if n.estimated:
            assert n.assumption, n.name


def test_registry_numbers_carry_source_line():
    d = run("S03")
    m = d.number("근저당 1번 채권최고액")
    assert m.value == 140_000_000 and "채권최고액" in m.source and m.source.startswith("등기부:")


def test_auction_rate_is_adjustable():
    lo, hi = run("S03", ), None
    from decimal import Decimal
    lab = LABELS["S03"]
    reg = extract_pdf(ROOT / lab["pdf"])
    hi = diagnose(reg, UserInputs.from_label(lab["user_inputs"], "seoul", Decimal("0.9")))
    assert hi.number("주택가액").value == 180_000_000 > lo.number("주택가액").value


def test_small_tenant_table_by_base_date():
    import datetime as dt
    from core.rules import small_tenant_rule
    d = dt.date.fromisoformat
    assert (small_tenant_rule("seoul", d("2020-03-16")).threshold,
            small_tenant_rule("seoul", d("2020-03-16")).limit) == (110_000_000, 37_000_000)
    assert small_tenant_rule("seoul", d("2008-03-14")).limit == 16_000_000      # 2001-09-15 table
    assert small_tenant_rule("seoul", d("2023-02-20")).limit == 50_000_000      # day before revision
    assert small_tenant_rule("seoul", d("2023-02-21")).limit == 55_000_000
    assert small_tenant_rule("seoul", None).limit == 55_000_000                 # no 담보물권
    assert small_tenant_rule("seoul", d("1980-01-01")).limit == 0               # before the system
    r = small_tenant_rule("metro", d("2017-01-01"))                            # 파주·이천·평택 = 그 밖
    assert r.ambiguous and r.limit == 17_000_000


def test_old_base_date_changes_the_result():
    # S09: 2008 mortgage -> 2001 table (4,000만 이하만 소액). Deposit 5,000만 gets no
    # priority; only what is left after the mortgage comes back.
    d = run("S09")
    assert d.number("소액임차인 기준").value == 40_000_000
    assert d.recovery.value == 112_000_000 - 90_000_000 and d.grade == DANGER
    assert any(h.rule == "I_BASE_TABLE" for h in d.rules)


def test_s08_with_table_of_2018():
    # comparison experiment case: deposit 1,500만, 2020 mortgage -> claims 3,700만 each
    d = run("S08", deposit=15_000_000)
    assert d.recovery.value == 350_000_000 * 15_000_000 // (14 * 37_000_000 + 15_000_000) == 9_849_906


def test_unknown_amount_means_pending_not_guess():
    text = """【 갑 구 】 ( 소유권에 관한 사항 )
1 소유권보존 2015년12월14일 소유자 홍길동 700101-*******
【 을 구 】 ( 소유권 이외의 권리에 관한 사항 )
1 근저당권설정 2016년8월1일 2016년8월1일 채권최고액 금12O,000,000원
-- 이 하 여 백 --"""
    reg = extract_text("등기사항전부증명서(말소사항 포함) - 집합건물\n오피스텔\n" + text)
    d = diagnose(reg, UserInputs(200_000_000, 10_000_000, "2026-12-01", "seoul"))
    assert d.grade == PENDING and d.recovery.value is None
    assert any("채권최고액" in m for m in d.missing)


def test_danger_flag_wins_over_missing():
    text = """등기사항전부증명서(말소사항 포함) - 집합건물
【 갑 구 】 ( 소유권에 관한 사항 )
1 소유권보존 2015년12월14일 소유자 홍길동 700101-*******
2 압류 2025년8월20일 2025년8월18일 권리자 국
처분청 성북세무서
-- 이 하 여 백 --"""
    d = diagnose(extract_text(text), UserInputs(200_000_000, 10_000_000, "2026-12-01", "seoul"))
    assert d.grade == DANGER


def test_safe_deposit_cap():
    from dataclasses import replace
    from core.rules import safe_deposit_cap
    lab = LABELS["S03"]
    reg = extract_pdf(ROOT / lab["pdf"])
    inp = UserInputs.from_label(lab["user_inputs"], "seoul")
    # 주택가액 1.4억 = 근저당 1.4억 -> only priority repayment is left: up to the limit of the
    # table in force on 2023-02-14 (2021-05-11 table, 5,000만)
    cap = safe_deposit_cap(reg, inp)
    assert cap == 50_000_000
    assert diagnose(reg, replace(inp, deposit=cap)).recovery.value >= cap
    assert diagnose(reg, replace(inp, deposit=cap + 1_000_000)).recovery.value < cap + 1_000_000


def test_safe_deposit_cap_zero_when_half_cap_is_shared():
    # S08: 14 other small tenants share the 1/2 cap, so even 100만 is pro-rated
    from core.rules import safe_deposit_cap
    lab = LABELS["S08"]
    reg = extract_pdf(ROOT / lab["pdf"])
    assert safe_deposit_cap(reg, UserInputs.from_label(lab["user_inputs"], "seoul")) == 0
