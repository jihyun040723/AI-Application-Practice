"""Estimate how much of the deposit comes back in an auction, and grade the risk.

Pure rules, no AI: same input -> same output. Money is handled as int won;
the only non-integer input (auction rate) goes through Decimal.

Every number in the result says where it came from (registry line, user input,
statute table, or an assumption) and whether it is an estimate.

Calculation (주택임대차보호법 + 시행령 제10·11조)
  house    = market price x auction rate                      (estimate)
  cap      = house / 2       total priority repayment may not exceed this
  claim_i  = min(limit, deposit_i) for each small tenant (deposit_i <= threshold)
  if sum(claim) > cap: each tenant gets cap x claim_i / sum(claim)   (시행령 10조 3항)
  senior   = live mortgages + senior 전세권 + other tenants' deposits not
             already paid by priority repayment
  recovery = my priority + min(rest of my deposit, max(0, house - priority total - senior))
  rate     = recovery / my deposit

Differences from the plain formula in the spec, on purpose:
  * other tenants' priority payout is subtracted from their deposit in `senior`;
    otherwise the same money would be counted twice (once in priority total,
    once in senior total).
  * the 1/2 cap is split in proportion to each tenant's claim (the statute's
    rule). This equals "cap / number of small tenants" when all claims are equal.
  * recovery is capped at the deposit (rate never exceeds 100%).
Not modelled: auction costs, 당해세/임금 채권, whether 대항요건 was kept until
the auction - all of which can only lower the recovery.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import asdict, dataclass, field
from decimal import ROUND_FLOOR, Decimal
from typing import Optional

from core.schema import ExtractionResult

# ---------------------------------------------------------------- tables

# 주택임대차보호법 시행령 제10조·제11조, 2023-02-21 시행분.
# (small-tenant threshold, priority repayment limit)
SMALL_TENANT = {
    "seoul": (165_000_000, 55_000_000),
    "overcrowded": (145_000_000, 48_000_000),   # 과밀억제권역(서울 제외), 세종, 용인, 화성, 김포
    "metro": (85_000_000, 28_000_000),          # 광역시(군 제외), 안산, 광주, 파주, 이천, 평택
    "other": (75_000_000, 25_000_000),
}
REGION_KO = {"seoul": "서울", "overcrowded": "과밀억제권역·세종·용인·화성·김포",
             "metro": "광역시·안산·광주·파주·이천·평택", "other": "그 밖의 지역"}
TABLE_SINCE = dt.date(2023, 2, 21)

# ASSUMPTION, not data: per-unit deposit range of other households in a 다가구
# when the user does not know them. Low end = typical monthly-rent deposit,
# high end = some units on 전세. No official source behind these numbers -
# adjust them, and the UI must show them as 가정.
AVG_DEPOSIT_RANGE = {
    "seoul": (10_000_000, 100_000_000),
    "overcrowded": (10_000_000, 80_000_000),
    "metro": (5_000_000, 50_000_000),
    "other": (5_000_000, 30_000_000),
}
DEFAULT_AUCTION_RATE = Decimal("0.7")
MULTI_UNIT_USAGES = ("다가구주택", "다중주택", "단독주택")

DANGER, CAUTION, SAFE, PENDING = "위험", "주의", "상대적 안전", "판정 보류"
_SEVERITY = {SAFE: 0, CAUTION: 1, PENDING: 2, DANGER: 3}


# ---------------------------------------------------------------- inputs / outputs

@dataclass
class OtherTenants:
    """Other households in the same 다가구 (not on the registry)."""
    count: Optional[int] = None              # None -> household_count - 1 from the registry
    deposit_total: Optional[int] = None      # None -> estimated from AVG_DEPOSIT_RANGE
    all_small_tenants: Optional[bool] = None


@dataclass
class UserInputs:
    market_price: int
    deposit: int
    contract_date: str                       # ISO
    region: str                              # key of SMALL_TENANT
    auction_rate: Decimal = DEFAULT_AUCTION_RATE
    monthly_rent: Optional[int] = None
    other_tenants: Optional[OtherTenants] = None

    @classmethod
    def from_label(cls, d: dict, region: str, auction_rate=DEFAULT_AUCTION_RATE) -> "UserInputs":
        ot = d.get("other_tenants")
        return cls(d["market_price"], d["deposit"], d["contract_date"], region,
                   Decimal(str(auction_rate)), d.get("monthly_rent"),
                   OtherTenants(**ot) if ot else None)


@dataclass
class Number:
    """One number shown to the user, with where it came from."""
    name: str
    value: Optional[int | float]             # None = unknown
    max_value: Optional[int | float] = None  # set when this is a range (value = min)
    source: str = ""                         # "등기부: <line>" / "사용자 입력" / "시행령" / "계산"
    estimated: bool = False
    assumption: Optional[str] = None         # always set when estimated

    @property
    def is_range(self) -> bool:
        return self.max_value is not None and self.max_value != self.value


@dataclass
class RuleHit:
    rule: str        # stable id, e.g. "R_TRUST"
    grade: str       # grade this rule pushes to
    message: str
    evidence: list[str] = field(default_factory=list)   # registry lines behind it


@dataclass
class Diagnosis:
    grade: str
    rules: list[RuleHit]
    numbers: list[Number]
    recovery: Number
    recovery_rate: Number
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)   # values we could not read

    def to_dict(self) -> dict:
        return asdict(self)

    def number(self, name: str) -> Number:
        return next(n for n in self.numbers if n.name == name)


# ---------------------------------------------------------------- helpers

def region_from_address(address: str) -> Optional[str]:
    """Only the unambiguous cases; anything else must be chosen by the user."""
    if address.startswith("서울"):
        return "seoul"
    if re.match(r"(부산|대구|인천|광주|대전|울산)광역시", address):
        return None   # 군 지역/과밀억제권역(인천 일부) 여부를 주소만으로 확정 못 함
    return None


def _minus_months(d: dt.date, months: int) -> dt.date:
    y, m = divmod(d.month - 1 - months, 12)
    year, month = d.year + y, m + 1
    for day in (d.day, 30, 29, 28):
        try:
            return dt.date(year, month, day)
        except ValueError:
            continue
    raise ValueError(d)


def _won(n) -> str:
    return "미상" if n is None else f"{n:,}원"


@dataclass
class _Scenario:
    my_priority: int
    priority_total: int
    others_priority: int
    senior_total: int
    recovery: int
    small_count: int
    cap_applied: bool


def _scenario(house: int, mortgages: int, jeonse: int, my_deposit: int,
              other_deposits: list[int], threshold: int, limit: int) -> _Scenario:
    cap = house // 2
    my_claim = min(limit, my_deposit) if my_deposit <= threshold else 0
    other_claims = [min(limit, d) if d <= threshold else 0 for d in other_deposits]
    total_claim = my_claim + sum(other_claims)
    cap_applied = total_claim > cap
    if cap_applied:   # 시행령 10조 3항: split cap by each claim's share
        my_p = cap * my_claim // total_claim
        others_p = [cap * c // total_claim for c in other_claims]
    else:
        my_p, others_p = my_claim, other_claims
    priority_total = my_p + sum(others_p)
    senior = mortgages + jeonse + (sum(other_deposits) - sum(others_p))
    residual = max(0, house - priority_total - senior)
    recovery = my_p + min(my_deposit - my_p, residual)
    small = (my_claim > 0) + sum(c > 0 for c in other_claims)
    return _Scenario(my_p, priority_total, sum(others_p), senior, recovery, small, cap_applied)


# ---------------------------------------------------------------- main

def diagnose(reg: ExtractionResult, inp: UserInputs) -> Diagnosis:
    hits: list[RuleHit] = []
    numbers: list[Number] = []
    warnings: list[str] = []
    missing: list[str] = []
    threshold, limit = SMALL_TENANT[inp.region]

    # --- legal red flags (grade does not depend on numbers) ---
    if reg.trust.value is True:
        hits.append(RuleHit("R_TRUST", DANGER, "신탁등기 있음: 실제 소유자는 신탁회사", [reg.trust.source]))
    elif reg.trust.value is None:
        missing.append("신탁 여부")
    if reg.has_seizure.value is True:
        kinds = ", ".join(sorted({s.kind for s in reg.seizures})) or "압류"
        hits.append(RuleHit("R_SEIZURE", DANGER, f"{kinds} 있음", [l for s in reg.seizures for l in s.source[:2]] or [reg.has_seizure.source]))
    elif reg.has_seizure.value is None:
        missing.append("압류·가압류·경매개시 여부")

    # --- inputs ---
    numbers.append(Number("시세", inp.market_price, source="사용자 입력"))
    numbers.append(Number("낙찰률", float(inp.auction_rate), source="가정", estimated=True,
                          assumption=f"경매 낙찰가 = 시세의 {inp.auction_rate} (기본 0.7, 바꿀 수 있음)"))
    house = int((inp.market_price * inp.auction_rate).to_integral_value(ROUND_FLOOR))
    numbers.append(Number("주택가액", house, source="계산: 시세 × 낙찰률", estimated=True,
                          assumption="낙찰률을 가정한 값"))
    numbers.append(Number("내 보증금", inp.deposit, source="사용자 입력"))
    numbers.append(Number("소액임차인 기준", threshold, source=f"시행령 2023-02-21 시행, {REGION_KO[inp.region]}"))
    numbers.append(Number("최우선변제 한도", limit, source=f"시행령 2023-02-21 시행, {REGION_KO[inp.region]}"))

    # --- 을구 ---
    mort_total: Optional[int] = 0
    if reg.mortgages is None:
        missing.append("근저당(을구)")
        mort_total = None
    else:
        for m in reg.mortgages:
            numbers.append(Number(f"근저당 {m.rank or '?'}번 채권최고액", m.max_claim.value,
                                  source=f"등기부: {m.max_claim.source}"))
            if m.max_claim.value is None:
                missing.append(f"근저당 {m.rank or '?'}번 채권최고액")
                mort_total = None
            elif mort_total is not None:
                mort_total += m.max_claim.value
    jeonse_total: Optional[int] = 0
    if reg.jeonse is None:
        jeonse_total = None
    else:
        for j in reg.jeonse:
            numbers.append(Number(f"전세권 {j.rank or '?'}번 전세금", j.deposit.value,
                                  source=f"등기부: {j.deposit.source}"))
            if j.deposit.value is None:
                missing.append(f"전세권 {j.rank or '?'}번 전세금")
                jeonse_total = None
            elif jeonse_total is not None:
                jeonse_total += j.deposit.value

    # --- 기준 시점 ---
    # WARNING ONLY: the small-tenant table is the 2023-02-21 one. The statute
    # judges "small tenant" by the date of the earliest 담보물권 (근저당·전세권),
    # whose older tables are lower. We do NOT load the historical tables here;
    # we only warn. Numbers below therefore may overstate priority repayment
    # for houses with an old first mortgage.
    dates = [x.date for x in (reg.mortgages or []) + (reg.jeonse or [])]
    known = sorted(d.value for d in dates if d.value)
    if any(d.value is None for d in dates):
        warnings.append("최초 담보 설정일을 읽지 못해 소액임차인 기준 시점을 확인할 수 없습니다.")
    if known and dt.date.fromisoformat(known[0]) < TABLE_SINCE:
        warnings.append(
            f"최초 담보 설정일이 {known[0]}입니다. 소액임차인 여부와 최우선변제 한도는 이 날짜 당시 "
            f"기준으로 정해지는데, 이 계산은 {TABLE_SINCE} 시행 기준을 썼습니다. 당시 기준은 더 낮아 "
            "최우선변제를 못 받거나 더 적게 받을 수 있습니다.")
        hits.append(RuleHit("W_BASE_DATE", SAFE, f"최초 담보 설정일 {known[0]}: 소액임차인 기준이 지금과 다를 수 있음 (경고만, 등급 미반영)",
                            [d.source for d in dates if d.value == known[0]]))

    # --- other households (다가구 only) ---
    multi = reg.building_kind.value != "집합건물" and reg.usage.value in MULTI_UNIT_USAGES
    scenarios_deposits: list[list[int]] = [[]]   # one or two scenarios (min, max)
    others_estimated = False
    if multi:
        ot = inp.other_tenants or OtherTenants()
        count = ot.count
        if count is None and reg.household_count.value:
            count = reg.household_count.value - 1
            src = f"등기부: {reg.household_count.source} (전체 세대 - 내 세대)"
        else:
            src = "사용자 입력"
        if count is None:
            hits.append(RuleHit("R_HOUSEHOLD_UNKNOWN", CAUTION,
                                "다가구인데 세대 수를 몰라 다른 세입자 보증금을 계산할 수 없음"))
            missing.append("다른 세대 수")
            scenarios_deposits = None
        else:
            numbers.append(Number("다른 세대 수", count, source=src))
            if ot.deposit_total is not None:
                each = ot.deposit_total // count if count else 0
                deps = [each] * count
                numbers.append(Number("선순위 임차보증금", ot.deposit_total, source="사용자 입력",
                                      assumption="세대별 금액을 몰라 총액을 세대 수로 나눠 소액 여부 판단"
                                      if count else None))
                scenarios_deposits = [deps]
            else:
                lo, hi = AVG_DEPOSIT_RANGE[inp.region]
                others_estimated = True
                numbers.append(Number(
                    "선순위 임차보증금", count * lo, count * hi, source="추정", estimated=True,
                    assumption=f"다른 {count}세대 × 세대당 {lo:,}~{hi:,}원 (지역 평균 보증금 가정값, 실제 확인 필요)"))
                scenarios_deposits = [[lo] * count, [hi] * count]
                hits.append(RuleHit("R_SENIOR_ESTIMATED", CAUTION,
                                    "다른 세대 보증금을 몰라 범위로 추정함: 전입세대열람·확정일자 현황으로 확인 필요"))
    else:
        numbers.append(Number("선순위 임차보증금", 0, source="계산",
                              assumption="집합건물(호실 단위 등기): 다른 호실 세입자는 이 호실 배당에 참여하지 않음"
                              if reg.building_kind.value == "집합건물" else
                              "단독 세대로 보고 다른 세입자 없음으로 계산"))

    # --- compute ---
    rec = rate = None
    if mort_total is None or jeonse_total is None or scenarios_deposits is None:
        rec = Number("회수 예상액", None, source="계산 불가: 미인식/미상 값 있음")
        rate = Number("회수율", None, source="계산 불가")
    else:
        scs = [_scenario(house, mort_total, jeonse_total, inp.deposit, deps, threshold, limit)
               for deps in scenarios_deposits]
        lo_sc, hi_sc = min(scs, key=lambda s: s.recovery), max(scs, key=lambda s: s.recovery)
        est = others_estimated
        why = "낙찰률" + (" + 다른 세대 보증금 범위" if est else "") + " 가정에 따른 추정"
        def rng(name, a, b, **kw) -> Number:
            return Number(name, min(a, b), max(a, b) if est else None, **kw)

        numbers.append(rng("소액임차인 수", lo_sc.small_count, hi_sc.small_count, source="계산",
                           estimated=est, assumption="다른 세대 보증금 가정에 따름" if est else None))
        numbers.append(rng("선순위 총액", lo_sc.senior_total, hi_sc.senior_total,
                           source="계산: 근저당 + 전세권 + (다른 세대 보증금 - 그 최우선변제분)",
                           estimated=est, assumption=why if est else None))
        numbers.append(rng("최우선변제 합산", lo_sc.priority_total, hi_sc.priority_total,
                           source=f"계산: 한도 {house // 2:,}원(주택가액의 1/2)" +
                           (" 초과분은 각자 최우선변제 대상액 비율로 나눔"
                            if lo_sc.cap_applied or hi_sc.cap_applied else " 이내"),
                           estimated=True, assumption=why))
        numbers.append(rng("내 최우선변제", lo_sc.my_priority, hi_sc.my_priority,
                           source="계산", estimated=True, assumption=why))
        rec = rng("회수 예상액", lo_sc.recovery, hi_sc.recovery,
                  source="계산", estimated=True, assumption=why)
        r_lo, r_hi = lo_sc.recovery / inp.deposit, hi_sc.recovery / inp.deposit
        rate = Number("회수율", round(r_lo, 4), round(r_hi, 4) if est else None,
                      source="계산: 회수 예상액 ÷ 내 보증금", estimated=True, assumption=why)
        if inp.deposit > threshold:
            warnings.append(f"보증금 {_won(inp.deposit)}이 소액임차인 기준 {_won(threshold)}을 넘어 최우선변제 대상이 아닙니다.")

        # grade by the optimistic end; the pessimistic end can only add 주의
        best, worst = r_hi, r_lo
        ev = [m.max_claim.source for m in reg.mortgages or []] + [j.deposit.source for j in reg.jeonse or []]
        if best < 0.8:
            hits.append(RuleHit("R_RATE_LOW", DANGER, f"회수율 {best:.0%} < 80%", ev))
        elif best < 1.0:
            hits.append(RuleHit("R_RATE_MID", CAUTION, f"회수율 {best:.0%} (80~99%)", ev))
        elif worst < 1.0:
            hits.append(RuleHit("R_RATE_RANGE", CAUTION,
                                f"추정 범위의 나쁜 쪽에서 회수율 {worst:.0%}"
                                + (" (80% 미만, 위험 수준)" if worst < 0.8 else ""), ev))

    # --- other 주의 rules ---
    since = reg.owner_since.value
    if since is None:
        missing.append("소유권 취득일")
    else:
        contract = dt.date.fromisoformat(inp.contract_date)
        if _minus_months(contract, 6) < dt.date.fromisoformat(since) <= contract:
            hits.append(RuleHit("R_OWNER_RECENT", CAUTION,
                                f"소유권이 {since}에 넘어옴 (계약일 기준 6개월 이내)", [reg.owner_since.source]))
    if reg.joint_collateral.value is True:
        hits.append(RuleHit("R_JOINT", CAUTION, "다른 부동산과 공동담보로 묶여 있음", [reg.joint_collateral.source]))
    elif reg.joint_collateral.value is None:
        missing.append("공동담보 여부")

    # --- final grade ---
    grade = max([h.grade for h in hits] + [SAFE], key=_SEVERITY.get)
    if missing and grade != DANGER:
        grade = PENDING
        hits.append(RuleHit("R_MISSING", PENDING, "읽지 못한 값이 있어 판정을 보류: " + ", ".join(missing)))
    if grade == SAFE:
        hits.append(RuleHit("R_SAFE", SAFE, "회수율 100%이고 위험 등기 없음"))
    return Diagnosis(grade, hits, numbers, rec, rate, warnings + reg.warnings, missing)


# ---------------------------------------------------------------- negotiation

def safe_deposit_cap(reg: ExtractionResult, inp: UserInputs, step: int = 1_000_000,
                     target: float = 1.0) -> Optional[int]:
    """Largest deposit (multiple of `step`) whose pessimistic recovery is >= target x deposit.
    None if recovery cannot be computed. Uses the same rules as diagnose(), so
    every assumption there (auction rate, deposit ranges) applies here too."""
    from dataclasses import replace

    def full(dep: int) -> Optional[bool]:
        d = diagnose(reg, replace(inp, deposit=dep))
        return None if d.recovery.value is None else d.recovery.value >= dep * target

    if full(step) is None:
        return None
    if not full(step):
        return 0
    lo, hi = 1, max(1, inp.market_price // step)      # in steps; full(lo) is True
    if full(hi * step):
        return hi * step
    while hi - lo > 1:                                 # recovery/deposit falls as deposit grows
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if full(mid * step) else (lo, mid)
    return lo * step
