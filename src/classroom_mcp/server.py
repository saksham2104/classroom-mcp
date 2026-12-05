"""The MCP server (stdio). Every tool runs in a headless browser on this computer, signed in as you.

Never print to stdout here: stdout carries the MCP protocol.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__, config, files, scrape, submit
from .browser import Browser, find_browser

browser = Browser()


@contextlib.asynccontextmanager
async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await browser.close()


F = TypeVar("F", bound=Callable[..., Awaitable[dict]])


def friendly(fn: F) -> F:
    """Pass the real reason for a failure back to the model (e.g. 'run classroom-mcp login')."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            msg = str(e).strip().split("\n=====")[0][:1500] or type(e).__name__
            raise ToolError(f"{type(e).__name__}: {msg}") from e

    return wrapper  # type: ignore[return-value]


INSTRUCTIONS = """\
Google Classroom for the signed-in student, read through their own browser on this computer.
Start with list_courses or list_todo. Every item comes with a `link`; pass it to get_assignment for the
full instructions, attachments and the student's own submission state, and pass attachment links to
read_attachment to read the files.
If a structured tool returns something odd, read_page gives the raw text of any Classroom page.
Turning in work is two steps: prepare_submission, then confirm_submission. Never call
confirm_submission unless the user has explicitly said yes to the summary prepare_submission returned.
"""

mcp = MCPServer("classroom", version=__version__, instructions=INSTRUCTIONS, lifespan=lifespan)
READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)


@mcp.tool(annotations=READ)
@friendly
async def status() -> dict:
    """Check that classroom-mcp is signed in, and which Google account and browser it uses."""
    async with browser.page() as page:
        who = await scrape.account(page)
    return {"signed_in": bool(who["email"]), **who, "browser": find_browser() or "Playwright Chromium",
            "profile_folder": str(config.profile_dir()), "account_index": config.account_index(),
            "submissions_enabled": config.submissions_enabled(), "version": __version__}


@mcp.tool(annotations=READ)
@friendly
async def list_courses(include_archived: bool = False) -> dict:
    """List your Google Classroom classes (name, section, teacher, course_id, link)."""
    async with browser.page() as page:
        courses = await scrape.list_courses(page)
        if include_archived:
            courses += await scrape.list_courses(page, archived=True)
    return {"count": len(courses), "courses": courses}


@mcp.tool(annotations=READ)
@friendly
async def list_todo(status: str = "assigned") -> dict:
    """Your Classroom to-do list across all classes.

    status: "assigned" (not turned in yet), "missing" (past due, not turned in) or "done".
    Each item has its course, due/posted date and a link for get_assignment.
    """
    async with browser.page() as page:
        items = await scrape.list_todo(page, status)
    return {"status": status, "count": len(items), "items": items}


@mcp.tool(annotations=READ)
@friendly
async def list_posts(course_id: str, limit: int = 20) -> dict:
    """Latest posts on a class's Stream: announcements (full text and attachments) and notices of new
    assignments and materials, newest first. course_id comes from list_courses (a class link works too)."""
    async with browser.page() as page:
        return await scrape.list_posts(page, course_id, max(1, min(limit, 100)))


@mcp.tool(annotations=READ)
@friendly
async def recent_activity(days: int = 7, per_class: int = 15) -> dict:
    """What was posted in all your classes in the last `days` days (announcements, new assignments,
    new materials), grouped by class. Slower: it opens each class's Stream."""
    cutoff = scrape.recent_cutoff(days)
    out, errors = [], []
    async with browser.page() as page:
        courses = await scrape.list_courses(page)
        for c in courses:
            try:
                res = await scrape.list_posts(page, c["id"], per_class)
            except Exception as e:  # keep going for the other classes
                errors.append(f"{c['name']}: {e}")
                continue
            posts = [p for p in res["posts"] if p.get("date") and p["date"] >= cutoff]
            if posts:
                out.append({"course": c["name"], "course_id": c["id"], "posts": posts})
    return {"since": cutoff, "classes": out, "errors": errors}


@mcp.tool(annotations=READ)
@friendly
async def list_classwork(course_id: str) -> dict:
    """Everything on a class's Classwork page (assignments, questions, materials) grouped by topic,
    with due dates and links."""
    async with browser.page() as page:
        return await scrape.list_classwork(page, course_id)


@mcp.tool(annotations=READ)
@friendly
async def my_grades(course_id: str) -> dict:
    """Your status and grade for every item in one class (Classroom's 'View your work' page)."""
    async with browser.page() as page:
        return await scrape.my_work(page, course_id)


@mcp.tool(annotations=READ)
@friendly
async def get_assignment(link: str) -> dict:
    """Full details of one assignment, question or material: instructions, points, due date, the
    teacher's attachments, and your own work (state, attached files, what you can do next).
    link: the item's https://classroom.google.com/... link from another tool."""
    async with browser.page() as page:
        return await scrape.get_item(page, link)


@mcp.tool(annotations=READ)
@friendly
async def read_attachment(link: str) -> dict:
    """Read a file attached in Classroom: pass its Google Drive / Docs / Slides / Sheets link (or file id).
    Docs and Slides come back as text, Sheets as CSV. Uploaded files (PDF, Word, PowerPoint, code, zip, ...)
    are saved under classroom-mcp's private cache folder and their local path is returned; .docx, .pptx and
    text files also come back as text (PDFs too if pypdf is installed)."""
    async with browser.page():  # makes sure the signed-in browser is running
        ctx = browser.context
        assert ctx is not None
        return await files.read(ctx, link)


@mcp.tool(annotations=READ)
@friendly
async def read_page(link: str) -> dict:
    """Raw text and links of any classroom.google.com page. A fallback for anything the other tools miss."""
    async with browser.page() as page:
        return await scrape.read_page(page, link)


if config.submissions_enabled():

    @mcp.tool(annotations=WRITE)
    @friendly
    async def prepare_submission(action: str, assignment_link: str, file_paths: list[str] | None = None) -> dict:
        """Step 1 of 2 for turning in or unsubmitting work. Submits nothing.

        action: "turn_in" or "unsubmit".
        assignment_link: the assignment's classroom.google.com link.
        file_paths: for turn_in, absolute paths of local files to attach (optional; with none it is
        "Mark as done"). They are uploaded and attached as a draft.
        Returns a summary, a screenshot path and a token. Show the summary to the user and ask them to
        confirm before calling confirm_submission.
        """
        async with browser.page() as page:
            return await submit.prepare(page, action, assignment_link, file_paths)

    @mcp.tool(annotations=WRITE)
    @friendly
    async def confirm_submission(token: str) -> dict:
        """Step 2 of 2: actually press Turn in (or Unsubmit). Only call this after the user has explicitly
        agreed to the summary from prepare_submission, using its token. Tokens expire after 15 minutes."""
        async with browser.page() as page:
            return await submit.confirm(page, token)


def run() -> None:
    mcp.run("stdio")
