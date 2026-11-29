"""Fillable-form helpers for pdf.py: field inventory, value validation, filling.

Inventory entries (sorted by page, then top-to-bottom, left-to-right):
  {"id": "person.name", "page": 1, "rect": [x0, y0, x1, y1], "type": "text", "value": ...}
  checkbox: adds "on_value" and "off_value"; radio: "options": [{"value": "/A", ...}];
  choice: "options": [{"value": "x", "label": "X"}]. rect is PDF points, origin BOTTOM-left.
"""
import sys

from _util import write_pdf

RADIO, PUSH = 1 << 15, 1 << 16


def inherited(obj, key):
    while obj is not None:
        if key in obj:
            return obj[key]
        obj = obj.get("/Parent")
        obj = obj.get_object() if obj is not None else None
    return None


def full_name(obj):
    parts = []
    while obj is not None:
        if "/T" in obj:
            parts.append(str(obj["/T"]))
        obj = obj.get("/Parent")
        obj = obj.get_object() if obj is not None else None
    return ".".join(reversed(parts))


def states(widget):
    ap = widget.get("/AP")
    if not ap:
        return []
    n = ap.get_object().get("/N")
    if n is None or not hasattr(n.get_object(), "keys"):
        return []
    return [str(k) for k in n.get_object().keys()]


def rect(widget):
    return [round(float(v), 1) for v in widget["/Rect"]]


def inventory(reader):
    fields, warnings, seen = {}, [], set()
    for pno, page in enumerate(reader.pages, start=1):
        for ref in page.get("/Annots") or []:
            w = ref.get_object()
            if w.get("/Subtype") != "/Widget":
                continue
            seen.add(id(w))
            ft = inherited(w, "/FT")
            flags = int(inherited(w, "/Ff") or 0)
            is_kid_without_name = "/T" not in w
            field_obj = w["/Parent"].get_object() if is_kid_without_name and "/Parent" in w else w
            fid = full_name(field_obj)
            if not fid:
                warnings.append(f"page {pno}: widget without a name skipped")
                continue
            val = inherited(w, "/V")
            val = None if val is None else str(val)
            if ft == "/Btn" and flags & PUSH:
                continue
            if ft == "/Btn" and flags & RADIO:
                on = [s for s in states(w) if s != "/Off"]
                f = fields.setdefault(fid, {"id": fid, "page": pno, "rect": rect(w), "type": "radio",
                                            "value": val, "options": []})
                f["options"].append({"value": on[0] if on else None, "page": pno, "rect": rect(w)})
            elif ft == "/Btn":
                st = states(w)
                on = [s for s in st if s != "/Off"]
                if not on:
                    warnings.append(f"{fid}: checkbox has no 'on' appearance state")
                elif on[0] not in ("/Yes", "/On", "/1"):
                    warnings.append(f"{fid}: unusual checkbox on-state {on[0]} - use exactly that value")
                fields[fid] = {"id": fid, "page": pno, "rect": rect(w), "type": "checkbox",
                               "value": val, "on_value": on[0] if on else None, "off_value": "/Off"}
            elif ft == "/Ch":
                opts = []
                for o in inherited(w, "/Opt") or []:
                    o = o.get_object() if hasattr(o, "get_object") else o
                    if isinstance(o, list):
                        opts.append({"value": str(o[0]), "label": str(o[1])})
                    else:
                        opts.append({"value": str(o), "label": str(o)})
                fields[fid] = {"id": fid, "page": pno, "rect": rect(w), "type": "choice",
                               "value": val, "options": opts}
            elif ft == "/Tx":
                fields[fid] = {"id": fid, "page": pno, "rect": rect(w), "type": "text", "value": val}
            elif ft == "/Sig":
                fields[fid] = {"id": fid, "page": pno, "rect": rect(w), "type": "signature", "value": None}
            else:
                warnings.append(f"{fid}: unknown field type {ft}")
    # fields defined in the AcroForm but with no widget on any page
    try:
        all_fields = reader.get_fields() or {}
    except Exception:  # noqa: BLE001
        all_fields = {}
    for name, f in all_fields.items():
        if name not in fields and f.get("/FT") in ("/Tx", "/Btn", "/Ch") and not f.get("/Kids"):
            warnings.append(f"{name}: field has no widget on any page (cannot be placed)")
    out = sorted(fields.values(), key=lambda f: (f["page"], -f["rect"][3], f["rect"][0]))
    return out, warnings


def norm(v):
    return v if v.startswith("/") else "/" + v


ON_WORDS = {"yes", "true", "on", "x", "1", "checked", "y"}
OFF_WORDS = {"no", "false", "off", "0", "", "none", "n", "unchecked"}


def resolve_id(fid, by_id):
    """Exact id, else a unique case-insensitive match on the id or its last part."""
    if fid in by_id:
        return fid
    low = str(fid).lower()
    hits = [k for k in by_id if k.lower() == low] or [k for k in by_id if k.split(".")[-1].lower() == low]
    return hits[0] if len(hits) == 1 else None


def pick(val, options):
    """Match val against option values/labels, ignoring case and a leading '/'."""
    key = str(val).lstrip("/").lower()
    for o in options:
        if str(o.get("value") or "").lstrip("/").lower() == key or str(o.get("label", "")).lower() == key:
            return o["value"]
    return None


def validate(fields, values):
    errors, plan = [], {}
    by_id = {f["id"]: f for f in fields}
    for item in values:
        fid, val = item.get("id"), item.get("value")
        real = resolve_id(fid, by_id)
        if real is None:
            close = [k for k in by_id if fid and str(fid).split(".")[-1].lower() in k.lower()]
            errors.append(f"unknown field '{fid}'" + (f" (did you mean {close[:3]}?)" if close else ""))
            continue
        fid, f = real, by_id[real]
        if item.get("page") is not None and int(item["page"]) != f["page"]:
            errors.append(f"'{fid}' is on page {f['page']}, not page {item['page']}")
        t = f["type"]
        if t == "checkbox":
            word = str(val).strip().lower() if not isinstance(val, bool) else ("yes" if val else "no")
            if val is None or word in OFF_WORDS or norm(str(val)) == "/Off":
                val = "/Off"
            elif word in ON_WORDS or norm(str(val)) == f["on_value"]:
                val = f["on_value"]
            else:
                errors.append(f"'{fid}': checkbox takes yes/no (or {f['on_value']}), got {val}")
        elif t in ("radio", "choice"):
            if val in (None, ""):
                continue  # left blank: keep what the form has
            allowed = [o["value"] for o in f["options"]]
            got = pick(val, f["options"])
            if got is None and (t == "radio" or allowed):
                errors.append(f"'{fid}': must be one of {[str(a).lstrip('/') for a in allowed]}, got {val}")
            val = got if got is not None else str(val)
        elif t == "signature":
            errors.append(f"'{fid}' is a signature field and cannot be filled with text")
        else:
            val = "" if val is None else str(val)
        plan[fid] = (f, val)
    return errors, plan


def set_widget_state(writer, fid, val):
    """Set /V on the field and /AS on each widget for checkboxes and radios."""
    from pypdf.generic import NameObject
    for page in writer.pages:
        for ref in page.get("/Annots") or []:
            w = ref.get_object()
            field = w if "/T" in w else (w["/Parent"].get_object() if "/Parent" in w else None)
            if field is None:
                continue
            if full_name(field) != fid:
                continue
            field[NameObject("/V")] = NameObject(val)
            ap = w.get("/AP")
            names = list(ap.get_object()["/N"].keys()) if ap and "/N" in ap.get_object() else []
            w[NameObject("/AS")] = NameObject(val if val in names else "/Off")


def fill(reader, plan, out, need_appearances=False):
    """Write `plan` ({id: (field, value)} from validate) into a copy of the form."""
    from pypdf import PdfWriter
    from pypdf.generic import NameObject, TextStringObject
    writer = PdfWriter(clone_from=reader)
    shown, exact = {}, {}
    for fid, (f, val) in plan.items():
        if f["type"] in ("checkbox", "radio"):
            set_widget_state(writer, fid, val)
            continue
        label = val
        if f["type"] == "choice":
            # draw the human label in the box, store the export value in /V
            label = next((o["label"] for o in f["options"] if o["value"] == val), val)
        shown.setdefault(f["page"], {})[fid] = label
        exact[fid] = val
    for pno, vals in shown.items():
        try:
            writer.update_page_form_field_values(writer.pages[pno - 1], vals, auto_regenerate=False)
        except Exception as e:  # noqa: BLE001
            # some pypdf versions choke on /Opt lists of [value, label] pairs; values are still set below
            print(f"warning: appearance not generated on page {pno}: {e}", file=sys.stderr)
    for page in writer.pages:  # make sure /V holds the exact value (export value for choices)
        for ref in page.get("/Annots") or []:
            w = ref.get_object()
            field = w if "/T" in w else (w["/Parent"].get_object() if "/Parent" in w else None)
            if field is not None and full_name(field) in exact:
                field[NameObject("/V")] = TextStringObject(exact[full_name(field)])
    if need_appearances:
        writer.set_need_appearances_writer(True)
    write_pdf(writer, out)
