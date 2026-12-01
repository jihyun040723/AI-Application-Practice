"""Turn registry text (from PDF or OCR) into an ExtractionResult.

Safety rules
  * Entries marked "[말소]" or killed by an "N번...말소" entry are dropped (and
    listed in result.excluded so the user can see what was ignored).
  * Anything we cannot read stays None (미인식). Money is never "repaired":
    digits are taken as written or the value is left unrecognized.
  * A date is taken by position (the first date of an entry = 접수일). If that
    one is garbled we do not fall through to the next date (등기원인일).
  * Boundary check: if OCR misses an entry's first line, its lines get glued to
    the previous entry. Key words (최고액/전세금/소유자...) left over on such
    lines produce an "unidentified" item with unknown values plus a warning,
    so a missed mortgage never turns into "no mortgage".
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

from core.schema import (ExcludedItem, ExtractionResult, Field, JeonseItem,
                         MortgageItem, SeizureItem, TextLine)

# OCR turns [말소] into (말소), 【말 소】, [왕소], (알소], 말소] ... so accept
# "<bracket> X소" or "X소 <bracket>". Bare "말소" is NOT a marker: it is part
# of "1번근저당권설정등기말소".
MARKER_RE = re.compile(r"[\[\(【〔{<]\s*[가-힣]\s*소\s*[\]\)】〕}>|]?|[가-힣]\s*소\s*[\]\)】〕}>]")
DATE_RE = re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")
YEAR_RE = re.compile(r"(?<![\d,.\-])(?:19|20)\d{2}(?![\d,.\-])")   # where a date starts

GAP_RE = re.compile(r"소\s*유\s*권\s*에\s*관\s*한\s*사\s*항|【\s*갑\s*구\s*】")
EUL_RE = re.compile(r"소\s*유\s*권\s*이\s*외\s*의\s*권\s*리|【\s*을\s*구\s*】")
END_RE = re.compile(r"이\s*하\s*여\s*백|관\s*할\s*등\s*기\s*소|주\s*요\s*등\s*기\s*사\s*항\s*요\s*약")
NOISE_RE = re.compile(
    r"^\s*(발\s*행\s*일|\[(집합건물|건물|토지)\]|-\s*\d+\s*-\s*$)"
    r"|순\s*위\s*번\s*호|열\s*람\s*일\s*시|고\s*유\s*번\s*호|테\s*스\s*트\s*용\s*합\s*성")

# Exact purposes first, then loose prefixes for OCR misreads (소유권어전, 근저당권셜정).
PURPOSES = ("소유권이전청구권가등기|신탁|가압류|압류|"
            "임의경매개시결정|강제경매개시결정|경매개시결정|가처분|"
            "주택임차권|임차권설정|임차권등기|소유권|근?저당권|전세권")
# Photos leave 1-2 junk characters at the line start (table border, shadow):
# "젤 1 소유권보존", ": 、 근저당권설정". `junk` absorbs them lazily.
START_RE = re.compile(rf"^\s*(?P<junk>(?:\S{{1,2}}\s+){{0,3}}?)"
                      rf"(?P<rank>\d{{1,3}}(?:-\d{{1,2}})?)?[\s_.,、|'\"`]*"
                      rf"(?P<purpose>(?:{PURPOSES})\S*|\d{{1,3}}번\S+)")

SEIZURE_KINDS = ("압류", "가압류", "임의경매개시결정", "강제경매개시결정", "경매개시결정")
KEYS = {   # words that appear exactly once in an entry of that kind
    "mortgage": re.compile(r"최\s*고\s*액"),
    "jeonse": re.compile(r"전\s*세\s*금"),
    "owner": re.compile(r"소\s*유\s*자|수\s*탁\s*자"),
    "seizure": re.compile(r"처\s*분\s*청"),
    "trust": re.compile(r"신\s*탁\s*원\s*부"),
}

CONF_MONEY = 0.90   # below this an amount gets "확인 필요"
CONF_OTHER = 0.75


# ---------------------------------------------------------------- parsing helpers

def strip_markers(s: str) -> str:
    return MARKER_RE.sub(" ", s)


def parse_amount(raw: str) -> tuple[int | None, bool]:
    """'123,000,000' -> (123000000, False). Returns (None, _) for anything that
    would need guessing (letters, odd symbols). The bool says 'irregular but
    digits untouched' (missing/odd separators) -> needs_check."""
    s = raw.strip()
    compact = s.replace(" ", "")
    irregular = compact != s
    if re.fullmatch(r"\d{1,3}(,\d{3})+", compact):
        return int(compact.replace(",", "")), irregular
    if re.fullmatch(r"\d{1,3}([,.]\d{3})+", compact):      # '.' misread for ','
        return int(re.sub(r"[,.]", "", compact)), True
    if re.fullmatch(r"\d+", compact):
        return int(compact), irregular or len(compact) > 4  # registry always uses commas
    return None, True


def span_conf(line: TextLine, start: int, end: int) -> float:
    if not line.spans:
        return 1.0
    confs = [c for s, e, c in line.spans if s < end and e > start]
    return min(confs) if confs else 0.0


def make_field(value, line: TextLine, start: int, end: int, money=False,
               irregular=False, always_check=False) -> Field:
    conf = span_conf(line, start, end)
    threshold = CONF_MONEY if money else CONF_OTHER
    return Field(value=value, source=line.text, confidence=round(conf, 3),
                 needs_check=always_check or irregular or conf < threshold or value is None)


def unread(line: TextLine | None) -> Field:
    return Field(None, line.text if line else None, 0.0, True)


def find_first(lines: list[TextLine], regex: re.Pattern):
    """First match over lines -> (line, match) or (None, None)."""
    for ln in lines:
        m = regex.search(ln.text)
        if m:
            return ln, m
    return None, None


def find_date(lines: list[TextLine]) -> Field:
    """The first date-looking spot of the entry; garbled -> 미인식 (no fallback)."""
    ln, y = find_first(lines, YEAR_RE)
    if not y:
        return unread(lines[0] if lines else None)
    m = DATE_RE.match(ln.text, y.start())
    if not m:
        return Field(None, ln.text, round(span_conf(ln, y.start(), y.end()), 3), True)
    try:
        value = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        value = None
    return make_field(value, ln, m.start(), m.end())


def find_name(lines: list[TextLine], roles: str) -> Field:
    regex = re.compile(rf"(?:{roles})\s*[:：]?\s*([가-힣A-Za-z()（）]+)")
    ln, m = find_first(lines, regex)
    if not m:
        return unread(lines[0] if lines else None)
    # OCR can swap one syllable with high confidence (강다은 -> 강다온): always ask
    return make_field(m.group(1), ln, m.start(1), m.end(1), always_check=ln.spans is not None)


def find_amount(lines: list[TextLine], keyword: str) -> Field:
    regex = re.compile(rf"{keyword}\s*[:：]?\s*금?\s*(.{{1,24}}?)\s*원")
    ln, m = find_first(lines, regex)
    if not m:
        ln2, _ = find_first(lines, re.compile(keyword))
        return unread(ln2 or (lines[0] if lines else None))
    value, irregular = parse_amount(m.group(1))
    return make_field(value, ln, m.start(1), m.end(1), money=True, irregular=irregular)


# ---------------------------------------------------------------- structure

@dataclass
class _Entry:
    section: str
    rank: str | None
    purpose: str
    lines: list[TextLine]
    marked: bool = False          # carries a [말소] marker
    dead_by: str | None = None    # rank of the 말소 entry that cancels it

    @property
    def live(self) -> bool:
        return not self.marked and self.dead_by is None

    @property
    def release_target(self) -> str | None:
        m = re.match(r"(\d{1,3})번", self.purpose)
        return m.group(1) if m and "말소" in self.purpose else None

    @property
    def kind(self) -> str | None:
        p = self.purpose
        if self.release_target or re.match(r"\d{1,3}번", p):
            return None
        if p.startswith("소유권") and not re.search(r"가등기|청구권", p):
            return "owner"
        if p.startswith("신탁"):
            return "trust"
        if p.startswith(SEIZURE_KINDS):
            return "seizure"
        if re.match(r"근?저당", p) and not re.search(r"변경|이전|말소", p):
            return "mortgage"
        if p.startswith("전세권") and not re.search(r"변경|이전|말소", p):
            return "jeonse"
        return None


def split_sections(lines: list[TextLine]):
    gap_i = next((i for i, l in enumerate(lines) if GAP_RE.search(l.text)), None)
    eul_i = next((i for i, l in enumerate(lines) if EUL_RE.search(l.text)), None)
    end_i = next((i for i, l in enumerate(lines) if END_RE.search(l.text)), len(lines))
    gap = lines[gap_i + 1:(eul_i if eul_i and eul_i > gap_i else end_i)] if gap_i is not None else None
    eul = lines[eul_i + 1:end_i] if eul_i is not None else None
    return gap, eul


def parse_entries(section: str, lines: list[TextLine]) -> tuple[list[_Entry], list[TextLine]]:
    """Returns (entries, orphan lines that came before the first entry)."""
    entries: list[_Entry] = []
    orphans: list[TextLine] = []
    for ln in lines:
        if NOISE_RE.search(ln.text):
            continue
        clean = strip_markers(ln.text)
        m = START_RE.match(clean)
        if m and re.match(r"\S*권자", m.group("purpose")):   # 근저당권자/전세권자 = holder line
            m = None
        # A rank-less start (OCR lost the number) must be followed directly by the
        # receipt date, so a continuation line such as "신탁 서울..." is not an entry.
        if m and (m.group("rank") or (not m.group("purpose")[0].isdigit() and re.match(
                r"[\s_.,、|'\"`]*(?:19|20)\d{2}(?!\d)", clean[m.end():]))):
            entries.append(_Entry(section, m.group("rank"), m.group("purpose"), [ln]))
        elif entries:
            entries[-1].lines.append(ln)
        else:
            orphans.append(ln)
    for e in entries:
        e.marked = any(MARKER_RE.search(l.text) for l in e.lines)
        # "1번근저당권설정등기" + next line "말소 ..." (purpose wrapped in its cell)
        if re.match(r"\d{1,3}번", e.purpose) and "말소" not in e.purpose and len(e.lines) > 1:
            head = strip_markers(e.lines[1].text).split()[:3]   # may start with junk
            tok = next((t for t in head if "말소" in t), None)
            if tok:
                e.purpose += tok
    live_releases = {e.release_target: e.rank for e in entries
                     if e.release_target and not e.marked}
    for e in entries:
        if not e.release_target and e.rank in live_releases:
            e.dead_by = live_releases[e.rank]
    return entries, orphans


def stray_keys(entries: list[_Entry], orphans: list[TextLine]) -> list[tuple[str, TextLine, int]]:
    """Key words on unmarked lines that their entry cannot account for.
    Returns (kind, line, index of the entry it was glued to; -1 = before first)."""
    out = []
    # An entry killed by a 말소 entry (no marker) still owns its key line; a
    # marked entry owns none, so an unmarked key line inside it is a glued entry.
    for idx, lines, own in [(-1, orphans, None)] + [
            (i, e.lines, None if e.marked else e.kind) for i, e in enumerate(entries)]:
        for kind, regex in KEYS.items():
            hits = [l for l in lines if regex.search(l.text) and not MARKER_RE.search(l.text)]
            out += [(kind, l, idx) for l in hits[1 if kind == own else 0:]]
    return out


# ---------------------------------------------------------------- main API

def extract_from_lines(lines: list[TextLine], source_kind: str = "pdf") -> ExtractionResult:
    gap_lines, eul_lines = split_sections(lines)
    gap, gap_orphans = parse_entries("갑구", gap_lines) if gap_lines is not None else ([], [])
    eul, eul_orphans = parse_entries("을구", eul_lines) if eul_lines is not None else ([], [])
    warnings: list[str] = []
    excluded = [ExcludedItem(e.section, e.rank, e.purpose,
                             "[말소] 표시" if e.marked else f"{e.dead_by}번 말소등기",
                             e.lines[0].text)
                for e in gap + eul if not e.live and not e.release_target]
    for x in excluded:
        if x.reason == "[말소] 표시" and not any(
                e.release_target == x.rank and e.section == x.section for e in gap + eul):
            warnings.append(f"{x.section} {x.rank or '?'}번에 말소 표시는 있지만 말소등기 항목을 못 찾았습니다. 원문을 확인하세요.")

    kind, usage, households = _title_part(lines)
    res = ExtractionResult(source_kind, gap_lines is not None, eul_lines is not None,
                           building_kind=kind, usage=usage, household_count=households,
                           owner=Field(), owner_since=Field(), trust=Field(),
                           has_seizure=Field(), excluded=excluded, warnings=warnings)
    if gap_lines is None:
        warnings.append("갑구(소유권에 관한 사항)를 찾지 못해 소유자·신탁·압류를 판단하지 않았습니다.")
    else:
        _fill_gapgu(res, gap, stray_keys(gap, gap_orphans))
    if eul_lines is None:
        warnings.append("을구(소유권 이외의 권리)를 찾지 못해 근저당·전세권을 판단하지 않았습니다.")
    else:
        _fill_eulgu(res, eul, stray_keys(eul, eul_orphans))
    return res


USAGES = ("다가구주택", "다중주택", "단독주택", "오피스텔", "아파트", "다세대주택", "연립주택")


def _title_part(lines: list[TextLine]) -> tuple[Field, Field, Field]:
    """Building kind, usage and household count from the title page (before 갑구)."""
    gap_i = next((i for i, l in enumerate(lines) if GAP_RE.search(l.text)), len(lines))
    head = lines[:gap_i]
    ln, m = find_first(head, re.compile(r"전\s*부\s*증\s*명\s*서.*-\s*(집\s*합\s*건\s*물|건\s*물|토\s*지)"))
    kind = (make_field(re.sub(r"\s", "", m.group(1)), ln, m.start(1), m.end(1)) if m
            else unread(None))
    usage = unread(None)
    for ln in head:
        hit = next(((u, i) for u in USAGES if (i := ln.text.find(u)) >= 0), None)
        if hit:
            usage = make_field(hit[0], ln, hit[1], hit[1] + len(hit[0]))
            break
    ln, m = find_first(head, re.compile(r"\(\s*(\d{1,3})\s*가\s*구\s*\)"))
    households = make_field(int(m.group(1)), ln, m.start(1), m.end(1)) if m else unread(None)
    return kind, usage, households


def _fill_gapgu(res: ExtractionResult, gap: list[_Entry], strays):
    warnings = res.warnings
    live = [e for e in gap if e.live]
    owners = [e for e in live if e.kind == "owner"]
    last_i = gap.index(owners[-1]) if owners else -1
    late_owner_strays = [l for k, l, i in strays if k == "owner" and i >= last_i]
    if late_owner_strays:
        warnings.append("갑구에서 항목 경계를 못 찾은 소유자 기록이 있어 현재 소유자를 확정하지 않았습니다. 원문을 확인하세요.")
        res.owner = unread(late_owner_strays[-1])
        res.owner_since = unread(late_owner_strays[-1])
    elif owners:
        last = owners[-1]
        res.owner = find_name(last.lines, "소유자|수탁자|공유자")
        res.owner_since = find_date(last.lines)
        if any("공유자" in l.text or "지분" in l.text for l in last.lines):
            warnings.append("공유(지분) 소유입니다. 소유자 전원을 확인하세요.")
    else:
        warnings.append("살아있는 소유권 항목을 찾지 못했습니다.")
        res.owner, res.owner_since = unread(None), unread(None)

    trust_e = next((e for e in live if e.kind == "trust" or (
        e.kind == "owner" and any("수탁자" in l.text for l in e.lines))), None)
    trust_strays = [l for k, l, _ in strays if k == "trust"]
    if trust_e:
        res.trust = Field(True, trust_e.lines[0].text)
    elif trust_strays:
        warnings.append("신탁 흔적(신탁원부)이 있지만 항목을 읽지 못했습니다. 원문을 확인하세요.")
        res.trust = unread(trust_strays[0])
    else:
        res.trust = Field(False)

    for e in live:
        if e.kind == "seizure":
            kind = next(k for k in SEIZURE_KINDS if e.purpose.startswith(k))
            res.seizures.append(SeizureItem(kind, e.rank, find_date(e.lines),
                                            find_name(e.lines, "권리자|채권자"),
                                            [l.text for l in e.lines]))
    seizure_strays = [l for k, l, _ in strays if k == "seizure"]
    if res.seizures:
        res.has_seizure = Field(True, res.seizures[0].source[0])
    elif seizure_strays:
        warnings.append("압류 흔적(처분청)이 있지만 항목을 읽지 못했습니다. 원문을 확인하세요.")
        res.has_seizure = unread(seizure_strays[0])
    else:
        res.has_seizure = Field(False)


def _fill_eulgu(res: ExtractionResult, eul: list[_Entry], strays):
    warnings = res.warnings
    live = [e for e in eul if e.live]
    changed = {m.group(1) for e in live if (m := re.match(r"(\d{1,3})번\S*변경", e.purpose))}
    res.mortgages, res.jeonse = [], []
    for e in live:
        if e.kind == "mortgage":
            ln, jm = find_first(e.lines, re.compile(r"공\s*동\s*담\s*보"))
            item = MortgageItem(e.rank, find_amount(e.lines, r"최\s*고\s*액"),
                                find_date(e.lines), find_name(e.lines, "근저당권자|저당권자"),
                                make_field(True, ln, jm.start(), jm.end()) if jm else Field(False),
                                [l.text for l in e.lines])
            if e.rank in changed:
                warnings.append(f"을구 {e.rank}번 근저당에 변경등기가 있어 채권최고액을 자동으로 쓰지 않았습니다.")
                item.max_claim = Field(None, item.max_claim.source, 0.0, True)
            res.mortgages.append(item)
        elif e.kind == "jeonse":
            res.jeonse.append(JeonseItem(e.rank, find_amount(e.lines, r"전\s*세\s*금"),
                                         find_date(e.lines), find_name(e.lines, "전세권자"),
                                         [l.text for l in e.lines]))
        elif e.purpose.startswith(("주택임차권", "임차권")):
            warnings.append(f"을구 {e.rank}번 임차권 등기가 있습니다. 앞선 세입자가 보증금을 못 받은 기록일 수 있습니다.")

    # Unidentified entries: count them, but every value stays unknown.
    for kind, line, _ in strays:
        if kind == "mortgage":
            warnings.append("을구에 항목 경계를 못 찾은 근저당 기록이 있어 '확인 필요' 근저당 1건으로 넣었습니다.")
            res.mortgages.append(MortgageItem(None, unread(line), unread(line), unread(line),
                                              unread(line), [line.text]))
        elif kind == "jeonse":
            warnings.append("을구에 항목 경계를 못 찾은 전세권 기록이 있어 '확인 필요' 전세권 1건으로 넣었습니다.")
            res.jeonse.append(JeonseItem(None, unread(line), unread(line), unread(line), [line.text]))

    joint = next((m.joint_collateral for m in res.mortgages if m.joint_collateral.value), None)
    unknown_joint = next((m.joint_collateral for m in res.mortgages
                          if m.joint_collateral.value is None), None)
    res.joint_collateral = joint or unknown_joint or Field(False)


# ---------------------------------------------------------------- inputs

def read_pdf_lines(pdf) -> list[TextLine]:
    """pdf: path or file-like. Returns [] for scanned PDFs without a text layer."""
    import pdfplumber
    out: list[TextLine] = []
    with pdfplumber.open(pdf) as doc:
        for no, page in enumerate(doc.pages, 1):
            for line in (page.extract_text() or "").splitlines():
                if line.strip():
                    out.append(TextLine(line, None, no))
    return out


def extract_pdf(pdf) -> ExtractionResult:
    lines = read_pdf_lines(pdf)
    res = extract_from_lines(lines, "pdf")
    if not lines:
        res.warnings.insert(0, "PDF에 글자 정보가 없습니다(스캔본). 사진 경로(OCR)로 읽어야 합니다.")
    return res


def extract_text(text: str, source_kind: str = "pdf") -> ExtractionResult:
    return extract_from_lines([TextLine(t) for t in text.splitlines() if t.strip()], source_kind)


def extract_file(path: str | Path) -> ExtractionResult:
    """Convenience for tools: .pdf -> text layer, image -> OCR."""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        return extract_pdf(path)
    from core.ocr import ocr_files
    return extract_from_lines(ocr_files([path]), "ocr")
