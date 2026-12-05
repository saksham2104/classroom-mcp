"""Command line: `classroom-mcp` (run the MCP server), `classroom-mcp login`, `classroom-mcp doctor`, ..."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys

from . import __version__, config

HELP = """\
classroom-mcp: Google Classroom for Claude Code, Codex, Gemini CLI and other MCP clients.

  classroom-mcp login      sign in to Google Classroom (once)
  classroom-mcp doctor     check that sign-in works and list your classes
  classroom-mcp            run the MCP server (your MCP client does this for you)
  classroom-mcp logout     delete the local browser profile (signs this tool out)
"""


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


def login() -> int:
    from .browser import find_browser, profile_in_use

    if profile_in_use():
        _err("The classroom-mcp browser profile is already open (a login window, or an MCP client using it).\n"
             "Close that window, or wait two minutes for the background browser to close, and try again.")
        return 1
    profile = config.ensure_private_dir(config.profile_dir())
    url = config.base_url() + "h"
    exe = find_browser()
    if exe:
        print(f"Opening a separate {_browser_name(exe)} window just for classroom-mcp.")
        print("1. Sign in with the Google account you use for Classroom (e.g. your school account).")
        print("2. Wait until you can see your classes.")
        print("3. Close that browser window. Signing in is then saved on this computer only.\n")
        proc = subprocess.Popen([exe, f"--user-data-dir={profile}", "--no-first-run",
                                 "--no-default-browser-check", "--new-window", url],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        proc.wait()
    else:
        print("No Chrome, Edge or Brave found; using Playwright's Chromium instead.")
        print("(If Google says the browser isn't secure, install Google Chrome and run login again.)\n")
        asyncio.run(_playwright_login(url))
    return doctor()


async def _playwright_login(url: str) -> None:
    from playwright.async_api import async_playwright

    from .browser import launch_options

    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(**launch_options(headless=False))
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(url)
        await asyncio.get_running_loop().run_in_executor(
            None, input, "Sign in in the browser window, wait for your classes to show, then press Enter here... ")
        await ctx.close()


def _browser_name(exe: str) -> str:
    low = exe.lower()
    return next((n for k, n in (("edge", "Microsoft Edge"), ("brave", "Brave"), ("chromium", "Chromium"))
                 if k in low), "Google Chrome")


def doctor() -> int:
    from .browser import Browser, NotSignedIn, find_browser
    from . import scrape

    print(f"classroom-mcp {__version__}")
    print(f"  browser:  {find_browser() or 'Playwright Chromium'}")
    print(f"  profile:  {config.profile_dir()}")
    print(f"  account:  /u/{config.account_index()}/")
    print(f"  turn-in tools: {'on' if config.submissions_enabled() else 'off (CLASSROOM_MCP_READ_ONLY)'}")

    async def check() -> int:
        b = Browser()
        try:
            async with b.page() as page:
                who = await scrape.account(page)
                courses = await scrape.list_courses(page)
        except NotSignedIn:
            print("\nNot signed in. Run:  classroom-mcp login")
            return 1
        finally:
            await b.close()
        print(f"\nSigned in as {who['name']} <{who['email']}>")
        print(f"{len(courses)} class(es):")
        for c in courses:
            print(f"  - {c['name']}" + (f"  ({c['teacher']})" if c.get("teacher") else ""))
        if not courses:
            print("  (none found: check you're signed in to the right account, or set CLASSROOM_MCP_ACCOUNT)")
        return 0

    try:
        return asyncio.run(check())
    except Exception as e:
        print(f"\nCheck failed: {e}")
        return 1


def logout() -> int:
    profile = config.profile_dir()
    if not profile.exists():
        print("Already signed out (no profile folder).")
        return 0
    if input(f"Delete {profile} and its Google session? [y/N] ").strip().lower() != "y":
        print("Kept.")
        return 0
    shutil.rmtree(profile)
    shutil.rmtree(config.cache_dir(), ignore_errors=True)
    print("Signed out: the profile and cached files were deleted.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="classroom-mcp", description=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="serve",
                        choices=["serve", "login", "doctor", "logout", "install-chromium"])
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if args.command == "serve":
        from .server import run
        run()
    elif args.command == "login":
        sys.exit(login())
    elif args.command == "doctor":
        sys.exit(doctor())
    elif args.command == "logout":
        sys.exit(logout())
    elif args.command == "install-chromium":
        sys.exit(subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"]))
