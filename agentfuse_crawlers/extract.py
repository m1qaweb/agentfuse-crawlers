"""Structured, source-linked HTML evidence extraction (never verified facts).

Captures semantic sections and raw pricing table cells without guessing columns,
currencies, billing tiers, or release importance. Designed for static HTML and
respectful Scrapy crawls, not browser rendering or paywall bypassing.
"""

import hashlib
import re
from collections import Counter
from datetime import datetime
import calendar
from urllib.parse import quote, urlsplit

from lxml import etree, html

from agentfuse_crawlers.release_events import extract_release_events
from agentfuse_crawlers.pricing_evidence import extract_pricing_evidence
from agentfuse_crawlers.pricing_visibility import prune_explicitly_nonvisible
from agentfuse_crawlers.documentation_scope import (
    extract_documentation_evidence, inspect_documentation_dom,
)

BLOCKS = frozenset({
    'article', 'blockquote', 'div', 'dl', 'dt', 'dd', 'h1', 'h2', 'h3',
    'h4', 'h5', 'h6', 'li', 'ol', 'p', 'pre', 'section', 'table',
    'tbody', 'thead', 'tfoot', 'tr', 'ul',
})
NOISE_XPATH = (
    './/script|.//style|.//noscript|.//template|.//nav|.//aside|'
    './/header|.//footer|.//form|.//svg|.//button|'
    ".//*[@role='navigation']|.//*[@aria-hidden='true']|"
    ".//*[contains(concat(' ',normalize-space(@class),' '),' sidebar ')]|"
    ".//*[contains(concat(' ',normalize-space(@class),' '),' table-of-contents ')]"
)
DATE_ISO = re.compile(r'\b(20\d{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])\b')
DATE_MONTH = re.compile(
    r'\b(January|February|March|April|May|June|July|August|September|October|November|December|'
    r'Jan\.?|Feb\.?|Mar\.?|Apr\.?|Jun\.?|Jul\.?|Aug\.?|Sep\.?|Sept\.?|Oct\.?|Nov\.?|Dec\.?)'
    r'\s+(\d{1,2})(?:st|nd|rd|th)?[,]?[ ]+(20\d{2})\b', re.I
)
# Date evidence from an explicit year/month section and standalone matching day.
GROUP_MONTH_YEAR = re.compile(r'([A-Za-z]{3,9})\s*,?\s*(20\d{2})', re.I)
GROUP_MONTH_DAY = re.compile(r'([A-Za-z]{3,9})\.?\s+(0?[1-9]|[12]\d|3[01])', re.I)

def _month_number(token):
    part = token.lower().rstrip('.')[:3]
    return next((i for i in range(1, 13)
                 if calendar.month_name[i].lower().startswith(part)), None)


def _date_from_month_group(heading, body):
    """Extract a date only when matching month/year and standalone day agree."""
    match = GROUP_MONTH_YEAR.fullmatch(heading.strip())
    if not match:
        return ''
    month = _month_number(match.group(1))
    if not month:
        return ''
    year = int(match.group(2))
    for line in body.splitlines()[1:10]:
        item = GROUP_MONTH_DAY.fullmatch(line.strip())
        if not item or _month_number(item.group(1)) != month:
            continue
        try:
            return datetime(year, month, int(item.group(2))).date().isoformat()
        except ValueError:
            continue
    return ''


def _leading_release_date(text):
    """Find a full, standalone, year-explicit date preceding release headings."""
    for line in text.splitlines()[:12]:
        candidate = line.strip()
        if DATE_ISO.fullmatch(candidate) or DATE_MONTH.fullmatch(candidate):
            day = _date_from_heading(candidate)
            if day:
                return day
    return ''

# Bump only when _clean/_collect_text change: content_sha256 of the same page is
# comparable between jobs exactly when this matches. Typed parsers (prices,
# release events, documentation scope) have their own revisions.
TEXT_EXTRACTION_REVISION = 'visible_text_v1'
MAX_SECTION_TEXT = 6000
MAX_SECTIONS = 180
MAX_TABLES = 40
MAX_ROWS = 150
MAX_COLS = 25


def _tag(element):
    return element.tag.lower() if isinstance(element.tag, str) else ''


def _clean(node, *, category=None, visibility_audit=None):
    if category == "pricing":
        # HTML marked hidden, inert or closed, or explicitly non-rendered by
        # inline CSS, cannot supply a visible price or regional scope.
        # This protects BOTH pricing tables and cards before normalization.
        node, removed = prune_explicitly_nonvisible(node)
        if visibility_audit is not None:
            visibility_audit["explicitly_hidden_subtrees_omitted"] = removed
    for unwanted in list(node.xpath(NOISE_XPATH)):
        if unwanted.getparent() is None:
            continue
        # Changelog cards often hold the release-owned <time datetime> in an
        # <article><header>. Global site headers/navigation remain noise.
        # Never keep arbitrary headers or navigation menus: only a nested
        # article header with its own explicit datetime/datelined time token.
        if (category == "changelog" and _tag(unwanted) == "header"
                and unwanted.xpath("ancestor::article")
                and unwanted.xpath(".//time|.//relative-time")
                and not unwanted.xpath(".//nav")):
            continue
        unwanted.drop_tree()
    return node


def _normalized_lines(value):
    return '\n'.join(
        line for line in (
            re.sub(r'[ \t\r\f\v]+', ' ', row).strip()
            for row in value.split('\n')
        ) if line
    )


def _collect_text(node):
    parts = []
    for event, element in etree.iterwalk(node, events=('start', 'end')):
        tag = _tag(element)
        if event == 'start':
            if tag in BLOCKS or tag == 'br':
                parts.append('\n')
            if tag in {'td', 'th'}:
                parts.append(' | ')
            if element.text:
                parts.append(element.text)
        else:
            if tag in BLOCKS:
                parts.append('\n')
            if element.tail:
                parts.append(element.tail)
    return _normalized_lines(''.join(parts))


def _date_from_heading(heading):
    iso = DATE_ISO.search(heading)
    if iso:
        try:
            return datetime.strptime(iso.group(0).replace('/', '-'), '%Y-%m-%d').date().isoformat()
        except ValueError:
            return ''
    match = DATE_MONTH.search(heading)
    if match:
        month = match.group(1).replace('.', '').lower()
        month_map = {v.lower(): k for k, v in enumerate(
            ['January', 'February', 'March', 'April', 'May', 'June',
             'July', 'August', 'September', 'October', 'November', 'December'], 1)}
        m = next((idx for name, idx in month_map.items() if name.startswith(month[:3])), None)
        if m:
            try:
                return datetime(int(match.group(3)), m, int(match.group(2))).date().isoformat()
            except ValueError:
                pass
    return ''


def _sections(main, source_url, *, max_sections=MAX_SECTIONS, max_excerpt=MAX_SECTION_TEXT):
    result, title_counts = [], Counter()
    current = None
    buffer = []
    total = 0
    current_day = ''

    def flush():
        if current is None:
            return
        body = _normalized_lines(''.join(buffer)).strip()
        if not current['date_candidate']:
            current['date_candidate'] = _date_from_month_group(current['heading'], body)
        # No speculative release classification: even dated sections are unverified.
        if len(result) >= max_sections:
            # Only keep a small historic sample for changelog pages;
            # recent release-event evidence is structured independently.
            return
        result.append({
            'section_id': current['section_id'],
            'heading': current['heading'],
            'level': current['level'],
            'date_candidate': current['date_candidate'],
            'section_url': current['section_url'],
            'excerpt': body[:max_excerpt],
            'excerpt_truncated': len(body) > max_excerpt,
            'sha256': hashlib.sha256(body.encode('utf-8')).hexdigest(),
        })

    for event, element in etree.iterwalk(main, events=('start', 'end')):
        tag = _tag(element)
        if event == 'start' and tag in {'h2', 'h3', 'h4'}:
            flush()
            total += 1
            heading = re.sub(r'\s+', ' ', element.text_content()).strip()[:250]
            key = re.sub(r'[^a-z0-9]+', '-', heading.lower()).strip('-')[:90] or 'untitled'
            title_counts[key] += 1
            suffix = f'-{title_counts[key]}' if title_counts[key] > 1 else ''
            raw_anchor = element.get('id', '')
            anchor = raw_anchor if re.fullmatch(r'[A-Za-z0-9_:.-]{1,120}', raw_anchor) else ''
            section_id = f'{key}{suffix}'
            # Prefer explicit stable anchors: repeated headings otherwise shift IDs
            # whenever a provider inserts another identically named section.
            if anchor:
                section_id = 'anchor-' + anchor.lower()
            section_url = source_url.split('#', 1)[0] + ('#' + quote(anchor) if anchor else '')
            heading_day = _date_from_heading(heading)
            if tag == 'h2':
                current_day = heading_day
            current = {
                'section_id': section_id,
                'heading': heading,
                'level': int(tag[1]),
                'date_candidate': heading_day or current_day,
                'section_url': section_url,
            }
            buffer = []
        if current is None:
            continue
        if event == 'start' and tag == 'time' and not current['date_candidate']:
            raw_date = (element.get('datetime') or '').strip()[:10]
            if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', raw_date):
                current['date_candidate'] = _date_from_heading(raw_date)
        if event == 'start':
            if tag in BLOCKS or tag == 'br':
                buffer.append('\n')
            if element.text:
                buffer.append(element.text)
        else:
            if tag in BLOCKS:
                buffer.append('\n')
            if element.tail:
                buffer.append(element.tail)
    flush()
    # Capture recent/top sections first without claiming older release completeness.
    return result, total > max_sections


def _tables(main):
    tables = []
    truncated = False
    for index, table in enumerate(main.xpath('.//table')):
        if index >= MAX_TABLES:
            truncated = True
            break
        rows = []
        row_nodes = table.xpath('.//tr')
        if len(row_nodes) > MAX_ROWS:
            truncated = True
        for row in row_nodes[:MAX_ROWS]:
            cells = []
            for cell in row.xpath('./th|./td')[:MAX_COLS]:
                # Preserve colspan/rowspan explicitly; don't fabricate alignment.
                content = re.sub(r'\s+', ' ', cell.text_content()).strip()[:1000]
                cells.append({
                    'text': content,
                    'header': _tag(cell) == 'th',
                    'rowspan': cell.get('rowspan', '1'),
                    'colspan': cell.get('colspan', '1'),
                })
            if len(row.xpath('./th|./td')) > MAX_COLS:
                truncated = True
            rows.append(cells)
        caption = table.xpath('./caption[1]')
        tables.append({
            'table_id': f'table-{index + 1}',
            'caption': re.sub(r'\s+', ' ', caption[0].text_content()).strip() if caption else '',
            'rows': rows,
            'rows_truncated': len(row_nodes) > MAX_ROWS,
        })
    return tables, truncated


def _attach_documentation_local_prose(main, sections):
    """Count only substantive visible <p> blocks inside each heading's span."""
    if not sections:
        return
    counts = [0] * len(sections)
    active = -1
    for node in main.iter():
        tag = _tag(node)
        if tag in {"h2", "h3", "h4"}:
            active += 1
        elif (tag == "p" and 0 <= active < len(counts)
              and len(re.sub(r"\s+", " ", node.text_content()).split()) >= 12):
            counts[active] += 1
    for section, count in zip(sections, counts):
        section["local_substantive_paragraph_count"] = count


def extract_evidence(raw_html, source_url, category=None, source_id=None,
                     pricing_table_window=None):
    """Return structured *unverified* evidence and stable text for comparisons."""
    root = html.fromstring(raw_html)
    # Inspect original documentation links and script/mount metadata BEFORE
    # removing nav/aside elements. This metadata is never a crawl allowlist.
    doc_dom = (
        inspect_documentation_dom(root, source_url, source_id)
        if category == "documentation" and source_id else None
    )
    title = ' '.join(root.xpath('//title[1]/text()') or []).strip()
    main_nodes = root.xpath('//main | //*[@role="main"]')
    if not main_nodes:
        main_nodes = root.xpath('//article')
    if not main_nodes:
        main_nodes = root.xpath('//body')
    main = max(main_nodes, key=lambda n: len(n.text_content())) if main_nodes else root
    visibility_audit = {}
    main = _clean(main, category=category, visibility_audit=visibility_audit)
    heading1 = main.xpath('.//h1[1]')
    if heading1:
        title = re.sub(r'\s+', ' ', heading1[0].text_content()).strip() or title
    text = _collect_text(main)
    paragraphs = main.xpath('.//p')
    prose_paragraphs = sum(
        len(re.sub(r'\s+', ' ', p.text_content()).strip()) >= 65
        for p in paragraphs
    )
    links = main.xpath('.//a[@href]')
    link_chars = sum(len(re.sub(r'\s+', ' ', a.text_content()).strip()) for a in links)
    main_link_text_ratio = min(1.0, link_chars / max(len(text), 1))
    pricing_details = {}
    if category == 'changelog':
        sections, sections_truncated = _sections(
            main, source_url, max_sections=24, max_excerpt=900,
        )
        tables, tables_truncated = [], False
    elif category == 'documentation':
        # Bound page-level sections; a landing page is never an entire corpus.
        sections, sections_truncated = _sections(
            main, source_url, max_sections=64, max_excerpt=1200,
        )
        _attach_documentation_local_prose(main, sections)
        tables, tables_truncated = _tables(main)
    else:
        sections, sections_truncated = _sections(main, source_url)
        if category == 'pricing' and source_id:
            pricing_details = extract_pricing_evidence(
                main, source_url, source_id,
                **(pricing_table_window or {}),
            )
            tables = pricing_details['pricing_legacy_table_excerpts']
            tables_truncated = not pricing_details['pricing_inventory_complete']
        else:
            tables, tables_truncated = _tables(main)
    dated_sections = [s['date_candidate'] for s in sections if s['date_candidate']]
    leading_date = _leading_release_date(text) if not dated_sections else ''
    canonical = root.xpath('//link[translate(@rel,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="canonical"]/@href')
    canonical_url = canonical[0].strip() if canonical else ''
    # Don't trust cross-domain canonical links for attribution or fetching.
    if canonical_url and (urlsplit(canonical_url).scheme != 'https'
                          or urlsplit(canonical_url).hostname != urlsplit(source_url).hostname):
        canonical_url = ''
    description = root.xpath('//meta[translate(@name,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="description"]/@content')
    description = re.sub(r'\s+', ' ', description[0]).strip()[:500] if description else ''
    release_info = (
        extract_release_events(main, source_url, source_id)
        if category == 'changelog' and source_id else {}
    )
    documentation_info = (
        extract_documentation_evidence(
            source_url, source_id, sections=sections, title=title, text=text,
            prose_paragraphs=prose_paragraphs,
            link_text_ratio=main_link_text_ratio,
            sections_truncated=sections_truncated,
            canonical_candidate=canonical[0] if canonical else '',
            document_dom=doc_dom,
        ) if category == 'documentation' and source_id else {}
    )
    pricing_visible_scope = ({
        "pricing_explicitly_hidden_subtrees_omitted":
            visibility_audit.get("explicitly_hidden_subtrees_omitted", 0),
        "pricing_scope_visibility_revision":
            "static_explicitly_nonvisible_html_exclusion_v1",
        "pricing_static_visible_page_only": True,
    } if category == "pricing" else {})
    return {
        **release_info,
        **pricing_details,
        **pricing_visible_scope,
        **documentation_info,
        'title': title[:300],
        'text': text,
        'word_count': len(text.split()),
        'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'text_extraction_revision': TEXT_EXTRACTION_REVISION,
        'canonical_url': canonical_url,
        'description': description,
        'language': root.get('lang', ''),
        'prose_paragraphs': prose_paragraphs,
        'main_link_count': len(links),
        'main_link_text_ratio': round(main_link_text_ratio, 4),
        'visible_latest_date_candidate': max(dated_sections + [leading_date], default=''),
        'visible_latest_date_provenance': (
            'dated_section_or_group' if dated_sections else
            'leading_explicit_date_line' if leading_date else ''
        ),
        'sections': sections,
        'sections_truncated': sections_truncated,
        'tables': tables,
        'tables_truncated': tables_truncated,
    }


def extract_text(raw_html):
    """Compatibility wrapper used by legacy callers and original tests."""
    evidence = extract_evidence(raw_html, 'https://example.invalid/source')
    return evidence['title'], evidence['text']
