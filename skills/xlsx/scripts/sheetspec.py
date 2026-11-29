"""Markdown sheet spec shared by make.py and edit.py (library, not a command).

Spec format (see reference.md for the full description):

    ## Sales                      <- sheet name (no heading = "Sheet1")
    format: B:C #,##0             <- columns (data rows) or a cell range, then a number format
    from: data.csv                <- make.py: csv/tsv rows first, table rows appended after
    | Month | Revenue | Cost |     <- first table row = header (bold, frozen)
    |---|---|---|
    | Jan | 1200 | 800 |
    | **Total** | =SUM(B2:B7) | =SUM(C2:C7) |

edit.py also takes cell lines:  B3: 1500   D2:D7: =B{r}-C{r}   ({r} = row number)
and `at: A10` to place the next table there (default: below the last used row).

Cell values: =formula, **bold**, 'forced text, 12.5% (percent), $1,200 (currency),
2026-01-31 (date), TRUE/FALSE, numbers with optional thousands commas; \\| for a literal |.
"""
import csv
import datetime as dt
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from lint_formulas import AVOID, check as lint_check, fix as lint_fix  # noqa: E402
from recalc import ERROR_TOKENS, recalculate, external_link_risk  # noqa: E402

ADDR = re.compile(r"^([A-Za-z]{1,3})(\d+)$")
CELL_LINE = re.compile(r"^([A-Za-z]{1,3}\d+(?::[A-Za-z]{1,3}\d+)?)\s*:\s?(.*)$")
INT = re.compile(r"^-?\d{1,3}(,\d{3})+$|^-?\d+$")
FLOAT = re.compile(r"^-?(\d{1,3}(,\d{3})+|\d+)\.\d+$|^-?\.\d+$")
CURRENCY = "$€£₹¥"
IGNORED = []  # spec lines skipped by parse(); reported by finish()


class SpecError(Exception):
    pass


# ---------------------------------------------------------------- parsing

def split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def is_sep(line):
    return bool(re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?", line.strip()))


def parse(text):
    """Return list of sections: {name, items: [...]} in spec order.

    item kinds: ("table", rows, at) ("cell", ref, raw) ("format", target, fmt) ("from", path)
    """
    sections, cur, table, at = [], None, None, None

    def section():
        nonlocal cur
        if cur is None:
            cur = {"name": "Sheet1", "items": [], "implicit": True}
            sections.append(cur)
        return cur

    def close_table():
        nonlocal table, at
        if table:
            section()["items"].append(("table", table, at))
            at = None
        table = None

    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        st = line.strip()
        if st.startswith("|"):
            if is_sep(st):
                continue
            table = table or []
            table.append(split_row(st))
            continue
        close_table()
        if not st or st.startswith("```"):
            continue
        if st.startswith("## "):
            cur = {"name": st[3:].strip(), "items": []}
            if not cur["name"] or len(cur["name"]) > 31 or re.search(r"[\[\]:*?/\\]", cur["name"]):
                raise SpecError(f"line {n}: bad sheet name {cur['name']!r} "
                                "(1-31 chars, none of []:*?/\\)")
            sections.append(cur)
            continue
        if st.startswith("#"):
            continue  # other headings are comments
        low = st.lower()
        if low.startswith("format:"):
            parts = st[7:].strip().split(None, 1)
            if len(parts) != 2:
                raise SpecError(f"line {n}: use 'format: B:C #,##0'")
            section()["items"].append(("format", parts[0], parts[1]))
        elif low.startswith("from:"):
            section()["items"].append(("from", st[5:].strip()))
        elif low.startswith("at:"):
            at = st[3:].strip().upper()
            if not ADDR.match(at):
                raise SpecError(f"line {n}: 'at:' needs a cell like A10")
        elif CELL_LINE.match(st):
            ref, val = CELL_LINE.match(st).groups()
            section()["items"].append(("cell", ref.upper(), val.strip()))
        else:
            IGNORED.append(n)  # prose / notes: skipped, reported as a warning
    close_table()
    if not sections:
        raise SpecError("spec is empty")
    return sections


def value(raw):
    """Spec cell text -> (value, bold, number_format or None)."""
    s = raw.strip()
    bold = False
    m = re.fullmatch(r"\*\*(.*)\*\*", s)
    if m:
        s, bold = m.group(1).strip(), True
    if s == "":
        return None, bold, None
    if s.startswith("="):
        return s, bold, None
    if s.startswith("'"):
        return s[1:], bold, "@"
    if s.upper() in ("TRUE", "FALSE"):
        return s.upper() == "TRUE", bold, None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            return dt.date.fromisoformat(s), bold, "yyyy-mm-dd"
        except ValueError:
            pass
    sym = ""
    t = s
    neg = t.startswith("-")
    if neg:
        t = t[1:]
    if t[:1] in CURRENCY:
        sym, t = t[0], t[1:]
    pct = t.endswith("%")
    if pct:
        t = t[:-1]
    sign = "-" if neg else ""
    if INT.match(t) or FLOAT.match(t):
        num_txt = t.replace(",", "")
        dec = len(num_txt.split(".")[1]) if "." in num_txt else 0
        num = float(sign + num_txt) if dec else int(sign + num_txt)
        if pct:
            num = num / 100
            return num, bold, "0" + ("." + "0" * dec if dec else "") + "%"
        if sym:
            return num, bold, f'"{sym}"#,##0' + ("." + "0" * dec if dec else "")
        return num, bold, ("#,##0" if "," in t else None)
    return s, bold, None


def col_index(letters):
    from openpyxl.utils import column_index_from_string
    return column_index_from_string(letters.upper())


def col_letter(i):
    from openpyxl.utils import get_column_letter
    return get_column_letter(i)


# ---------------------------------------------------------------- writing

def put(ws, row, col, raw, sheets):
    from openpyxl.styles import Font
    v, bold, fmt = value(raw)
    if isinstance(v, str) and v.startswith("="):
        v = lint_fix(v, sheets)
    c = ws.cell(row=row, column=col)
    c.value = v
    if bold:
        c.font = Font(bold=True)
    if fmt:
        c.number_format = fmt
    return c


def write_table(ws, rows, top, left, sheets, header=True):
    from openpyxl.styles import Font
    for i, r in enumerate(rows):
        for j, raw in enumerate(r):
            c = put(ws, top + i, left + j, raw, sheets)
            if header and i == 0 and c.value is not None:
                c.font = Font(bold=True)


def apply_format(ws, target, fmt):
    t = target.upper()
    m = re.fullmatch(r"([A-Z]{1,3})(?::([A-Z]{1,3}))?", t)
    if m:
        a, b = col_index(m.group(1)), col_index(m.group(2) or m.group(1))
        rng = ws.iter_rows(min_row=2, max_row=max(ws.max_row, 2), min_col=a, max_col=b)
    else:
        try:
            rng = ws[t] if ":" in t else ((ws[t],),)
        except ValueError:
            raise SpecError(f"format target {target!r}: use B, B:C or B2:C9")
    for row in rng:
        for c in row:
            c.number_format = fmt


def cell_targets(ref):
    """'B3' -> [(B3, 3)], 'D2:D7' -> each cell with its row."""
    from openpyxl.utils import range_boundaries
    if ":" not in ref:
        m = ADDR.match(ref)
        return [(col_index(m.group(1)), int(m.group(2)))]
    c1, r1, c2, r2 = range_boundaries(ref)
    return [(c, r) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]


def write_cells(ws, ref, raw, sheets):
    for col, row in cell_targets(ref):
        put(ws, row, col, raw.replace("{r}", str(row)), sheets)


def autosize(ws):
    widths = {}
    for row in ws.iter_rows():
        for c in row:
            if c.value is None:
                continue
            v = c.value
            n = 10 if isinstance(v, str) and v.startswith("=") else len(str(v))
            widths[c.column_letter] = max(widths.get(c.column_letter, 0), n)
    for col, n in widths.items():
        ws.column_dimensions[col].width = min(max(n + 2, 8), 50)


def read_delimited(path):
    p = Path(path)
    if not p.is_file():
        raise SpecError(f"from: file not found: {path}")
    text = p.read_text(encoding="utf-8-sig", errors="replace")
    delim = "\t" if p.suffix.lower() == ".tsv" else (csv.Sniffer().sniff(text[:4096], ",;\t").delimiter
                                                     if text.strip() else ",")
    return [r for r in csv.reader(text.splitlines(), delimiter=delim)]


# ---------------------------------------------------------------- checking

def lint_issues(wb):
    """Formulas using functions LibreOffice/Excel do not handle (after auto-fix)."""
    out = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    for msg in lint_check(c.value, wb.sheetnames):
                        out.append(f"{ws.title}!{c.coordinate} {msg}")
    return out


def error_cells(path):
    """[(sheet!cell, token)] for cells whose cached value is an Excel error."""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith(ERROR_TOKENS):
                    out.append((f"{ws.title}!{c.coordinate}", v.strip()))
    return out


def fmt_num(v):
    if isinstance(v, float):
        return f"{v:.6g}" if abs(v) < 1e15 else str(v)
    return str(v)


def finish(path, label, recalc=True, before_errors=()):
    """Recalculate, check, print the short report. Returns exit code."""
    import openpyxl
    path = Path(path)
    wb = openpyxl.load_workbook(path)
    formulas = [(ws.title, c.coordinate, c.value) for ws in wb.worksheets for row in ws.iter_rows()
                for c in row if isinstance(c.value, str) and c.value.startswith("=")]
    warn = lint_issues(wb)
    note = ""
    if recalc and formulas:
        try:
            recalculate(path, 60)
        except RuntimeError as e:
            note = f" (NOT recalculated: {e})"
    errs = error_cells(path)
    old = set(before_errors)
    new = [e for e in errs if e not in old]
    sheets = len(wb.worksheets)
    rows = sum(ws.max_row for ws in wb.worksheets)
    head = (f"{label}: {path.name} - {sheets} sheet{'s' * (sheets != 1)}, {rows} rows, "
            f"{len(formulas)} formula{'s' * (len(formulas) != 1)}, {len(new)} error{'s' * (len(new) != 1)}{note}")
    ftext = {f"{s}!{a}": f for s, a, f in formulas}
    lines = []
    if new:
        head = "errors" + head[len(label):]
        lines.append("fix: " + "; ".join(f"{ref} {tok} ({ftext.get(ref, '')})" for ref, tok in new[:6])
                     + (f"; +{len(new) - 6} more" if len(new) > 6 else ""))
    if len(errs) > len(new):
        lines.append(f"note: {len(errs) - len(new)} error cells were already in the file")
    if IGNORED:
        warn.append(f"spec lines {', '.join(map(str, IGNORED[:5]))} ignored "
                    "(not a table row, ## sheet, format:/from:/at: or cell line)")
    if warn:
        lines.append("warn: " + "; ".join(warn[:4]))
    if formulas and not note:
        wv = openpyxl.load_workbook(path, data_only=True)
        shown = []
        for s, a, _ in formulas[-6:]:
            v = wv[s][a].value
            shown.append(f"{s}!{a}={fmt_num(v)}" if sheets > 1 else f"{a}={fmt_num(v)}")
        lines.append("values: " + ", ".join(shown) + (" (last 6)" if len(formulas) > 6 else ""))
    print(head)
    for ln in lines:
        print(ln)
    return 1 if new else 0


def load_spec(arg):
    if arg == "-":
        return sys.stdin.read()
    p = Path(arg)
    if not p.is_file():
        raise SpecError(f"spec file not found: {arg}")
    return p.read_text(encoding="utf-8")
