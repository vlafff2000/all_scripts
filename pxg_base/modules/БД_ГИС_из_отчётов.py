"""БД ГИС из отчётов: отчёты по ГИС-контролю (Word .doc/.docx, PDF с текстовым слоем и сканы через вывод OCR MinerU (``*_content_list.json`` или ``*.ocr.md`` рядом с PDF или отдельно), в том числе внутри архивов ZIP/TAR/RAR) → «БД_ГИС_из_отчётов.xlsx» и таблицы.

Из каждого отчёта берутся: выполненный комплекс ГИС, доход шаблона / остановка прибора (отдельная БД шаблонировок), термобарические
условия (давление и температура по глубинам, в таблице или в тексте), заполнение ствола, таблицы результатов интерпретации по пачкам
(в том числе покрышка, перемычка, «поиск вторичных скоплений газа») с ГВК в MD и а.о., таблица ГВК по датам. Разбор — `pxg_core.gis_report`:
по структуре таблиц Word, без Word и LibreOffice. У каждого значения — источник (таблица, строка), уверенность и основание решения;
решения программы (пачка по заголовку, среднее по диапазону Кг, ГВК по границе газ/вода) — подсказки, правятся листом «Заголовки пачек».
Параметры: --files (файлы, папки, архивы, по одному в строке), --mapping (сопоставление заголовков пачек), --kg-min (порог Кг для hэф, доля).
Результаты — в текущую папку. Для RAR нужен пакет rarfile и программа unrar/unar/7z; если её нет, об этом сказано в выводе.
"""
from __future__ import annotations

import os
import sys

from pxg_core import append_mode, archives, gis_report, параметры
from pxg_core.parallel import map_jobs

_ = sys


def _paths(value: str) -> list:
    return [x.strip().strip('"') for x in (value or "").splitlines() if x.strip()]


# список всех скважин объекта (один номер в строке); если файл есть, подключается сам
DEFAULT_KNOWN = r"C:\OCR\БАЗЫ ДАННЫХ\список_скважин.txt"


def _read_job(job):
    gis_report.set_known_wells(job[2])      # рабочие процессы не видят настроек главного: список передаётся с каждым заданием
    return gis_report.parse_file(job[0], job[1])


# версия правил разбора отчётов: увеличивать при любой правке gis_report.parse_*, иначе дополнение возьмёт старый разбор
PARSE_VERSION = 2
SCHEMA_VERSION = "gis_report-1"


def read_all(files, mapping, known=()):
    known = list(known)
    jobs = [(f, mapping, known) for f in files]
    if len(jobs) > 8:
        return list(map_jobs(_read_job, jobs, 120.0))
    return [_read_job(j) for j in jobs]


def main(argv=None):
    args = параметры.parse(
        "БД ГИС из отчётов", argv,
        files="отчёты ГИС (.doc/.docx/.pdf/.json/.md), папки и архивы (ZIP, TAR, RAR), по одному пути в строке",
        db="прежняя БД ГИС из отчётов (.xlsx), необязательно",
        mapping="файл сопоставления заголовков пачек (Excel/CSV, лист «Заголовки пачек» прежней выгрузки), необязательно",
        kg_min="порог Кг для hэф, доля единицы (0 — порог 25 %)",
        known="список известных скважин: БД конструкций (csv/Excel со столбцом well), необязательно",
        cache="папка кэша разбора отчётов (по умолчанию ~/.pxg/append_cache по набору входных путей)",
        **append_mode.FLAGS)
    paths = _paths(args.files)
    if not paths:
        one = параметры.ask_path("Отчёты ГИС: файл, папка или архив", args.files if args.files is not None else None, "folder")
        paths = [one] if one else []
    files, notes, tmp = archives.expand(paths, (".doc", ".docx", ".pdf", ".json", ".md"))
    try:
        for n in notes:
            print("⚠️ %s" % n)
        if any(p.lower().endswith(".rar") for p in paths) or any(".rar" in n for n in notes):
            ok_rar, why = archives.rar_support()
            print(("ℹ️ RAR: " if ok_rar else "⚠️ RAR: ") + why)
        files, same = gis_report.pick_report_files(files, explicit=[path for path in paths if os.path.isfile(path)])
        for n in same:
            print("ℹ️ %s" % n)
        if not files:
            print("⚠️ Файлов .doc/.docx/.pdf и вывода OCR не найдено.")
            return 0
        known_path = параметры.clean_path(args.known or "") or (DEFAULT_KNOWN if os.path.isfile(DEFAULT_KNOWN) else "")
        known = gis_report.load_known_wells(known_path) if known_path else []
        gis_report.set_known_wells(known)
        if known:
            print("ℹ️ Известных скважин в списке: %d (%s)" % (len(known), os.path.basename(known_path)))
        mapping = gis_report.load_mapping(параметры.clean_path(args.mapping or ""))
        kg_min = float((args.kg_min or "0").replace(",", ".") or 0)
        print("📚 Отчётов: %d" % len(files))
        cache = append_mode.ParseCache(
            append_mode.cache_dir("gis_reports", paths, параметры.clean_path(args.cache or "")), SCHEMA_VERSION, PARSE_VERSION,
            append_mode.context_key(sorted(mapping.items()) if mapping else [], sorted(map(str, known))))
        try:
            root = os.path.commonpath([os.path.dirname(path) for path in files])
        except ValueError:  # разные диски Windows
            root = os.path.dirname(files[0])
        try:
            reports, plan = append_mode.run_cached(
                cache, files, root, lambda paths: read_all(paths, mapping, known),
                rebuild=параметры.yes(args.rebuild), drop_missing=параметры.yes(args.drop_missing),
                plan_only=параметры.yes(args.plan_only), rows_of=lambda r: len(r.intervals), cacheable=lambda r: not r.error)
        except append_mode.AppendError as e:
            print("❌ Дополнение невозможно: %s (параметр --rebuild=да)" % e)
            return 1
        print("🧩 %s" % append_mode.summary(plan))
        for _, row in plan[plan["Статус"] != append_mode.SAME].iterrows():
            print("   • %s: %s → %s (%s)" % (row["Файл"], row["Статус"], row["Действие"], row["Причина"]))
        if параметры.yes(args.plan_only):
            return 0
        append_mode.write_registry_xlsx(cache)
        for r in reports:
            if r.error:
                print("❌ %s: %s" % (r.file, r.error))
        good = [r for r in reports if not r.error]
        print("📊 Прочитано: %d, скважин: %d, строк интервалов: %d, точек давления/температуры: %d, строк комплекса ГИС: %d" % (
            len(good), len({r.well for r in good}), sum(len(r.intervals) for r in good), sum(len(r.thermo) for r in good), sum(len(r.complex) for r in good)))
        for code, label in (("no_intervals", "без таблицы интервалов"), ("no_thermo", "без температуры и давления"), ("no_template", "без дохода шаблона/прибора"),
                            ("pack_unknown", "с пачкой, не определённой по заголовку")):
            n = sum(1 for r in reports for i in r.issues if i["Код"] == code)
            if n:
                print("⚠️ Отчётов %s: %d — лист «Проверка»" % (label, n))
        if not good:
            return 1
        try:
            out, _frames = gis_report.export(good, os.getcwd(), mapping, kg_min, source="; ".join(paths),
                                             previous=параметры.clean_path(args.db or ""))
        except (ValueError, OSError) as exc:
            print("❌ Выгрузка БД ГИС: %s" % exc)
            return 1
        for f in out:
            print("✅ %s" % os.path.basename(f))
        return 0
    finally:
        tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
