"""Read files attached in Classroom (Google Docs/Slides/Sheets and Drive uploads) through the signed-in
browser session. Downloads go to a private cache folder on this computer and nowhere else."""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from playwright.async_api import BrowserContext

from . import config

MAX_INLINE_CHARS = 100_000
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
TEXTY = re.compile(r"^(text/|application/(json|xml|x-python|javascript|x-sh|x-tex|csv))")
TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".py", ".c", ".h", ".cpp", ".java", ".js", ".ts",
            ".ipynb", ".tex", ".sql", ".r", ".m", ".yaml", ".yml", ".html", ".xml", ".sh"}

_PATTERNS = [
    ("doc", r"docs\.google\.com/document/(?:u/\d+/)?d/([\w-]+)"),
    ("slides", r"docs\.google\.com/presentation/(?:u/\d+/)?d/([\w-]+)"),
    ("sheet", r"docs\.google\.com/spreadsheets/(?:u/\d+/)?d/([\w-]+)"),
    ("form", r"docs\.google\.com/forms/(?:u/\d+/)?d/(?:e/)?([\w-]+)"),
    ("file", r"drive\.google\.com/(?:u/\d+/)?file/d/([\w-]+)"),
    ("file", r"drive\.google\.com/.*[?&]id=([\w-]+)"),
]


def identify(ref: str) -> tuple[str, str]:
    """Turn a Drive/Docs link (or a bare file id) into (kind, id)."""
    ref = ref.strip()
    for kind, pat in _PATTERNS:
        m = re.search(pat, ref)
        if m:
            return kind, m.group(1)
    if re.fullmatch(r"[\w-]{20,}", ref):
        return "file", ref
    raise ValueError(f"Not a Google Drive / Docs link or file id: {ref}")


def _paragraphs(xml: bytes, ns: str) -> list[str]:
    root = ET.fromstring(xml)
    return ["".join(t.text or "" for t in p.iter(f"{ns}t")) for p in root.iter(f"{ns}p")]


def office_text(path: Path) -> str | None:
    """Plain text of a .docx / .pptx using only the standard library."""
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if "word/document.xml" in names:
                return "\n".join(_paragraphs(z.read("word/document.xml"), W_NS))
            slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                            key=lambda n: int(re.search(r"\d+", n).group()))
            if slides:
                return "\n\n".join(
                    f"--- Slide {i} ---\n" + "\n".join(p for p in _paragraphs(z.read(n), A_NS) if p.strip())
                    for i, n in enumerate(slides, 1))
    except (KeyError, zipfile.BadZipFile, ET.ParseError):
        pass
    return None


def pdf_text(path: Path) -> str | None:
    try:
        from pypdf import PdfReader  # optional: pip install "classroom-mcp[pdf]"
    except ImportError:
        return None
    try:
        reader = PdfReader(str(path))
        return "\n\n".join(f"--- Page {i} ---\n{p.extract_text() or ''}" for i, p in enumerate(reader.pages, 1))
    except Exception:
        return None


def _filename(headers: dict[str, str], fallback: str) -> str:
    cd = headers.get("content-disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd)
    name = urllib.parse.unquote(m.group(1)) if m else fallback
    return re.sub(r"[^\w. -]+", "_", name).strip()[:120] or fallback


def _inline(text: str) -> dict:
    return {"text": text[:MAX_INLINE_CHARS], "truncated": len(text) > MAX_INLINE_CHARS}


def _looks_like_login(body: bytes, ctype: str) -> bool:
    return "text/html" in ctype and (b"accounts.google.com" in body[:20000] or b"ServiceLogin" in body[:20000])


async def read(ctx: BrowserContext, ref: str) -> dict:
    kind, file_id = identify(ref)
    req = ctx.request
    if kind == "form":
        return {"kind": "form", "id": file_id,
                "note": "Google Forms can't be read as a file. Open the form link to see or fill it."}

    exports = {
        "doc": [f"https://docs.google.com/document/d/{file_id}/export?format=txt"],
        "slides": [f"https://docs.google.com/presentation/d/{file_id}/export/txt",
                   f"https://docs.google.com/presentation/d/{file_id}/export/pptx"],
        "sheet": [f"https://docs.google.com/spreadsheets/d/{file_id}/export?format=csv"],
    }
    for url in exports.get(kind, []):
        resp = await req.get(url, timeout=60_000)
        body = await resp.body()
        ctype = resp.headers.get("content-type", "")
        if not resp.ok or _looks_like_login(body, ctype):
            continue
        if url.endswith("pptx"):
            path = _save(file_id, "slides.pptx", body)
            text = office_text(path) or ""
        else:
            text = body.decode("utf-8-sig", "replace")
        return {"kind": kind, "id": file_id, **_inline(text),
                **({"note": "First sheet only, as CSV."} if kind == "sheet" else {})}
    if kind in exports:
        raise PermissionError(f"Couldn't export this Google {kind}. You may not have access to it.")

    url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
    resp = await req.get(url, timeout=120_000)
    body = await resp.body()
    ctype = resp.headers.get("content-type", "").split(";")[0].strip()
    if not resp.ok or _looks_like_login(body, ctype):
        raise PermissionError(f"Couldn't download Drive file {file_id} (HTTP {resp.status}). "
                              "It may be private, or it may be a Google Doc: pass its docs.google.com link.")
    if len(body) > config.max_download_bytes():
        raise ValueError("File is larger than CLASSROOM_MCP_MAX_DOWNLOAD_MB.")
    name = _filename(resp.headers, file_id)
    path = _save(file_id, name, body)
    result: dict = {"kind": "file", "id": file_id, "name": name, "mime_type": ctype,
                    "path": str(path), "size_bytes": len(body)}
    ext = path.suffix.lower()
    text = None
    if ctype in (DOCX, PPTX) or ext in (".docx", ".pptx"):
        text = office_text(path)
    elif ctype == "application/pdf" or ext == ".pdf":
        text = pdf_text(path)
        if text is None:
            result["note"] = "PDF saved locally. Open the path with your file-reading tool."
    elif TEXTY.match(ctype) or ext in TEXT_EXT:
        text = body.decode("utf-8-sig", "replace")
    else:
        result["note"] = "Saved locally. Open the path with your file-reading tool."
    if text is not None:
        result.update(_inline(text))
    return result


def _save(file_id: str, name: str, body: bytes) -> Path:
    folder = config.ensure_private_dir(config.cache_dir() / "files")
    path = folder / f"{file_id}_{name}"
    path.write_bytes(body)
    return path
