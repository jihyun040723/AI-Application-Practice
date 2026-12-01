"""Data classes that hold what we read from a registry (등기사항전부증명서).

The same classes are used in two places:
  * tools/make_samples.py builds them first, renders a PDF from them, and dumps
    them as the ground-truth label.
  * core/extract.py (step 2) must rebuild them from PDF/OCR text.
So a label and an extraction result can be compared field by field.

Conventions
  * money: int, in won (금44,000,000원 -> 44000000)
  * dates: ISO string "YYYY-MM-DD" (2019년5월12일 -> "2019-05-12")
  * cancelled=True means the entry is struck out on the real document
    ("[말소]" marker on our synthetic PDFs)
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional


@dataclass
class FloorArea:
    floor: str          # "1층", "지1층"
    area_m2: float


@dataclass
class PropertyInfo:
    """표제부 (title section)."""
    building_kind: str               # "집합건물" (officetel) or "건물" (다가구)
    unique_no: str                   # 고유번호
    address: str                     # 소재지번
    building_name: Optional[str]     # 건물명칭
    structure: str                   # 구조, e.g. "철근콘크리트구조"
    usage: str                       # "오피스텔", "다가구주택"
    floors: list[FloorArea] = field(default_factory=list)
    household_count: Optional[int] = None    # 다가구주택(12가구) -> 12
    unit: Optional[str] = None               # 전유부분 "제5층 제502호"
    exclusive_area_m2: Optional[float] = None


@dataclass
class GapguEntry:
    """갑구 (ownership) row."""
    rank: str                        # 순위번호
    purpose: str                     # 등기목적: 소유권보존/소유권이전/신탁/압류/가압류...
    receipt_date: str                # 접수일
    receipt_no: str                  # 접수번호 "제12345호"
    cause_date: Optional[str] = None # 등기원인 날짜
    cause: Optional[str] = None      # 등기원인: 매매/신탁/압류...
    holder_role: Optional[str] = None  # 소유자/수탁자/권리자/채권자
    holder: Optional[str] = None
    authority: Optional[str] = None  # 처분청 (압류)
    trust_no: Optional[str] = None   # 신탁원부 번호
    price: Optional[int] = None      # 거래가액
    cancelled: bool = False


@dataclass
class EulguEntry:
    """을구 (rights other than ownership) row."""
    rank: str
    purpose: str                     # 근저당권설정 / 전세권설정 / 1번근저당권설정등기말소 ...
    receipt_date: str
    receipt_no: str
    cause_date: Optional[str] = None
    cause: Optional[str] = None      # 설정계약 / 해지 ...
    max_claim: Optional[int] = None  # 채권최고액
    debtor: Optional[str] = None     # 채무자
    creditor_role: Optional[str] = None  # 근저당권자 / 전세권자
    creditor: Optional[str] = None
    jeonse_deposit: Optional[int] = None  # 전세금
    joint_collateral: Optional[str] = None  # 공동담보목록 번호
    target_rank: Optional[str] = None       # rank cancelled by a 말소 entry
    cancelled: bool = False


@dataclass
class RegistryRecord:
    property: PropertyInfo
    gapgu: list[GapguEntry] = field(default_factory=list)
    eulgu: list[EulguEntry] = field(default_factory=list)
    issue_date: Optional[str] = None   # 열람/발급일

    def to_dict(self) -> dict:
        return asdict(self)

    # --- convenience views used by rules (step 3) and label summaries ---
    def current_owner(self) -> Optional[str]:
        owner = None
        for e in self.gapgu:
            if e.cancelled:
                continue
            if e.purpose in ("소유권보존", "소유권이전") and e.holder:
                owner = e.holder
        return owner

    def active_mortgages(self) -> list[EulguEntry]:
        return [e for e in self.eulgu
                if e.purpose == "근저당권설정" and not e.cancelled]


# ---------------------------------------------------------------------------
# Extraction output (core/extract.py). Every value carries the line it came
# from and how sure we are. value=None means "미인식" - never guessed.
# ---------------------------------------------------------------------------

@dataclass
class TextLine:
    """One line of input text. `spans` holds (start, end, conf 0-1) per OCR word;
    None for PDF text, which is treated as fully certain."""
    text: str
    spans: Optional[list[tuple[int, int, float]]] = None
    page: int = 1


@dataclass
class Field:
    value: object = None             # None = 미인식
    source: Optional[str] = None     # original line shown as evidence
    confidence: float = 1.0          # 0-1, from OCR word confidences
    needs_check: bool = False        # UI: "이 값은 한 번 확인하세요"

    @property
    def recognized(self) -> bool:
        return self.value is not None


@dataclass
class SeizureItem:
    kind: str                        # 압류 / 가압류 / 임의경매개시결정 ...
    rank: Optional[str]
    date: Field
    holder: Field
    source: list[str] = field(default_factory=list)


@dataclass
class MortgageItem:
    rank: Optional[str]
    max_claim: Field                 # 채권최고액 (int won)
    date: Field                      # 접수일 = 설정일
    creditor: Field
    joint_collateral: Field          # True if 공동담보 noted on this entry
    source: list[str] = field(default_factory=list)


@dataclass
class JeonseItem:
    rank: Optional[str]
    deposit: Field                   # 전세금
    date: Field
    holder: Field
    source: list[str] = field(default_factory=list)


@dataclass
class ExcludedItem:
    """An entry dropped because it is cancelled - shown so the user can verify."""
    section: str                     # 갑구 / 을구
    rank: Optional[str]
    purpose: str
    reason: str                      # "[말소] 표시" / "2번 말소등기"
    source: str


@dataclass
class ExtractionResult:
    source_kind: str                 # "pdf" / "ocr"
    gapgu_found: bool
    eulgu_found: bool
    building_kind: Field             # 집합건물 / 건물 (title line)
    usage: Field                     # 오피스텔 / 다가구주택 / ... (표제부)
    household_count: Field           # 다가구주택(12가구) -> 12
    owner: Field
    owner_since: Field               # receipt date of the latest live ownership entry
    trust: Field                     # bool
    has_seizure: Field               # bool (압류/가압류/경매개시결정)
    seizures: list[SeizureItem] = field(default_factory=list)
    mortgages: Optional[list[MortgageItem]] = None   # None = 을구 미인식
    jeonse: Optional[list[JeonseItem]] = None
    joint_collateral: Field = field(default_factory=Field)
    excluded: list[ExcludedItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)
