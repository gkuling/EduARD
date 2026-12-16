"""Turn one course material into text, split into the units an answer points at; run by Claude and the shipped tools, never by users.

    python3 .eduard/tools/extract.py <path> [--kind pdf] [--units 14-18] [--max-chars 50000]

read_source.py (answer time) and .eduard/tools/crawl.py (build time) import extract() and html_to_text()
from this file by path. stdout is one JSON object:
  {"status": "ok|needs_read_tool|not_readable|failed", "kind", "units": [{"n", "label", "text"}],
   "units_total", "units_read", "chars", "truncated", "reason", "engine"}
Units are PDF pages, slides (speaker notes included), document sections under their headings,
spreadsheet sheets, or a web page's sections; their labels ("slide 14", "page 3", "Iron absorption")
are the location pointers an answer gives. `needs_read_tool` means the material has no text to
extract (an image, a scanned PDF) and the model's own file reader has to look at it.

PDF engines, first that yields plausible text wins: PDFKit through osascript (macOS, no install),
pdftotext (where poppler is installed), then pypdf (where it happens to be importable). A computer with
none of them gets `needs_read_tool` for every PDF, and the model's own file reader looks at the pages:
slower, but correct, and nothing to install. Everything else is stdlib: zipfile and ElementTree for
Office and OpenDocument files, html.parser for pages, a small RTF reader (textutil on macOS for RTF
and old .doc files).

Gotchas:
- Never writes a file and never touches the network. PDFKit, pdftotext and textutil read the bytes on
  standard input, so a material fetched into memory is converted without ever landing on disk.
- Course files are untrusted input. Every size is capped (input, each zip part, the whole document's
  decompression), zip parts are only read by known names, XML carrying a DOCTYPE or ENTITY is refused,
  and the subprocess engines have a timeout.
- Students may run the macOS system python3 (3.9): no match statements, no 3.10+ APIs.
- html_to_text() must keep producing exactly what crawl.py wrote before it moved here: the build's
  staged text and its verbatim-span check (check.py S6) read that output.
"""
from __future__ import annotations

import argparse
import html.parser
import importlib.util
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import unicodedata
import zipfile
import zlib
from xml.etree import ElementTree

# Windows pipes default to the locale's code page (cp1252), which cannot carry course text: UTF-8 out, always.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')


MAX_INPUT = 200 * 2**20          # bytes of one material
MAX_PART = 32 * 2**20            # one zip part
MAX_INFLATE = 256 * 2**20        # everything one document may decompress to
MAX_ZIP_PARTS = 5000
MAX_SHEET_CELLS = 20_000
DEFAULT_MAX_CHARS = 50_000       # about 12,000 tokens; a reader asks for --units past that
ENGINE_TIMEOUT = 120             # seconds for one subprocess engine on one document
CHUNK_CHARS = 4000               # a long unheaded text is cut into parts this size
MIN_LETTERS_PER_PAGE = 15        # below this a PDF has no real text layer: a scan, or images of slides

EXT_KIND = {
    '.pdf': 'pdf', '.pptx': 'pptx', '.pptm': 'pptx', '.ppsx': 'pptx', '.potx': 'pptx',
    '.docx': 'docx', '.docm': 'docx', '.dotx': 'docx', '.xlsx': 'xlsx', '.xlsm': 'xlsx',
    '.odt': 'odt', '.odp': 'odp', '.ods': 'ods', '.html': 'html', '.htm': 'html',
    '.txt': 'text', '.md': 'text', '.csv': 'text', '.tsv': 'text', '.rtf': 'rtf', '.doc': 'doc',
    '.ppt': 'legacy', '.xls': 'legacy', '.key': 'legacy', '.pages': 'legacy', '.numbers': 'legacy',
    '.png': 'image', '.jpg': 'image', '.jpeg': 'image', '.gif': 'image', '.webp': 'image',
    '.heic': 'image', '.tif': 'image', '.tiff': 'image', '.bmp': 'image', '.svg': 'image',
    '.mp4': 'video', '.mov': 'video', '.m4v': 'video', '.avi': 'video', '.wmv': 'video',
    '.webm': 'video', '.mkv': 'video', '.mp3': 'audio', '.m4a': 'audio', '.wav': 'audio',
    '.aac': 'audio', '.ogg': 'audio', '.flac': 'audio',
    '.zip': 'archive', '.gz': 'archive', '.tar': 'archive', '.7z': 'archive', '.rar': 'archive',
}
MIME_KIND = (('application/pdf', 'pdf'), ('presentationml', 'pptx'), ('wordprocessingml', 'docx'),
             ('spreadsheetml', 'xlsx'), ('opendocument.text', 'odt'),
             ('opendocument.presentation', 'odp'), ('opendocument.spreadsheet', 'ods'),
             ('text/html', 'html'), ('application/xhtml', 'html'), ('text/rtf', 'rtf'),
             ('application/rtf', 'rtf'), ('msword', 'doc'), ('ms-powerpoint', 'legacy'),
             ('ms-excel', 'legacy'), ('text/', 'text'), ('image/', 'image'), ('video/', 'video'),
             ('audio/', 'audio'), ('zip', 'archive'))
KINDS = sorted(set(EXT_KIND.values()) | {'other'})
UNREADABLE = {'video': 'video', 'audio': 'audio', 'archive': 'archive',
              'legacy': 'an old Office or iWork format', 'other': 'unknown format'}


class Unreadable(Exception):
    """The material cannot be turned into text here; the message is the plain reason."""


def kind_for(name: str | None, mime: str | None = None) -> str:
    """The extractor kind for a file name or title ('Week 3 slides.pptx' -> 'pptx'), else from the mime type."""
    ext = os.path.splitext((name or '').strip().lower())[1]
    if ext in EXT_KIND:
        return EXT_KIND[ext]
    mime = (mime or '').lower()
    for marker, kind in MIME_KIND:
        if marker in mime:
            return kind
    return 'other'


def sniff(data: bytes) -> str | None:
    """The kind the bytes themselves declare, which beats a name: a '.pdf' that is really a
    sign-in page must never reach the PDF engines, and a mislabelled deck is still a deck."""
    head = data[:2048]
    if head.startswith(b'%PDF') or b'%PDF-' in head[:1024]:
        return 'pdf'
    if head.startswith(b'PK\x03\x04'):
        try:
            names = set(zipfile.ZipFile(io.BytesIO(data)).namelist()[:MAX_ZIP_PARTS])
        except (zipfile.BadZipFile, ValueError, OSError):
            return 'archive'
        if 'ppt/presentation.xml' in names:
            return 'pptx'
        if 'word/document.xml' in names:
            return 'docx'
        if 'xl/workbook.xml' in names:
            return 'xlsx'
        if 'content.xml' in names:
            try:
                mimetype = zipfile.ZipFile(io.BytesIO(data)).read('mimetype')[:100]
            except (KeyError, zipfile.BadZipFile, OSError):
                mimetype = b''
            for marker, kind in ((b'presentation', 'odp'), (b'spreadsheet', 'ods'), (b'text', 'odt')):
                if marker in mimetype:
                    return kind
        return 'archive'
    if head.startswith(b'{\\rtf'):
        return 'rtf'
    if head.startswith(b'\xd0\xcf\x11\xe0'):
        return None   # an old Office file: the name says which of doc, ppt or xls
    if head.startswith((b'\x89PNG', b'\xff\xd8\xff', b'GIF8')) or head[8:12] == b'WEBP':
        return 'image'
    lowered = head.lstrip().lower()
    if lowered.startswith((b'<!doctype html', b'<html')) or b'<body' in lowered:
        return 'html'
    return None


def parse_units(spec: str | None) -> tuple[int, int] | None:
    """'14-18' -> (14, 18), '3' -> (3, 3), None or '' -> None (every unit)."""
    if not spec:
        return None
    m = re.fullmatch(r'\s*(\d+)\s*(?:-\s*(\d+)\s*)?', spec)
    if not m or int(m.group(1)) < 1:
        raise ValueError(f'units {spec!r}: give a page, slide or section number, or a range such as 14-18')
    first, last = int(m.group(1)), int(m.group(2) or m.group(1))
    return (first, last) if last >= first else (last, first)


# ---- the result every kind returns ----

def _result(kind: str, units: list[tuple[str, str]], total: int | None, *, first: int = 1,
            max_chars: int, engine: str | None = None) -> dict:
    """units: (label, text) for the requested range, numbered from `first`. Cut at max_chars on a
    word boundary, with `truncated` saying so, so a reader knows to ask for the rest by --units."""
    out, chars, truncated = [], 0, False
    for n, (label, text) in enumerate(units, start=first):
        text = text.strip()
        room = max_chars - chars
        if room <= 0:
            truncated = True
            break
        if len(text) > room:
            cut = text.rfind(' ', 0, room)
            text = text[:cut if cut > room * 0.8 else room].rstrip() + ' [cut here]'
            truncated = True
        out.append({'n': n, 'label': label, 'text': text})
        chars += len(text)
        if truncated:
            break
    if not any(u['text'] for u in out):
        status, reason = 'not_readable', 'no text in it'
    else:
        status, reason = 'ok', None
    return {'status': status, 'kind': kind, 'units': out if status == 'ok' else [],
            'units_total': total, 'units_read': len(out) if status == 'ok' else 0,
            'chars': chars if status == 'ok' else 0, 'truncated': truncated and status == 'ok',
            'reason': reason, 'engine': engine}


def _status(status: str, kind: str, reason: str, *, total: int | None = None, engine: str | None = None) -> dict:
    return {'status': status, 'kind': kind, 'units': [], 'units_total': total, 'units_read': 0,
            'chars': 0, 'truncated': False, 'reason': reason, 'engine': engine}


def _window(items: list, rng: tuple[int, int] | None) -> tuple[list, int]:
    """The slice of 1-based units a caller asked for, and the number its first one carries."""
    if not rng:
        return items, 1
    first, last = rng
    return items[first - 1:last], first


def _chunks(text: str, label: str = 'part') -> list[tuple[str, str]]:
    """A long text with no headings, cut into numbered parts at paragraph breaks."""
    text = text.strip()
    if len(text) <= CHUNK_CHARS:
        return [('text', text)]
    parts, cur = [], ''
    for para in re.split(r'\n\s*\n', text):
        if cur and len(cur) + len(para) > CHUNK_CHARS:
            parts.append(cur)
            cur = ''
        cur = f'{cur}\n\n{para}' if cur else para
    if cur:
        parts.append(cur)
    return [(f'{label} {n}', p) for n, p in enumerate(parts, 1)]


def _clip_label(text: str, limit: int = 80) -> str:
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + '...'


# ---- web pages ----

HEADING_MARK = '\ue000'   # private use: never in real text, and not whitespace, so strip() keeps it


class _TextParser(html.parser.HTMLParser):
    """Visible text of a Canvas page body or instructions, one block per line."""
    _BLOCK = {'p', 'div', 'br', 'tr', 'table', 'ul', 'ol', 'section', 'article', 'blockquote',
              'pre', 'hr', 'dt', 'dd', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
    _SKIP = {'script', 'style', 'noscript', 'template'}
    _HEADINGS = {'h1', 'h2', 'h3', 'h4'}

    def __init__(self, mark_headings: bool = False):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0
        self._mark = mark_headings

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skipping += 1
        elif tag == 'li':
            self.parts.append('\n- ')
        elif tag in ('td', 'th'):
            self.parts.append(' ')
        elif tag in self._BLOCK:
            self.parts.append(f'\n{HEADING_MARK}\n' if self._mark and tag in self._HEADINGS else '\n')

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self._BLOCK or tag == 'li':
            self.parts.append('\n')

    def handle_data(self, data):
        if not self._skipping:
            self.parts.append(data)


def _html_lines(markup: str, mark_headings: bool) -> list[str]:
    parser = _TextParser(mark_headings=mark_headings)
    parser.feed(markup)
    parser.close()
    lines = (re.sub(r'\s+', ' ', line).strip() for line in ''.join(parser.parts).splitlines())
    return [line for line in lines if line and line != '-']


def html_to_text(markup: str) -> str:
    return '\n'.join(_html_lines(markup, mark_headings=False))


def html_units(markup: str) -> list[tuple[str, str]]:
    """A page's sections under its headings; the text before the first heading is 'opening'."""
    sections, label, cur = [], 'opening', []
    lines = _html_lines(markup, mark_headings=True)
    i = 0
    while i < len(lines):
        if lines[i] == HEADING_MARK:
            if any(cur):
                sections.append((label, '\n'.join(cur)))
            # the heading's own text is the line after the mark; a mark with nothing after it is dropped
            label = _clip_label(lines[i + 1]) if i + 1 < len(lines) and lines[i + 1] != HEADING_MARK else label
            cur = []
            i += 2
            continue
        cur.append(lines[i])
        i += 1
    if any(cur):
        sections.append((label, '\n'.join(cur)))
    if len(sections) == 1 and sections[0][0] == 'opening':
        return _chunks(sections[0][1])
    return sections


def _decode_text(data: bytes) -> str:
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16', errors='replace')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return data.decode('cp1252', errors='replace')


def _text_units(text: str, markdown: bool) -> list[tuple[str, str]]:
    if markdown:
        sections, label, cur = [], 'opening', []
        for line in text.splitlines():
            m = re.match(r'#{1,4}\s+(.+)', line)
            if m:
                if ''.join(cur).strip():
                    sections.append((label, '\n'.join(cur)))
                label, cur = _clip_label(m.group(1)), []
            else:
                cur.append(line)
        if ''.join(cur).strip():
            sections.append((label, '\n'.join(cur)))
        if len(sections) > 1:
            return sections
    return _chunks(text)


# ---- RTF and old Word files ----

_RTF_TOKEN = re.compile(r"\\([a-z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-f]{2})|\\([^a-z])|([{}])|[\r\n]+|([^\\{}\r\n]+)",
                        re.I)
_RTF_SKIP = {'fonttbl', 'colortbl', 'stylesheet', 'info', 'pict', 'header', 'footer', 'headerl',
             'headerr', 'footerl', 'footerr', 'object', 'themedata', 'datastore', 'latentstyles',
             'xmlnstbl', 'listtable', 'listoverridetable', 'rsidtbl', 'generator', 'mmathPr',
             'fldinst', 'bkmkstart', 'bkmkend', 'field', 'nonshppict', 'shp', 'footnote'}
_RTF_CHARS = {'par': '\n', 'line': '\n', 'row': '\n', 'sect': '\n', 'page': '\n', 'tab': '\t',
              'cell': ' | ', 'emdash': '\u2014', 'endash': '\u2013', 'lquote': '\u2018',
              'rquote': '\u2019', 'ldblquote': '\u201c', 'rdblquote': '\u201d', 'bullet': '\u2022',
              '~': ' ', '_': '-', '-': '', '\n': '\n', '\r': '\n'}   # backslash-newline is a paragraph break


def _rtf_text(raw: bytes) -> str:
    """A small RTF reader: text and paragraph breaks, destinations such as font tables skipped."""
    out, stack, ignorable, uc, skip = [], [], False, 1, 0
    for m in _RTF_TOKEN.finditer(raw.decode('latin-1')):
        word, arg, hexcode, symbol, brace, text = m.groups()
        if brace == '{':
            stack.append((ignorable, uc))
        elif brace == '}':
            ignorable, uc = stack.pop() if stack else (False, 1)
        elif symbol == '*':
            ignorable = True
        elif ignorable:
            continue
        elif word:
            if word in _RTF_SKIP:
                ignorable = True
            elif word == 'uc':
                uc = int(arg or 1)
            elif word == 'u' and arg:
                code = int(arg)
                out.append(chr(code + 65536 if code < 0 else code))
                skip = uc
            elif word in _RTF_CHARS:
                out.append(_RTF_CHARS[word])
        elif hexcode:
            if skip:
                skip -= 1
            else:
                out.append(bytes([int(hexcode, 16)]).decode('cp1252', errors='replace'))
        elif symbol:
            if symbol in _RTF_CHARS:
                out.append(_RTF_CHARS[symbol])
            elif symbol in '\\{}':
                out.append(symbol)
        elif text:
            if skip:
                text, skip = text[skip:], max(0, skip - len(text))
            out.append(text)
    return re.sub(r'\n{3,}', '\n\n', ''.join(out))


def _textutil(data: bytes, fmt: str) -> str | None:
    """macOS's own converter, reading standard input; None where it does not exist or fails."""
    if not shutil.which('textutil'):
        return None
    try:
        done = subprocess.run(['textutil', '-convert', 'txt', '-stdin', '-stdout', '-format', fmt],
                              input=data, capture_output=True, timeout=ENGINE_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode('utf-8', errors='replace') if done.returncode == 0 else None


# ---- zip-based documents: Office Open XML and OpenDocument ----

NS_A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
NS_P = '{http://schemas.openxmlformats.org/presentationml/2006/main}'
NS_R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
NS_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
NS_S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
NS_REL = '{http://schemas.openxmlformats.org/package/2006/relationships}'
NS_TEXT = '{urn:oasis:names:tc:opendocument:xmlns:text:1.0}'
NS_DRAW = '{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}'
NS_TABLE = '{urn:oasis:names:tc:opendocument:xmlns:table:1.0}'
NS_OFFICE = '{urn:oasis:names:tc:opendocument:xmlns:office:1.0}'


class _Package:
    """One zip-based document, read part by part by name, with every byte that comes out counted:
    the sizes a zip's headers state can be false, and a small hostile file can expand enormously."""

    def __init__(self, data: bytes):
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(data))
        except (zipfile.BadZipFile, ValueError, OSError) as e:
            raise Unreadable(f'a damaged document ({type(e).__name__})') from None
        if len(self.zf.infolist()) > MAX_ZIP_PARTS:
            raise Unreadable('a document with too many parts to be a real one')
        self.budget = MAX_INFLATE

    def read(self, name: str) -> bytes | None:
        name = name.lstrip('/')
        try:
            info = self.zf.getinfo(name)
        except KeyError:
            return None
        try:
            with self.zf.open(info) as fh:
                data = fh.read(MAX_PART + 1)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as e:
            raise Unreadable(f'a damaged or protected document ({type(e).__name__})') from None
        if len(data) > MAX_PART:
            raise Unreadable('one part of the document is too large to read safely')
        self.budget -= len(data)
        if self.budget < 0:
            raise Unreadable('the document expands to more than can be read safely')
        return data

    def xml(self, name: str) -> ElementTree.Element | None:
        data = self.read(name)
        if data is None:
            return None
        # Office and OpenDocument parts never carry a DTD; one that does is an entity-expansion attack
        if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
            raise Unreadable('a document part declares its own entities, which a real one never does')
        try:
            return ElementTree.fromstring(data)
        except ElementTree.ParseError as e:
            raise Unreadable(f'a damaged document part ({e})') from None

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """Relationship id -> (relationship type, target part path), for the part named. A target
        that climbs out of the package simply names no part; nothing here touches the disk."""
        folder, base = posixpath.split(part)
        root = self.xml(posixpath.join(folder, '_rels', f'{base}.rels'))
        out = {}
        for rel in root.iter(f'{NS_REL}Relationship') if root is not None else ():
            target = rel.get('Target') or ''
            if rel.get('TargetMode') == 'External' or not target:
                continue
            path = target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join(folder, target))
            out[rel.get('Id')] = ((rel.get('Type') or '').rsplit('/', 1)[-1], path)
        return out


def _paragraphs(el: ElementTree.Element, para_tag: str, text_tag: str) -> list[str]:
    lines = []
    for p in el.iter(para_tag):
        line = ''.join(t.text or '' for t in p.iter(text_tag)).strip()
        if line:
            lines.append(line)
    return lines


def _pptx(pkg: _Package) -> list[tuple[str, str]]:
    pres = pkg.xml('ppt/presentation.xml')
    rels = pkg.rels('ppt/presentation.xml')
    # display order is the sldIdLst, never the slide file numbers, which a reordered deck scrambles
    paths = [rels[s.get(f'{NS_R}id')][1] for s in (pres.iter(f'{NS_P}sldId') if pres is not None else ())
             if s.get(f'{NS_R}id') in rels]
    if not paths:
        names = [n for n in pkg.zf.namelist() if re.fullmatch(r'ppt/slides/slide\d+\.xml', n)]
        paths = sorted(names, key=lambda n: int(re.findall(r'\d+', n)[-1]))
    return [(f'slide {n}', path) for n, path in enumerate(paths, 1)]


def _pptx_slide(pkg: _Package, path: str) -> str:
    slide = pkg.xml(path)
    lines = _paragraphs(slide, f'{NS_A}p', f'{NS_A}t') if slide is not None else []
    notes_path = next((p for kind, p in pkg.rels(path).values() if kind == 'notesSlide'), None)
    notes = pkg.xml(notes_path) if notes_path else None
    # a notes page repeats the slide number as its own paragraph; it says nothing
    said = [line for line in (_paragraphs(notes, f'{NS_A}p', f'{NS_A}t') if notes is not None else [])
            if not line.isdigit()]
    if said:
        lines.append('Speaker notes: ' + ' '.join(said))
    return '\n'.join(lines)


def _w_text(el: ElementTree.Element) -> str:
    out = []
    for node in el.iter():
        if node.tag == f'{NS_W}t':
            out.append(node.text or '')
        elif node.tag == f'{NS_W}tab':
            out.append('\t')
        elif node.tag in (f'{NS_W}br', f'{NS_W}cr'):
            out.append('\n')
    return ''.join(out).strip()


def _docx(pkg: _Package) -> list[tuple[str, str]]:
    doc = pkg.xml('word/document.xml')
    body = doc.find(f'{NS_W}body') if doc is not None else None
    if body is None:
        raise Unreadable('a Word document with no body')
    sections, label, cur = [], 'opening', []

    def paragraph(p):
        nonlocal label, cur
        text = _w_text(p)
        if not text:
            return
        ppr = p.find(f'{NS_W}pPr')
        style = ppr.find(f'{NS_W}pStyle') if ppr is not None else None
        heading = (ppr is not None and ppr.find(f'{NS_W}outlineLvl') is not None) or bool(
            style is not None and re.match(r'(?i)(heading|title|subtitle)', style.get(f'{NS_W}val') or ''))
        if heading and len(text) <= 200:
            if cur:
                sections.append((label, '\n'.join(cur)))
            label, cur = _clip_label(text), []
        else:
            cur.append(text)

    for el in body:
        if el.tag == f'{NS_W}p':
            paragraph(el)
        elif el.tag == f'{NS_W}tbl':
            for tr in el.iter(f'{NS_W}tr'):
                cells = [_w_text(tc) for tc in tr.findall(f'{NS_W}tc')]
                if any(cells):
                    cur.append(' | '.join(cells))
        else:   # content controls and the like wrap ordinary paragraphs
            for p in el.iter(f'{NS_W}p'):
                paragraph(p)
    if cur:
        sections.append((label, '\n'.join(cur)))
    if len(sections) == 1 and sections[0][0] == 'opening':
        return _chunks(sections[0][1])
    return sections


def _xlsx(pkg: _Package) -> list[tuple[str, str]]:
    book = pkg.xml('xl/workbook.xml')
    if book is None:
        raise Unreadable('a spreadsheet with no workbook')
    rels = pkg.rels('xl/workbook.xml')
    strings_root = pkg.xml('xl/sharedStrings.xml')
    shared = ([''.join(t.text or '' for t in si.iter(f'{NS_S}t')) for si in strings_root.iter(f'{NS_S}si')]
              if strings_root is not None else [])
    sheets, cells = [], 0
    for sheet in book.iter(f'{NS_S}sheet'):
        path = rels.get(sheet.get(f'{NS_R}id'), ('', None))[1]
        ws = pkg.xml(path) if path else None
        lines = []
        for row in ws.iter(f'{NS_S}row') if ws is not None else ():
            values = []
            for c in row.findall(f'{NS_S}c'):
                v, kind = c.find(f'{NS_S}v'), c.get('t')
                if kind == 's' and v is not None and (v.text or '').isdigit() and int(v.text) < len(shared):
                    values.append(shared[int(v.text)])
                elif kind == 'inlineStr':
                    values.append(''.join(t.text or '' for t in c.iter(f'{NS_S}t')))
                elif v is not None and v.text:
                    values.append(v.text)
            cells += len(values)
            if any(x.strip() for x in values):
                lines.append(' | '.join(x.strip() for x in values))
            if cells > MAX_SHEET_CELLS:
                lines.append('[the rest of the workbook is not read: too many cells]')
                break
        sheets.append((f'sheet {_clip_label(sheet.get("name") or str(len(sheets) + 1), 60)}', '\n'.join(lines)))
        if cells > MAX_SHEET_CELLS:
            break
    return sheets


def _odf(pkg: _Package, kind: str) -> list[tuple[str, str]]:
    root = pkg.xml('content.xml')
    body = root.find(f'{NS_OFFICE}body') if root is not None else None
    if body is None:
        raise Unreadable('an OpenDocument file with no body')

    def text_of(el):
        return ' '.join(''.join(el.itertext()).split())

    if kind == 'odp':
        return [(f'slide {n}', '\n'.join(t for t in (text_of(p) for p in page.iter(f'{NS_TEXT}p')) if t))
                for n, page in enumerate(body.iter(f'{NS_DRAW}page'), 1)]
    if kind == 'ods':
        out = []
        for table in body.iter(f'{NS_TABLE}table'):
            rows = [' | '.join(text_of(c) for c in row.iter(f'{NS_TABLE}table-cell'))
                    for row in table.iter(f'{NS_TABLE}table-row')]
            out.append((f'sheet {_clip_label(table.get(f"{NS_TABLE}name") or str(len(out) + 1), 60)}',
                        '\n'.join(r for r in rows if r.strip(' |'))))
        return out
    sections, label, cur = [], 'opening', []
    for el in body.iter():
        if el.tag == f'{NS_TEXT}h':
            if cur:
                sections.append((label, '\n'.join(cur)))
            label, cur = _clip_label(text_of(el) or label), []
        elif el.tag == f'{NS_TEXT}p' and text_of(el):
            cur.append(text_of(el))
    if cur:
        sections.append((label, '\n'.join(cur)))
    if len(sections) == 1 and sections[0][0] == 'opening':
        return _chunks(sections[0][1])
    return sections


# ---- PDF: the engines ----

class _EngineFailed(Exception):
    """This engine cannot read this PDF; `reason` 'locked' means no engine can."""


_PDFKIT_SCRIPT = r'''
ObjC.import('Foundation');
ObjC.import('PDFKit');
function run(argv) {
  var data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  var doc = $.PDFDocument.alloc.initWithData(data);
  if (doc.isNil()) { return JSON.stringify({error: 'unparseable'}); }
  if (doc.isLocked) { return JSON.stringify({error: 'locked'}); }
  var total = Number(doc.pageCount);
  var first = Math.max(1, parseInt(argv[0], 10));
  var last = Math.min(total, parseInt(argv[1], 10));
  var pages = [];
  for (var i = first - 1; i < last; i++) {
    var page = doc.pageAtIndex(i);
    var text = page.isNil() ? '' : ObjC.unwrap(page.string);
    pages.push(text ? text : '');
  }
  return JSON.stringify({total: total, pages: pages});
}
'''


def _run_engine(cmd: list[str], data: bytes) -> bytes:
    try:
        done = subprocess.run(cmd, input=data, capture_output=True, timeout=ENGINE_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise _EngineFailed('timed out') from None
    except OSError as e:
        raise _EngineFailed(f'could not start ({e.strerror})') from None
    if done.returncode != 0:
        raise _EngineFailed(f'exited {done.returncode}')
    return done.stdout


def _pdf_pdfkit(data: bytes, first: int, last: int) -> tuple[list[str], int | None]:
    out = _run_engine(['osascript', '-l', 'JavaScript', '-e', _PDFKIT_SCRIPT, str(first), str(last)], data)
    try:
        got = json.loads(out.decode('utf-8', errors='replace'))
    except ValueError:
        raise _EngineFailed('unreadable answer') from None
    if got.get('error'):
        raise _EngineFailed(got['error'])
    total = got.get('total')
    return [str(p) for p in got.get('pages') or []], int(total) if str(total).isdigit() else None


def _pdf_pdftotext(data: bytes, first: int, last: int) -> tuple[list[str], int | None]:
    out = _run_engine(['pdftotext', '-q', '-enc', 'UTF-8', '-f', str(first), '-l', str(last), '-', '-'], data)
    # pdftotext ends every page with a form feed, so the piece after the last one is empty
    return out.decode('utf-8', errors='replace').split('\f')[:-1] or [''], None


def _pdf_pypdf(data: bytes, first: int, last: int) -> tuple[list[str], int | None]:
    import logging
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError
    logging.getLogger('pypdf').setLevel(logging.ERROR)   # malformed-PDF chatter, never useful here
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(''):
            raise _EngineFailed('locked')
        total = len(reader.pages)
        return [reader.pages[i].extract_text() or '' for i in range(first - 1, min(total, last))], total
    except (PyPdfError, ValueError, KeyError, TypeError, IndexError, AttributeError, OSError,
            RecursionError, NotImplementedError) as e:
        # a malformed PDF surfaces as any of these from deep inside the parser
        raise _EngineFailed(f'unparseable ({type(e).__name__})') from None


def _pdf_engines() -> list[tuple[str, object]]:
    engines = []
    if sys.platform == 'darwin' and shutil.which('osascript'):
        engines.append(('pdfkit', _pdf_pdfkit))
    if shutil.which('pdftotext'):
        engines.append(('pdftotext', _pdf_pdftotext))
    if importlib.util.find_spec('pypdf') is not None:
        engines.append(('pypdf', _pdf_pypdf))
    return engines


def _letters(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _plausible(text: str) -> bool:
    """Real words rather than glyph codes: a font without a usable unicode map comes out as
    replacement or private-use characters, which no answer can use."""
    s = ''.join(text.split())
    if not s:
        return False
    bad = sum(1 for ch in s if ch == '\ufffd' or unicodedata.category(ch) in ('Co', 'Cc', 'Cs', 'Cn'))
    return bad / len(s) < 0.05 and _letters(s) / len(s) > 0.4


def _pdf(data: bytes, rng: tuple[int, int] | None, max_chars: int) -> dict:
    first, last = rng or (1, 10**6)
    tried, total = [], None
    engines = _pdf_engines()
    if not engines:
        # no engine on this computer: the file reader looks at the pages (slower, nothing to install)
        return _status('needs_read_tool', 'pdf', 'no PDF reader on this computer')
    for name, engine in engines:
        try:
            pages, n = engine(data, first, last)
        except _EngineFailed as e:
            if str(e) == 'locked':
                return _status('not_readable', 'pdf', 'password-protected', engine=name)
            tried.append(f'{name}: {e}')
            continue
        total = n or total
        if not pages and total and first > total:
            return _status('not_readable', 'pdf', f'the document ends at page {total}', total=total, engine=name)
        text = '\n'.join(pages)
        if _letters(text) < MIN_LETTERS_PER_PAGE * max(1, len(pages)):
            # no text layer, or one so thin (slide titles over pictures) that looking is the only way
            tried.append(f'{name}: no text layer')
            continue
        if not _plausible(text):
            tried.append(f'{name}: text came out as glyph codes')
            continue
        return _result('pdf', [(f'page {n}', p) for n, p in enumerate(pages, first)], total,
                       first=first, max_chars=max_chars, engine=name)
    if tried and all(t.endswith('no text layer') for t in tried):
        return _status('needs_read_tool', 'pdf', 'scanned', total=total)
    if any('glyph codes' in t or 'no text layer' in t for t in tried):
        return _status('needs_read_tool', 'pdf', 'no usable text layer', total=total)
    return _status('needs_read_tool', 'pdf', 'unparseable here (' + '; '.join(tried)[:300] + ')', total=total)


# ---- the entry point ----

def extract(source: bytes | str, *, kind: str | None = None, name: str = '', mime: str | None = None,
            units: tuple[int, int] | None = None, max_chars: int = DEFAULT_MAX_CHARS) -> dict:
    """Text of one material as units. `source` is its bytes or a local path; `kind` forces the
    format, else the bytes' own signature, the name and the mime type decide, in that order."""
    if isinstance(source, str):
        if os.path.getsize(source) > MAX_INPUT:
            return _status('not_readable', kind or kind_for(source, mime), 'too large to read safely')
        with open(source, 'rb') as fh:
            data = fh.read()
        name = name or source
    else:
        data = source
    if len(data) > MAX_INPUT:
        return _status('not_readable', kind or kind_for(name, mime), 'too large to read safely')
    kind = kind or sniff(data) or kind_for(name, mime)
    try:
        if kind == 'pdf':
            return _pdf(data, units, max_chars)
        if kind == 'image':
            return _status('needs_read_tool', kind, 'image')
        if kind in ('pptx', 'odp'):
            pkg = _Package(data)
            if kind == 'odp':
                slides = _odf(pkg, kind)
                chosen, first = _window(slides, units)
                return _result(kind, chosen, len(slides), first=first, max_chars=max_chars)
            slides = _pptx(pkg)
            chosen, first = _window(slides, units)
            # only the requested slides are parsed: a 300-slide deck asked for slides 14 to 18 reads five
            return _result(kind, [(label, _pptx_slide(pkg, path)) for label, path in chosen], len(slides),
                           first=first, max_chars=max_chars)
        if kind in ('docx', 'xlsx', 'odt', 'ods'):
            pkg = _Package(data)
            parts = _docx(pkg) if kind == 'docx' else _xlsx(pkg) if kind == 'xlsx' else _odf(pkg, kind)
        elif kind == 'html':
            parts = html_units(_decode_text(data))
        elif kind == 'text':
            parts = _text_units(_decode_text(data), markdown=name.lower().endswith('.md'))
        elif kind == 'rtf':
            text = _textutil(data, 'rtf')
            parts, engine = _chunks(text if text is not None else _rtf_text(data)), 'textutil' if text else None
            chosen, first = _window(parts, units)
            return _result(kind, chosen, len(parts), first=first, max_chars=max_chars, engine=engine)
        elif kind == 'doc':
            text = _textutil(data, 'doc')
            if text is None:
                return _status('not_readable', kind, 'an old Word format this computer cannot convert')
            parts = _chunks(text)
        elif kind == 'other' and data and _plausible(_decode_text(data[:20000])):
            parts = _text_units(_decode_text(data), markdown=False)
        else:
            reason = UNREADABLE.get(kind, 'unknown format')
            return _status('not_readable', kind, reason)
    except Unreadable as e:
        return _status('not_readable', kind, str(e))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, zlib.error) as e:
        return _status('failed', kind, f'could not be parsed ({type(e).__name__})')
    chosen, first = _window(parts, units)
    return _result(kind, chosen, len(parts), first=first, max_chars=max_chars)


parser = argparse.ArgumentParser(description='Turn one course material into text units (JSON on stdout).')
parser.add_argument('path', help='a local file: a material already in the session scratchpad')
parser.add_argument('--kind', choices=KINDS, help='force the format instead of detecting it')
parser.add_argument('--units', help='pages, slides or sections to read, e.g. 14-18 (default: all, up to --max-chars)')
parser.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS)


def main(path: str, kind: str | None, units: str | None, max_chars: int) -> int:
    try:
        rng = parse_units(units)
    except ValueError as e:
        print(f'extract: {e}', file=sys.stderr)
        return 2
    try:
        result = extract(path, kind=kind, units=rng, max_chars=max_chars)
    except OSError as e:
        print(f'extract: cannot read {path} ({e.strerror}); give the path of a file that exists', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    args = parser.parse_args()
    sys.exit(main(path=args.path, kind=args.kind, units=args.units, max_chars=args.max_chars))
