# How the pdf, docx, xlsx and pptx skills were written

Earlier versions of pos bundled document skills that were not under an open
license. They were removed, and pos's own `pdf`, `docx`, `xlsx` and `pptx`
skills were written to replace them, in a clean-room process (2026-11-29):

1. **Specification.** A reader studied what the earlier skills *do* and wrote
   a functional specification for each format in its own words: the tasks
   supported, the open-source libraries and tools involved, input and output
   of each helper, and known pitfalls of the file formats. No text, prompts,
   code or document structure was copied into the specifications.
2. **Implementation.** Separate builders, who never had access to the earlier
   skills, wrote new `SKILL.md` files and scripts from those specifications
   and from the public documentation of the libraries: python-docx, pypdf,
   pdfplumber, reportlab, openpyxl, python-pptx, markitdown, pandoc, poppler
   and LibreOffice.
3. **Testing.** Every script was run against files created for the purpose,
   inside pos's sandbox, and compared by behavior (not text) with the earlier
   skills on the same tasks.

Functionality and file-format knowledge are not protected by copyright; the
expression of the new skills is original to pos and licensed under
Apache-2.0 with the rest of the project.
