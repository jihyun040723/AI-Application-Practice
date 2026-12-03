"""Questions for the agent and contract clauses (특약), only for risks that were found.

Wording follows commonly used clause patterns; it is a starting point, not
legal advice (the app shows a disclaimer).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from core.rules import Diagnosis
from core.schema import ExtractionResult


@dataclass
class Advice:
    topic: str
    questions: list[str] = field(default_factory=list)
    clauses: list[str] = field(default_factory=list)


def _ranks(items) -> str:
    ranks = [i.rank for i in items if i.rank]
    return ", ".join(f"{r}번" for r in ranks) or "해당"


def advice_for(diag: Diagnosis, reg: ExtractionResult) -> list[Advice]:
    rules = {h.rule for h in diag.rules}
    out: list[Advice] = []

    if "R_TRUST" in rules:
        out.append(Advice(
            "신탁등기",
            ["신탁원부를 떼어 보셨나요? 임대 권한이 위탁자(집주인)에게 있다고 적혀 있나요?",
             "신탁회사(수탁자)와 우선수익자(대출 은행)의 임대차 동의서를 받을 수 있나요?",
             "보증금은 누구 계좌로 받나요? (신탁회사 동의 없이 위탁자에게 주면 보호받기 어렵습니다)"],
            ["임대인은 수탁자 및 우선수익자의 임대차 동의서를 잔금일 전까지 임차인에게 제출하며, "
             "제출하지 못하면 이 계약은 무효로 하고 임대인은 받은 금액 전액을 즉시 반환한다."]))

    if "R_SEIZURE" in rules:
        kinds = ", ".join(sorted({s.kind for s in reg.seizures})) or "압류"
        out.append(Advice(
            kinds,
            [f"갑구 {_ranks(reg.seizures)} {kinds}의 금액은 얼마이고, 언제 해제되나요?",
             "임대인의 국세·지방세 완납증명서를 보여 주실 수 있나요?"],
            [f"임대인은 잔금일까지 갑구 {_ranks(reg.seizures)} {kinds} 등기를 해제(말소)하고 "
             "말소된 등기사항증명서를 임차인에게 제공한다. 이행하지 않으면 임차인은 계약을 해제할 수 있고 "
             "임대인은 받은 금액 전액을 즉시 반환한다.",
             "임대인은 계약 체결 전 국세·지방세 완납증명서를 임차인에게 제시한다."]))

    if rules & {"R_RATE_LOW", "R_RATE_MID", "R_RATE_RANGE"} and reg.mortgages:
        out.append(Advice(
            "근저당 부담",
            [f"을구 {_ranks(reg.mortgages)} 근저당의 실제 대출 잔액은 얼마인가요? "
             "(채권최고액은 보통 대출금의 120~130%입니다)",
             "잔금일에 일부를 갚고 채권최고액을 줄이는 감액등기가 가능한가요?"],
            [f"임대인은 잔금일에 을구 {_ranks(reg.mortgages)} 근저당권의 피담보채무를 상환하고 "
             "말소등기(또는 채권최고액 ○○○원으로 감액하는 변경등기)를 신청하며, 그 접수증을 임차인에게 제공한다."]))

    if reg.jeonse:
        out.append(Advice(
            "선순위 전세권",
            [f"을구 {_ranks(reg.jeonse)} 전세권은 아직 유효한가요? 전세권자가 실제로 살고 있나요?"],
            [f"임대인은 잔금일까지 을구 {_ranks(reg.jeonse)} 전세권설정등기를 말소하고, "
             "이행하지 않으면 임차인은 계약을 해제할 수 있으며 임대인은 받은 금액 전액을 반환한다."]))

    if "R_OWNER_RECENT" in rules:
        out.append(Advice(
            "최근 소유권 변경",
            ["최근 매매가는 얼마였고, 매수할 때 대출을 얼마나 받았나요?",
             "잔금일과 같은 날 새 대출(근저당)을 받을 계획이 있나요?"],
            ["임대인은 잔금일 다음 날까지 이 주택에 저당권 등 담보권이나 그 밖의 권리를 새로 설정하지 않으며, "
             "위반하면 임차인은 계약을 해제할 수 있고 임대인은 받은 금액 전액과 손해를 배상한다."]))

    if rules & {"R_SENIOR_ESTIMATED", "R_HOUSEHOLD_UNKNOWN"}:
        out.append(Advice(
            "다른 세대 보증금 (다가구)",
            ["이 건물에 몇 세대가 살고, 먼저 들어온 세대 보증금 합계는 얼마인가요?",
             "확정일자 부여현황과 전입세대 열람 내역을 보여 주실 수 있나요? (임대인 동의로 계약 전 열람 가능)"],
            ["임대인은 계약 체결 전 확정일자 부여현황과 전입세대 열람 내역을 임차인에게 제공한다. "
             "임대인이 고지한 선순위 보증금 합계(○○○원)가 사실과 다르면 임차인은 계약을 해제할 수 있고 "
             "임대인은 받은 금액 전액을 즉시 반환한다."]))

    if "R_JOINT" in rules:
        out.append(Advice(
            "공동담보",
            ["공동담보로 묶인 다른 부동산은 무엇이고, 그 대출 잔액은 얼마인가요?",
             "공동담보목록을 떼어 볼 수 있나요?"],
            ["임대인은 계약 체결 전 공동담보목록과 해당 근저당 채무의 잔액증명서를 임차인에게 제공한다."]))

    if "W_BASE_AMBIGUOUS" in rules:
        out.append(Advice(
            "소액임차인 기준 시점",
            ["(직접 확인) 최초 근저당 설정일 당시 이 집이 있는 시·군은 어느 구간이었나요? "
             "구간에 따라 소액임차인 기준이 달라집니다. 법률구조공단이나 주택임대차분쟁조정위원회에 물어볼 수 있습니다."]))
    return out
