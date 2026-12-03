# pdf skill - advanced reference

All commands: `python <Skill folder>/scripts/pdf.py <command> ...`; `<command> -h` shows options.
Pages: `--pages 1-3,7,10-` (1-based; `10-` = to the end).

## More commands

| Task | Command |
|---|---|
| Crop margins (points) | `pdf.py crop in.pdf -o out.pdf --left 36 --right 36 --top 50 --bottom 50` |
| Watermark | `pdf.py watermark in.pdf -o out.pdf --text DRAFT` or `--stamp logo.pdf [--under]` |
| Password-protect | `pdf.py protect lock in.pdf -o out.pdf --password PW [--no-print] [--no-modify]` |
| Remove password | `pdf.py protect unlock in.pdf -o out.pdf --password PW` |
| Shrink / repair | `pdf.py optimize in.pdf -o out.pdf [--image-quality 60]` |
| Save embedded images | `pdf.py images in.pdf -o imgs/` |
| Word/Excel/PPT/HTML -> PDF | `pdf.py convert file.docx -o outdir/` |
| Keep column layout | `pdf.py text in.pdf -o out.txt --layout` |
| Tables without ruled lines | add `--text-mode` to `tables` or `to-md` |
| Fill-in template for a form | `pdf.py fields form.pdf -o values.json` (edit it, then `fill form.pdf values.json -o out.pdf`) |

## create input (Markdown subset)

`# Title`, `## Heading`, `### Sub`, paragraphs, `- bullet`, `1. item`, pipe tables (first row =
header), `![](chart.png)`, `---page---` (page break). Inline: `**bold**`, `*italic*`, `H~2~O`,
`x^2^`. Do not type Unicode sub/superscript digits (they print as boxes). Options:
`--pagesize letter`, `--title T`. For custom layouts write reportlab code (canvas y=0 is the BOTTOM).

## ONLY for models that can view images

Skip this whole section if you cannot look at images.

- Render pages: `pdf.py render in.pdf -o imgs/ [--pages 1] [--dpi 200] [--max-side 1000] [--jpeg]`
  (prints each image's pixel size).

### Flat form (no fillable fields): write text on top of the page

1. `pdf.py layout form.pdf -o layout.json` - labels/words with boxes, long rules, small square
   boxes (checkboxes), row bands. No words found = image-only form: render it and read
   positions from the image.
2. Write `boxes.json` (boxes are `[x0, top, x1, bottom]`, origin TOP-left):

```json
{"pages": [{"page": 1, "pdf_width": 612, "pdf_height": 792}],
 "fields": [
  {"page": 1, "label": "Name", "label_box": [72, 62, 128, 74],
   "entry_box": [132, 60, 540, 79], "text": "Jane Doe", "font_size": 10},
  {"page": 1, "label": "Member", "entry_box": [130, 124, 140, 134], "text": "X"}]}
```

   - Per page declare EITHER `pdf_width`/`pdf_height` (points, from layout.json) OR
     `image_width`/`image_height` (pixels of a rendered image, exactly as `render` printed).
   - Entry box: starts a few points right of the label's `x1`, ends at the next label or the
     margin, sits above the rule under it. Checkbox: the detected box, `"text": "X"`.
   - Optional per field: `font` (Helvetica, Times-Roman, Courier), `color` ("#rrggbb"), `align` ("center").
3. `pdf.py check-boxes boxes.json --pdf form.pdf` - must print `OK`.
4. `pdf.py preview-boxes form.pdf boxes.json --page 1 -o preview.png` - red = entry, blue = label.
5. `pdf.py fill-flat form.pdf boxes.json -o filled.pdf`, then render and check.

## Facts

- PDF native coordinates start bottom-left (y up); pdfplumber, layout.json and images start top-left.
- 72 points = 1 inch. US Letter = 612x792 pt, A4 = 595x842 pt.
- Empty text or `(cid:123)` junk = scan or broken font: use `ocr`.
- Large PDFs: work in `--pages` ranges. Many files: loop in the shell, continue on failure.
- Always there: pypdf, pdfplumber, reportlab, pandas. Not PyMuPDF/qpdf. System tools may be missing (often on Windows): poppler (`pdftoppm`, for render/OCR), LibreOffice (`soffice`, for convert), tesseract (OCR). A script says which is missing; tell the user, don't work around it.
