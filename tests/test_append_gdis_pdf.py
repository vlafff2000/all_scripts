"""База ГДИ из PDF: чтение отчётов по кэшу даёт ту же базу, что без кэша; PDF заново читаются только новые и изменённые."""
import importlib
import os
import shutil
import sys

import pytest

pd = pytest.importorskip("pandas")
pytest.importorskip("openpyxl")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pxg_core import гдис_pdf as g  # noqa: E402

module = importlib.import_module("pxg_base.modules.База_ГДИ_из_отчётов_PDF")
DATA = os.path.join(ROOT, "tests", "data_gdis")


@pytest.fixture
def fake_reports(monkeypatch):
    """Отчёты в виде текстовых файлов (текстовая сетка страниц): вместо PDF; читает их тот же scan_pages."""
    calls = []

    def scan(path):
        calls.append(os.path.basename(path))
        text = open(path, encoding="utf-8").read()
        return g.scan_pages([p.split("\n") for p in text.split("\f")], os.path.basename(path))

    monkeypatch.setattr(module.pdf, "scan_report", scan)
    monkeypatch.setattr(module.pdf, "find_reports", lambda folder: sorted(
        os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".txt")))
    return calls


def _run(work, folder, *extra):
    os.makedirs(work, exist_ok=True)
    cwd = os.getcwd()
    os.chdir(work)
    try:
        return module.main(["--folder", str(folder), "--output", "out.xlsx"] + list(extra))
    finally:
        os.chdir(cwd)


def _book(work):
    return {k: v.fillna("") for k, v in pd.read_excel(os.path.join(work, "out.xlsx"), sheet_name=None, dtype=str).items()}


def test_cache_equals_no_cache_and_scans_only_new(tmp_path, fake_reports, capsys):
    reports = tmp_path / "reports"
    reports.mkdir()
    shutil.copy(os.path.join(DATA, "gdis_2026.txt"), reports / "a.txt")
    assert _run(tmp_path / "inc", reports) == 0
    shutil.copy(os.path.join(DATA, "gdis_2019.txt"), reports / "b.txt")
    fake_reports.clear()
    capsys.readouterr()
    assert _run(tmp_path / "inc", reports) == 0
    assert fake_reports == ["b.txt"]                     # a.txt берётся из кэша
    assert "новых 1" in capsys.readouterr().out
    fake_reports.clear()
    assert _run(tmp_path / "full", reports, "--cache", str(tmp_path / "full_cache")) == 0
    assert sorted(fake_reports) == ["a.txt", "b.txt"]
    inc, full = _book(tmp_path / "inc"), _book(tmp_path / "full")
    assert inc.keys() == full.keys()
    for name in full:
        pd.testing.assert_frame_equal(inc[name], full[name], obj=name)


def test_plan_only_and_rebuild(tmp_path, fake_reports, capsys):
    reports = tmp_path / "reports"
    reports.mkdir()
    shutil.copy(os.path.join(DATA, "gdis_2026.txt"), reports / "a.txt")
    assert _run(tmp_path / "w", reports) == 0
    fake_reports.clear()
    capsys.readouterr()
    assert _run(tmp_path / "w", reports, "--plan-only", "да") == 0
    assert fake_reports == [] and "без изменений 1" in capsys.readouterr().out
    assert _run(tmp_path / "w", reports, "--rebuild", "да") == 0
    assert fake_reports == ["a.txt"]


def test_update_from_plain_ocr_md_and_json(tmp_path):
    import json
    from test_pxg_ocr_extract import GDI

    md = tmp_path / "report.md"
    md.write_text(GDI, encoding="utf-8")
    initial = tmp_path / "initial.xlsx"
    assert module.main(["--files", str(md), "--output", str(initial)]) == 0
    source = tmp_path / "second.json"
    import re
    # Вложенный формат MinerU и произвольное имя.
    parts = re.split(r"(<table>.*?</table>)", GDI.replace(">533<", ">534<"), flags=re.S)
    blocks = []
    for part in parts:
        if part.startswith("<table>"):
            blocks.append({"type": "table", "content": {"table_content": part}})
        elif "|" not in part:
            blocks.append({"type": "paragraph", "content": {"paragraph_content": [{"content": part}]}})
    source.write_text(json.dumps({"pages": [blocks]}, ensure_ascii=False), encoding="utf-8")
    updated = tmp_path / "updated.xlsx"
    assert module.main(["--files", str(source), "--db", str(initial), "--output", str(updated)]) == 0
    book = pd.read_excel(updated, sheet_name=None)
    assert book["Лист1"]["№скв"].dropna().tolist() == [533, 534]
    assert book["Режимы (подробно)"]["Скважина"].tolist() == [533, 533, 534, 534]
    from schedule_pxg.gdi_adapt import selection

    frame = selection.read_db(str(updated))
    studies, _ = selection.build_studies(frame, selection.detect_columns(frame.columns), selection.Settings())
    assert len(studies) == 1
    assert studies[0].wname == "533"
    assert list(studies[0].q) == [534780, 727440]
