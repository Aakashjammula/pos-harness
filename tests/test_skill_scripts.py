"""The bundled document skills' main commands, run like the agent runs them."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1] / "skills"
# As pos runs them (agent._shell_env): UTF-8 everywhere, also on Windows.
ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def run(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True, encoding="utf-8", env=ENV, timeout=120)


@pytest.fixture
def report(tmp_path: Path) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table

    s = getSampleStyleSheet()
    SimpleDocTemplate(str(tmp_path / "report.pdf"), pagesize=A4).build([
        Paragraph("Quarterly report", s["Title"]),
        Paragraph("Revenue grew in every region.", s["Normal"]),
        Table([["Region", "Q1", "Q2"], ["North", "120", "140"], ["South", "90", "110"], ["West", "75", "95"]]),
        PageBreak(),
        Paragraph("A page of prose only. " * 40, s["Normal"]),
        Paragraph("Another paragraph that is just text, with no table in it at all. " * 20, s["Normal"]),
    ])
    return tmp_path


def test_to_md_finds_a_table_without_ruled_lines_in_one_call(report):
    out = run(report, str(SKILLS / "pdf/scripts/pdf.py"), "to-md", "report.pdf", "-o", "report.md")
    assert out.returncode == 0, out.stderr
    md = (report / "report.md").read_text(encoding="utf-8")
    assert "| Region | Q1 | Q2 |" in md.replace("  ", " ")
    assert "| North | 120 | 140 |" in md.replace("  ", " ")


def test_prose_page_does_not_become_a_table(report):
    run(report, str(SKILLS / "pdf/scripts/pdf.py"), "to-md", "report.pdf", "-o", "report.md")
    page2 = (report / "report.md").read_text(encoding="utf-8").split("A page of prose only.")[1]
    assert "|" not in page2


@pytest.mark.parametrize("args,made", [
    (["pdf/scripts/pdf.py", "to-md", "/report.pdf", "-o", "/report.md"], "report.md"),
    (["docx/scripts/make.py", "/doc.md", "/out.docx"], "out.docx"),
    (["pptx/scripts/make.py", "/deck.md", "/out.pptx"], "out.pptx"),
])
def test_folder_paths_written_like_file_tool_paths_work(report, args, made):
    """The file tools show the open folder as `/`; `/report.pdf` must mean the folder's file."""
    (report / "doc.md").write_text("# Title\n\nHello.\n", encoding="utf-8")
    (report / "deck.md").write_text("# Deck\nsub\n## One\n- a\n- b\n", encoding="utf-8")
    out = run(report, str(SKILLS / args[0]), *args[1:])
    assert out.returncode == 0, out.stderr + out.stdout
    assert (report / made).exists()


def test_xlsx_make_accepts_folder_paths(tmp_path):
    spec = "## S\n| A | B |\n|---|---|\n| x | 1 |\n| **Total** | =SUM(B2:B2) |\n"
    out = subprocess.run([sys.executable, str(SKILLS / "xlsx/scripts/make.py"), "-", "/t.xlsx"], cwd=tmp_path,
                         input=spec, capture_output=True, encoding="utf-8", env=ENV, timeout=180)
    assert out.returncode == 0, out.stderr + out.stdout
    assert (tmp_path / "t.xlsx").exists()


@pytest.mark.parametrize("script", sorted(str(p.relative_to(SKILLS)) for p in SKILLS.glob("*/scripts/*.py")
                                          if "_paths.fix_argv" in p.read_text(encoding="utf-8")))
def test_every_main_command_starts(script):
    out = run(SKILLS, str(SKILLS / script), "--help")
    assert out.returncode == 0, out.stderr
