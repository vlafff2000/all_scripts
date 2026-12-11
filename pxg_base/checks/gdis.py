"""Проверка исходников «Базы ГДИ из PDF-отчётов»: папка с отчётами «Мониторинг ГДИС», разбор тот же, что у модуля."""
from __future__ import annotations

from typing import Dict

from pxg_core import гдис_карта as kart
from pxg_core import гдис_pdf as pdf
from pxg_core import qc
from pxg_core.qc import Report
from pxg_base.webspec import lines_of


def check_gdis(values: Dict[str, str]) -> Report:
    rep = Report(title="База ГДИ из отчётов")
    paths = lines_of(values.get("files") or values.get("folder") or "")
    if not paths:
        rep.error("FILE", "Не указаны файлы или папка с отчётами")
        return rep
    for key, label in (("db", "Прежняя база"), ("groups", "Таблица «скважина → ГСП»")):
        if (values.get(key) or "").strip():
            qc.check_path(rep, values[key].strip(), label)
    try:
        with pdf.report_sources(paths) as (files, _):
            if not files:
                rep.note("FILE", "Отчётов PDF, Markdown или JSON не найдено")
                return rep
            scans = [pdf.scan_report(path) for path in files]
    except (ValueError, OSError, pdf.zipfile.BadZipFile) as exc:
        rep.error("FILE", str(exc))
        return rep
    templates = {sc.fingerprint for sc in scans if not sc.error}
    wells = set()
    for sc in scans:
        if sc.error:
            rep.warn("GDI", sc.error, file=sc.file)
            continue
        mapping, _src = kart.effective(sc, kart.load_saved(sc.fingerprint, (values.get("mapping") or "").strip()))
        s = kart.build_study(sc, mapping, sc.fingerprint)
        wells.add(s.well)
        for field, text in s.issues:
            rep.warn("GDI", "%s: %s" % (field, text), file=s.file)
    rep.saw("%d отчёт(ов), %d скважин, шаблонов отчёта: %d" % (len(files), len(wells - {""}), len(templates)))
    return rep
