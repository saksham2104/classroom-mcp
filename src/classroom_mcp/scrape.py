"""Read Google Classroom pages and turn them into plain data.

Classroom has no public page API, so this reads the page the way a person would. It leans on the
most stable hooks the site has (link shapes, data-stream-item-* attributes, ARIA roles) rather than
generated CSS class names. If Google changes the site and something stops parsing, `read_page`
still returns the raw page text, and the fix is usually a one-line change here.

Assumes Classroom's interface language is English.
"""

from __future__ import annotations

import base64
import contextlib
import re
from datetime import date, datetime, timedelta

from playwright.async_api import Page

from . import config
from .browser import open_classroom

NOISE = {"more_vert", "More options", "Add comment", "Add class comment", "Add class comment…", "book",
         "assignment", "live_help", "Reply", "Reply to this comment", "Post", "comment", "attach_file",
         "Estigfend", "add", "Skip to main content", "Main Menu", "Help and Feedback",
         "Screen reader support enabled.", "•", "|", "keyboard_arrow_up", "keyboard_arrow_down",
         "Collapse", "Expand"}
ITEM_TYPES = {"1": "assignment", "2": "question", "5": "material"}
URL_PART = {"assignment": "a", "question": "mc", "material": "m"}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# ---------- ids and urls ----------

def encode_id(numeric: str) -> str:
    return base64.b64encode(numeric.encode()).decode().rstrip("=")


def decode_id(url_id: str) -> str:
    with contextlib.suppress(Exception):
        raw = base64.b64decode(url_id + "=" * (-len(url_id) % 4)).decode()
        if raw.isdigit():
            return raw
    return url_id


def course_id_from(ref: str) -> str:
    """Accept a course id (as in the URL), its numeric form, or any Classroom URL inside the course."""
    ref = ref.strip()
    m = re.search(r"/(?:c|w)/([A-Za-z0-9_-]+)", ref)
    if m:
        return m.group(1)
    if ref.isdigit():
        return encode_id(ref)
    return ref


def item_url(course_id: str, kind: str, numeric_id: str) -> str:
    return f"{config.base_url()}c/{course_id}/{URL_PART.get(kind, 'a')}/{encode_id(numeric_id)}/details"


def absolute(href: str) -> str:
    return href if href.startswith("http") else "https://classroom.google.com" + href


def _lines(text: str) -> list[str]:
    return [s for s in (l.strip() for l in text.split("\n")) if s and s not in NOISE]


# ---------- dates ----------

def parse_date(text: str, today: date | None = None) -> str | None:
    """Best-effort: 'Nov 28', 'Dec 3, 2025', 'Saturday, Nov 28', 'Yesterday', '10:30 AM' -> ISO date."""
    today = today or date.today()
    t = text.lower()
    if "today" in t or re.fullmatch(r"\d{1,2}:\d{2}\s*[ap]m", t.strip()):
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    if "tomorrow" in t:
        return (today + timedelta(days=1)).isoformat()
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:,\s*(\d{4}))?", t)
    if not m:
        return None
    month, day = MONTHS[m.group(1)], int(m.group(2))
    if m.group(3):
        year = int(m.group(3))
    else:  # Classroom omits the year for dates within about a year of today: pick the closest
        year = min((today.year - 1, today.year, today.year + 1),
                   key=lambda y: abs((_safe(y, month, day) - today).days))
    return _safe(year, month, day).isoformat()


def _safe(y: int, m: int, d: int) -> date:
    try:
        return date(y, m, d)
    except ValueError:
        return date(y, m, 28)


# ---------- waiting ----------

async def _wait_any(page: Page, selector: str, timeout: int = 15_000) -> bool:
    try:
        await page.wait_for_selector(selector, timeout=timeout)
        await page.wait_for_timeout(600)  # let the rest of the list render
        return True
    except Exception:
        return False


async def _scroll_until(page: Page, selector: str, want: int, max_rounds: int = 12) -> None:
    """Classroom loads streams in pages as you scroll."""
    last = -1
    for _ in range(max_rounds):
        count = await page.locator(selector).count()
        if count >= want or count == last:
            return
        last = count
        await page.mouse.wheel(0, 20_000)
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(1200)


# ---------- account / courses ----------

async def account(page: Page) -> dict:
    await open_classroom(page, "h")
    label = ""
    with contextlib.suppress(Exception):
        label = await page.locator('[aria-label^="Google Account:"]').first.get_attribute("aria-label", timeout=8000)
    m = re.match(r"Google Account:\s*(.*?)\s*\((.*?)\)", label or "")
    return {"name": m.group(1), "email": m.group(2)} if m else {"name": None, "email": None}


COURSES_JS = r"""
() => {
  const out = [];
  for (const h of document.querySelectorAll('h2')) {
    const a = h.querySelector('a[href*="/c/"]');
    if (!a) continue;
    const m = a.getAttribute('href').match(/\/c\/([A-Za-z0-9_-]+)$/);
    if (!m) continue;
    const parts = [...a.children].map(c => c.innerText.trim()).filter(Boolean);
    const card = h.parentElement;
    const teacher = [...card.children].filter(c => c !== h && !c.querySelector('a') && c.innerText.trim())
                      .map(c => c.innerText.trim())[0] || null;
    out.push({id: m[1], name: parts[0] || a.innerText.trim(), section: parts.slice(1).join(' ') || null, teacher});
  }
  return out;
}
"""


async def list_courses(page: Page, archived: bool = False) -> list[dict]:
    await open_classroom(page, "h/archived" if archived else "h")
    await _wait_any(page, 'h2 a[href*="/c/"]')
    courses = await page.evaluate(COURSES_JS)
    seen, out = set(), []
    for c in courses:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        out.append({**c, "numeric_id": decode_id(c["id"]), "archived": archived,
                    "link": f"{config.base_url()}c/{c['id']}"})
    return out


# ---------- to-do ----------

TODO_JS = r"""
() => {
  const SECTIONS = /^(No due date|This week|Next week|Later|Last week|Earlier|Today|Tomorrow|Yesterday)$/;
  const items = []; let section = null;
  const walker = document.createTreeWalker(document.querySelector('main') || document.body, NodeFilter.SHOW_ELEMENT);
  for (let el = walker.currentNode; el; el = walker.nextNode()) {
    if (el.children.length === 0 && SECTIONS.test((el.textContent || '').trim())) section = el.textContent.trim();
    if (el.tagName === 'A') {
      const href = el.getAttribute('href') || '';
      const m = href.match(/\/c\/([A-Za-z0-9_-]+)\/(a|mc|sa|m)\/([A-Za-z0-9_-]+)\/details/);
      if (m) items.push({section, href, course_id: m[1], part: m[2], item_id: m[3], text: el.innerText});
    }
  }
  return items;
}
"""
TODO_PAGES = {"assigned": "a/not-turned-in/all", "missing": "a/missing/all", "done": "a/turned-in/all"}


def parse_todo(raw: list[dict]) -> list[dict]:
    out = []
    for it in raw:
        lines = _lines(it["text"])
        title = lines[0] if lines else None
        course = lines[1] if len(lines) > 1 else None
        rest = lines[2:]
        when = next((l for l in rest if re.search(r"\d|today|tomorrow|yesterday", l, re.I)), None)
        out.append({
            "title": title, "course": course, "course_id": it["course_id"],
            "kind": {"a": "assignment", "m": "material"}.get(it["part"], "question"),
            "section": it["section"], "date_text": when, "date": parse_date(when) if when else None,
            "accepting_work": "Not accepting work" not in rest,
            "link": absolute(it["href"]),
        })
    return out


async def list_todo(page: Page, status: str = "assigned") -> list[dict]:
    if status not in TODO_PAGES:
        raise ValueError(f"status must be one of {sorted(TODO_PAGES)}")
    await open_classroom(page, TODO_PAGES[status])
    await _wait_any(page, 'a[href*="/details"]', timeout=12_000)
    # open collapsed date sections so their items are in the page
    for btn in await page.get_by_role("button").filter(has_text=re.compile(r"Expand")).all():
        with contextlib.suppress(Exception):
            await btn.click(timeout=2000)
    await _scroll_until(page, 'a[href*="/details"]', want=10_000, max_rounds=6)
    return parse_todo(await page.evaluate(TODO_JS))


# ---------- course stream (posts) ----------

STREAM_JS = r"""
(limit) => {
  const outer = [...document.querySelectorAll('[data-stream-item-id]')]
      .filter(e => !e.parentElement.closest('[data-stream-item-id]'));
  return outer.slice(0, limit).map(e => ({
    id: e.dataset.streamItemId, text: e.innerText,
    links: [...e.querySelectorAll('a[href]')].map(a => ({href: a.getAttribute('href'),
        text: (a.innerText || a.getAttribute('aria-label') || '').split('\n')[0].trim()}))
  }));
}
"""


def parse_post(raw: dict, course_id: str) -> dict:
    lines = _lines(raw["text"])
    post: dict = {"id": raw["id"], "kind": "announcement", "author": None, "date_text": None, "edited": None}
    m = next((re.match(r'^(Material|Assignment|Question):\s*"(.*)"$', l) for l in lines
              if re.match(r'^(Material|Assignment|Question):', l)), None)
    created = next((l for l in lines if l.startswith("Created ")), None)
    if created:
        post["date_text"] = created[len("Created "):]
    edited = next((re.search(r"\(Edited ([^)]*)\)", l) for l in lines if "(Edited" in l), None)
    if edited:
        post["edited"] = edited.group(1)
    if m:
        kind = m.group(1).lower()
        posted_by = next((l for l in lines if " posted a new " in l), "")
        post.update(kind=kind, title=m.group(2), author=posted_by.split(" posted a new ")[0] or None,
                    link=item_url(course_id, kind, raw["id"]))
    else:
        if lines and lines[0].startswith("Post by "):
            post["author"] = lines[0][len("Post by "):]
        body, started, skip_next = [], False, False
        for l in lines:
            if not started:
                # the body starts after the header: "Post by X", "X", "Created ...", "<date>"
                if l.startswith("Created "):
                    started = True
                    skip_next = True
                continue
            if skip_next:
                skip_next = False
                continue
            if re.fullmatch(r"\d+ class comments?", l):
                post["class_comments"] = int(l.split()[0])
                continue
            body.append(l)
        files = [x for x in raw["links"] if x["text"]]
        names = {f["text"] for f in files}
        post["text"] = "\n".join(l for l in body if l not in names and not l.startswith("http"))
        post["attachments"] = [{"title": f["text"], "link": absolute(f["href"])} for f in
                               {f["href"]: f for f in files}.values()]
    post["date"] = parse_date(post["date_text"]) if post["date_text"] else None
    return post


async def list_posts(page: Page, course_ref: str, limit: int = 20) -> dict:
    course_id = course_id_from(course_ref)
    await open_classroom(page, f"c/{course_id}")
    has_items = await _wait_any(page, "[data-stream-item-id]")
    course_name = await _course_name(page)
    if not has_items:
        return {"course": course_name, "course_id": course_id, "posts": []}
    await _scroll_until(page, "[data-stream-item-id]", want=limit * 3)
    raw = await page.evaluate(STREAM_JS, limit)
    return {"course": course_name, "course_id": course_id, "posts": [parse_post(r, course_id) for r in raw]}


async def _course_name(page: Page) -> str | None:
    t = await page.title()
    return t.rsplit(" - ", 1)[0].strip() if " - " in t else None


# ---------- classwork ----------

CLASSWORK_JS = r"""
() => [...document.querySelectorAll('[data-stream-item-type]')].map(e => {
  const topic = e.closest('[data-topic-id]');
  const heading = topic && topic.querySelector('h2,h3,[role=heading]');
  return {id: e.dataset.streamItemId, type: e.dataset.streamItemType, text: e.innerText,
          topic: heading ? heading.innerText.trim() : null};
})
"""


def parse_classwork(raw: list[dict], course_id: str) -> list[dict]:
    items = []
    for r in raw:
        kind = ITEM_TYPES.get(r["type"], "other")
        all_lines = _lines(r["text"])
        status = all_lines[0] if all_lines and all_lines[0].lower() not in {"material", "assignment", "question"} else None
        lines = [l for l in all_lines if l.lower() not in {"material", "assignment", "question"}]
        if status and lines and lines[0] == status:
            lines = lines[1:]
        title = lines[0] if lines else None
        when = next((l for l in lines if re.match(r"^(Due|Posted|Edited|No due date)", l)), None)
        comments = next((int(l.split()[0]) for l in lines if re.fullmatch(r"\d+ comments?", l)), 0)
        items.append({"title": title, "kind": kind, "topic": r["topic"] or "No topic",
                      "status": status, "date_text": when,
                      "due": parse_date(when) if when and when.startswith("Due") else None,
                      "class_comments": comments, "link": item_url(course_id, kind, r["id"])})
    return items


async def list_classwork(page: Page, course_ref: str) -> dict:
    course_id = course_id_from(course_ref)
    await open_classroom(page, f"w/{course_id}/t/all")
    has_items = await _wait_any(page, "[data-stream-item-type]")
    course_name = (await _course_name(page) or "").removeprefix("Classwork for ").strip() or None
    items = parse_classwork(await page.evaluate(CLASSWORK_JS), course_id) if has_items else []
    return {"course": course_name, "course_id": course_id, "items": items}


# ---------- your work / grades in one course ----------

MYWORK_JS = r"""
() => [...document.querySelectorAll('[data-stream-item-id][data-expandable-row-id]')].map(e => ({
  id: e.dataset.streamItemId, type: e.dataset.streamItemType, text: e.innerText}))
"""


def parse_my_work(raw: list[dict], course_id: str) -> list[dict]:
    items = []
    for r in raw:
        lines = _lines(r["text"])
        title = lines[0] if lines else None
        due = next((l for l in lines if re.match(r"^(Due |No due date)", l)), None)
        grade = next((re.match(r"^(\d+(?:\.\d+)?) points out of possible (\d+(?:\.\d+)?)", l) for l in lines
                      if "points out of possible" in l), None)
        status = next((l for l in lines if l in {"Assigned", "Missing", "Turned in", "Not turned in",
                       "Done late", "Turned in late", "Returned", "Graded", "Done", "Excused", "Draft graded"}), None)
        kind = ITEM_TYPES.get(r.get("type") or "1", "assignment")
        items.append({"title": title, "kind": kind, "due_text": due,
                      "due": parse_date(due) if due and due.startswith("Due") else None,
                      "grade": float(grade.group(1)) if grade else None,
                      "max_points": float(grade.group(2)) if grade else None,
                      "status": status or ("Graded" if grade else None),
                      "attachments": next((int(l.split()[0]) for l in lines
                                           if re.fullmatch(r"\d+ submission attachments?", l)), 0),
                      "link": item_url(course_id, kind, r["id"])})
    return items


async def my_work(page: Page, course_ref: str) -> dict:
    """Every item in a course with your status and grade (Classroom's 'View your work' page)."""
    course_id = course_id_from(course_ref)
    await open_classroom(page, f"w/{course_id}/t/all")
    if not await _wait_any(page, "[data-stream-item-type]"):
        return {"course_id": course_id, "items": []}
    student = await page.locator("[data-submission-id]").first.get_attribute("data-submission-id")
    await open_classroom(page, f"c/{course_id}/sp/{encode_id(student)}/all/default")
    await _wait_any(page, "[data-expandable-row-id]")
    await _scroll_until(page, "[data-expandable-row-id]", want=10_000, max_rounds=8)
    items = parse_my_work(await page.evaluate(MYWORK_JS), course_id)
    return {"course": (await _course_name(page) or "").removeprefix("Your work in ").strip() or None,
            "course_id": course_id, "items": items}


# ---------- one assignment / material / question ----------

DETAILS_JS = r"""
() => {
  const panel = [...document.querySelectorAll('[role=complementary]')].find(e => /^\s*Your work/.test(e.innerText));
  const main = document.querySelector('main') || document.body;
  const inPanel = el => panel && panel.contains(el);
  const nav = document.querySelector('[aria-label="Titlebar navigation"]');
  const files = [...main.querySelectorAll('a[href]')]
      .filter(a => !inPanel(a) && /drive\.google|docs\.google|youtube|youtu\.be|forms\.gle|^https?:/.test(a.getAttribute('href'))
               && !/mail\.google|accounts\.google|\/about\/products/.test(a.getAttribute('href')))
      .map(a => ({href: a.getAttribute('href'), text: (a.innerText || a.getAttribute('aria-label') || '').trim()}));
  const vis = b => b.offsetParent !== null;
  return {
    title: document.title,
    nav: nav ? nav.innerText : '',
    text: main.innerText,
    files,
    panel: panel ? {
      text: panel.innerText,
      files: [...panel.querySelectorAll('a[href]')].map(a => ({href: a.getAttribute('href'),
                 text: (a.innerText || '').trim()})),
      buttons: [...panel.querySelectorAll('button,[role=button]')].filter(vis)
                 .map(b => ({label: (b.getAttribute('aria-label') || b.innerText || '').replace(/\s+/g, ' ').trim(),
                             disabled: b.disabled || b.getAttribute('aria-disabled') === 'true'}))
    } : null
  };
}
"""
WORK_STATES = ["Assigned", "Missing", "Turned in", "Done late", "Turned in late", "Handed in", "Graded",
               "Returned", "Done", "Excused", "Draft graded"]


def _dedupe_files(files: list[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    for f in files:
        name, _, ftype = f["text"].partition("\n")
        cur = out.setdefault(f["href"], {"title": name.strip(), "type": ftype.strip() or None,
                                         "link": absolute(f["href"])})
        if not cur["type"] and ftype.strip():
            cur["type"] = ftype.strip()
    return list(out.values())


def parse_item(d: dict, url: str) -> dict:
    title = d["title"].rsplit(" - Classroom", 1)[0].strip()
    nav = [l for l in _lines(d["nav"]) if l not in {"Classroom", "Google apps"} and not l.startswith("Google Account")]
    files = _dedupe_files(d["files"])
    names = {f["title"] for f in files}
    lines = _lines(d["text"])
    # header: <course lines> <title> <author> <date> <points/grade/due ...> <description...> <attachments> <Your work...>
    with contextlib.suppress(ValueError):
        lines = lines[lines.index(title) + 1:]
    cut = next((i for i, l in enumerate(lines)
                if l in {"Your work", "Class comments", "Private comments"} or re.fullmatch(r"\d+ class comments?", l)),
               len(lines))
    head, tail = lines[:cut], lines[cut:]
    author = head[0] if head else None
    posted = head[1] if len(head) > 1 else None
    meta, desc = [], []
    for l in head[2:]:
        if not desc and (re.fullmatch(r"\d+(\.\d+)? points?|\d+(\.\d+)?|/\d+(\.\d+)?|No due date", l)
                         or "points out of possible" in l or l.startswith("Due ")):
            meta.append(l)
            continue
        desc.append(l)
    # drop attachment captions ("lab8.pdf", "PDF") from the end of the description
    captions = names | {f["type"] for f in files if f["type"]}
    while desc and desc[-1] in captions:
        desc.pop()
    points = next((l for l in meta if re.fullmatch(r"\d+(\.\d+)? points?", l)), None)
    grade_line = next((l for l in meta if "points out of possible" in l), None)
    due = next((l for l in meta if l.startswith("Due ") or l == "No due date"), None)
    kind = "material" if "/m/" in url else "question" if re.search(r"/(mc|sa)/", url) else "assignment"
    result: dict = {
        "title": title, "kind": kind, "course": " ".join(nav) or None, "author": author,
        "posted": posted, "due_text": due, "due": parse_date(due) if due and due.startswith("Due") else None,
        "max_points": float(points.split()[0]) if points else None,
        "description": "\n".join(desc).strip(), "attachments": files, "link": url,
    }
    if grade_line:
        g = re.match(r"^(\d+(?:\.\d+)?) points out of possible (\d+(?:\.\d+)?)", grade_line)
        if g:
            result.update(grade=float(g.group(1)), max_points=float(g.group(2)))
    cc = next((l for l in tail if re.fullmatch(r"\d+ class comments?", l)), None)
    result["class_comments"] = int(cc.split()[0]) if cc else 0
    p = d["panel"]
    if p:
        plines = _lines(p["text"])
        state = next((l for l in plines if l in WORK_STATES), None)
        actions = [b for b in p["buttons"] if re.search(
            r"^(Turn in|Mark as done|Hand in|Resubmit|Unsubmit|Mark as not done)$", b["label"])]
        notes = [l for l in plines if l.startswith(("Work cannot", "Not accepting", "Turned in on", "Due"))]
        result["your_work"] = {
            "state": state,
            "attachments": _dedupe_files(p["files"]),
            "available_actions": [b["label"] for b in actions if not b["disabled"]],
            "disabled_actions": [b["label"] for b in actions if b["disabled"]],
            "notes": notes,
            "has_private_comments": "No private comments" not in plines,
        }
    return result


async def get_item(page: Page, url: str) -> dict:
    if not url.startswith("https://classroom.google.com/"):
        raise ValueError("Pass the item's https://classroom.google.com/... link (from another tool).")
    await open_classroom(page, url)
    with contextlib.suppress(Exception):
        await page.get_by_text(re.compile(r"^(Your work|Class comments|\d+ class comments?)$")).first.wait_for(timeout=15_000)
    await page.wait_for_timeout(500)
    return parse_item(await page.evaluate(DETAILS_JS), url)


# ---------- anything else ----------

async def read_page(page: Page, url: str, max_chars: int = 30_000) -> dict:
    await open_classroom(page, url)
    await page.wait_for_timeout(2500)
    data = await page.evaluate(r"""() => ({title: document.title,
        text: (document.querySelector('main') || document.body).innerText,
        links: [...document.querySelectorAll('main a[href]')].map(a => ({href: a.getAttribute('href'),
               text: (a.innerText || a.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim()}))})""")
    text = "\n".join(_lines(data["text"]))
    links = [{"text": l["text"][:120], "link": absolute(l["href"])} for l in
             {l["href"]: l for l in data["links"] if l["text"]}.values()]
    return {"title": data["title"], "url": page.url, "text": text[:max_chars],
            "truncated": len(text) > max_chars, "links": links[:200]}


def recent_cutoff(days: int) -> str:
    return (datetime.now().date() - timedelta(days=days)).isoformat()
