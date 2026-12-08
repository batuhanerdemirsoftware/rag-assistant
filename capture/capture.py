"""Capture the portfolio screenshots and the demo GIF from the running app.

Runs inside the `capture` container and may only reach the compose service `web`:
    python capture.py cover /out   -> 00-cover.png (static HTML, no network)
    python capture.py gif   /out   -> demo.gif (<= 20 s)
    python capture.py shots /out   -> 01..04 PNGs
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Page, Route, sync_playwright

BASE = os.environ.get("CAPTURE_BASE_URL", "http://web:8000")
ALLOWED = frozenset(os.environ.get("CAPTURE_ALLOWED_HOSTS", "web").split(","))
USER = os.environ.get("ADMIN_USERNAME", "admin")
PASSWORD = os.environ["ADMIN_PASSWORD"]
SIZE = {"width": 1600, "height": 1000}
FFMPEG = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"


def _guard(route: Route) -> None:
    if (urlsplit(route.request.url).hostname or "") in ALLOWED:
        route.continue_()
    else:
        route.abort()


def _open(page: Page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def _context(browser: object, **kwargs: object) -> BrowserContext:
    context: BrowserContext = browser.new_context(**kwargs)  # type: ignore[attr-defined]
    context.route("**/*", _guard)
    return context


def _ask(page: Page, question: str, delay: int = 0) -> None:
    """Type a question, send it, wait for the assistant's reply."""
    replies = page.locator(".msg.bot:not(.thinking)").count()
    page.locator("#question").type(question, delay=delay)
    page.locator("#ask button").click()
    page.locator(".msg.bot:not(.thinking)").nth(replies).wait_for()


def _login(page: Page) -> None:
    _open(page, "/login")
    page.locator("input[name=username]").fill(USER)
    page.locator("input[name=password]").fill(PASSWORD)
    page.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")


def _cropped(page: Page, path: Path, margin: int = 32) -> None:
    """Screenshot at 1600 px width, cut below the content, at most 1000 px high."""
    bottom = page.evaluate(
        "Math.ceil([...document.querySelector('main').children]"
        ".filter(e => e.tagName !== 'SCRIPT').pop().getBoundingClientRect().bottom)"
    )
    height = min(int(bottom) + margin, SIZE["height"])
    page.screenshot(path=path, clip={"x": 0, "y": 0, "width": SIZE["width"], "height": height})


def cover(out: Path) -> None:
    """Portfolio cover rendered from the bundled static HTML (makes no requests)."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=SIZE)
        page.route("**/*", lambda route: route.abort())
        page.set_content((Path(__file__).parent / "cover.html").read_text(encoding="utf-8"))
        page.screenshot(path=out / "00-cover.png")
        browser.close()


def shots(out: Path) -> None:
    """Cited answer, refusal + escalation, document admin, eval report."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = _context(browser, viewport=SIZE).new_page()
        _open(page, "/")
        _ask(page, "Can I carry unused vacation days over to next year?")
        _ask(page, "What is the hotel budget per night when I travel?")
        page.locator(".cite").last.click()
        _cropped(page, out / "01-cited-answer.png")

        _open(page, "/")
        _ask(page, "What is the vesting schedule for stock options?")
        page.locator(".escalate textarea").fill("I received an offer letter that mentions options.")
        page.locator(".escalate button").click()
        page.locator("text=Escalated as ticket").wait_for()
        _ask(page, "Does the company pay for a gym membership for my partner?")
        _cropped(page, out / "02-refusal-escalation.png")

        _login(page)
        _open(page, "/admin")
        _cropped(page, out / "03-document-admin.png")
        _open(page, "/admin/eval")
        page.evaluate("document.body.style.zoom = '0.8'")
        page.screenshot(path=out / "04-eval-report.png")
        browser.close()


def gif(out: Path) -> None:
    """Ask, follow a citation, get a refusal for something the documents don't say."""
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = _context(
            browser,
            viewport={"width": 1280, "height": 800},
            record_video_dir=tmp,
            record_video_size={"width": 1280, "height": 800},
        )
        page = context.new_page()
        _open(page, "/")
        page.wait_for_timeout(800)
        _ask(page, "How many days of paid annual leave do I get?", delay=45)
        page.wait_for_timeout(1200)
        page.locator(".cite").first.click()
        page.wait_for_timeout(2200)
        _ask(page, "What is the vesting schedule for stock options?", delay=45)
        page.wait_for_timeout(1500)
        page.locator(".escalate textarea").type("Asked by a new hire.", delay=40)
        page.locator(".escalate button").click()
        page.locator("text=Escalated as ticket").wait_for()
        page.wait_for_timeout(2500)
        video = page.video
        context.close()
        browser.close()
        if video is None:
            raise RuntimeError("video recording was not enabled")
        _to_gif(Path(video.path()), Path(tmp), out / "demo.gif")


def _to_gif(webm: Path, tmp: Path, target: Path) -> None:
    palette = tmp / "palette.png"
    scale = "fps=10,scale=960:-1:flags=lanczos"
    base = [FFMPEG, "-y", "-loglevel", "error"]
    subprocess.run([*base, "-i", str(webm), "-vf", f"{scale},palettegen", str(palette)], check=True)
    subprocess.run(
        [
            *base,
            "-t",
            "20",
            "-i",
            str(webm),
            "-i",
            str(palette),
            "-lavfi",
            f"{scale}[x];[x][1:v]paletteuse",
            str(target),
        ],
        check=True,
    )


if __name__ == "__main__":
    mode, target_dir = sys.argv[1], Path(sys.argv[2])
    {"cover": cover, "shots": shots, "gif": gif}[mode](target_dir)
