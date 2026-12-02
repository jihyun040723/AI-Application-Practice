"""Take README screenshots of the app at phone size with Playwright (chromium).

Only the built-in demo ("예시로 체험") with synthetic samples is used: nothing
is uploaded and real/ is never read.

    python -m playwright install chromium     # once
    python tools/make_screenshots.py          # -> docs/screenshots/*.png
"""
from __future__ import annotations

import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots"
PHONE = {"width": 390, "height": 844}
TALL = 3200                      # temporary viewport height for multi-section shots

RISK_SAMPLE = "S08"              # 다가구 15세대 -> 위험, chart and negotiation are meaningful
SAFE_SAMPLE = "S01"              # 깨끗한 오피스텔 -> 상대적 안전
OCR_SAMPLE = "S06"               # photo version shows yellow "확인 필요" boxes


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_app(port: int) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "streamlit", "run", "app.py", "--server.port", str(port),
           "--server.address", "127.0.0.1", "--server.headless", "true",
           "--browser.gatherUsageStats", "false"]
    return subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_idle(page: Page, timeout: float = 90):
    """Wait until Streamlit finished the current rerun."""
    time.sleep(0.4)
    end = time.time() + timeout
    while time.time() < end:
        if not page.locator('[data-testid="stStatusWidget"]').is_visible():
            time.sleep(0.6)       # let charts/fonts settle
            return
        time.sleep(0.3)
    raise TimeoutError("Streamlit kept running")


SHOT_CSS = """
[data-testid="stElementToolbar"] {display: none !important;}   /* chart hover toolbar */
"""


def page_top(page: Page):
    """Scroll every scrollable container (Streamlit's main block) back to the top."""
    page.mouse.move(1, 1)
    page.evaluate("""() => document.querySelectorAll('*').forEach(el => {
        if (el.scrollTop > 0) el.scrollTop = 0; })""")
    page.evaluate("window.scrollTo(0, 0)")
    time.sleep(0.4)


def to_report(page: Page):
    """Click 진단하기 and wait until the old step-2 widgets are really gone."""
    page.get_by_role("button", name="진단하기 →").click()
    expect(page.get_by_text("왜 이 등급인가요?")).to_be_visible(timeout=60_000)
    expect(page.get_by_role("button", name="진단하기 →")).to_have_count(0, timeout=60_000)
    wait_idle(page)
    page.add_style_tag(content=SHOT_CSS)
    page_top(page)


def scroll_to_top(page: Page, locator, offset: int = 8):
    """Scroll Streamlit's main container so `locator` sits at the top of the viewport."""
    page.mouse.move(1, 1)
    locator.scroll_into_view_if_needed()
    locator.evaluate(
        """(el, offset) => {
            let p = el.parentElement;
            while (p && !(p.scrollHeight > p.clientHeight &&
                         ['auto', 'scroll'].includes(getComputedStyle(p).overflowY))) p = p.parentElement;
            const box = el.getBoundingClientRect();
            (p || document.scrollingElement).scrollBy(0, box.top - offset);
        }""", offset)
    time.sleep(0.4)


def shot_between(page: Page, start, end, path: Path):
    """Screenshot from the top of `start` to the top of `end` at phone width."""
    page.set_viewport_size({"width": PHONE["width"], "height": TALL})
    wait_idle(page)
    scroll_to_top(page, start, offset=12)
    a, b = start.bounding_box(), end.bounding_box()
    page.screenshot(path=path, clip={"x": 0, "y": a["y"] - 12, "width": PHONE["width"],
                                     "height": b["y"] - a["y"] + 4})
    page.set_viewport_size(PHONE)
    wait_idle(page)


def run_demo(page: Page, base: str, sid: str, mode: str):
    page.goto(base)
    expect(page.get_by_text("자취도우미").first).to_be_visible(timeout=60_000)
    wait_idle(page)
    page.get_by_role("tab", name=re.compile("예시로 체험")).click()
    page.locator('[data-testid="stSelectbox"]').filter(has_text="예시").click()
    page.get_by_role("option", name=re.compile(rf"^{sid}")).click()
    wait_idle(page)
    page.locator('[data-testid="stRadio"]').get_by_text(mode, exact=True).click()
    wait_idle(page)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    if not (ROOT / "samples_photo" / f"{OCR_SAMPLE}_p1.png").exists():
        subprocess.run([sys.executable, "tools/make_photos.py", "--level", "mild"], cwd=ROOT, check=True)

    port = free_port()
    app = start_app(port)
    base = f"http://127.0.0.1:{port}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport=PHONE, device_scale_factor=2, is_mobile=True,
                                      has_touch=True, locale="ko-KR", color_scheme="light")
            page = ctx.new_page()
            for _ in range(60):          # wait for the server
                try:
                    page.goto(base, timeout=2000)
                    break
                except Exception:
                    time.sleep(1)

            # 01 input with the demo tab open
            run_demo(page, base, RISK_SAMPLE, "PDF")
            page_top(page)
            shot_between(page, page.get_by_text("1/3 · 입력"),
                         page.get_by_role("heading", name="2. 계약 정보"), OUT / "01_input.png")
            print("01_input.png")

            # 02 confirm screen from the photo (OCR) version: yellow boxes + source lines
            run_demo(page, base, OCR_SAMPLE, "사진(OCR)")
            page.get_by_role("button", name="이 예시로 체험하기").click()
            expect(page.get_by_text("추출 결과 확인").first).to_be_visible(timeout=120_000)
            expect(page.get_by_role("button", name="이 예시로 체험하기")).to_have_count(0, timeout=60_000)
            wait_idle(page)
            shot_between(page, page.get_by_role("heading", name="갑구 · 소유권"),
                         page.get_by_role("button", name="+ 근저당 추가"), OUT / "02_confirm.png")
            print("02_confirm.png")

            # 03-05 risky sample report
            run_demo(page, base, RISK_SAMPLE, "PDF")
            page.get_by_role("button", name="이 예시로 체험하기").click()
            expect(page.get_by_text("추출 결과 확인").first).to_be_visible(timeout=120_000)
            wait_idle(page)
            to_report(page)
            shot_between(page, page.get_by_text("3/3 · 진단 리포트"),
                         page.get_by_role("heading", name=re.compile("세대가 많을수록")),
                         OUT / "03_report_risk.png")
            print("03_report_risk.png")

            slider = page.get_by_role("slider").first
            slider.focus()
            for _ in range(10):           # 15 -> 25 households
                slider.press("ArrowRight")
            wait_idle(page)
            shot_between(page, page.get_by_role("heading", name=re.compile("세대가 많을수록")),
                         page.get_by_role("heading", name=re.compile("협상 카드")),
                         OUT / "04_slider.png")
            print("04_slider.png")

            shot_between(page, page.get_by_role("heading", name=re.compile("협상 카드")),
                         page.get_by_text(re.compile("^⚖️ 이 결과는")),
                         OUT / "05_negotiation.png")
            print("05_negotiation.png")

            # 06 safe sample report
            run_demo(page, base, SAFE_SAMPLE, "PDF")
            page.get_by_role("button", name="이 예시로 체험하기").click()
            expect(page.get_by_text("추출 결과 확인").first).to_be_visible(timeout=120_000)
            wait_idle(page)
            to_report(page)
            shot_between(page, page.get_by_text("3/3 · 진단 리포트"),
                         page.get_by_role("heading", name=re.compile("세대가 많을수록")),
                         OUT / "06_report_safe.png")
            print("06_report_safe.png")
            browser.close()
    finally:
        app.terminate()
        app.wait(timeout=10)


if __name__ == "__main__":
    main()
