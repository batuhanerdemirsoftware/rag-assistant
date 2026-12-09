"""Capture the portfolio screenshots and the demo GIF from the running app.

Runs inside the `capture` container and may only reach the compose service `web`:
    python capture.py cover /out   -> 00-cover.png (static HTML, no network)
    python capture.py gif   /out   -> demo.gif (<= 20 s)
    python capture.py shots /out   -> 01..06 PNGs
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, Route, sync_playwright

BASE = os.environ.get("CAPTURE_BASE_URL", "http://web:8000")
ALLOWED = frozenset(os.environ.get("CAPTURE_ALLOWED_HOSTS", "web").split(","))
PASSWORDS = {"admin": os.environ["ADMIN_PASSWORD"], "demo": os.environ["DEMO_PASSWORD"]}
SIZE = {"width": 1600, "height": 1000}
PAIR = {"width": 770, "height": 790}
FFMPEG = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
BAND = "What is the salary band for an E3 engineer?"
HERE = Path(__file__).parent


def _guard(route: Route) -> None:
    if (urlsplit(route.request.url).hostname or "") in ALLOWED:
        route.continue_()
    else:
        route.abort()


def _open(page: Page, path: str) -> None:
    page.goto(BASE + path, wait_until="networkidle")


def _context(browser: Browser, **kwargs: object) -> BrowserContext:
    context = browser.new_context(**kwargs)  # type: ignore[arg-type]
    context.route("**/*", _guard)
    return context


def _signed_in(browser: Browser, user: str, **kwargs: object) -> BrowserContext:
    """A browser context with `user` signed in (the sign-in happens before any recording)."""
    setup = _context(browser)
    page = setup.new_page()
    _open(page, "/login")
    page.locator("input[name=username]").fill(user)
    page.locator("input[name=password]").fill(PASSWORDS["admin" if user == "admin" else "demo"])
    page.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    state = setup.storage_state()
    setup.close()
    return _context(browser, storage_state=state, **kwargs)


def _ask(page: Page, question: str, delay: int = 0) -> None:
    """Type a question, send it, wait for the reply."""
    replies = page.locator(".answer:not(.pending)").count()
    page.locator("#question").type(question, delay=delay)
    page.locator("#ask button").click()
    page.locator(".answer:not(.pending)").nth(replies).wait_for()


def _data_url(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def _font_css() -> str:
    fonts = HERE / "fonts"
    faces = [
        ("Literata", "literata-latin-opsz-normal.woff2", "normal"),
        ("Literata", "literata-latin-opsz-italic.woff2", "italic"),
        ("Schibsted Grotesk", "schibsted-grotesk-latin-wght-normal.woff2", "normal"),
    ]
    return "".join(
        f'@font-face {{ font-family: "{family}"; font-style: {style}; font-weight: 200 900; '
        f"src: url(data:font/woff2;base64,{base64.b64encode((fonts / file).read_bytes()).decode()})"
        ' format("woff2"); }'
        for family, file, style in faces
    )


def _static(browser: Browser, html: str, target: Path) -> None:
    """Render bundled HTML with no network access at all."""
    page = browser.new_page(viewport=SIZE)
    page.route("**/*", lambda route: route.abort())
    page.set_content(html.replace("/*FONTS*/", _font_css()))
    page.wait_for_timeout(300)
    page.screenshot(path=target)
    page.close()


def cover(out: Path) -> None:
    """Portfolio cover rendered from the bundled static HTML (makes no requests)."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        _static(browser, (HERE / "cover.html").read_text(encoding="utf-8"), out / "00-cover.png")
        browser.close()


def shots(out: Path) -> None:
    """Same question for two people, cited answer, quarantine, evals, refusal, sign-in."""
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = pw.chromium.launch()
        noor = _signed_in(browser, "noor", viewport=SIZE).new_page()
        _open(noor, "/")
        _ask(noor, BAND)
        noor.locator(".cite").last.click()
        noor.wait_for_timeout(400)
        noor.screenshot(path=out / "02-cited-answer.png")

        # The pair: both people at a narrow width, so the composite is readable at 1:1.
        for user in ("noor", "leo"):
            narrow = _signed_in(browser, user, viewport=PAIR).new_page()
            _open(narrow, "/")
            _ask(narrow, BAND)
            if user == "noor":
                narrow.locator(".cite").last.click()
            narrow.wait_for_timeout(300)
            narrow.screenshot(path=Path(tmp) / f"{user}.png")
            narrow.context.close()
        html = (HERE / "pair.html").read_text(encoding="utf-8")
        html = html.replace("{{LEFT}}", _data_url(Path(tmp) / "noor.png"))
        html = html.replace("{{RIGHT}}", _data_url(Path(tmp) / "leo.png"))
        _static(browser, html, out / "01-same-question-two-people.png")

        leo = _signed_in(browser, "leo", viewport=SIZE).new_page()
        _open(leo, "/")
        _ask(leo, BAND)

        leo.locator(".escalate textarea").fill("I am preparing my salary review.")
        leo.locator(".escalate button").click()
        leo.locator("text=Sent to a person").wait_for()
        _ask(leo, "How do I connect to the VPN?")
        leo.screenshot(path=out / "05-refusal-then-answer.png")

        admin = _signed_in(browser, "admin", viewport=SIZE).new_page()
        _open(admin, "/admin")
        admin.screenshot(path=out / "03-quarantine-and-access.png")
        _open(admin, "/admin/eval")
        admin.screenshot(path=out / "04-injection-eval.png")

        login = _context(browser, viewport=SIZE).new_page()
        _open(login, "/login")
        login.screenshot(path=out / "06-sign-in.png")
        browser.close()


def gif(out: Path) -> None:
    """Noor gets a cited answer; Leo asks the same and is refused; the admin's held file."""
    clips: list[Path] = []
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch()
        video = {"width": 1280, "height": 800}

        def record(user: str, script: object) -> None:
            context = _signed_in(
                browser, user, viewport=video, record_video_dir=tmp, record_video_size=video
            )
            page = context.new_page()
            script(page)  # type: ignore[operator]
            recorded = page.video
            context.close()
            if recorded is None:
                raise RuntimeError("video recording was not enabled")
            clips.append(Path(recorded.path()))

        def noor(page: Page) -> None:
            _open(page, "/")
            page.wait_for_timeout(500)
            _ask(page, BAND, delay=18)
            page.wait_for_timeout(700)
            page.locator(".cite").last.click()
            page.wait_for_timeout(2200)

        def leo(page: Page) -> None:
            _open(page, "/")
            page.wait_for_timeout(700)
            _ask(page, BAND, delay=18)
            page.wait_for_timeout(2600)

        def admin(page: Page) -> None:
            _open(page, "/admin")
            page.wait_for_timeout(2800)

        record("noor", noor)
        record("leo", leo)
        record("admin", admin)
        browser.close()
        _to_gif(clips, Path(tmp), out / "demo.gif")


def _to_gif(clips: list[Path], tmp: Path, target: Path) -> None:
    base = [FFMPEG, "-y", "-loglevel", "error"]
    joined = tmp / "joined.webm"
    inputs = [arg for clip in clips for arg in ("-i", str(clip))]
    streams = "".join(f"[{n}:v]" for n in range(len(clips)))
    subprocess.run(
        [*base, *inputs, "-filter_complex", f"{streams}concat=n={len(clips)}:v=1[v]",
         "-map", "[v]", str(joined)],
        check=True,
    )  # fmt: skip
    palette = tmp / "palette.png"
    scale = "fps=10,scale=960:-1:flags=lanczos"
    subprocess.run(
        [*base, "-i", str(joined), "-vf", f"{scale},palettegen", str(palette)], check=True
    )
    subprocess.run(
        [*base, "-t", "20", "-i", str(joined), "-i", str(palette),
         "-lavfi", f"{scale}[x];[x][1:v]paletteuse", str(target)],
        check=True,
    )  # fmt: skip


if __name__ == "__main__":
    mode, target_dir = sys.argv[1], Path(sys.argv[2])
    {"cover": cover, "shots": shots, "gif": gif}[mode](target_dir)
