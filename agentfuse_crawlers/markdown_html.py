"""Render publisher-provided Markdown pages so the HTML extractor can read them.

Some publishers (e.g. Google AI Studio) render docs client-side but serve the
same page as Markdown at an explicit ``.md`` URL intended for automated clients.
Markdoc extensions are reduced to plain Markdown: ``{% table %}`` blocks become
HTML tables, each ``{% tab %}`` becomes a sub-heading naming the parent heading
and tab (so Standard/Batch/... rate tables keep distinct identities), and every
other ``{% ... %}`` tag is dropped.
"""
import html
import re
from urllib.parse import urlsplit

import markdown

MARKDOWN_TYPES = ("text/markdown", "text/x-markdown", "text/plain")
MARKDOC_TABLE = re.compile(r"\{%\s*table\b[^%]*%\}(.*?)\{%\s*/table\s*%\}", re.S)
TABLE_ROW_RULE = re.compile(r"^\s*---\s*$", re.M)
TEMPLATE_TAG = re.compile(r"\{%.*?%\}", re.S)
FENCE = re.compile(r"^\s*(```|~~~)")
FIRST_H1 = re.compile(r"^#\s+(.+?)\s*$", re.M)
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
TAB_OPEN = re.compile(r"^\s*\{%\s*tab\s+title=\"([^\"]+)\"[^%]*%\}\s*$")


def is_markdown_url(url):
    path = urlsplit(url).path.rstrip("/").lower()
    return path.endswith(".md") or path.endswith("/llms.txt") or path == "llms.txt"


def is_markdown_response(url, content_type):
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return is_markdown_url(url) and kind in MARKDOWN_TYPES


def _inline(text):
    rendered = markdown.markdown(TEMPLATE_TAG.sub("", text).strip())
    return re.sub(r"^<p>(.*)</p>$", r"\1", rendered, flags=re.S)


def _markdoc_table(match):
    rows = []
    for chunk in TABLE_ROW_RULE.split(match.group(1)):
        cells = []
        for line in chunk.splitlines():
            stripped = line.strip()
            if stripped.startswith("* "):
                cells.append(stripped[2:])
            elif stripped and cells:
                cells[-1] += " " + stripped
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    head = "".join(f"<th>{_inline(c)}</th>" for c in rows[0])
    body = "".join(
        "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in row) + "</tr>"
        for row in rows[1:]
    )
    return f"\n\n<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>\n\n"


def _dedent_outside_fences(text):
    """Markdoc indents content inside tags; plain Markdown would read it as code."""
    out, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            out.append(line.strip())
        else:
            out.append(line if fenced else line.lstrip())
    return "\n".join(out)


def _tabs_as_headings(text):
    out, parent, fenced = [], None, False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        heading = None if fenced else HEADING.match(line)
        tab = None if fenced else TAB_OPEN.match(line)
        if heading:
            parent = (len(heading.group(1)), TEMPLATE_TAG.sub("", heading.group(2)).strip())
        if tab and parent:
            level, name = parent
            out.append(f"\n{'#' * min(level + 1, 6)} {name} ({tab.group(1)})\n")
        else:
            out.append(line)
    return "\n".join(out)


def markdown_to_html(text):
    cleaned = MARKDOC_TABLE.sub(_markdoc_table, _tabs_as_headings(text))
    cleaned = _dedent_outside_fences(TEMPLATE_TAG.sub("", cleaned))
    match = FIRST_H1.search(cleaned)
    title = html.escape(match.group(1).strip()) if match else ""
    body = markdown.markdown(cleaned, extensions=["tables", "fenced_code"])
    return (f"<html><head><title>{title}</title></head>"
            f"<body><main>{body}</main></body></html>")
