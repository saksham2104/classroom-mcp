"""The local browser that holds your Google sign-in.

Sign-in happens in a normal window of your own Chrome (or Edge / Brave / Chromium), started with a
separate profile folder that only this tool uses. The MCP server later opens that same profile
headless to read Classroom. Cookies never leave the profile folder on your computer.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
from pathlib import Path
from typing import AsyncIterator

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from . import config


class NotSignedIn(RuntimeError):
    def __init__(self, detail: str = "") -> None:
        msg = "Not signed in to Google Classroom. Ask the user to run:  classroom-mcp login"
        super().__init__(f"{msg}\n{detail}".strip())


class ProfileBusy(RuntimeError):
    pass


def _candidates() -> list[str]:
    if sys.platform == "darwin":
        names = ["Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"]
        bins = {"Google Chrome": "Google Chrome", "Microsoft Edge": "Microsoft Edge",
                "Brave Browser": "Brave Browser", "Chromium": "Chromium"}
        out = []
        for root in ("/Applications", str(Path.home() / "Applications")):
            out += [f"{root}/{n}.app/Contents/MacOS/{bins[n]}" for n in names]
        return out
    if sys.platform == "win32":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rel = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
               r"BraveSoftware\Brave-Browser\Application\brave.exe"]
        return [str(Path(r) / p) for r in roots if r for p in rel]
    return [p for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                        "microsoft-edge", "brave-browser") if (p := shutil.which(n))]


def find_browser() -> str | None:
    """Path of an installed Chromium-family browser, or None to fall back to Playwright's Chromium."""
    override = config.browser_path_override()
    if override:
        return override
    return next((p for p in _candidates() if Path(p).is_file()), None)


def profile_in_use() -> bool:
    """True while a browser process holds the profile (Chrome leaves a SingletonLock link)."""
    lock = config.profile_dir() / "SingletonLock"
    if not os.path.lexists(lock):
        return False
    try:  # the link target is "<host>-<pid>"
        pid = int(os.readlink(lock).rsplit("-", 1)[-1])
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False  # stale lock from a crash; Chrome clears it itself


def launch_options(headless: bool) -> dict:
    exe = find_browser()
    opts: dict = {
        "user_data_dir": str(config.ensure_private_dir(config.profile_dir())),
        "headless": headless,
        "accept_downloads": True,
        "viewport": {"width": 1280, "height": 900},
        # Use the OS keychain like the normal login window did, or the saved cookies can't be decrypted.
        "ignore_default_args": ["--use-mock-keychain", "--password-store=basic", "--enable-automation"],
        "args": ["--disable-blink-features=AutomationControlled", "--no-first-run",
                 "--no-default-browser-check"],
    }
    if exe:
        opts["executable_path"] = exe
    return opts


async def _fix_user_agent(ctx: BrowserContext, page: Page) -> None:
    """Headless Chrome announces itself as 'HeadlessChrome', which Google treats differently."""
    ua = await page.evaluate("navigator.userAgent")
    if "Headless" in ua:
        cdp = await ctx.new_cdp_session(page)
        await cdp.send("Network.setUserAgentOverride", {"userAgent": ua.replace("HeadlessChrome", "Chrome")})


class Browser:
    """One shared, lazily started browser context. Calls are serialised; it closes itself when idle."""

    def __init__(self) -> None:
        self._pw: Playwright | None = None
        self._ctx: BrowserContext | None = None
        self._lock = asyncio.Lock()
        self._idle: asyncio.TimerHandle | None = None

    async def _ensure(self) -> BrowserContext:
        if self._ctx is not None:
            return self._ctx
        if profile_in_use():
            raise ProfileBusy("The classroom-mcp browser profile is open in another window "
                              "(probably `classroom-mcp login`). Close that window and try again.")
        if not (config.profile_dir() / "Default").exists():
            raise NotSignedIn()
        self._pw = await async_playwright().start()
        try:
            self._ctx = await self._pw.chromium.launch_persistent_context(**launch_options(config.headless()))
        except Exception as e:
            await self._pw.stop()
            self._pw = None
            if "Executable doesn't exist" in str(e):
                raise RuntimeError("No Chrome, Edge or Brave found, and Playwright's Chromium isn't installed. "
                                   "Install Chrome, or run:  playwright install chromium") from e
            raise
        for p in self._ctx.pages:  # a restored blank tab
            await p.close()
        return self._ctx

    @contextlib.asynccontextmanager
    async def page(self) -> AsyncIterator[Page]:
        async with self._lock:
            if self._idle:
                self._idle.cancel()
            ctx = await self._ensure()
            page = await ctx.new_page()
            page.set_default_timeout(20_000)
            await _fix_user_agent(ctx, page)
            try:
                yield page
            finally:
                with contextlib.suppress(Exception):
                    await page.close()
                loop = asyncio.get_running_loop()
                self._idle = loop.call_later(config.idle_close_seconds(),
                                             lambda: asyncio.ensure_future(self.close()))

    @property
    def context(self) -> BrowserContext | None:
        return self._ctx

    async def close(self) -> None:
        async with self._lock:
            if self._ctx is not None:
                with contextlib.suppress(Exception):
                    await self._ctx.close()
                self._ctx = None
            if self._pw is not None:
                with contextlib.suppress(Exception):
                    await self._pw.stop()
                self._pw = None


async def open_classroom(page: Page, path: str = "h") -> None:
    """Go to a Classroom page (path relative to classroom.google.com/u/N/, or a full URL) and check sign-in."""
    url = path if path.startswith("https://") else config.base_url() + path.lstrip("/")
    if not url.startswith("https://classroom.google.com/"):
        raise ValueError("Only https://classroom.google.com/ pages can be opened.")
    await page.goto(url, wait_until="domcontentloaded")
    if "accounts.google.com" in page.url or "/signin" in page.url:
        raise NotSignedIn("Your Google session has expired or was signed out.")
    with contextlib.suppress(Exception):
        await page.wait_for_load_state("networkidle", timeout=8_000)
