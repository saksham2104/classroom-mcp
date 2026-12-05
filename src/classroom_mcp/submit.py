"""Turn in / unsubmit work by using classroom.google.com the way you would.

Google's Classroom API refuses student turn-in on work a teacher created, so this drives the page.
Always two steps:
  1. prepare  - opens the assignment, checks it, and (for turn-in) attaches your files as a draft.
                Nothing is turned in. Returns a short-lived token and a screenshot of 'Your work'.
  2. confirm  - only with that token, after the user has said yes: clicks Turn in (or Unsubmit).
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from playwright.async_api import Locator, Page

from . import config
from .browser import open_classroom

TURN_IN = re.compile(r"^(Turn in|Mark as done|Hand in|Resubmit)$")
UNSUBMIT = re.compile(r"^(Unsubmit|Mark as not done)$")
TOKEN_TTL = 15 * 60
MAX_FILE_BYTES = 100 * 1024 * 1024


@dataclass
class Pending:
    action: str
    url: str
    title: str
    files: list[str] = field(default_factory=list)
    created: float = field(default_factory=time.time)


_pending: dict[str, Pending] = {}


def _panel(page: Page) -> Locator:
    return page.locator('[role="complementary"]').filter(has_text="Your work").first


async def _open(page: Page, url: str) -> tuple[str, Locator]:
    if not re.match(r"^https://classroom\.google\.com/(u/\d+/)?c/[\w-]+/a/[\w-]+", url):
        raise ValueError("Pass an assignment link like https://classroom.google.com/u/0/c/<course>/a/<id>/details. "
                         "Questions and materials can't be turned in this way.")
    await open_classroom(page, url)
    panel = _panel(page)
    await panel.wait_for(timeout=20_000)
    await page.wait_for_timeout(800)
    title = (await page.title()).rsplit(" - Classroom", 1)[0].strip()
    return title, panel


async def _state(panel: Locator) -> str:
    text = await panel.inner_text()
    for s in ("Turned in late", "Turned in", "Done late", "Handed in", "Graded", "Returned", "Missing", "Assigned", "Done"):
        if s in text:
            return s
    return "unknown"


async def _button(panel: Locator, pattern: re.Pattern) -> Locator | None:
    for b in await panel.get_by_role("button", name=pattern).all():
        if await b.is_visible():
            return b
    return None


async def _attached_names(panel: Locator) -> list[str]:
    names = []
    for a in await panel.locator("a[href]").all():
        t = (await a.inner_text()).split("\n")[0].strip()
        if t and t not in names:
            names.append(t)
    return names


async def _screenshot(page: Page, panel: Locator, token: str) -> str | None:
    folder = config.ensure_private_dir(config.cache_dir() / "screenshots")
    path = folder / f"{token}.png"
    try:
        await panel.screenshot(path=str(path))
        return str(path)
    except Exception:
        return None


async def _attach(page: Page, panel: Locator, paths: list[Path]) -> None:
    await panel.get_by_role("button", name=re.compile("Add or create")).first.click()
    menu = page.get_by_role("menu", name="Add or create")
    await menu.get_by_role("menuitem", name="File").click()
    picker = page.frame_locator('iframe[src*="drive.google.com/picker"]')
    try:
        await picker.get_by_role("tab", name="Upload").click(timeout=8_000)
    except Exception:
        pass  # Upload is usually already the open tab
    files = [str(p) for p in paths]
    try:
        await picker.locator('input[type="file"]').first.set_input_files(files, timeout=10_000)
    except Exception:
        async with page.expect_file_chooser(timeout=15_000) as chooser:
            await picker.get_by_role("button", name="Browse").click()
        await (await chooser.value).set_files(files)
    deadline = time.time() + 240
    while time.time() < deadline:
        names = await _attached_names(panel)
        if all(any(p.name in n or n in p.name for n in names) for p in paths):
            return
        # some picker versions need an explicit Insert / Select after the upload finishes
        for label in ("Insert", "Select", "Upload"):
            btn = picker.get_by_role("button", name=label, exact=True)
            try:
                if await btn.is_visible(timeout=500) and await btn.is_enabled():
                    await btn.click(timeout=2_000)
            except Exception:
                pass
        await page.wait_for_timeout(2_000)
    raise TimeoutError("The files did not show up under 'Your work' within 4 minutes. "
                       "Check the assignment page; the upload may still be running.")


def _expire() -> None:
    now = time.time()
    for t in [t for t, p in _pending.items() if now - p.created > TOKEN_TTL]:
        del _pending[t]


async def prepare(page: Page, action: str, url: str, file_paths: list[str] | None) -> dict:
    _expire()
    if action not in ("turn_in", "unsubmit"):
        raise ValueError("action must be 'turn_in' or 'unsubmit'")
    paths: list[Path] = []
    for f in file_paths or []:
        p = Path(f).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"No such file: {p}")
        if p.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"{p.name} is over 100 MB; upload it in the browser instead.")
        paths.append(p)
    if action == "unsubmit" and paths:
        raise ValueError("unsubmit doesn't take files.")

    title, panel = await _open(page, url)
    state = await _state(panel)
    token = secrets.token_urlsafe(8)
    if action == "turn_in":
        if await _button(panel, UNSUBMIT):
            raise RuntimeError(f"'{title}' is already turned in ({state}). Unsubmit it first if you want to change it.")
        btn = await _button(panel, TURN_IN)
        if btn is None or not await btn.is_enabled():
            notes = await panel.inner_text()
            raise RuntimeError(f"'{title}' can't be turned in right now. Classroom says: "
                               + " ".join(l for l in notes.split("\n") if "cannot" in l or "accepting" in l)[:300])
        if paths:
            await _attach(page, panel, paths)
    else:
        if await _button(panel, UNSUBMIT) is None:
            raise RuntimeError(f"'{title}' isn't turned in ({state}), so there's nothing to unsubmit.")

    attached = await _attached_names(panel)
    shot = await _screenshot(page, panel, token)
    _pending[token] = Pending(action, page.url, title, [p.name for p in paths])
    verb = "turn in" if action == "turn_in" else "unsubmit"
    return {
        "token": token,
        "action": action,
        "assignment": title,
        "current_state": state,
        "attached_now": attached,
        "newly_attached": [p.name for p in paths],
        "screenshot": shot,
        "expires_in_minutes": TOKEN_TTL // 60,
        "next_step": (f"Nothing has been submitted. Show the user this summary and ask whether to {verb} "
                      f"'{title}'. Only if they clearly say yes, call confirm_submission with this token."
                      + (" The files are attached as a draft; they stay attached even if the user says no, "
                         "and can be removed on the assignment page." if paths else "")),
    }


async def confirm(page: Page, token: str) -> dict:
    _expire()
    p = _pending.pop(token, None)
    if p is None:
        raise ValueError("Unknown or expired token. Call prepare_submission again.")
    title, panel = await _open(page, p.url)
    if p.action == "turn_in":
        names = await _attached_names(panel)
        missing = [f for f in p.files if not any(f in n or n in f for n in names)]
        if missing:
            raise RuntimeError(f"These files are no longer attached: {missing}. Nothing was turned in.")
        btn = await _button(panel, TURN_IN)
        if btn is None:
            raise RuntimeError("Turn in button not found; it may already be turned in. Nothing was clicked.")
        await btn.click()
        await _confirm_dialog(page, TURN_IN)
        await panel.get_by_role("button", name=UNSUBMIT).first.wait_for(timeout=30_000)
    else:
        btn = await _button(panel, UNSUBMIT)
        if btn is None:
            raise RuntimeError("Unsubmit button not found; it may already be unsubmitted. Nothing was clicked.")
        await btn.click()
        await _confirm_dialog(page, UNSUBMIT)
        await panel.get_by_role("button", name=TURN_IN).first.wait_for(timeout=30_000)
    await page.wait_for_timeout(800)
    return {"done": True, "action": p.action, "assignment": title, "state_now": await _state(panel),
            "attachments": await _attached_names(panel), "link": p.url}


async def _confirm_dialog(page: Page, pattern: re.Pattern) -> None:
    """Classroom asks 'Turn in your work?' / 'Unsubmit?' in a dialog; press its confirm button."""
    dialog = page.get_by_role("dialog").filter(has=page.get_by_role("button", name=pattern))
    try:
        await dialog.first.wait_for(timeout=6_000)
    except Exception:
        return  # some actions finish without a dialog
    buttons = await dialog.first.get_by_role("button", name=pattern).all()
    await buttons[-1].click()
