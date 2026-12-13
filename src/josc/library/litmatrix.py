"""Extract provisional literature tables from verified local text."""

import html
import io
import json
import re

from . import evidence


FIELDS = {
    "paper_key": "Kunci",
    "title": "Judul",
    "author": "Penulis",
    "year": "Tahun",
    "method": "Metode",
    "dataset": "Data",
    "findings": "Temuan",
    "limitations": "Keterbatasan",
}
MISSING = "Belum tersedia"
NOTICE = "Kutipan dipilih otomatis. Periksa PDF sebelum mengutip."

# Prefer direct statements by the authors. Avoid inferring study design from
# keywords, citations, or the reference list.
_CUES = {
    "method": (
        r"(?:we|this (?:study|paper|work|research)) (?:used?|employ|adopt|appl(?:y|ied)|"
        r"conduct|propos|implement|develop)\w*|"
        r"(?:kami|penelitian ini|studi ini) (?:menggunakan|memakai|menerapkan|dilakukan|"
        r"merupakan penelitian)|metode (?:yang digunakan|penelitian ini)"
    ),
    "dataset": (
        r"(?:data|samples?) (?:were |was |are |is )?(?:collected|obtained|drawn|sourced|"
        r"berasal|diperoleh|dikumpulkan|diambil)|"
        r"(?:our |the |this )?data ?set (?:used (?:in|for)|consists?|contains?|comprises?|includes?|"
        r"was obtained|yang digunakan|terdiri|berisi)|"
        r"(?:we|this (?:work|study)) (?:uses?|used|collected|analy[sz]ed) "
        r"(?:(?!(?:for|of|to|on|with) )[-\w]+ ){0,5}(?:data ?set|data)|"
        r"using (?:[\w-]+ ){0,5}data ?set|"
        r"(?:sampel|populasi) (?:dalam |pada )?(?:penelitian|studi) ini|"
        r"(?:data ?set|sample) of [\d,]+"
    ),
    "findings": (
        r"(?:our |the )?(?:results?|findings?) (?:of (?:the |this )?(?:study|research) )?"
        r"(?:show|reveal|indicat|demonstrat|found|suggest|confirm)\w*|"
        r"we (?:found|observed|show|demonstrated) that|"
        r"hasil (?:penelitian |analisis |studi )?(?:ini )?(?:menunjukkan|ditemukan|"
        r"didapatkan|memperlihatkan|mengungkapkan|membuktikan)"
    ),
    "limitations": (
        r"(?:this (?:study|work|paper|research)|our (?:study|work|approach|model)) "
        r"(?:is limited|was limited|has (?:\w+ ){0,3}limitations?|suffers from)|"
        r"limitations? of (?:this|our|the present) (?:study|research|work|analysis|model)|"
        r"(?:penelitian|studi) ini (?:memiliki (?:beberapa )?keterbatasan|terbatas)|"
        r"keterbatasan (?:dalam |pada )?(?:penelitian|studi) ini"
    ),
}
_PATTERNS = {name: re.compile(r"\b(?:" + cue + r")\b", re.I) for name, cue in _CUES.items()}
_LABEL = re.compile(
    r"^(?P<label>methods?|methodology|metode(?: penelitian)?|data ?set|data source|"
    r"results?|findings|hasil(?: penelitian)?|limitations?|keterbatasan)\s*:\s*", re.I)
_END = re.compile(
    r"(?im)^[ \t]*(?:[\d.]+[ \t]+)?(?:references|bibliography|daftar pustaka|"
    r"daftar referensi)[ \t]*:?[ \t]*$")
_BREAK = re.compile(r"(?<=[.?!])\s+|\f|\n[ \t]*\n+|\Z")
_PREVIOUS = re.compile(r"\b(?:previous|prior|earlier|terdahulu|sebelumnya|et al\.)", re.I)


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_GENERIC_LIMIT = re.compile(
    r"(?:has (?:\w+ ){0,3}limitations?|memiliki (?:beberapa )?keterbatasan)"
    r"(?: that [^,.:]{1,70})?\.$|limitations? of (?:our|this) work "
    r"can be summarized [^.]+\.$", re.I)


def _limit_end(body, offset, stop):
    """Keep a limitation lead-in and its first explanation together."""
    following = _BREAK.search(body, offset, stop)
    if not following:
        return None
    extra = body[offset:following.start()]
    if len(extra.split()) < 5 or extra[-1] != "." or _CONTROL.search(extra):
        return None
    return following.start()


def _extract(body):
    """Map a column to an original [start, end) span. Never stitch excerpts."""
    references = _END.search(body)
    stop = references.start() if references else len(body)
    spans = {}
    start = 0
    for boundary in _BREAK.finditer(body, 0, stop):
        sentence = body[start:boundary.start()]
        offset = start + len(sentence) - len(sentence.lstrip())
        start = boundary.end()
        sentence = sentence.strip()
        if not 20 <= len(sentence) <= 480 or sentence[-1] not in ".?!":
            continue
        normalized = " ".join(sentence.split())
        if _PREVIOUS.search(normalized) or _CONTROL.search(sentence):
            continue
        label = _LABEL.match(normalized)
        if label:
            name = label["label"].lower()
            field = ("method" if name.startswith("met") else
                     "dataset" if name.startswith("data") else
                     "limitations" if name.startswith(("lim", "ket")) else "findings")
            if field != "dataset" or offset < 4000:
                spans.setdefault(field, (offset, offset + len(sentence)))
        else:
            for field, pattern in _PATTERNS.items():
                if field in spans:
                    continue
                cue = pattern.search(normalized)
                if not cue or cue.start() > 130:
                    continue
                end = offset + len(sentence)
                if field == "limitations":
                    if re.search(r"\bsection\b", normalized, re.I):
                        continue
                    if _GENERIC_LIMIT.search(normalized):
                        end = _limit_end(body, start, stop)
                        if not end or end - offset > 480 or "\f" in body[offset:end]:
                            continue
                spans[field] = (offset, end)
        if len(spans) == len(_PATTERNS):
            break
    return spans


def build(con, keys):
    """Preserve input ranking, including papers without usable extracted text."""
    rows = []
    for key in dict.fromkeys(keys):
        meta = con.execute("SELECT title,author,year FROM papers WHERE key=?", (key,)).fetchone()
        if meta is None:
            raise ValueError(f"Kunci tidak ditemukan di katalog: {key}")
        row = dict(paper_key=key, title=meta[0], author=meta[1], year=meta[2])
        spans = _extract(evidence.text(con, key) or "")
        for field in _PATTERNS:
            row[field] = evidence.source(con, key, *spans[field]) if field in spans else None
        rows.append(row)
    return rows


def _value(value):
    if not value:
        return MISSING
    if isinstance(value, dict):
        first, last = value["page_start"], value["page_end"]
        page = str(first) if first else "tidak diketahui"
        if first and last and last != first:
            page += f"–{last}"
        return (f"“{' '.join(value['quote'].split())}” "
                f"[hlm. {page}, karakter {value['start']}–{value['end']}]")
    return _CONTROL.sub("�", " ".join(str(value).split()))


def _markdown(table):
    def line(row):
        cells = [re.sub(r"([\\|\[\]*_`~])", r"\\\1", html.escape(cell, quote=False))
                 for cell in row]
        return "| " + " | ".join(cells) + " |"

    return "\n".join([NOTICE, "", line(FIELDS.values()), line(["---"] * len(FIELDS)),
                     *(line(row) for row in table), ""])


_TEX = str.maketrans({**{char: "\\" + char for char in "&%$#_{}"},
                      "\\": r"\textbackslash{}", "~": r"\textasciitilde{}",
                      "^": r"\textasciicircum{}"})


def _latex(table):
    lines = [r"% XeLaTeX / LuaLaTeX, \usepackage{longtable}", NOTICE + r"\par",
             r"\begin{longtable}{@{}p{0.19\linewidth}p{0.75\linewidth}@{}}"]
    for row in table:
        lines.append(r"\hline")
        for label, value in zip(FIELDS.values(), row):
            lines.append(label + " & " + value.translate(_TEX) + r" \\")
    lines.append(r"\end{longtable}")
    return "\n".join(lines) + "\n"


def _xlsx(table):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise ValueError("Ekspor Excel memerlukan openpyxl.") from exc
    book = Workbook()
    sheet = book.active
    sheet.title = "Matriks"
    sheet.freeze_panes = "B2"
    for col, width in enumerate((30, 42, 30, 12, 52, 52, 52, 52), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    for i, values in enumerate([list(FIELDS.values()), *table], 1):
        sheet.row_dimensions[i].height = 24 if i == 1 else 180
        for j, value in enumerate(values, 1):
            cell = sheet.cell(i, j, value)
            cell.data_type = "s"  # Treat untrusted catalog formulas as literal text.
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if i == 1:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="164059")
    sheet.auto_filter.ref = sheet.dimensions
    sheet.cell(sheet.max_row + 2, 1, NOTICE)
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


_BIB_TYPES = {"article", "inproceedings", "conference", "book", "incollection",
              "inbook", "misc", "phdthesis", "mastersthesis", "thesis", "techreport",
              "manual", "proceedings", "unpublished"}
_FIELD_START = re.compile(r",\s*([\w-]+)\s*=\s*")
_PUBLIC_FIELDS = frozenset("""
    title author year journal booktitle howpublished institution publisher volume
    number pages doi eprint edition editor month series isbn issn address school
    organization archiveprefix primaryclass
""".split())


def _public_bibtex(entry):
    """Parse one stored entry and emit only public bibliographic fields.

    Keep brace and quote boundaries intact, including nested groups and escapes.
    Reject unsupported syntax instead of copying unparsed fragments.
    """
    error = ValueError("Invalid or unsupported BibTeX entry")
    match = re.fullmatch(r"\s*@([A-Za-z]+)\s*\{\s*([\w.:-]+)\s*(,.*)?\}\s*", entry, re.S)
    if not match or match[1].lower() not in _BIB_TYPES:
        raise error
    body = (match[3] or "").strip()
    pos = 0
    fields = []
    while pos < len(body):
        if pos == len(body) - 1 and body[pos] == ",":
            break
        field = _FIELD_START.match(body, pos)
        if not field or field.end() == len(body):
            raise error
        start = pos = field.end()
        if body[pos] in '{"':
            quoted = body[pos] == '"'
            depth = 0 if quoted else 1
            pos += 1
            while pos < len(body):
                char = body[pos]
                pos += 1
                if char == "\\":
                    pos += 1
                elif char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth < 0:
                        raise error
                    if not quoted and depth == 0:
                        break
                elif quoted and char == '"' and depth == 0:
                    break
            else:
                raise error
        else:
            while pos < len(body) and body[pos] != ",":
                pos += 1
            if not re.fullmatch(r"[\w.:-]+", body[start:pos].strip()):
                raise error
        name = field[1].lower()
        if name in _PUBLIC_FIELDS:
            fields.append(f", {name}={body[start:pos].strip()}")
        while pos < len(body) and body[pos].isspace():
            pos += 1
    return f"@{match[1]}{{{match[2]}{''.join(fields)}}}"


def public_bibtex_entry(con, key):
    row = con.execute("SELECT raw_bib FROM papers WHERE key=?", (key,)).fetchone()
    if not row or not row[0]:
        raise ValueError(f"BibTeX tidak tersedia untuk {key}")
    return _public_bibtex(row[0])


def render(con, rows, fmt):
    """Render a portable table or its references without touching the filesystem."""
    if fmt == "json":
        return (json.dumps(rows, ensure_ascii=False, indent=2) + "\n").encode()
    if fmt == "bib":
        entries = [public_bibtex_entry(con, row["paper_key"]) for row in rows]
        return ("\n\n".join(entries) + "\n").encode() if entries else b""
    table = [[_value(row[name]) for name in FIELDS] for row in rows]
    if fmt == "xlsx":
        return _xlsx(table)
    if fmt == "md":
        return _markdown(table).encode()
    if fmt == "tex":
        return _latex(table).encode()
    raise ValueError(f"Format matriks tidak dikenal: {fmt}")
