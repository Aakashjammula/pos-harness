"""Shared helpers for the pdf skill scripts."""
import json
import os
import re
import shutil
import sys


def find_soffice():
    """LibreOffice's soffice: on PATH, else where its installers put it
    (the Windows installer doesn't add it to PATH)."""
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    cands = ["/usr/lib/libreoffice/program/soffice", "/opt/libreoffice/program/soffice",
             "/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        if os.environ.get(var):
            # soffice.com is the console build: it waits, and passes output through.
            cands += [os.path.join(os.environ[var], "LibreOffice", "program", exe) for exe in ("soffice.com", "soffice.exe")]
    return next((c for c in cands if os.path.isfile(c)), None)


def die(msg):
    """Print an error to stderr and exit 1."""
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def parse_pages(spec, total):
    """Turn '1-3,5,8-' into a list of 0-based page indexes. None/'all' = every page."""
    if spec in (None, "", "all"):
        return list(range(total))
    out = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                start = int(a) if a else 1
                end = int(b) if b else total
            else:
                start = end = int(part)
        except ValueError:
            die(f"bad page range '{part}' (use e.g. 1-3,5,8-)")
        if start < 1 or end > total or start > end:
            die(f"page range '{part}' is outside 1-{total}")
        out.extend(range(start - 1, end))
    return out


def open_reader(path, password=None):
    """Open a PDF with pypdf, decrypting if needed."""
    from pypdf import PdfReader
    try:
        reader = PdfReader(path)
    except FileNotFoundError:
        die(f"file not found: {path}")
    except Exception as e:  # noqa: BLE001
        die(f"cannot open {path}: {e}")
    if reader.is_encrypted:
        if not reader.decrypt(password or ""):
            die(f"{path} is encrypted; pass the right --password")
    return reader


def write_pdf(writer, path):
    try:
        with open(path, "wb") as f:
            writer.write(f)
    except Exception as e:  # noqa: BLE001
        die(f"cannot write {path}: {e}")


def dump_json(obj, path=None):
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    # keep short lists of numbers/strings on one line: [1.0, 2.0, 3.0, 4.0]
    text = re.sub(r"\[\s*((?:(?:-?[\d.]+|\"[^\"\n]*\"),\s*)*(?:-?[\d.]+|\"[^\"\n]*\"))\s*\]",
                  lambda m: "[" + re.sub(r",\n\s*", ", ", m.group(1)) + "]", text)
    if path:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    else:
        print(text)


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        die(f"file not found: {path}")
    except json.JSONDecodeError as e:
        die(f"{path} is not valid JSON: {e}")
