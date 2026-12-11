"""БД из отчётов (заключений) по ГИС-контролю: Word (.doc/.docx) → комплекс ГИС, доход шаблона/прибора, термобарика, заполнение
ствола, интервалы насыщения по пачкам с ГВК.

Отчёт — это Word с таблицами; разбирается по структуре (границы ячеек, объединённая на всю ширину ячейка = название пачки,
шапка с датами замеров = столбцы-замеры), а не по положению в документе: таблицы разных подрядчиков отличаются. Каждое значение
несёт источник («таблица 7, строка 12» или «текст») и уверенность; всё, что программа решила сама, имеет видимое основание в
столбце «Основание» — это подсказка, окончательное слово за инженером (пачки правятся файлом сопоставления заголовков).
Интервалы собираются в те же структуры, что и «База ГИС» (`pxg_core.gis`), поэтому Атлас читает их так же.
"""
from __future__ import annotations

import datetime as dt
import io
import os
import re
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import gis, gis_tech_state as gts, qc, word_doc, word_tables as wt

NUM = r"-?\d+(?:[.,]\d+)?"
HIGH, MID, LOW = "высокая", "средняя", "низкая"
_WATER_RX = re.compile(r"вод[оа][\s\-]*насы[щшс]", re.I)      # «водонасыщен» (в отчётах встречается «водо насыщен», «водо-насыщен», «водонасышен» — опечатка/OCR)
WATER_KG = 0.25                       # справочно: Кг водонасыщенного интервала в Excel-базе (в сборке из отчётов не подставляется); равен порогу hэф, поэтому hэф = 0
MD_BASIS = "по стволу (MD)"
_DATE = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})(?!\d)")
_MONTH = re.compile(r"(?<![\d.])(\d{1,2})[./](\d{4})(?!\d)")
_UNITS_P = (("мпа", 10.1972), ("кгс/см", 1.0), ("атм", 1.0), ("ат", 1.0), ("бар", 1.0197))
_MINUS = str.maketrans({"−": "-", "–": "-", "—": "-", "−": "-"})


def fnum(text) -> Optional[float]:
    try:
        return float(str(text).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return None


def nums(text: str) -> List[float]:
    """Все числа в тексте (запятая — десятичная; тире перед числом — минус только у отрицательных вида «-668.7»)."""
    out = []
    for m in re.finditer(r"(?<![\w.])(" + NUM + r")", text.translate(_MINUS)):
        v = fnum(m.group(1))
        if v is not None:
            out.append(v)
    return out


def pdate(text: str) -> Optional[dt.date]:
    m = _DATE.search(text or "")
    if not m:
        return None
    y = int(m.group(3))
    y += 2000 if y < 100 else 0
    try:
        return dt.date(y, int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def low(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


# ------------------------------------------------------------------------------------------------ модель

@dataclass
class Report:
    file: str
    path: str = ""
    error: str = ""
    well: str = ""
    storage: str = ""
    date: Optional[dt.date] = None
    date_note: str = ""
    alt: Optional[float] = None
    category: str = ""
    pxg_mode: str = ""
    executor: str = ""
    kind: str = ""                      # «ГИС при ЭПБ»: отчёт без таблиц интервалов насыщения и ГВК (комплекс, термобарика, заполнение есть)
    interpreter: str = ""
    study_from: Optional[float] = None
    study_to: Optional[float] = None
    kv: List[Tuple[str, str, str]] = field(default_factory=list)      # (ключ, значение, источник)
    complex: List[dict] = field(default_factory=list)
    bottoms: List[dict] = field(default_factory=list)
    thermo: List[dict] = field(default_factory=list)
    filling: List[dict] = field(default_factory=list)
    rpl: List[dict] = field(default_factory=list)              # пластовое давление одной величиной (без таблицы глубин): «Рпл=80,3 (от 19.06.2026 г)»
    intervals: List[dict] = field(default_factory=list)
    packs: List[dict] = field(default_factory=list)            # итоги по пачке и замеру (Нг, ГВК, «полностью газонасыщен»)
    gvk_history: List[dict] = field(default_factory=list)
    summary: List[dict] = field(default_factory=list)          # выводы по пачкам из текста
    tables: List[dict] = field(default_factory=list)           # что за таблица найдена (для проверки глазами)
    issues: List[dict] = field(default_factory=list)
    annotations: List[dict] = field(default_factory=list)      # пометки для Атласа: почему нет ГВК или Кг, недоход, «скоплений газа не отмечено»
    tech: List[dict] = field(default_factory=list)             # техсостояние из текста: скопления газа (за колонной, покрышка), перетоки, дефекты, толщины, насыщение
    walls: List[dict] = field(default_factory=list)            # толщина стенки по трубам (приложения МИД)

    def issue(self, level: str, code: str, msg: str, where: str = "") -> None:
        self.issues.append({"Уровень": level, "Код": code, "Файл": self.file, "Скважина": self.well, "Где": where, "Сообщение": msg})


def _src(tbl: wt.Table, row: int) -> str:
    page = ", стр. %d" % tbl.row_pages[row] if row < len(tbl.row_pages) else ""
    return "таблица %d, строка %d%s" % (tbl.index + 1, row + 1, page)


# ------------------------------------------------------------------------------------------------ шапка

def _is_header_row(row: wt.TRow) -> bool:
    """Строка шапки: нет ячейки, похожей на значение (число, дата, интервал). Строка «1 2 3 …» — номера столбцов — тоже шапка."""
    vals = [c.text for c in row.cells if c.text.strip()]
    if not vals:
        return True
    if all(re.fullmatch(r"\d{1,2}", v.strip()) for v in vals) and len(vals) >= 3:
        ints = [int(v) for v in vals]
        if ints == list(range(ints[0], ints[0] + len(ints))):
            return True
    for v in vals:
        s = v.strip()
        if re.fullmatch(r"(?:0?[1-9]|1[0-2])[./](?:19|20)\d\d\s*(?:г\.?)?", s):
            continue                                              # «04.2024» без слова «г» — месяц замера в шапке, а не число
        if re.fullmatch(r"-?\d+(?:[.,]\d+)?", s) or re.match(r"\d{1,2}[./]\d{1,2}[./]\d{2,4}", s) or re.fullmatch(r"\d+(?:[.,]\d+)?\s*[-–]\s*\d+(?:[.,]\d+)?", s):
            return False
    return True


def _is_wide_heading(tbl: wt.Table, r: wt.TRow) -> bool:
    """Одна непустая ячейка на (почти) всю ширину таблицы — название пачки, а не шапка."""
    texts = [c for c in r.cells if c.text.strip()]
    return len(texts) == 1 and r.width >= 0.8 * (tbl.x1 - tbl.x0) and len(tbl.rows) > 2 and not any(c.vcont for c in r.cells)


def header_rows(tbl: wt.Table) -> int:
    n = 0
    for i, r in enumerate(tbl.rows):
        if i > 0 and _is_wide_heading(tbl, r):
            break
        if _is_header_row(r):
            n += 1
        else:
            break
    return n


def hdr_label(tbl: wt.Table, nhdr: int, xc: float) -> str:
    parts: List[str] = []
    for r in tbl.rows[:nhdr]:
        for c in r.cells:
            if c.text and not c.vcont and c.x0 - 2 <= xc <= c.x1 + 2 and c.text not in parts:
                parts.append(c.text)
    return " / ".join(parts)


def _kv_pairs(tbl: wt.Table) -> List[Tuple[str, str, int]]:
    """Пары «ключ → значение» из строк-подписей. Склеенные в одну ячейку подписи (через перевод строки) разводятся по значениям."""
    out = []
    for i, r in enumerate(tbl.rows):
        cells = [c for c in r.cells if not c.vcont]
        if len(cells) < 2 or not cells[0].text.strip():
            continue
        key, rest = cells[0].text, [c.text for c in cells[1:]]
        keys = [k.strip(" :/") for k in key.split("\n") if k.strip(" :/")]
        vals = (rest[0].split("\n") if len(rest) == 1 else None)
        if len(keys) > 1 and vals is not None and len(vals) == len(keys):
            for k, v in zip(keys, vals):
                out.append((k, v.strip(" /"), i))
        elif len(keys) > 1 and len(rest) >= 1 and "/" in rest[0] and len(rest[0].split("/")) == len(keys):
            for k, v in zip(keys, rest[0].split("/")):
                out.append((k, v.strip(), i))
        else:
            out.append((" ".join(keys), " | ".join(x for x in rest if x.strip()), i))
    return out


def _find(kv: List[Tuple[str, str, str]], rx: str) -> Optional[Tuple[str, str, str]]:
    r = re.compile(rx, re.I)
    for k, v, s in kv:
        if r.search(low(k)):
            return k, v, s
    return None


# строгий номер скважины: 1–4 цифры, не более одной буквы, необязательный «-номер ствола» (21, 7А, 12-2)
_WELL_SHAPE = re.compile(r"\d{1,4}[A-Za-zА-Яа-яЁё]?(?:-\d{1,3}|/\d{1,4}[A-Za-zА-Яа-яЁё]?)?")
_KNOWN_WELLS: set = set()


def set_known_wells(wells) -> None:
    """Известные скважины (например, из БД конструкций): номер вне списка не отбрасывается, а попадает в лист «Проверка». Пустой список — проверка отключена."""
    global _KNOWN_WELLS
    _KNOWN_WELLS = {well_norm(w) for w in wells if str(w).strip()}


def load_known_wells(path: str) -> List[str]:
    """Номера скважин объекта: файл в один столбец (txt/csv/xlsx, заголовок необязателен) или любая таблица со столбцом `well` / «Скважина»."""
    p = str(path)
    if p.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(p, dtype=str, header=None)
    else:
        raw = open(p, encoding="utf-8-sig").read()
        df = pd.read_csv(io.StringIO(raw), sep=";" if ";" in raw else "\t" if "\t" in raw else ",", dtype=str, header=None, engine="python")
    head = [str(x).strip().lower() for x in df.iloc[0]] if len(df) else []
    col = next((i for i, h in enumerate(head) if h in ("well", "скважина", "скв", "скв.", "номер скважины")), 0)
    vals = [str(x).strip() for x in df.iloc[:, col].dropna()] if len(df.columns) else []
    return sorted({qc.well_key(v) for v in vals if valid_well(qc.well_key(v))})


def well_norm(w) -> str:
    return qc.well_key(w).upper().replace("A", "А")


def valid_well(key: str) -> bool:
    return bool(_WELL_SHAPE.fullmatch(key or ""))


def _pick_well(rep: "Report", kv, text: str, cells_text: str) -> None:
    """Номер скважины из шапки. Берётся только значение формы «21», «7А», «12-2»; всё остальное («Альтитуда», «ы», «503-», «o42») не попадает в БД,
    а записывается в «Проверку» с исходным текстом — решает инженер."""
    cands = []      # (сырой текст, надёжный ли источник)
    hit = _find(kv, r"^скважина$")
    if hit:
        cands.append((hit[1], True))
    sign = r"скважин\w*[ \t]*(?:№|N|No)[ \t]*([\w][\w\-/]*)"
    for rx, src in ((sign, text), (r"(?:№|(?<![A-Za-z])No|(?<![A-Za-z])N)\s*(\d+(?:-\d+)?(?:[а-яa-z](?![а-яa-z]))?)", cells_text)):
        m = re.search(rx, src, re.I)
        if m:
            cands.append((m.group(1), True))
    for m in re.finditer(r"скважин(?:а|ы|е|у|ой)?\b[ \t:]*(?:\n[ \t:]*)?([^\s,;:()]+)", text, re.I):     # значение может стоять в следующем абзаце (OCR)
        cands.append((m.group(1), False))
    bad = []
    for raw, solid in cands:
        key = qc.well_key(raw.strip().strip(".,;:"))
        if valid_well(key):
            rep.well = key
            break
        if raw.strip() and (solid or any(ch.isdigit() for ch in raw)):
            bad.append(raw.strip())
    if not rep.well and _KNOWN_WELLS:
        m = re.match(r"\s*(\d{1,4}(?:[-/]\d{1,4})?(?:[A-Za-zА-Яа-яЁё](?![A-Za-zА-Яа-яЁё]))?)(?!\d)", os.path.basename(rep.file))
        key = qc.well_key(m.group(1)) if m else ""
        if valid_well(key) and well_norm(key) in _KNOWN_WELLS:
            rep.well = key
            rep.issue("warn", "well_from_name", "Номер скважины в шапке не найден: взят из имени файла (%s) и подтверждён списком известных скважин — сверить" % key, "имя файла")
            return
    if rep.well:
        if _KNOWN_WELLS and well_norm(rep.well) not in _KNOWN_WELLS:
            rep.issue("warn", "unknown_well", "Номера «%s» нет в списке известных скважин: проверить, не ошибка ли распознавания" % rep.well, "шапка")
        return
    for raw in dict.fromkeys(bad):
        hint = ""
        fix = qc.well_key(re.sub(r"(?<![A-Za-zА-Яа-я])[OoОо](?=\d)", "0", raw))
        if fix != raw and valid_well(fix) and (not _KNOWN_WELLS or well_norm(fix) in _KNOWN_WELLS):
            hint = "; возможно, «%s»" % fix
        rep.issue("error", "bad_well", "В поле номера скважины «%s» — это не номер (ждём вида 21, 7А, 12-2); скважина не определена%s" % (raw[:60], hint), "шапка")

def read_header(rep: Report, blocks: List[wt.Block]) -> None:
    for b in blocks:
        if isinstance(b, wt.Table):
            for k, v, i in _kv_pairs(b):
                rep.kv.append((k, v, _src(b, i)))
        else:
            m = re.match(r"^([^:]{3,60}):\s*(.+)$", b.text)
            if m:
                rep.kv.append((m.group(1).strip(), m.group(2).strip(), "абзац"))
    text = "\n".join(b.text for b in blocks if isinstance(b, wt.Para))
    kv = rep.kv
    cells_text = "\n".join(c.text for b in blocks[:6] if isinstance(b, wt.Table) for r in b.rows for c in r.cells)   # шапка в таблице: подписи и значения могут быть склеены (OCR)
    _pick_well(rep, kv, text, cells_text)
    sto = r"([А-ЯЁ][а-яё]+(?:ского|ское|ский|ое))\s+"
    m = (re.search(sto + r"ПХГ", text) or re.search(sto + r"ПХГ", cells_text) or re.search(sto + r"(?:УПХГ|ПХГ)", text)
         or re.search(r"([А-ЯЁ][а-яё]+(?:ского|ское|ского|ский)?)\s+(?:УПХГ|ПХГ)", text))
    hit = _find(kv, r"^пхг$")
    rep.storage = (hit[1].strip() if hit else (m.group(0) if m else ""))
    hit = _find(kv, r"дата исследован")
    d = pdate(hit[1]) if hit else None
    if d is None:
        m = re.search(r"дата\s+исследован\w*\s*[:\-]?\s*(\S+)", text, re.I)
        d = pdate(m.group(1)) if m else None
    rep.date = d
    hit = _find(kv, r"альтитуд")
    if hit and len(hit[0]) > 60 and re.search(r"дата исследован", low(hit[0])):      # подписи и значения склеены в одну ячейку (OCR): берём число перед « м» после слова
        g = re.search(r"[а-яё](" + NUM + r")\s*м", hit[1])
        rep.alt = fnum(g.group(1)) if g else None
    elif hit:
        v = nums(hit[1].split("/")[0] if "/" in hit[1] and len(hit[0].split("/")) == 1 else hit[1])
        rep.alt = v[0] if v else None
    if rep.alt is None:
        m = re.search(r"альтитуд\w*[^0-9]{0,40}(" + NUM + r")", text, re.I)
        rep.alt = fnum(m.group(1)) if m else None
    if rep.alt is not None and not (0 < rep.alt < 400):
        rep.issue("warn", "alt_suspect", "Альтитуда %g м выглядит неправдоподобно (ждём 0–400 м): глубины а.о. посчитаны от неё, проверить по отчёту" % rep.alt)
    hit = _find(kv, r"категори")
    rep.category = (hit[1].strip() if hit else "")
    hit = _find(kv, r"режим работы пхг|период эксплуатации")
    rep.pxg_mode = (hit[1].strip() if hit else "")
    hit = _find(kv, r"исполнитель гис|подрядчик")
    rep.executor = (hit[1].strip() if hit else "")
    hit = _find(kv, r"^интерпретатор")
    if hit:
        rep.interpreter = hit[1].split("\n")[0].strip()
    else:
        m = re.search(r"Интерпретатор\s*:?\s*([А-ЯЁ][\w.\s]{3,40})", text)
        rep.interpreter = m.group(1).strip() if m else ""
    hit = _find(kv, r"интервал исследован")
    if hit:
        v = nums(hit[1])
        if len(v) >= 2:
            rep.study_from, rep.study_to = v[0], v[1]
    if rep.date is None:
        m = _DATE.search(os.path.basename(rep.file))
        rep.date = pdate(m.group(0)) if m else None
        if rep.date is None:                          # «141Касимов_280524»: шесть цифр ДДММГГ
            m6 = re.search(r"(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)", os.path.basename(rep.file))
            if m6:
                try:
                    cand = dt.date(2000 + int(m6.group(3)), int(m6.group(2)), int(m6.group(1)))
                    rep.date = cand if 2015 <= cand.year <= 2030 else None
                except ValueError:
                    rep.date = None
        if rep.date:
            rep.date_note = "дата взята из имени файла"
            rep.issue("warn", "date_from_name", "Дата исследования в тексте не найдена: взята из имени файла", "имя файла")
    if not rep.well:
        rep.issue("error", "no_well", "Номер скважины не найден")
    if rep.date is None:
        rep.issue("error", "no_date", "Дата исследования не найдена")
    if rep.alt is None:
        rep.issue("warn", "no_alt", "Альтитуда не найдена: а.о. будет браться только как написано в отчёте")


def ao(rep: Report, depth: Optional[float]) -> Optional[float]:
    return None if depth is None or rep.alt is None else round(rep.alt - depth, 2)


# ------------------------------------------------------------------------------------------------ комплекс ГИС

def _col_key(label: str) -> str:
    s = low(label)
    for key, rx in (("p_start_ust", r"руст.*нач|нач.*руст"), ("p_end_ust", r"руст.*кон|кон.*руст"),
                    ("p_start_zat", r"рзатр.*нач|нач.*рзатр"), ("p_end_zat", r"рзатр.*кон|кон.*рзатр"),
                    ("p_ust_before", r"уст.*до гис"), ("p_ust_after", r"уст.*после гис"),
                    ("method", r"вид исследован|метод"), ("apparatus", r"аппаратур"), ("interval", r"интервал"),
                    ("quality", r"качеств"), ("note", r"примечан"), ("time", r"время"), ("date", r"дата")):
        if re.search(rx, s):
            return key
    return ""


def read_complex(rep: Report, tbl: wt.Table, nhdr: int) -> None:
    quality_tail = ""
    rows = []
    for i in range(nhdr, len(tbl.rows)):
        r = tbl.rows[i]
        cells = [c for c in r.cells if c.text.strip()]
        if len(cells) == 1 and r.width >= 0.8 * (tbl.x1 - tbl.x0):
            if re.search(r"качеств", cells[0].text, re.I):
                quality_tail = cells[0].text
            rows.append((i, None, cells[0].text))
            continue
        cols: Dict[str, str] = {}
        for c in r.cells:
            if c.vcont:
                continue
            key = _col_key(hdr_label(tbl, nhdr, c.xc))
            if key and key not in cols:
                cols[key] = c.text
        rows.append((i, cols, ""))
    for i, cols, tail in rows:
        if cols is None:
            continue
        dtext = cols.get("date", "")
        d = pdate(dtext) or rep.date
        tm = cols.get("time") or (re.search(r"\d{1,2}[:.]\d{2}\s*[-–]\s*\d{1,2}[:.]\d{2}|\d{4}\s*[-–]\s*\d{4}", dtext) or [""])[0]
        methods = cols.get("method", "")
        parts = [p.strip() for p in re.split(r"[\n;]|,(?![^()]*\))", methods) if p.strip()]
        abbr = []
        for p in parts:
            m = re.search(r"\(([А-ЯA-Z0-9\-]{1,8})\)", p)
            abbr.append(m.group(1) if m else p)
        app = [x.strip(" /") for x in cols.get("apparatus", "").split("\n") if x.strip(" /")]
        iv = nums(cols.get("interval", ""))
        frm, to = (iv[0], iv[1]) if len(iv) >= 2 else (None, None)
        rec = OrderedDict([
            ("Скважина", rep.well), ("Дата", d), ("Время", tm), ("Методы (как в отчёте)", "; ".join(parts)), ("Методы (сокращения)", "; ".join(abbr)),
            ("Аппаратура", app[0] if app else ""), ("Аппаратура: №/калибровка/сертификат", "; ".join(app[1:])),
            ("Интервал от, м", frm), ("Интервал до, м", to), ("Направление записи", "" if frm is None else ("вверх" if frm > to else "вниз")),
            ("Руст нач", cols.get("p_start_ust") or cols.get("p_ust_before", "")), ("Руст кон", cols.get("p_end_ust") or cols.get("p_ust_after", "")),
            ("Рзатр нач", cols.get("p_start_zat", "")), ("Рзатр кон", cols.get("p_end_zat", "")),
            ("Качество", cols.get("quality") or quality_tail), ("Примечание", cols.get("note", "")),
            ("Файл", rep.file), ("Источник", _src(tbl, i)), ("Уверенность", HIGH), ("Основание", "")])
        if not cols.get("quality") and quality_tail:
            rec["Уверенность"], rec["Основание"] = MID, "качество одно на всю таблицу (строка под таблицей)"
        rep.complex.append(rec)
    if not rep.complex:
        rep.issue("warn", "no_complex", "Таблица комплекса ГИС найдена, но строк с исследованиями нет", "таблица %d" % (tbl.index + 1))


# ------------------------------------------------------------------------------------------------ забой, доход шаблона

def add_bottom(rep: Report, kind: str, depth: Optional[float], source: str, conf: str = HIGH, why: str = "", tool: str = "", note: str = "") -> None:
    if depth is None:
        return
    for b in rep.bottoms:
        if b["Вид"] == kind and abs(b["Глубина, м"] - depth) < 1e-6:
            if source not in b["Источник"]:
                b["Источник"] += "; " + source
            return
    rep.bottoms.append(OrderedDict([("Скважина", rep.well), ("Дата", rep.date), ("Вид", kind), ("Глубина, м", depth), ("Глубина а.о., м", ao(rep, depth)),
                                    ("Прибор", tool), ("Примечание", note), ("Файл", rep.file), ("Источник", source), ("Уверенность", conf), ("Основание", why)]))


KIND_TEMPLATE, KIND_STOP, KIND_FIELD, KIND_ART, KIND_DRILLED = ("доход шаблона", "остановка прибора", "текущий забой (промысловые данные)",
                                                                 "искусственный забой", "пробуренный забой")


def read_bottoms(rep: Report, blocks: List[wt.Block]) -> None:
    for b in blocks:
        if isinstance(b, wt.Para):
            for m in re.finditer(r"(?:максимальн\w*\s+)?доход\w*\s+(?:шаблон\w*|прибор\w*)\s+(?:[^.\d]{0,50}?\s)?(?:составляет|равен|—|–|-|:)?\s*[-–—]?\s*(" + NUM + r")\s*м", b.text, re.I):
                add_bottom(rep, KIND_TEMPLATE, fnum(m.group(1)), "текст", HIGH)
            m = re.match(r"\s*текущ\w*\s+забой\s+(" + NUM + r")\s+(" + NUM + r")\s*\(\s*доход\s+прибор", b.text, re.I)     # строка таблицы, ставшая текстом
            if m:
                add_bottom(rep, KIND_FIELD, fnum(m.group(1)), "текст", MID, "строка таблицы прочитана как текст")
                add_bottom(rep, KIND_TEMPLATE, fnum(m.group(2)), "текст", MID, "строка таблицы прочитана как текст")
            for m in re.finditer(r"остановк\w*\s+прибор\w*\s*([^\s]*(?:\s*№\s*\d+)?)[^.]{0,40}?(?:на глубине|глубин\w*)\s*(" + NUM + r")\s*м", b.text, re.I):
                tool = re.search(r"(?:прибор\w*)\s+([\w\-]+\s*№\s*\d+)", b.text, re.I)
                note = ""
                loc = re.search(r"стоянка локатора муфт\s*(" + NUM + r")\s*м\s*\+\s*«?мертвая зона»?\s*(" + NUM + r")\s*м", b.text, re.I)
                if loc:
                    note = "стоянка локатора муфт %s м + «мёртвая зона» %s м" % (loc.group(1), loc.group(2))
                add_bottom(rep, KIND_STOP, fnum(m.group(2)), "текст", HIGH, tool=tool.group(1) if tool else "", note=note)
            for m in re.finditer(r"искусственн\w*\s+забо\w*\s*(" + NUM + r")\s*м", b.text, re.I):
                add_bottom(rep, KIND_ART, fnum(m.group(1)), "текст", MID, "по заявке/из текста отчёта")
            m = re.search(r"максимальн\w*\s+глубин\w*\s+прохождения\s+прибор\w*\s*[-–—]?\s*(" + NUM + r")\s*м", b.text, re.I)
            if m:
                add_bottom(rep, KIND_STOP, fnum(m.group(1)), "текст", HIGH)
            m = re.search(r"текущ\w*\s+забой\s+на\s+глубине\s*(" + NUM + r")\s*м\s*\(\s*стоянк\w*[^)]*\)\s*\+\s*(" + NUM + r")\s*м\s*\(\s*[«\"]?\s*м[её]ртв\w*\s+зон\w*", b.text, re.I)
            if m:           # «Текущий забой на глубине 799.8 м (стоянка) + 1.8 м («мертвая зона» прибора) = 801.6 м.» (отчёты 2021, графы ГИС в таблице нет)
                add_bottom(rep, KIND_STOP, fnum(m.group(1)), "текст", HIGH, note="стоянка %s м + «мёртвая зона» %s м" % (m.group(1), m.group(2)))
        else:
            for i, r in enumerate(b.rows):
                cells = [c.text for c in r.cells if not c.vcont]
                if not cells:
                    continue
                label = low(cells[0])
                tail = cells[1:]
                if re.search(r"текущ\w*\s+забо", label):
                    for j, t in enumerate(tail):
                        v = nums(t)
                        if not v:
                            continue
                        if re.search(r"доход|шаблон", t, re.I):
                            add_bottom(rep, KIND_TEMPLATE, v[0], _src(b, i), HIGH)
                        elif j == 0:
                            add_bottom(rep, KIND_FIELD, v[0], _src(b, i), HIGH)
                        else:
                            add_bottom(rep, KIND_STOP if re.search(r"прибор", t, re.I) else KIND_TEMPLATE, v[0], _src(b, i), MID,
                                       "подпись у значения не написана: вид выбран по столбцу «данные ГИС»")
                elif re.match(r"забой\s*\(?иск", label) or re.match(r"искусственн", label):
                    v = nums(tail[0]) if tail else []
                    if v:
                        add_bottom(rep, KIND_ART, v[0], _src(b, i), HIGH)
                    for t in tail[1:]:
                        m = re.search(r"остановка прибора\s*[-–:]?\s*(" + NUM + r")", t, re.I)
                        if m:
                            add_bottom(rep, KIND_STOP, fnum(m.group(1)), _src(b, i), HIGH)
                elif re.match(r"(пробуренн\w*[/ ]*)?(искусственн\w*\s*)?забой$", label) or re.match(r"пробуренн", label):
                    vals = nums(tail[0].split("/")[0]) if tail else []
                    if vals:
                        add_bottom(rep, KIND_DRILLED, vals[0], _src(b, i), HIGH)
                    if "/" in cells[0] and len(tail) and "/" in tail[0]:
                        art = nums(tail[0].split("/")[1])
                        if art:
                            add_bottom(rep, KIND_ART, art[0], _src(b, i), MID, "из ячейки «пробуренный/искусственный»")
    kinds = {b["Вид"] for b in rep.bottoms}
    if not (kinds & {KIND_TEMPLATE, KIND_STOP}):
        rep.issue("warn", "no_template", "Доход шаблона / остановка прибора в отчёте не найдены", "")


# ------------------------------------------------------------------------------------------------ термобарика

def _pressure(text: str, header: str = "") -> Tuple[Optional[float], str]:
    """(значение, единица как написано). Единица — в ячейке, иначе в шапке."""
    v = nums(text)
    if not v:
        return None, ""
    for src in (text, header):
        m = re.search(r"мпа|кгс\s*/\s*см|атм|(?<![а-я])ат(?![а-я])|бар", low(src))
        if m:
            return v[0], m.group(0).replace(" ", "")
    return v[0], ""


def _p_to_kgs(value: Optional[float], unit: str) -> Tuple[Optional[float], str]:
    if value is None:
        return None, ""
    u = low(unit)
    for key, k in _UNITS_P:
        if u.startswith(key):
            why = "«атм» принято равным кгс/см² (значения в отчётах Касимовского ПХГ совпадают с кгс/см²)" if key == "атм" else ""
            return round(value * k, 3), why
    return value, "единица давления не написана: принято кгс/см²"


def unit_name(unit: str) -> str:
    return "кгс/см²" if low(unit).startswith("кгс") else unit


DEPTH_NOTES = (("кровля коллектора", r"кровл\w*\s*(?:пласт|коллект)"), ("подошва коллектора", r"подошв\w*\s*(?:пласт|коллект)"),
               ("покрышка", r"покрышк"), ("перемычка", r"перемычк"), ("остановка прибора", r"остановк\w*\s*прибор"),
               ("начало замера", r"начальн"), ("башмак НКТ", r"башмак"), ("забой", r"забо"), ("кровля коллектора", r"на кровлю"))


def depth_note(text: str) -> Tuple[str, str]:
    s = low(text)
    for kind, rx in DEPTH_NOTES:
        if re.search(rx, s):
            return kind, text
    return "", text


def add_thermo(rep: Report, depth: Optional[float], note_text: str, t: Optional[float], p: Optional[float], p_unit: str, source: str,
               conf: str = HIGH, why: str = "", t_unit: str = "°C") -> None:
    if depth is None or (t is None and p is None):
        return
    kind, _ = depth_note(note_text)
    pk, pwhy = _p_to_kgs(p, p_unit)
    if pwhy and conf == HIGH:
        conf = MID
    rep.thermo.append(OrderedDict([("Скважина", rep.well), ("Дата", rep.date), ("Глубина, м", depth), ("Глубина а.о., м", ao(rep, depth)),
                                   ("Пометка к глубине", kind), ("Пометка (как в отчёте)", re.sub(r"^\s*" + NUM + r"\s*(м)?\s*", "", note_text).strip()),
                                   ("Температура, °C", t), ("Давление (как в отчёте)", p), ("Единица давления", unit_name(p_unit)), ("Давление, кгс/см²", pk),
                                   ("Файл", rep.file), ("Источник", source), ("Уверенность", conf), ("Основание", "; ".join(x for x in (why, pwhy) if x))]))


def read_thermo_table(rep: Report, tbl: wt.Table) -> bool:
    first = [low(r.cells[0].text) if r.cells else "" for r in tbl.rows]
    horizontal = any(re.match(r"температур|давлен", f) for f in first[1:])
    nh = header_rows(tbl)
    # вертикальная: столбцы «Глубина | Температура | Давление»
    hdr_all = low(" ".join(c.text for r in tbl.rows[:max(nh, 1)] for c in r.cells))
    if not horizontal and "глубин" in hdr_all and "температур" in hdr_all and "давлен" in hdr_all:
        rowsn = 0
        for i in range(nh, len(tbl.rows)):
            r = tbl.rows[i]
            by: Dict[str, str] = {}
            for c in r.cells:
                lab = low(hdr_label(tbl, nh, c.xc))
                key = "d" if "глубин" in lab else ("t" if "температур" in lab else ("p" if "давлен" in lab else ""))
                if key and key not in by:
                    by[key] = (c.text, hdr_label(tbl, nh, c.xc))
            if "d" not in by:
                continue
            dtext = by["d"][0]
            dv = nums(dtext)
            if not dv:
                continue
            tv = nums(by.get("t", ("", ""))[0])
            pv, pu = _pressure(*by["p"]) if "p" in by else (None, "")
            add_thermo(rep, dv[0], dtext, tv[0] if tv else None, pv, pu, _src(tbl, i))
            rowsn += 1
        return rowsn > 0
    # горизонтальная: строки «температура», «давление», глубины — в шапке
    trow = next((i for i, f in enumerate(first) if f.startswith("температур")), None)
    prow = next((i for i, f in enumerate(first) if f.startswith("давлен")), None)
    if trow is None and prow is None:
        return False
    first_row = min(x for x in (trow, prow) if x is not None)
    rowsn = 0
    for c in tbl.rows[trow if trow is not None else prow].cells[1:]:
        lab = re.sub(r"^глубина\s*/\s*", "", hdr_label(tbl, first_row, c.xc))
        lab = re.sub(r"(\d{2,4})[.,](\d)\.0(?=\s*м)", r"\1.\2", lab)      # опечатка «820,6.0м» = 820.6 м
        dv = [x for x in re.findall(r"(" + NUM + r")\s*м\b", lab)]
        if not dv:                                            # «500.0 (верхняя граница…)» — число без «м», единица в шапке «Глубина, м»
            m0 = re.search(r"(?<![\w.,])(" + NUM + r")\b(?!\s*[°%])", re.sub(r"^.*?глубина,?\s*м\s*/?", "", lab, flags=re.I | re.S) or lab)
            dv = [m0.group(1)] if m0 and fnum(m0.group(1)) is not None and fnum(m0.group(1)) >= 1 else []
        if not dv:
            continue
        t = p = None
        pu = ""
        if trow is not None:
            for cc in tbl.rows[trow].cells[1:]:
                if abs(cc.xc - c.xc) < 2:
                    tv = nums(cc.text)
                    t = tv[0] if tv else None
        if prow is not None:
            for cc in tbl.rows[prow].cells[1:]:
                if abs(cc.xc - c.xc) < 2:
                    p, pu = _pressure(cc.text, tbl.rows[prow].cells[0].text)
        add_thermo(rep, fnum(dv[-1]), lab, t, p, pu, _src(tbl, trow if trow is not None else prow))
        rowsn += 1
    return rowsn > 0


_THERMO_HEAD = re.compile(r"глубина,?\s*м\s+температура[^\d]*давление", re.I)
_THERMO_ROW = re.compile(r"^\s*(" + NUM + r")\s+(?:([^\d].*?)\s+)?(" + NUM + r")\s+(" + NUM + r")\s*$")


def read_thermo_lines(rep: Report, blocks: List[wt.Block]) -> None:
    """Таблица «глубина | температура | давление», прочитанная построчно как текст (без линий в PDF, абзацы OCR): «414.6 кровля пласта 18.9 30.0»."""
    inside = False
    have = [t["Глубина, м"] for t in rep.thermo]
    p_unit = "кгс/см2"
    for n, b in enumerate(blocks):
        if not isinstance(b, wt.Para):
            inside = False
            continue
        for line in b.text.split("\n"):       # заголовок и строки таблицы PDF/OCR часто в одном абзаце
            if _THERMO_HEAD.search(line):
                inside = True
                unit = re.search(r"давление[^\n]*?(кгс\s*/\s*см\s*[2²]?|мпа|атм)", line, re.I)
                p_unit = unit.group(1) if unit else "кгс/см2"
                continue
            if not inside:
                continue
            m = _THERMO_ROW.match(line)
            if not m:
                inside = False
                continue
            d = fnum(m.group(1))
            if d is not None and not any(abs(d - h) < 0.05 for h in have):
                add_thermo(rep, d, "%g м %s" % (d, m.group(2) or ""), fnum(m.group(3)), fnum(m.group(4)), p_unit, "абзац %d" % (n + 1), MID,
                           "строка таблицы прочитана как текст: порядок столбцов глубина, температура, давление по заголовку")
                have.append(d)


def read_thermo_text(rep: Report, blocks: List[wt.Block]) -> None:
    have = [t["Глубина, м"] for t in rep.thermo]
    for b in blocks:
        text = b.text if isinstance(b, wt.Para) else ""
        if not text or not re.search(r"температур", text, re.I) or not re.search(r"глубин", text, re.I):
            continue
        segs = re.split(r"(?=на\s+глубине\s+" + NUM + r"\s*м)", text, flags=re.I)
        for seg in segs:
            m = re.match(r"на\s+глубине\s+(" + NUM + r")\s*м", seg, re.I)
            if not m:
                continue
            d = fnum(m.group(1))
            tm = re.search(r"(" + NUM + r")\s*°\s*[CС]", seg)
            pm = re.search(r"давлени\w*\s*[-–:]?\s*(" + NUM + r")\s*(мпа|кгс\s*/\s*см\s*[2²]?|атм|ат\b)", seg, re.I)
            if d is None or (tm is None and pm is None) or any(abs(d - h) < 0.05 for h in have):
                continue
            tail = seg[m.end():]
            add_thermo(rep, d, "%g м %s" % (d, tail[:80]), fnum(tm.group(1)) if tm else None, fnum(pm.group(1)) if pm else None,
                       pm.group(2) if pm else "", "текст", MID, "из текста отчёта (таблицы с этой глубиной нет)")
            have.append(d)


def read_pl_temp(rep: Report, blocks: List[wt.Block]) -> None:
    """«Пластовая температура (кровля пласта на глубине 761.6 м) | 23.1 °С» — температура без давления."""
    for k, v, s in rep.kv:
        if re.search(r"пластов\w*\s+температур", low(k)):
            d = re.search(r"глубин\w*\s*(" + NUM + r")", k)
            t = nums(v)
            if d and t and not any(abs(h["Глубина, м"] - fnum(d.group(1))) < 0.05 for h in rep.thermo):
                add_thermo(rep, fnum(d.group(1)), "%s м %s" % (d.group(1), k), t[0], None, "", s, MID, "пластовая температура из таблицы промысловых данных")


# ------------------------------------------------------------------------------------------------ заполнение ствола

FILL_WORDS = (("газ", r"\bгаз(?!он)"), ("вода", r"\bвод"), ("нефть", r"нефт"), ("жидкость", r"жидк"), ("осадок", r"осад|шлам"), ("газ+жидкость", r"гжс|газожидк"))


def fill_kind(text: str) -> str:
    s = low(text)
    if re.search(r"газожидк|гжс", s):
        return "газ+жидкость"
    for kind, rx in FILL_WORDS:
        if re.search(rx, s):
            return kind
    return ""


def _fill_rec(rep: Report, tbl: wt.Table, i: int, typ: str, interval: str, dens_text: str) -> bool:
    iv, dens = nums(interval), nums(dens_text)
    if len(iv) < 2:
        return False                                  # «-»: такого заполнения в стволе нет
    rep.filling.append(OrderedDict([
        ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", ""), ("От, м", iv[0]), ("До, м", iv[1]),
        ("Плотность от, г/см³", min(dens) if dens else None), ("Плотность до, г/см³", max(dens) if dens else None),
        ("Заполнение (как в отчёте)", typ), ("Заполнение", fill_kind(typ)), ("Уровень жидкости, м", None), ("Уровень (как в отчёте)", ""),
        ("Откуда", "таблица заполнения ствола (показатели)"), ("Файл", rep.file), ("Источник", _src(tbl, i)), ("Уверенность", HIGH), ("Основание", "")]))
    return True


def read_filling_indicators(rep: Report, tbl: wt.Table) -> bool:
    """«Показатели | Интервал, м | Плотность, г/см3»: типы заполнения списком в одной ячейке (Word) или по строке на тип «- газ» (OCR)."""
    n = 0
    for i, r in enumerate(tbl.rows):
        cells = r.cells
        if len(cells) < 3 or low(cells[0].text).startswith("показател"):
            continue
        lines = [clean_line for clean_line in (x.strip(" -–—\t") for x in cells[0].text.split("\n")) if clean_line]
        iv_lines = [x.strip() for x in cells[1].text.split("\n") if x.strip()]
        d_lines = [x.strip() for x in cells[2].text.split("\n") if x.strip()]
        if len(lines) > 1 and low(lines[0]).startswith("заполнение"):
            types = lines[1:]
            if len(iv_lines) != len(types):                # прочерком пропущена строка «разгазированная жидкость»: интервалы идут подряд без неё
                types = [t for t in types if not low(t).startswith("разгаз")]
                if len(iv_lines) != len(types):
                    iv_lines = [x for x in iv_lines if len(nums(x)) >= 2]
                    d_lines = [x for x in d_lines if nums(x)]
            if len(iv_lines) == len(types):
                for k, typ in enumerate(types):
                    n += _fill_rec(rep, tbl, i, typ, iv_lines[k], d_lines[k] if len(d_lines) == len(types) else "")
        elif len(lines) == 1 and fill_kind(lines[0]) and not low(lines[0]).startswith("заполнение"):
            n += _fill_rec(rep, tbl, i, lines[0], cells[1].text, cells[2].text)
    return n > 0


def _value_row(row: wt.TRow) -> bool:
    """Строка значений: в какой-нибудь ячейке первая строка — число или интервал («0-780,2» над «с гл. 780,2»). Шапка такой не бывает."""
    return any(re.fullmatch(NUM + r"(?:\s*[-–—]\s*" + NUM + r")?", c.text.strip().split("\n")[0].strip()) for c in row.cells if c.text.strip())


def read_filling_table(rep: Report, tbl: wt.Table) -> bool:
    nh = header_rows(tbl)
    while nh > 1 and _value_row(tbl.rows[nh - 1]):
        nh -= 1                                   # многострочные ячейки значений header_rows принимает за шапку
    n = 0
    if tbl.rows and tbl.rows[0].cells and low(tbl.rows[0].cells[0].text).startswith("показател") and not re.search(r"тип|режим", low(" ".join(c.text for c in tbl.rows[0].cells))):
        return read_filling_indicators(rep, tbl)
    for i in range(nh, len(tbl.rows)):
        r = tbl.rows[i]
        by: Dict[str, str] = {}
        for c in r.cells:
            lab = low(hdr_label(tbl, nh, c.xc))
            for key, rx in (("mode", r"режим"), ("interval", r"интервал"), ("dens", r"плотност"), ("type", r"тип заполнен|заполнен"), ("level", r"уровень")):
                if re.search(rx, lab) and key not in by:
                    by[key] = c.text
                    break
        if not by.get("type") and not by.get("interval"):
            continue
        t_lines = [x.strip() for x in by.get("type", "").split("\n") if x.strip()]
        i_lines = [x.strip() for x in by.get("interval", "").split("\n") if x.strip()]
        if len(t_lines) > 1 and len(t_lines) == len(i_lines):       # «газ / уплотненный осадок» и «0-780,2 / с гл. 780,2»: по записи на строку ячейки
            d_lines = [x.strip() for x in by.get("dens", "").split("\n") if x.strip()]
            lv = nums(by.get("level", ""))
            for k, (typ, ivt) in enumerate(zip(t_lines, i_lines)):
                iv = nums(ivt)
                dens = nums(d_lines[k]) if len(d_lines) == len(t_lines) else []
                rep.filling.append(OrderedDict([
                    ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", by.get("mode", "")), ("От, м", iv[0] if iv else None),
                    ("До, м", iv[1] if len(iv) > 1 else None), ("Плотность от, г/см³", min(dens) if dens else None), ("Плотность до, г/см³", max(dens) if dens else None),
                    ("Заполнение (как в отчёте)", typ), ("Заполнение", fill_kind(typ)),
                    ("Уровень жидкости, м", lv[0] if lv and k == 0 else None), ("Уровень (как в отчёте)", re.sub(r"\s+", " ", by.get("level", "")).strip() if k == 0 else ""),
                    ("Откуда", "таблица фазового заполнения"), ("Файл", rep.file), ("Источник", _src(tbl, i)), ("Уверенность", HIGH),
                    ("Основание", "строка %d из %d в ячейке «%s»" % (k + 1, len(t_lines), ivt))]))
                n += 1
            continue
        iv = nums(by.get("interval", ""))
        dens = nums(by.get("dens", ""))
        lv = nums(by.get("level", ""))
        rep.filling.append(OrderedDict([
            ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", by.get("mode", "")), ("От, м", iv[0] if len(iv) > 1 else None),
            ("До, м", iv[1] if len(iv) > 1 else None), ("Плотность от, г/см³", min(dens) if dens else None), ("Плотность до, г/см³", max(dens) if dens else None),
            ("Заполнение (как в отчёте)", by.get("type", "")), ("Заполнение", fill_kind(by.get("type", ""))),
            ("Уровень жидкости, м", lv[0] if lv else None), ("Уровень (как в отчёте)", by.get("level", "")), ("Откуда", "таблица фазового заполнения"),
            ("Файл", rep.file), ("Источник", _src(tbl, i)), ("Уверенность", HIGH), ("Основание", "")]))
        n += 1
    return n > 0


_RPL_EQ = re.compile(r"р\s*пл\s*[=:]\s*(" + NUM + r")\s*(мпа|кгс\s*/\s*см\S*|атм|ат(?![а-я]))?(?:\s*\(([^)]*)\))?", re.I)
_RPL_WORDS = re.compile(r"пластовое\s+давление[^\d\n]{0,40}?(" + NUM + r")\s*(мпа|кгс\s*/\s*см\S*|атм|ат(?![а-я]))", re.I)


def _add_rpl(rep: Report, p: float, unit: str, date_text: str, raw: str, source: str, conf: str = HIGH, extra: str = "") -> None:
    unit = re.sub(r"\s+", "", unit or "")
    pk, why = _p_to_kgs(p, unit)
    dm = pdate(date_text or "")
    if any(abs((x["Давление (как в отчёте)"] or 0) - p) < 1e-9 and x["Дата замера"] == dm for x in rep.rpl):
        return                                   # то же значение из условий и из промысловых данных
    rep.rpl.append(OrderedDict([("Скважина", rep.well), ("Дата отчёта", rep.date), ("Дата замера", dm), ("Давление (как в отчёте)", p), ("Единица давления", unit_name(unit)),
                                ("Давление, кгс/см²", pk), ("Как в отчёте", raw[:120]), ("Файл", rep.file), ("Источник", source), ("Уверенность", conf),
                                ("Основание", "; ".join(x for x in ("глубина приведения не указана: давление нужно привести к расчётной глубине", why, extra) if x))]))


def read_rpl(rep: Report, blocks: List[wt.Block]) -> None:
    """Пластовое давление одной величиной: «Рпл=80,3 (от 19.06.2026 г)» в условиях исследований и «Пластовое давление | 91.48 атм» в промысловых данных."""
    for b in blocks:
        if isinstance(b, wt.Table):
            for i, r in enumerate(b.rows):
                text = " ".join(c.text for c in r.cells)
                m = _RPL_EQ.search(text)
                if m:
                    unit = m.group(2) or ("кгс/см²" if "кгс" in low(text) else ("ат" if re.search(r"(?<![а-я])ат(?![а-я])", low(text)) else ""))
                    tail = text[m.start():m.start() + 160]
                    dm = re.search(r"\((?:[^)]*?)(" + _DATE.pattern + r")", tail)
                    _add_rpl(rep, fnum(m.group(1)), unit, dm.group(1) if dm else "", text.replace("\n", " "), _src(b, i))
                    continue
                if len(r.cells) >= 2 and re.match(r"пластовое давление", low(r.cells[0].text)):
                    mv = re.search(r"(" + NUM + r")\s*(мпа|кгс\s*/\s*см\S*|атм|ат(?![а-я]))?", r.cells[1].text, re.I)
                    if mv:
                        _add_rpl(rep, fnum(mv.group(1)), mv.group(2) or "", "", r.cells[0].text + ": " + r.cells[1].text, _src(b, i))
        elif isinstance(b, wt.Para):
            m = _RPL_WORDS.search(b.text)
            if m:
                _add_rpl(rep, fnum(m.group(1)), m.group(2), "", b.text.replace("\n", " "), "абзац", MID, "значение из текста отчёта")


def read_filling_text(rep: Report, blocks: List[wt.Block]) -> None:
    """Заполнение из промысловых данных (ячейки «Заполнение скважины / Ствол заполнен») и из текста («Скважина заполнена жидкостью»)."""
    have_table = any(f["Откуда"].startswith("таблица") for f in rep.filling)
    has_ind = any(f["Откуда"].startswith("таблица заполнения ствола (показатели)") for f in rep.filling)
    for k, v, s in rep.kv:
        if has_ind and low(k).startswith("заполнение ствола"):
            continue                                          # то же самое из таблицы «Показатели» уже разобрано по интервалам и плотностям
        if re.search(r"заполнени\w*\s+(скважин|ствол)|ствол\w*\s+скважин\w*\s+заполнен|заполнен\w*\s+ствол", low(k)) and v.strip(" -/|"):
            rep.filling.append(OrderedDict([
                ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", ""), ("От, м", rep.study_from), ("До, м", rep.study_to),
                ("Плотность от, г/см³", None), ("Плотность до, г/см³", None), ("Заполнение (как в отчёте)", v), ("Заполнение", fill_kind(v)),
                ("Уровень жидкости, м", None), ("Уровень (как в отчёте)", ""), ("Откуда", "промысловые данные"), ("Файл", rep.file), ("Источник", s),
                ("Уверенность", HIGH if not have_table else MID, ), ("Основание", "" if not have_table else "по заявке заказчика; по ГИС см. таблицу заполнения")]))
        m = re.search(r"уровень жидкости.*?\(по данным начальника партии\)", k, re.I)
        if m:
            lv = nums(v)
            if lv:
                rep.filling.append(OrderedDict([
                    ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", ""), ("От, м", None), ("До, м", None), ("Плотность от, г/см³", None),
                    ("Плотность до, г/см³", None), ("Заполнение (как в отчёте)", ""), ("Заполнение", ""), ("Уровень жидкости, м", lv[0]),
                    ("Уровень (как в отчёте)", v), ("Откуда", "данные начальника партии"), ("Файл", rep.file), ("Источник", s), ("Уверенность", MID),
                    ("Основание", "уровень со слов начальника партии, не по ГИС")]))
    if have_table:
        return
    for b in blocks:
        if isinstance(b, wt.Para):
            m = re.search(r"скважин\w*\s+заполнен\w*\s+([а-яё]+)", b.text, re.I)
            if m:
                rep.filling.append(OrderedDict([
                    ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", ""), ("От, м", rep.study_from), ("До, м", rep.study_to),
                    ("Плотность от, г/см³", None), ("Плотность до, г/см³", None), ("Заполнение (как в отчёте)", m.group(0)), ("Заполнение", fill_kind(m.group(1))),
                    ("Уровень жидкости, м", None), ("Уровень (как в отчёте)", ""), ("Откуда", "текст (барометрия)"), ("Файл", rep.file), ("Источник", "текст"),
                    ("Уверенность", MID), ("Основание", "из описания барометрии; плотности и интервала в тексте нет")]))
            m = re.search(r"уровень\s+жидкости\s+в\s+интервале\s+исследования\s+не\s+отбивается", b.text, re.I)
            if m:
                rep.filling.append(OrderedDict([
                    ("Скважина", rep.well), ("Дата", rep.date), ("Режим исследования", ""), ("От, м", rep.study_from), ("До, м", rep.study_to),
                    ("Плотность от, г/см³", None), ("Плотность до, г/см³", None), ("Заполнение (как в отчёте)", m.group(0)), ("Заполнение", ""),
                    ("Уровень жидкости, м", None), ("Уровень (как в отчёте)", "не отбивается"), ("Откуда", "текст"), ("Файл", rep.file), ("Источник", "текст"),
                    ("Уверенность", HIGH), ("Основание", "")]))


# ------------------------------------------------------------------------------------------------ пачки

PACK_RULES = ((gis.POKR, r"покрышк"), (gis.PERE, r"перемычк"), (gis.VERH, r"верхн"), (gis.NIZ, r"нижн"))


def load_mapping(path: str) -> Dict[str, str]:
    """Файл сопоставления заголовков пачек (Excel/CSV: «Заголовок в документе», «Пачка»; читается и лист «Заголовки пачек» выгрузки)."""
    if not path:
        return {}
    if path.lower().endswith((".csv", ".txt")):
        frame = pd.read_csv(path, sep=None, engine="python", dtype=str, encoding="utf-8-sig")
    else:
        sheets = pd.read_excel(path, sheet_name=None, dtype=str)
        frame = sheets.get("Заголовки пачек")
        if frame is None:
            frame = next(iter(sheets.values()))
    frame.columns = [str(c).strip() for c in frame.columns]
    out = {}
    for _, r in frame.fillna("").iterrows():
        key = low(str(r.get("Заголовок в документе", "")))
        if key:
            out[key] = str(r.get("Пачка", "")).strip()
    return out


def classify_pack(title: str, mapping: Optional[Dict[str, str]] = None) -> Tuple[str, str, str]:
    """Заголовок пачки → (пачка, источник, основание). Подсказка: файл сопоставления сильнее правила по словам."""
    key = low(title)
    if mapping and key in mapping:
        return mapping[key], "файл сопоставления", ""
    for pack, rx in PACK_RULES:
        if re.search(rx, key):
            return pack, "по слову в заголовке", "слово «%s» в заголовке" % re.search(rx, key).group(0)
    return "", "не определена", "в заголовке нет слов «покрышка / перемычка / верхняя / нижняя»: укажите пачку в файле сопоставления"


def horizon_of(title: str) -> str:
    m = re.search(r"\(([A-Za-z][A-Za-z0-9]*)\)", title)
    if m:
        return m.group(1)
    m = re.search(r"горизонт\w*\s+([А-ЯЁA-Z][\w\-]+)", title)
    return m.group(1) if m else ""


# ------------------------------------------------------------------------------------------------ интервалы по пачкам

_FRAC_UNIT = re.compile(r"д\.?\s*е(?:д)?\b|доли\s+ед", re.I)


def _is_frac(label: str) -> bool:
    """Заголовок столбца с единицей «д.е.» / «д.ед.»: значения уже в долях единицы, на 100 не делить."""
    return bool(_FRAC_UNIT.search(label or ""))


def _clay(*texts: str) -> bool:
    """Заглинизированный пропласток (не коллектор, газа нет): слово в ячейке Кг, насыщения или литологии."""
    return bool(re.search(r"заглинизир|глинист\w*\s+(?:пропласт|прослой|прослои|перемыч)", " ".join(t or "" for t in texts), re.I))


def _kg(text: str, frac: bool = False) -> Tuple[Optional[float], Optional[float], Optional[float], str]:
    """«50-55», «70», «<20%», «~20», «-» → (среднее, мин, макс, текст) в долях единицы. Текст — исходная запись, когда она не просто число.
    frac=True: столбец в долях единицы («д.е.»), числа берутся как есть."""
    s = text.translate(_MINUS).strip()
    k = 1.0 if frac else 100.0
    if not s or s in ("-", "—", "н/д"):
        return None, None, None, s
    clean = re.sub(r"\([^)]*\)|[*†‡]+", "", s).strip()      # сноска «0.45*» или пометка в скобках «0.60 (заглинизирован)»: число берётся, исходный текст сохраняется
    if clean and clean != s:
        v = _kg(clean, frac)
        if v[0] is not None:
            return v[0], v[1], v[2], s
    rng = re.fullmatch(r"~?\s*(\d+(?:[.,]\d+)?)\s*-\s*(\d+(?:[.,]\d+)?)\s*%?", s)
    if rng:
        a, b = fnum(rng.group(1)) / k, fnum(rng.group(2)) / k
        return round((a + b) / 2, 4), min(a, b), max(a, b), s
    one = re.fullmatch(r"(" + gis.KG_SIGN + r")?\s*(\d+(?:[.,]\d+)?)\s*%?", s, re.I)
    if one:
        v = fnum(one.group(2)) / k
        return v, v, v, s if one.group(1) else ""      # приписка («<», «~»): число для расчётов, исходный текст — для таблиц
    return None, None, None, s


def _gvk_from(text: str) -> Tuple[Optional[float], Optional[float]]:
    """«ГВК на гл. 803.7м (а.о-668.7м)» → (MD, а.о.)."""
    t = text.translate(_MINUS)
    m = re.search(r"ГВК(?:[^0-9\-]|(?<=[а-яёa-z])-(?=[а-яёa-z]))*(" + NUM + r")\s*м?", t, re.I)       # дефис внутри слова («пласта-коллектора») не минус
    md = fnum(m.group(1)) if m else None
    a = re.search(r"(?:а\.?\s*о\.?|абсолютн\w*\s*(?:глубин\w*|отметк\w*))\s*[:=]?\s*(-?\s*\d+(?:[.,]\d+)?)", t, re.I)      # «(а.о.- 654.2)»: пробел после минуса
    ab = fnum(a.group(1).replace(" ", "")) if a else None
    return md, ab


@dataclass
class Group:
    label: str
    x0: float
    x1: float
    date: Optional[dt.date]
    exact: bool
    base: bool = False
    text: str = ""


_DATE_ONLY = re.compile(r"\s*(?:\d{1,2}[./])?\d{1,2}[./]\d{4}\s*г?\.?\s*", re.I)


def _add_months(d: dt.date, n: int) -> dt.date:
    m = d.month - 1 + n
    return dt.date(d.year + m // 12, m % 12 + 1, 1)


def _repair_header_dates(groups: List[Group], rep: Report) -> None:
    """Даты столбцов-замеров слева направо возрастают. Повтор или убывание («04.2023, 10.2023, 04.2023») — опечатка шапки: дата сдвигается шагами по полгода,
    пока не станет больше предыдущей. Не трогаем, если после починки дата ушла бы дальше чем на 2 месяца за дату отчёта."""
    prev = None
    for g in groups:
        if g.date is None:
            continue
        if prev is not None and g.date <= prev:
            limit = _add_months(dt.date(rep.date.year, rep.date.month, 1), 2) if rep.date is not None else None
            fixed, step = g.date, "шаг 6 мес."
            if g.date < prev:                                 # «05.2025» после «10.2025»: опечатка в году, месяц замера (весна) верный — сдвиг на год, не на полгода (иначе весна станет осенью)
                same = g.date
                while same <= prev:
                    same = _add_months(same, 12)
                if limit is None or same <= limit:
                    fixed, step = same, "месяц замера сохранён, год сдвинут"
            while fixed <= prev:
                fixed = _add_months(fixed, 6)
            if limit is None or fixed <= limit:
                rep.issue("warn", "header_date_fixed", "Дата столбца-замера «%s»: %s не больше предыдущей (%s) — опечатка шапки, принята %s (%s), сверить по отчёту" % (
                    g.label[:30], g.date.strftime("%m.%Y"), prev.strftime("%m.%Y"), fixed.strftime("%m.%Y"), step), "шапка таблицы")
                g.date, g.exact = fixed, False
        prev = g.date
    # последний столбец позже месяца отчёта (отчёт от 30.03.2023, столбец «04.2023г»): такого замера на дату отчёта быть не может, это опечатка текущего замера;
    # трогаем только если такой столбец один (последний), а предыдущий не позже месяца отчёта
    dated = [g for g in groups if g.date is not None]
    if rep.date is not None and len(dated) >= 2:
        last, before = dated[-1], dated[-2]
        rep_first = dt.date(rep.date.year, rep.date.month, 1)
        if last.date > rep_first and before.date <= rep_first and not last.exact:
            rep.issue("warn", "header_date_fixed", "Дата столбца-замера «%s»: %s позже даты отчёта (%s) — опечатка шапки, принят месяц отчёта %s, сверить по отчёту" % (
                last.label[:30], last.date.strftime("%m.%Y"), rep.date.strftime("%d.%m.%Y"), rep_first.strftime("%m.%Y")), "шапка таблицы")
            last.date = rep_first


def _groups(tbl: wt.Table, nhdr: int, rep: Report) -> List[Group]:
    """Столбцы-замеры: ячейки шапки с датой («РИГИС от 10.2026г», «ГИС-контроль от 19.11.2020 г.»). Слева от них — столбцы коллектора (Кп)."""
    found: List[Group] = []
    for r in tbl.rows[:nhdr]:
        for c in r.cells:
            if c.vcont or not c.text:
                continue
            t = c.text
            if not re.search(r"\bот(?![а-яё])", t, re.I) and not _DATE_ONLY.fullmatch(t.translate(_MINUS)):   # «от31.10.2025г»: OCR склеил слово с датой
                continue                                          # «10.2022г» без «от»: ячейка только с датой — тоже столбец-замер
            d = pdate(t)
            if d is not None:
                found.append(Group(t, c.x0, c.x1, d, True, text=t))
                continue
            mm = _MONTH.search(t)
            if mm:
                try:
                    found.append(Group(t, c.x0, c.x1, dt.date(int(mm.group(2)), int(mm.group(1)), 1), False, text=t))
                except ValueError:
                    pass
    uniq: List[Group] = []
    for g in sorted(found, key=lambda g: g.x0):
        if not any(abs(g.x0 - u.x0) < 5 and abs(g.x1 - u.x1) < 5 for u in uniq):
            uniq.append(g)
    _repair_header_dates(uniq, rep)
    out: List[Group] = []
    if uniq and uniq[0].x0 - tbl.x0 > 300:
        out.append(Group("коллектор", tbl.x0, uniq[0].x0, None, False, base=True))
    out += uniq
    if not uniq:
        out = [Group("замер отчёта", tbl.x0, tbl.x1, rep.date, True)]
    return out


def _leaf(tbl: wt.Table, nhdr: int, c: wt.Cell) -> str:
    lab = low(hdr_label(tbl, nhdr, c.xc))
    for key, rx in (("sat", r"насыщен"), ("lith", r"литолог"), ("kp", r"пористост|\bк[пn]\b"), ("kg", r"(?<![а-яa-z])[кk]\s*[гrg]"), ("iv", r"интервал"), ("h", r"н\s*общ|мощност|толщин"), ("hg", r"\bнг\b")):
        if re.search(rx, lab):
            return key
    return ""


_KG_TOKEN = re.compile(r"^\s*[<>≤≥~≈]?\s*\d{1,3}(?:[.,]\d+)?\s*%?\s*$")
_DEPTH_TOKEN = re.compile(r"^\s*\d{2,4}[.,]\d{1,2}\s*$")


_POROSITY_HDR = re.compile(r"пористост|\bк[пn]\b", re.I)


def _group_has_porosity(tbl: wt.Table, nhdr: int, g: Group) -> bool:
    """В шапке замера есть столбец пористости («Кп, %», «Пористость»): она относится к интервалу исследования, а не к Нг и не к Кг."""
    return any(not c.vcont and g.x0 - 3 <= c.xc <= g.x1 + 3 and _POROSITY_HDR.search(c.text) and not re.search(r"\bот\b", c.text, re.I)
               for r in tbl.rows[:nhdr] for c in r.cells)


def _span_frac(tbl: wt.Table, nhdr: int, x0: float, x1: float) -> bool:
    """В шапке над столбцами x0..x1 есть единица «д.е.»: Кп и Кг этих столбцов даны в долях единицы."""
    return any(not c.vcont and _is_frac(c.text) and x0 - 3 <= c.xc <= x1 + 3 for r in tbl.rows[:nhdr] for c in r.cells)


BASE_TOL = 0.35


def _in_base(v: float, base_rows: list) -> bool:
    return any(br["from"] - BASE_TOL <= v <= br["to"] + BASE_TOL for br in base_rows)         # интервал замера может выходить за интервал коллектора на десятые доли метра


def _row_base(row: wt.TRow, base_rows: list) -> list:
    """Интервал коллектора строки: из столбцов коллектора, а если шапка их не отделила (OCR) — две первые ячейки-глубины строки."""
    if base_rows:
        return base_rows
    toks = [c.text.strip() for c in row.cells if not c.vcont and not c.dup and c.text.strip()]
    if len(toks) >= 4 and _DEPTH_TOKEN.match(toks[0]) and _DEPTH_TOKEN.match(toks[1]) and fnum(toks[0]) < fnum(toks[1]):
        return [{"from": fnum(toks[0]), "to": fnum(toks[1])}]
    return []


def _geometry_broken(row_recs: list, base_rows: list) -> bool:
    """Столбцы шапки не сошлись с ячейками строки: «Кг» похож на глубину или интервал замера вне интервала коллектора."""
    if not base_rows:
        return False
    for _gi, _g, ivn, rec in row_recs:
        kg = (rec.get("kg") or "").strip()
        if _DEPTH_TOKEN.match(kg) and fnum(kg) is not None and fnum(kg) > 100:
            return True
        if not (_in_base(ivn[0], base_rows) and _in_base(ivn[1], base_rows)):
            return True
    return False


def _seq_epochs(row: wt.TRow, n_groups: int, base_rows: list, por_groups: Optional[set] = None):
    """Строка данных по порядку ячеек: [от, до (коллектор), Кп] и для каждого замера [от, до, (пористость,) Кг]; Кг, потерянный OCR, остаётся пустым.
    Пористость идёт сразу после интервала замера, только если в шапке замера есть её столбец (por_groups).
    Возвращает [(номер замера, [от, до], {"kg": …})] или None, если порядок не угадывается."""
    toks = [c.text.strip() for c in row.cells if not c.vcont and not c.dup and c.text.strip()]
    if len(toks) < 4 or fnum(toks[0]) is None or fnum(toks[1]) is None:
        return None
    lo, hi = fnum(toks[0]), fnum(toks[1])
    near = lambda t: fnum(t) is not None and _DEPTH_TOKEN.match(t) is not None and lo - BASE_TOL <= fnum(t) <= hi + BASE_TOL
    pos = 2
    if pos < len(toks) and not near(toks[pos]):
        pos += 1                                       # Кп (или «-»)
    out = []
    for gi in range(n_groups):
        if pos + 1 < len(toks) and near(toks[pos]) and near(toks[pos + 1]):
            pair = [fnum(toks[pos]), fnum(toks[pos + 1])]
            pos += 2
            kg = ""
            por = ""
            if gi in (por_groups or ()) and pos < len(toks) and not (pos + 1 < len(toks) and near(toks[pos]) and near(toks[pos + 1])) \
                    and (_KG_TOKEN.match(toks[pos]) or toks[pos] == "-"):
                por = toks[pos]
                pos += 1
            if pos < len(toks) and not (pos + 1 < len(toks) and near(toks[pos]) and near(toks[pos + 1])) and (_KG_TOKEN.match(toks[pos]) or toks[pos] == "-"):
                kg = toks[pos]
                pos += 1
            out.append((gi, pair, {"kg": kg, "h": "", "sat": "", "lith": "", "kp": por, "hg": ""}))
    return out or None


def _vspan(tbl: wt.Table, i: int, g: "Group", base: Optional["Group"], nhdr: int) -> List[List[float]]:
    """Ячейка Кг/Нг строки i объединена по вертикали с ячейками ниже: интервалы (из столбца «Интервал») строк под ней, без самой строки i."""
    if base is None:
        return []
    key = next((c for c in tbl.rows[i].cells if g.x0 - 3 <= c.xc <= g.x1 + 3 and c.text.strip() and _leaf(tbl, nhdr, c) in ("kg", "hg")), None)
    if key is None:
        return []
    out: List[List[float]] = []
    j = i + 1
    while j < len(tbl.rows) and any(c.vcont and abs(c.x0 - key.x0) < 5 and abs(c.x1 - key.x1) < 5 for c in tbl.rows[j].cells):
        vals = [v for c in tbl.rows[j].cells if base.x0 - 3 <= c.xc <= base.x1 + 3 and not c.vcont and _leaf(tbl, nhdr, c) in ("iv", "") for v in nums(c.text)]
        if len(vals) >= 2:
            out.append(vals[:2])
        j += 1
    return out


def _once(cells: List[wt.Cell]) -> List[wt.Cell]:
    """Копии одной объединённой ячейки (после `wt.unmerge_table`) считаются один раз: остаётся первая."""
    seen: set = set()
    out: List[wt.Cell] = []
    for c in cells:
        if c.origin:
            if c.origin in seen:
                continue
            seen.add(c.origin)
        out.append(c)
    return out


UNMERGE = True            # False — прежнее чтение с объединёнными ячейками (только для сверки «до/после», tools/gis_unmerge_report.py)
_FOOT = re.compile(r"^[*†‡\s]+|[*†‡\s]+$")
_SUMMARY_ROW = re.compile(r"(?:^|\s)[НнHh]\s?[гg]?\s*=\s*\d|(?:^|\s)ГВК|полностью|^\s*\*|примечан", re.I)
_WORD_VALUE = re.compile(r"заглинизир|глинист\w*\s+(?:пропласт|прослой|прослои|перемыч)|вод[оа]насы[щшс]", re.I)
_HAS_VALUE = re.compile(r"\d|заглинизир|глинист\w*\s+(?:пропласт|прослой|прослои|перемыч)|вод[оа]насы[щшс]", re.I)


def read_intervals(rep: Report, tbl: wt.Table, nhdr: int, mapping: Optional[Dict[str, str]], title: str, section: str) -> int:
    if UNMERGE:
        tbl = wt.unmerge_table(tbl, nhdr)      # объединённые ячейки разъединены, значения продублированы: границы исследований определяются по столбцам
    wanted: Dict[tuple, str] = {}              # самопроверка: (строка, замер) → значения в столбцах замера; у каждого должен появиться интервал
    got: set = set()
    groups = _groups(tbl, nhdr, rep)
    base = next((g for g in groups if g.base), None)
    sgroups = [g for g in groups if not g.base]
    por_groups = {gi for gi, g in enumerate(sgroups) if _group_has_porosity(tbl, nhdr, g)}
    frac_groups = {gi for gi, g in enumerate(sgroups) if _span_frac(tbl, nhdr, g.x0, g.x1)}
    base_frac = base is not None and _span_frac(tbl, nhdr, base.x0, base.x1)
    tid = tbl.index + 1
    rep.tables.append({"Файл": rep.file, "Таблица": tid, "Тип": "интервалы насыщения", "Заголовок перед таблицей": title, "Раздел": section,
                       "Столбцы-замеры": "; ".join("%s%s" % (g.label[:40], "" if g.exact else " (только месяц)") for g in sgroups),
                       "Строк": len(tbl.rows) - nhdr})
    pack_title = ""
    pack_range: Optional[Tuple[float, float]] = None
    pack = ""
    n = 0
    cur_rows: Dict[int, List[dict]] = defaultdict(list)       # индекс замера -> строки текущей пачки
    base_rows: List[dict] = []

    def close_pack() -> None:
        nonlocal base_rows
        cur_rows.clear()
        base_rows = []

    def inb(g: Group, c: wt.Cell) -> bool:
        return g.x0 - 3 <= c.xc <= g.x1 + 3

    for i in range(nhdr, len(tbl.rows)):
        r = tbl.rows[i]
        texts = [c for c in r.cells if c.text.strip()]
        if not texts:
            continue
        if len(texts) >= 3 and [c.text.strip() for c in texts] == [str(k) for k in range(1, len(texts) + 1)]:
            continue                                                  # строка номеров столбцов «1 2 3 4 …»
        if len(texts) == 1 and r.width >= 0.8 * (tbl.x1 - tbl.x0) and not any(c.vcont for c in r.cells):    # остальные ячейки — продолжение объединённых сверху: строка данных, не заголовок
            t = texts[0].text
            if re.match(r"\s*(ГВК|водо)", t, re.I) and re.search(r"ГВК", t, re.I):
                md, ab = _gvk_from(t)
                cell = texts[0]
                narrow = (cell.x1 - cell.x0) < 0.8 * (tbl.x1 - tbl.x0)        # ГВК в ячейке под одним замером (пустые ячейки рядом растянули строку): это его ГВК, а не последнего
                g = (next((x for x in sgroups if inb(x, cell)), None) if narrow else None) or (sgroups[-1] if sgroups else None)
                named = classify_pack(t, mapping)[0]              # «ГВК по верхней песчаной пачке…» стоит после заголовка нижней: ГВК той пачки, что названа в строке
                gv_pack, gv_title = pack, pack_title
                if named and named != pack:
                    gv_pack = named
                    gv_title = next((p["Заголовок в документе"] for p in reversed(rep.packs) if p.get("_kind") == "heading" and p.get("Таблица") == tid and p.get("Пачка") == named), pack_title)
                if g is not None:
                    _add_gvk(rep, g, gv_pack, gv_title, md, ab, t, _src(tbl, i), MID,
                             "строка ГВК под одним замером: отнесена к нему" if narrow and g is not None and inb(g, cell) else "строка ГВК на всю ширину таблицы: отнесена к последнему замеру (текущему), а не ко всем столбцам")
                continue
            if re.match(r"\s*примечан", t, re.I):
                continue
            pack_title = t
            pack, src, why = classify_pack(t, mapping)
            m = re.search(r"\((" + NUM + r")\s*[-–]\s*(" + NUM + r")\s*м?\)", t)
            pack_range = (fnum(m.group(1)), fnum(m.group(2))) if m else None
            close_pack()
            rep.packs.append({"Файл": rep.file, "Скважина": rep.well, "Заголовок в документе": t, "Пачка": pack, "Горизонт": horizon_of(t), "Источник пачки": src,
                              "Основание": why, "Источник": _src(tbl, i), "Таблица": tid,
                              "Диапазон пачки от, м": pack_range[0] if pack_range else None, "Диапазон пачки до, м": pack_range[1] if pack_range else None,
                              "_kind": "heading"})
            continue
        if not pack_title:
            pack_title = title
            pack, _s, _w = classify_pack(title, mapping)
        # строки итогов: «Нг=13.7», «ГВК на гл. …», «Полностью газонасыщен»
        joined = " ".join(c.text for c in texts)
        if re.search(r"Нг\s*=|ГВК|полностью", joined, re.I) and not any(re.fullmatch(NUM, c.text.strip()) for c in texts):
            for g in sgroups:
                for c in _once([x for x in texts if inb(g, x)]):
                    t = c.text
                    if re.search(r"ГВК", t, re.I):
                        md, ab = _gvk_from(t)
                        named = classify_pack(t, mapping)[0]         # «ГВК по верхней песчаной пачке…» после заголовка нижней: ГВК названной пачки
                        gv_pack, gv_title = pack, pack_title
                        if named and named != pack:
                            gv_pack = named
                            gv_title = next((x["Заголовок в документе"] for x in reversed(rep.packs) if x.get("_kind") == "heading" and x.get("Таблица") == tid and x.get("Пачка") == named), pack_title)
                        _add_gvk(rep, g, gv_pack, gv_title, md, ab, t, _src(tbl, i), HIGH, "")
                    m = re.search(r"Нг\s*=\s*(" + NUM + r")", t, re.I)
                    if m:
                        _pack_summary(rep, g, pack, pack_title, "Нг по отчёту, м", fnum(m.group(1)), _src(tbl, i), tid)
                    if re.search(r"полностью\s+газонасыщ", t, re.I):
                        _pack_summary(rep, g, pack, pack_title, "Полностью газонасыщена", True, _src(tbl, i), tid)
            continue
        # строка данных
        if base is not None:
            vals = _once([c for c in r.cells if inb(base, c) and c.text.strip()])
            iv = [c for c in vals if _leaf(tbl, nhdr, c) in ("iv", "")]
            kpc = [c for c in vals if _leaf(tbl, nhdr, c) == "kp"]
            ivn = [v for c in iv for v in nums(c.text)]            # «775.0-777.1» в одной ячейке или две ячейки
            if len(ivn) >= 2:
                kp = _kg(kpc[0].text, base_frac)[0] if kpc else None
                base_rows.append({"from": ivn[0], "to": ivn[1], "kp": kp, "src": _src(tbl, i), "fresh": any(c.dup != "v" for c in iv)})
        def emit(gi, g, ivn, rec, extra_why="", cap_conf=False):
            nonlocal n
            frac = gi in frac_groups
            kg, kmin, kmax, ktext = _kg(rec["kg"], frac)
            h = fnum(rec["h"])
            hg = fnum(rec.get("hg", ""))
            por, _pmin, _pmax, _ptext = _kg(rec.get("kp", ""), frac)
            sat = rec["sat"]
            water = bool(_WATER_RX.search(sat) or _WATER_RX.search(rec["kg"] or ""))
            gas_text = bool(re.search(r"газонасыщ", sat or "", re.I)) and not _WATER_RX.search(sat or "")
            dash = kg is None and bool(re.fullmatch(r"[-–—]", ktext or "")) and not gas_text       # «-» при насыщении «Газонасыщ.»: Кг не определён, а не вода
            water_nokg = water and kg is None and not dash      # приписка «водонасыщен» вместо числа: интервал водонасыщенный, Кг остаётся как в отчёте (текстом); прочерк «-» тоже остаётся как в отчёте — ничего не подставляется (решение инженера)
            clay = _clay(rec["kg"], sat, rec["lith"])
            clay_nokg = clay and kg is None and not re.search(r"\d", rec["kg"] or "")       # заглинизированный пропласток без числа: интервал не теряется, Кг не подставляется
            if clay and not sat:
                sat = "заглинизирован"
            kp = None
            kp_why = ""
            for br in base_rows:
                if br["from"] - 0.05 <= ivn[0] and ivn[1] <= br["to"] + 0.05:
                    kp, kp_why = br["kp"], "Кп из интервала коллектора %g–%g (%s)" % (br["from"], br["to"], br["src"])
                    break
            por_val = por if por is not None else kp
            if por is None and kp is not None:
                kp_why = kp_why + " (взята как пористость)"
            conf, why = HIGH, ""
            if water_nokg:
                conf, why = MID, "в отчёте приписка «%s» вместо числа Кг: интервал водонасыщенный, Кг оставлен как в отчёте (текстом)" % (ktext or sat)
            elif dash:
                conf, why = MID, "Кг «-» в отчёте: оставлено как в отчёте, число не подставлено"
            elif clay_nokg:
                conf, why = MID, "заглинизированный пропласток (не коллектор): Кг в отчёте не числом, оставлено как в отчёте"
            elif ktext and kmin is not None and kmin != kmax:
                conf, why = MID, "Кг дан диапазоном: взято среднее; границы — в столбцах Кг мин/макс"
            elif ktext and kg is not None:
                conf, why = MID, "Кг с припиской «%s»: для расчётов взято число %g %%, исходный текст сохранён" % (ktext, kg * 100)
            elif kg is None and not water:
                conf, why = MID, "Кг не число («%s»)" % ktext
            if clay and not clay_nokg:
                why = "; ".join(x for x in (why, "в отчёте пометка «заглинизирован» (число Кг сохранено)") if x)
                conf = MID
            if extra_why:
                conf, why = MID, "; ".join(x for x in (extra_why, why) if x)
            rep.intervals.append(OrderedDict([
                ("Скважина", rep.well), ("Файл", rep.file), ("Таблица", tid), ("Источник", _src(tbl, i)), ("Столбец-замер", g.label), ("_g", gi),
                ("Дата замера", g.date), ("Дата точная", g.exact), ("Раздел таблицы", title), ("Заголовок пачки", pack_title), ("Пачка", pack),
                ("Горизонт", horizon_of(pack_title)), ("От, м", ivn[0]), ("До, м", ivn[1]), ("От а.о., м", ao(rep, ivn[0])), ("До а.о., м", ao(rep, ivn[1])),
                ("hi, м", round(ivn[1] - ivn[0], 3)), ("Нобщ по отчёту, м", h), ("Нг по отчёту, м", hg), ("Кг", kg), ("Кг мин", kmin), ("Кг макс", kmax),
                ("Кг (как в отчёте)", rec["kg"]), ("Пористость", por_val), ("Пористость (как в отчёте)", rec.get("kp", "")), ("Насыщение", sat), ("Литология", rec["lith"]), ("Водонасыщенный", water), ("Глубины", MD_BASIS),
                ("Уверенность", conf), ("Основание", "; ".join(x for x in (why, kp_why) if x))]))
            n += 1
        row_recs = []
        for gi, g in enumerate(sgroups):
            cells = _once([c for c in r.cells if inb(g, c) and c.text.strip()])
            if not cells:
                continue
            ivn, rec, extras = [], {"kg": "", "h": "", "sat": "", "lith": "", "kp": "", "hg": ""}, []
            fresh = any(c.dup != "v" for c in cells)             # все значения — повтор вертикально объединённых ячеек строки выше: нового исследования нет
            for c in cells:
                k = _leaf(tbl, nhdr, c)
                if not re.search(r"\d", c.text) and (_clay(c.text) or _WATER_RX.search(c.text)):      # слово в объединённой ячейке стоит над столбцами разных признаков: относится к замеру целиком
                    if _clay(c.text):
                        rec["kg"] = rec["kg"] or c.text
                    else:                                             # слово остаётся в Кг как в отчёте; признак «водонасыщенный» берётся из него
                        rec["kg"] = rec["kg"] or c.text
                        rec["sat"] = rec["sat"] or c.text
                    continue
                ctext = _FOOT.sub("", c.text)                      # «792.3*»: звёздочка — сноска («глубина остановки прибора»), глубина — число
                if k in ("iv", "") and len(ivn) < 2 and (fnum(ctext) is not None or re.fullmatch(r"\s*" + NUM + r"\s*[–—-]\s*" + NUM + r"\s*", ctext.translate(_MINUS))):
                    ivn.extend(nums(ctext)[:2 - len(ivn)] if fnum(ctext) is None else [fnum(ctext)])      # интервал одной ячейкой «784.8-788.4» или две ячейки
                elif k in rec:
                    rec[k] = c.text
            if len(ivn) < 2 and base_rows and (rec["kg"] or rec["hg"] or rec["sat"]) and base_rows[-1]["src"] == _src(tbl, i):
                ivn = [base_rows[-1]["from"], base_rows[-1]["to"]]   # в замере только Нг и Кг: интервал — из столбца «Интервал» этой строки
                fresh = fresh or base_rows[-1].get("fresh", True)
                if any(c.dup == "v" for c in cells):
                    rec["_span"] = 1                                 # ячейка Нг/Кг объединена по вертикали: значение относится ко всем строкам-интервалам под ней
                if not UNMERGE:                                      # прежнее чтение (для сверки «до/после»): интервалы строк под объединённой ячейкой берутся отсюда
                    extras = _vspan(tbl, i, g, base, nhdr)
                    if extras:
                        rec["_span"] = len(extras) + 1
            seq_nums = [c.text.strip() for c in _once(r.cells) if c.text.strip()]
            ints = [int(x) for t in seq_nums for x in re.findall(r"\d+", t)] if all(re.fullmatch(r"\d{1,2}(?:\s+\d{1,2})*", t) for t in seq_nums) else []
            numbering = len(ints) >= 3 and ints == sorted(set(ints))               # строка номеров столбцов «1 2 3 4 5» (с пропусками, склеенные OCR)
            numbering = numbering or len(set(seq_nums)) <= 1                         # одно и то же число на всю строку — итог (Нг), а не исследование
            if fresh and not numbering and not any(_SUMMARY_ROW.search(c.text) for c in cells) and any(_HAS_VALUE.search(c.text) for c in cells) and (
                    any(_WORD_VALUE.search(c.text) or re.match(r"\d{3,4}[.,]\d", _FOOT.sub("", c.text)) for c in cells) or any(b["src"] == _src(tbl, i) and b.get("fresh", True) for b in base_rows)):
                wanted[(i, gi)] = " | ".join(c.text.replace("\n", " ")[:20] for c in cells)[:80]
            if len(ivn) < 2 or not fresh:
                continue
            row_recs.append((gi, g, ivn, rec))
            row_recs.extend((gi, g, ex, dict(rec)) for ex in extras)
        for wide in _once([x for x in r.cells if not x.vcont and _clay(x.text) and not re.search(r"\d", x.text)]):      # одна объединённая ячейка «заглинизирован» на несколько замеров: непроницаемый прослой — строка в каждом замере под ней
            if not base_rows or base_rows[-1]["src"] != _src(tbl, i):
                continue
            copies = [x for x in r.cells if x.origin and x.origin == wide.origin] or [wide]
            for gi, g in enumerate(sgroups):
                if (any(inb(g, x) for x in copies) if wide.origin else (g.x0 >= wide.x0 - 3 and g.x1 <= wide.x1 + 3)) and not any(x[0] == gi for x in row_recs):
                    row_recs.append((gi, g, [base_rows[-1]["from"], base_rows[-1]["to"]],
                                     {"kg": "заглинизирован", "h": "", "sat": "", "lith": "", "kp": "", "hg": ""}))
        rb = _row_base(r, base_rows)
        if rb is base_rows and not any(b["src"] == _src(tbl, i) and b.get("fresh", True) for b in base_rows):
            rb = []                      # интервал коллектора в этой строке — продолжение ячейки выше: границы замера с ним не сверяются
        seq = _seq_epochs(r, len(sgroups), rb, por_groups) if (rb and not row_recs) or _geometry_broken(row_recs, rb) else None
        if seq is not None and row_recs and len(seq) < len(row_recs):
            seq = None                   # чтение «по порядку» нашло меньше замеров, чем столбцы шапки: ячейки по столбцам надёжнее, замер не теряется
        if seq is not None:
            row_recs = [(gi, sgroups[gi], ivn, rec) for gi, ivn, rec in seq]
        for gi, g, ivn, rec in row_recs:
            got.add((i, gi))
            emit(gi, g, ivn, rec, "ячейки строки прочитаны по порядку (столбцы шапки не сошлись с данными: OCR) — сверить с оригиналом" if seq is not None else (
                "значения Нг/Кг взяты из ячейки, объединённой по вертикали: каждой строке-интервалу они повторены" if rec.get("_span") else ""))
    _boundary_gvk(rep, sgroups, tid)
    _check_coverage(rep, tbl, tid, sgroups, wanted, got, n)
    return n


def _check_coverage(rep: Report, tbl: wt.Table, tid: int, sgroups: List[Group], wanted: Dict[tuple, str], got: set, n: int) -> None:
    """Самопроверка разбора: каждая ячейка исследования со значением (число, «водонасыщен», «заглинизирован») должна стать интервалом БД. Сверяется число
    «строка × исследование» в таблице с числом взятых интервалов; расхождение — предупреждение со списком пропущенных ячеек (в «Проверку»)."""
    lost = sorted(k for k in wanted if k not in got)
    rep.tables[-1].update({"Исследований в шапке": len(sgroups), "Ячеек со значениями": len(wanted), "Интервалов взято": n, "Не взято": len(lost)})
    for i, gi in lost[:20]:
        rep.issue("warn", "interval_cell_skipped", "Таблица %d, замер «%s»: в строке есть значения (%s), но интервал не определён — исследование не взято в БД, сверить с отчётом" % (
            tid, sgroups[gi].label[:30], wanted[(i, gi)]), _src(tbl, i))
    if len(lost) > 20:
        rep.issue("warn", "interval_cell_skipped", "Таблица %d: ещё %d ячеек исследований без интервала" % (tid, len(lost) - 20), "таблица %d" % tid)
    if sgroups and not got:
        return
    empty = [g.label[:30] for gi, g in enumerate(sgroups) if not any(k[1] == gi for k in got)]
    if empty and got and len(sgroups) > 1:
        rep.issue("warn", "study_without_intervals", "Таблица %d: у замеров %s нет ни одного интервала, хотя в шапке они есть — исследование пропущено?" % (tid, "; ".join(empty)), "таблица %d" % tid)


def read_simple_intervals(rep: Report, tbl: wt.Table, nhdr: int, mapping: Optional[Dict[str, str]], title: str, section: str) -> int:
    """Таблица одного замера: «Интервал, м | Мощность, м | Пористость | Газонасыщенность». Замер — по дате отчёта; пачка — по предложению перед таблицей
    («… в верхней песчаной пачке в интервале 784.8 – 796.0 м, Нг = 11.2 м»); если пачку оно не называет, её подберёт `resolve_packs` по глубине."""
    cols: Dict[str, int] = {}
    hdr_cells = [c for r in tbl.rows[:max(nhdr, 1)] for c in r.cells if c.text.strip()]
    for k, rx in (("iv", r"интервал|прослои|прослой"), ("h", r"мощност|\bнг\b"), ("kp", r"пористост"), ("kg", r"газонасыщенност|(?<![а-яa-z])[кk]\s*[гrg]")):
        cell = next((c for c in hdr_cells if re.search(rx, low(c.text))), None)
        if cell is not None:
            cols[k] = cell.xc
    if "iv" not in cols or "kg" not in cols:
        return 0
    frac_kp = any("д.е" in low(c.text) or "д. е" in low(c.text) for c in hdr_cells if re.search(r"пористост", low(c.text)))
    frac_kg = any("д.е" in low(c.text) or "д. е" in low(c.text) for c in hdr_cells if re.search(r"газонасыщенност|(?<![а-яa-z])[кk]\s*[гrg]", low(c.text)))
    pack, src, why = classify_pack(title, mapping)
    m_h = re.search(r"Нг\s*=\s*(" + NUM + r")", title)
    label = "замер отчёта"
    g = Group(label, tbl.x0, tbl.x1, rep.date, rep.date is not None)
    tid = tbl.index + 1
    rep.tables.append({"Файл": rep.file, "Таблица": tid, "Тип": "интервалы насыщения", "Заголовок перед таблицей": title, "Раздел": section, "Столбцы-замеры": label, "Строк": len(tbl.rows) - nhdr})
    rep.packs.append({"Файл": rep.file, "Скважина": rep.well, "Заголовок в документе": title, "Пачка": pack, "Горизонт": horizon_of(title), "Источник пачки": src, "Основание": why,
                      "Источник": _src(tbl, nhdr), "Таблица": tid, "Диапазон пачки от, м": None, "Диапазон пачки до, м": None, "_kind": "heading"})
    n = 0
    for i in range(nhdr, len(tbl.rows)):
        r = tbl.rows[i]
        cell = lambda k: next((c for c in r.cells if not c.vcont and abs(c.xc - cols[k]) < 450), None) if k in cols else None
        ivc = cell("iv")
        ivn = nums(ivc.text) if ivc is not None else []
        if len(ivn) < 2 or ivn[1] < ivn[0]:
            continue
        hc, kpc, kgc = cell("h"), cell("kp"), cell("kg")
        kg, kmin, kmax, ktext = _kg(kgc.text if kgc is not None else "", frac_kg)
        kp, _a, _b, _t = _kg(kpc.text if kpc is not None else "", frac_kp)
        sat = kgc.text if kgc is not None and _WATER_RX.search(kgc.text) else ""
        water = bool(sat)
        gas_text = bool(re.search(r"газонасыщ", " ".join(x.text for x in r.cells), re.I)) and not _WATER_RX.search(" ".join(x.text for x in r.cells))
        dash = kg is None and bool(re.fullmatch(r"[-–—]", ktext or "")) and not gas_text
        kg_cell = kgc.text if kgc is not None else ""
        clay = _clay(kg_cell)
        clay_nokg = clay and kg is None and not re.search(r"\d", kg_cell)
        if clay and not sat:
            sat = "заглинизирован"
        conf, why_row = HIGH, ""
        if dash:
            conf, why_row = MID, "Кг «-» в отчёте: оставлено как в отчёте, число не подставлено"
        elif clay_nokg:
            conf, why_row = MID, "заглинизированный пропласток (не коллектор): Кг в отчёте не числом, оставлено как в отчёте"
        elif ktext and kmin is not None and kmin != kmax:
            conf, why_row = MID, "Кг дан диапазоном: взято среднее; границы — в столбцах Кг мин/макс"
        elif ktext and kg is not None:
            conf, why_row = MID, "Кг с припиской «%s»: для расчётов взято число %g %%, исходный текст сохранён" % (ktext, kg * 100)
        elif kg is None and not water:
            conf, why_row = MID, "Кг не число («%s»)" % ktext
        rep.intervals.append(OrderedDict([
            ("Скважина", rep.well), ("Файл", rep.file), ("Таблица", tid), ("Источник", _src(tbl, i)), ("Столбец-замер", label), ("_g", 0),
            ("Дата замера", g.date), ("Дата точная", g.exact), ("Раздел таблицы", title), ("Заголовок пачки", title), ("Пачка", pack),
            ("Горизонт", horizon_of(title)), ("От, м", ivn[0]), ("До, м", ivn[1]), ("От а.о., м", ao(rep, ivn[0])), ("До а.о., м", ao(rep, ivn[1])),
            ("hi, м", round(ivn[1] - ivn[0], 3)), ("Нобщ по отчёту, м", fnum(hc.text) if hc is not None else None), ("Нг по отчёту, м", None), ("Кг", kg), ("Кг мин", kmin), ("Кг макс", kmax),
            ("Кг (как в отчёте)", kgc.text if kgc is not None else ""), ("Пористость", kp), ("Пористость (как в отчёте)", kpc.text if kpc is not None else ""), ("Насыщение", sat),
            ("Литология", ""), ("Водонасыщенный", water), ("Глубины", MD_BASIS), ("Уверенность", conf),
            ("Основание", "; ".join(x for x in (why_row, "таблица одного замера: дата и пачка взяты из отчёта и предложения перед таблицей") if x))]))
        n += 1
    if n and m_h and pack:
        _pack_summary(rep, g, pack, title, "Нг по отчёту, м", fnum(m_h.group(1)), _src(tbl, nhdr), tid)
    return n


_CLAUSE_SPLIT = re.compile(r",\s*(?=(?:а\s+)?(?:в|во)\s+(?:верхн|нижн)\w*)", re.I)
_SENT_SPLIT = re.compile(r"(?<=[а-яёa-z)%м])\.\s+(?=[А-ЯЁA-Z\-•\\])")
_RANGE = re.compile(r"(" + NUM + r")\s*[–—-]\s*(" + NUM + r")\s*м")


def read_interval_text(rep: Report, blocks: List[wt.Block]) -> int:
    """Интервалы пачки из предложений вида «Пласт-коллектор в верхней песчаной пачке … газонасыщен в интервале 784.8-796.0 м, Нг=11.2 м, Кг=45-85%» —
    для шаблонов, где таблицы интервалов нет. Только если таблицы дали ноль интервалов и отчёт не «ГИС при ЭПБ». Строка — вся пачка целиком (без разбивки по
    прослоям), уверенность средняя, основание «из текста»."""
    if rep.intervals or rep.kind or rep.date is None:
        return 0
    n = 0
    label = "замер отчёта"
    prev = ""
    for b in blocks:
        if not isinstance(b, wt.Para):
            continue
        ctx_gas = bool(re.search(r"скоплени\w+ газа|газонасыщ", prev, re.I)) and len(prev) < 200       # «Скопления газа отмечаются:» и список пачек ниже
        prev = b.text
        sentences = []
        for whole in _SENT_SPLIT.split(b.text.replace("\n", " ")):
            parts = _CLAUSE_SPLIT.split(whole)         # «… газонасыщен в верхней пачке в интервале A–B м, в нижней пачке в интервале C–D м»: по пачке на часть
            whole_low = low(whole)
            sentences += [(p, whole_low) for p in parts] if len(parts) > 1 else [(whole, whole_low)]
        for sent, whole_low in sentences:
            low_s = low(sent)
            if len(sentences) and sent is not None and whole_low != low_s:
                low_s_ctx = whole_low
            else:
                low_s_ctx = low_s
            named = "пачк" in low_s and re.search(r"верхн|нижн", low_s)
            if not named and not re.search(r"коллектор|горизонт", low_s):
                continue
            m = re.search(r"интервал\w*\s+((?:" + NUM + r"\s*[–—-]\s*" + NUM + r"\s*м\s*(?:и|,)?\s*)+)", sent)
            if not m:
                continue
            ranges = [(fnum(a), fnum(c2)) for a, c2 in _RANGE.findall(m.group(1))]
            water = bool(_WATER_RX.search(low_s)) and "газонасыщ" not in low_s_ctx if _WATER_RX.search(low_s_ctx) else False
            if re.search(r"не\s+(?:отмечает|выявлен|отмечен|выделяет)", low_s):
                continue                                   # «скоплений газа не отмечается»
            gas = "газонасыщ" in low_s_ctx or bool(re.search(r"скоплени\w+ газа[^.]{0,60}(?:отмечаются|выделяются)|(?:отмечаются|выделяются)[^.]{0,30}скоплени\w+ газа", low_s)) or (ctx_gas and not water and re.match(r"\s*[•\-\\–]", sent) is not None)
            if not ranges or not (water or gas):
                continue
            pack = ("Верхняя пачка" if re.search(r"верхн", low_s) else "Нижняя пачка") if named else ""      # пачка не названа: её подберёт resolve_packs по глубине
            para = b.text.replace("\n", " ")
            hg = re.search(r"Нг\s*=\s*(" + NUM + r")", sent) or (re.search(r"Нг\s*=\s*(" + NUM + r")", para) if len(ranges) == 1 else None)
            kg_rx = r"Кг\s*=\s*(" + NUM + r")(?:\s*[–—-]\s*(" + NUM + r"))?\s*%"
            kg_m = re.search(kg_rx, sent) or (re.search(kg_rx, para) if len(ranges) == 1 else None)
            kg = kmin = kmax = None
            if kg_m:
                a1 = fnum(kg_m.group(1)) / 100
                a2 = fnum(kg_m.group(2)) / 100 if kg_m.group(2) else a1
                kmin, kmax = min(a1, a2), max(a1, a2)
                kg = round((a1 + a2) / 2, 4)
            for lo, hi in ranges:
                if lo is None or hi is None or hi < lo:
                    continue
                rep.intervals.append(OrderedDict([
                    ("Скважина", rep.well), ("Файл", rep.file), ("Таблица", 0), ("Источник", "текст"), ("Столбец-замер", label), ("_g", 0),
                    ("Дата замера", rep.date), ("Дата точная", True), ("Раздел таблицы", "текст отчёта"), ("Заголовок пачки", sent.strip()[:120]), ("Пачка", pack),
                    ("Горизонт", horizon_of(sent)), ("От, м", lo), ("До, м", hi), ("От а.о., м", ao(rep, lo)), ("До а.о., м", ao(rep, hi)), ("hi, м", round(hi - lo, 3)),
                    ("Нобщ по отчёту, м", None), ("Нг по отчёту, м", fnum(hg.group(1)) if hg else None), ("Кг", None if water else kg), ("Кг мин", None if water else kmin),
                    ("Кг макс", None if water else kmax), ("Кг (как в отчёте)", kg_m.group(0) if kg_m and not water else ""), ("Пористость", None), ("Пористость (как в отчёте)", ""),
                    ("Насыщение", "водонасыщена" if water else "газонасыщена"), ("Литология", ""), ("Водонасыщенный", water), ("Глубины", MD_BASIS), ("Уверенность", MID),
                    ("Основание", "из текста отчёта: интервал пачки целиком, без разбивки по прослоям — сверить с таблицей или оригиналом")]))
                n += 1
    return n


_ANN_RULES = (
    ("ГВК не достигнут (исследованиями не охвачен)", re.compile(r"ГВК\s+исследовани\w*\s+не\s+охвачен", re.I)),
    ("ГВК на глубине остановки прибора", re.compile(r"остановк\w*\s+прибора[^.]{0,40}ниже\s+пласт\s+не\s+исследован", re.I)),
    ("Кг не определён: влияние конструкции/диаметра", re.compile(r"(?:Кг|коэффициент\w*\s+газонасыщенност\w*)\s+(?:не\s+определя\w+|определить\s+затруднительно)[^.]{0,120}?(?:конструкц|диаметр|расширк|фильтр)|(?:влияни\w+\s+конструкц\w+|увеличенн\w+\s+диаметр\w*)[^.]{0,80}Кг\s+не\s+определя", re.I)),
    ("ГВК без изменений с предыдущего замера", re.compile(r"уровень\s+ГВК\s+не\s+изменил", re.I)),
    ("Скоплений газа в пачке не отмечено", re.compile(r"(?:верхн|нижн)\w*\s+(?:песчан\w+\s+)?пачк\w*[^.]{0,60}скоплений\s+газа\s+не\s+отмечен", re.I)),
    ("Пласт ниже не исследован", re.compile(r"пласт[-\s]коллектор\s+исследованиями\s+не\s+охвачен|ниже\s+пласт\s+не\s+исследован", re.I)),
)


def read_annotations(rep: Report, blocks: List[wt.Block]) -> None:
    """Пометки отчёта для Атласа и таблиц авторского надзора: что в отчёте сказано словами о ГВК, Кг и охвате пласта. Дата — замер этого отчёта."""
    if rep.date is None:
        return
    texts = [b.text for b in blocks if isinstance(b, wt.Para)]
    texts += [c.text for b in blocks if isinstance(b, wt.Table) for r in b.rows if len(r.cells) <= 4 for c in r.cells if c.text.strip()]
    seen = set()
    for t in texts:
        for sent in _SENT_SPLIT.split(t.replace("\n", " ")):
            for kind, rx in _ANN_RULES:
                if not rx.search(sent) or (kind, sent.strip()) in seen:
                    continue
                seen.add((kind, sent.strip()))
                low_s = low(sent)
                pack = "Верхняя пачка" if re.search(r"верхн", low_s) else "Нижняя пачка" if re.search(r"нижн", low_s) else ""
                rng = _RANGE.search(sent)
                rep.annotations.append(OrderedDict([
                    ("Скважина", rep.well), ("Дата", rep.date), ("Пачка", pack), ("Вид", kind), ("Текст", sent.strip()[:300]),
                    ("От, м", fnum(rng.group(1)) if rng else None), ("До, м", fnum(rng.group(2)) if rng else None),
                    ("Файл", rep.file), ("Источник", "текст отчёта"), ("Уверенность", HIGH)]))


def annotations_frame(reports: List[Report]) -> pd.DataFrame:
    """Все пометки: из текста отчётов и заглинизированные прослои из интервалов (непроницаемые, не коллектор)."""
    rows = [dict(a) for rep in reports if not rep.error for a in rep.annotations]
    seen = set()
    for rep in reports:
        if rep.error:
            continue
        for r in rep.intervals:
            if r.get("Дата замера") is None or not _clay(r.get("Насыщение", ""), r.get("Кг (как в отчёте)", "")):
                continue
            key = (rep.well, r["Дата замера"], r["Пачка"], r["От, м"], r["До, м"])
            if key in seen:
                continue
            seen.add(key)
            rows.append(OrderedDict([("Скважина", rep.well), ("Дата", r["Дата замера"]), ("Пачка", r["Пачка"]), ("Вид", "Заглинизированный прослой"),
                                     ("Текст", "непроницаемый глинистый прослой: газа нет, не коллектор"), ("От, м", r["От, м"]), ("До, м", r["До, м"]),
                                     ("Файл", rep.file), ("Источник", r["Источник"]), ("Уверенность", r["Уверенность"])]))
    rows += gts.as_annotations([t for rep in reports if not rep.error for t in rep.tech])     # техсостояние — те же пометки (Атлас: схема, события)
    cols = ["Скважина", "Дата", "Пачка", "Вид", "Текст", "От, м", "До, м", "Файл", "Источник", "Уверенность"]
    return pd.DataFrame(rows, columns=cols)


def _boundary_gvk(rep: Report, sgroups: List[Group], tid: int) -> None:
    """Замеру без записанного ГВК: ГВК = кровля первого водонасыщенного интервала под газовыми (подсказка, уверенность средняя)."""
    mine = [r for r in rep.intervals if r["Таблица"] == tid]
    have = {(p["Столбец-замер"], p["Заголовок в документе"]) for p in rep.packs if p.get("_kind") == "gvk"}
    for g in sgroups:
        for title in OrderedDict.fromkeys(r["Заголовок пачки"] for r in mine):
            part = [r for r in mine if r["Столбец-замер"] == g.label and r["Заголовок пачки"] == title]
            water = [r for r in part if r["Водонасыщенный"]]
            gas = [r for r in part if not r["Водонасыщенный"] and r["Кг"] is not None]
            if not water or not gas or (g.label, title) in have:
                continue
            md = min(r["От, м"] for r in water if r["От, м"] >= max(x["До, м"] for x in gas) - 0.05) if any(r["От, м"] >= max(x["До, м"] for x in gas) - 0.05 for r in water) else None
            if md is not None:
                _add_gvk(rep, g, part[0]["Пачка"], title, md, None, "кровля водонасыщенного интервала", part[0]["Источник"], MID,
                         "ГВК для этого замера не написан: взята кровля водонасыщенного интервала под газонасыщенными")


def _add_gvk(rep: Report, g: Group, pack: str, title: str, md: Optional[float], ab: Optional[float], text: str, source: str, conf: str, why: str) -> None:
    calc = ao(rep, md) if rep.alt is not None and 0 < rep.alt < 400 else None         # явно ошибочная альтитуда (1970 м) в расчёт а.о. не берётся
    if ab is not None and ab > 0 and calc is not None and calc < 0 and abs(ab - abs(calc)) <= 0.6:
        ab = -ab                      # «а.о. 660.7» без минуса: отметка ниже уровня моря, как всегда в этих отчётах
        why = "; ".join(x for x in (why, "знак а.о. исправлен: в отчёте без минуса, по альтитуде отрицательная") if x)
    notes = why
    abs_val = ab
    if md is not None and ab is None and calc is not None:
        abs_val, conf, notes = calc, MID, "а.о. не написана: рассчитана как альтитуда − MD"
    elif md is not None and ab is not None and calc is not None and abs(abs(ab) - abs(calc)) > 0.6:
        rep.issue("warn", "gvk_abs", "ГВК: а.о. в отчёте %g, по альтитуде %g (MD %g)" % (ab, calc, md), source)
        notes = "; ".join(x for x in (notes, "а.о. в отчёте расходится с альтитудой − MD (%g)" % calc) if x)
        conf = MID
    rep.packs.append({"Файл": rep.file, "Скважина": rep.well, "Столбец-замер": g.label, "Дата замера": g.date, "Заголовок в документе": title, "Пачка": pack,
                      "Источник": source, "Основание": notes, "Уверенность": conf, "ГВК MD, м": md, "ГВК а.о., м": abs_val, "ГВК (как в отчёте)": text, "_kind": "gvk"})


_GVK_SENT = re.compile(r"ГВК[^.]{0,60}?(?:отмечается|фиксируется)\s+на\s+глубине\s*[–—-]?\s*(" + NUM + r")\s*м", re.I)
_GVK_ABS = re.compile(r"абс[^()]{0,12}?[–—-]\s*[–—-]?\s*(" + NUM + r")\s*м", re.I)
_GVK_AO = re.compile(r"(?<![а-яa-z])а\.\s?о\.\s*[:=]?\s*(" + NUM + r")\s*м", re.I)         # «(а.о.-664.4 м)»: тире — это минус


def read_gvk_text(rep: Report, blocks: List[wt.Block]) -> int:
    """ГВК, записанный предложением вне таблицы («ГВК по верхней песчаной пачке отмечается на глубине 803.7 м (абс.отметка – -668.7 м)»).
    Относится к замеру этого отчёта (по дате, иначе к последнему столбцу); если ГВК этой пачки в этом замере уже взят из таблицы, не дублируется."""
    n = 0
    cols = [(r["Дата замера"], r["Столбец-замер"]) for r in rep.intervals]
    for b in blocks:
        if not isinstance(b, wt.Para):
            continue
        for sent in re.split(r"(?<=[м)])\.\s+", b.text):
            m = _GVK_SENT.search(sent)
            if not m:
                continue
            pack = classify_pack(sent)[0]
            if not pack:
                continue                                  # пачка в предложении не названа — отнести ГВК некуда
            md = fnum(m.group(1))
            a = _GVK_ABS.search(sent.translate(_MINUS)) or _GVK_AO.search(sent.translate(_MINUS))
            ab = fnum(a.group(1)) if a else None
            same = [x for x in cols if rep.date is not None and x[0] == rep.date] or [x for x in cols if rep.date is not None and x[0] and (x[0].year, x[0].month) == (rep.date.year, rep.date.month)] or cols[-1:]
            if not same or md is None:
                continue
            date, label = same[0]
            title = next((r["Заголовок пачки"] for r in rep.intervals if r["Пачка"] == pack and r["Столбец-замер"] == label), "")
            if any(p.get("_kind") == "gvk" and (p["Пачка"] == pack or abs((p.get("ГВК MD, м") or -1e9) - md) < 0.2) for p in rep.packs):      # ГВК этой пачки уже взят из таблицы отчёта — текст его только повторяет
                continue
            _add_gvk(rep, Group(label, 0, 0, date, True), pack, title, md, ab, sent.strip(), "текст", MID,
                     "ГВК записан предложением вне таблицы: отнесён к замеру этого отчёта — сверить")
            n += 1
    return n


def _pack_summary(rep: Report, g: Group, pack: str, title: str, what: str, value, source: str, tid: int) -> None:
    rep.packs.append({"Файл": rep.file, "Скважина": rep.well, "Столбец-замер": g.label, "Дата замера": g.date, "Заголовок в документе": title, "Пачка": pack,
                      "Источник": source, "Таблица": tid, "Показатель": what, "Значение": value, "_kind": "summary"})


# ------------------------------------------------------------------------------------------------ ГВК по датам

def read_gvk_history(rep: Report, tbl: wt.Table, nhdr: int, mapping: Optional[Dict[str, str]]) -> int:
    pack_title, pack = "", ""
    n = 0
    for i in range(nhdr, len(tbl.rows)):
        r = tbl.rows[i]
        texts = [c for c in r.cells if c.text.strip()]
        if len(texts) == 1 and r.width >= 0.8 * (tbl.x1 - tbl.x0):
            pack_title = texts[0].text
            pack = classify_pack(pack_title, mapping)[0]
            continue
        by: Dict[str, str] = {}
        for c in r.cells:
            lab = low(hdr_label(tbl, nhdr, c.xc))
            for key, rx in (("date", r"дата"), ("mode", r"режим"), ("gvk", r"гвк"), ("dh", r"δh|дельта|изменен"), ("level", r"уровень"), ("p", r"рпл|давлен")):
                if re.search(rx, lab) and key not in by:
                    by[key] = c.text
                    break
        d = pdate(by.get("date", ""))
        if d is None:
            continue
        md, ab = _gvk_from("ГВК " + by.get("gvk", "")) if nums(by.get("gvk", "")) else (None, None)
        full = bool(re.search(r"полностью\s+газонасыщ", by.get("gvk", ""), re.I))
        dh = nums(by.get("dh", ""))
        p = nums(by.get("p", ""))
        lv = nums(by.get("level", ""))
        rep.gvk_history.append(OrderedDict([
            ("Скважина", rep.well), ("Дата", d), ("Режим ПХГ", by.get("mode", "")), ("Заголовок пачки", pack_title), ("Пачка", pack),
            ("ГВК MD, м", md), ("ГВК а.о., м", ab if ab is not None else (ao(rep, md))), ("Полностью газонасыщена", full), ("Δh по стволу, м", dh[0] if dh else None),
            ("Уровень воды/жидкости, м", lv[0] if lv else None), ("Рпл, кгс/см²", p[0] if p else None), ("ГВК (как в отчёте)", by.get("gvk", "")),
            ("Файл", rep.file), ("Источник", _src(tbl, i)), ("Уверенность", HIGH if (md is None or ab is not None) else MID),
            ("Основание", "" if (md is None or ab is not None) else "а.о. не написана: рассчитана по альтитуде")]))
        n += 1
    return n


# ------------------------------------------------------------------------------------------------ выводы текстом

def read_summaries(rep: Report, blocks: List[wt.Block]) -> None:
    for pi, b in enumerate(blocks):
        if not isinstance(b, wt.Para):
            continue
        t = b.text
        if not re.search(r"газонасыщен\w*\s+в\s+интервале|скопления газа отмечаются", t, re.I):
            continue
        for sent in re.split(r"(?<=[.])\s+(?=[А-ЯЁ])", t):
            m = re.search(r"интервале\s*(" + NUM + r")\s*[-–]\s*(" + NUM + r")\s*м", sent, re.I)
            if not m or not re.search(r"газонасыщен|скопления газа", sent, re.I):
                continue
            hg = re.search(r"Нг\s*=\s*(" + NUM + r")", sent)
            kgm = re.search(r"Кг\s*=\s*(\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?)", sent)
            md, ab = _gvk_from(sent) if re.search(r"ГВК", sent) else (None, None)
            rep.summary.append(OrderedDict([
                ("Скважина", rep.well), ("Дата", rep.date), ("Текст", sent.strip()), ("Пачка (по тексту)", classify_pack(sent)[0]), ("От, м", fnum(m.group(1))),
                ("До, м", fnum(m.group(2))), ("Нг, м", fnum(hg.group(1)) if hg else None), ("Кг, % (как в отчёте)", kgm.group(1) if kgm else ""),
                ("ГВК MD, м", md), ("ГВК а.о., м", ab), ("Файл", rep.file), ("Источник", "абзац %d" % (pi + 1)), ("Уверенность", MID), ("Основание", "разбор предложения; сверяется с таблицей")]))


# ------------------------------------------------------------------------------------------------ разбор файла

KIND_EPB = "ГИС при ЭПБ"
KIND_NAMES = {"complex": "комплекс ГИС", "gvk_history": "ГВК по датам", "thermo": "термобарика", "filling": "заполнение ствола",
              "intervals": "интервалы насыщения", "walls": "толщина стенок по трубам (МИД)"}


def table_kind(tbl: wt.Table) -> Tuple[str, int]:
    nh = header_rows(tbl)
    hdr = low(" ".join(c.text for r in tbl.rows[:max(nh, 1)] for c in r.cells))
    first = [low(r.cells[0].text) if r.cells else "" for r in tbl.rows]
    if gts.is_wall_table(tbl):
        return "walls", 1
    if re.search(r"вид\s*исследовани", hdr):          # OCR склеивает слова шапки: «Видисследований»
        return "complex", nh
    if re.search(r"гвк", hdr) and "дата" in hdr and re.search(r"режим|δh|рпл", hdr):
        return "gvk_history", nh
    if "глубин" in hdr and "температур" in hdr and "давлен" in hdr:
        return "thermo", nh
    if any(re.match(r"температур", f) for f in first) and any(re.match(r"давлен", f) for f in first):
        return "thermo", nh
    if "глубин" in hdr and any(re.match(r"температур", f) for f in first[1:]):       # только температура по глубинам (отчёты 2019: «метод | глубина»)
        return "thermo", nh
    if "показател" in hdr and "интервал" in hdr and "плотност" in hdr and "температур" not in hdr:
        return "filling", nh
    if "тип заполнения" in hdr or ("плотност" in hdr and "интервал" in hdr and "режим" in hdr):
        return "filling", nh
    if re.search(r"(?<![а-яa-z])[кk]\s*[гrg]", hdr) and "интервал" in hdr:       # OCR: «Kr %» латиницей вместо «Кг %»
        return "intervals", nh
    if re.search(r"интервал|прослои|прослой", hdr) and re.search(r"газонасыщенност", hdr) and re.search(r"мощност|\bнг\b", hdr) and not re.search(r"дат|\bот\b", hdr):
        return "simple_intervals", nh          # один замер без столбцов-дат: «Интервал, м | Мощность, м | Пористость, д.е. | Газонасыщенность, д.е.»
    return "", nh


_EPB_RX = re.compile(r"(?:диагностик\w*|определени\w*|оценк\w*)\s+(?:\w+\s+){0,1}?техническ\w+\s+состояни\w*|диагностик\w*\s+скважин", re.I)
_EPB_TASKS_RX = re.compile(r"толщин\w+\s+(?:стен|труб)", re.I)


def report_kind(blocks: List[wt.Block]) -> str:
    """«ГИС при ЭПБ» — по тексту шапки отчёта (решаемые задачи, заголовок): диагностика / оценка / определение технического состояния скважины.
    ГИС-контроль этих слов в шапке не содержит."""
    head = " ".join(b.text for b in blocks[:30] if isinstance(b, wt.Para) and not re.match(r"\s*РЕШАЕМЫЕ ЗАДАЧИ", b.text, re.I))[:6000]     # «Оценка технического состояния скважины» в задачах есть и у поглотительных скважин (ГИС-контроль)
    head += " " + " ".join(c.text for b in blocks[:8] if isinstance(b, wt.Table) for r in b.rows for c in r.cells)[:3000]
    tasks = " ".join(b.text for b in blocks[:40] if isinstance(b, wt.Para) and re.match(r"\s*РЕШАЕМЫЕ ЗАДАЧИ", b.text, re.I))       # метод «толщины стенок» есть и в комплексе ГИС-контроля: смотрим только задачи
    return KIND_EPB if _EPB_RX.search(head) or _EPB_TASKS_RX.search(tasks) else ""


def _check_unrecognized(rep: Report, tbl: wt.Table) -> None:
    """Самопроверка: таблица похожа на результаты интерпретации (в верхних строках «Кг», внутри — глубины интервалов), но не распознана — её интервалы потеряны."""
    if len(tbl.rows) < 3:
        return
    top = " ".join(c.text for r in tbl.rows[:3] for c in r.cells)
    if not re.search(r"(?<![а-яa-z])[кk]\s*[гrg](?![а-яa-z])", top, re.I):
        return
    depths = sum(1 for r in tbl.rows[2:] for c in r.cells if re.search(r"(?<![\d.])[5-9]\d\d[.,]\d", c.text))
    if depths >= 4:
        rep.issue("warn", "table_unrecognized", "Таблица %d похожа на результаты интерпретации (есть «Кг» и %d глубин), но не распознана как таблица интервалов — интервалы из неё не взяты" % (
            tbl.index + 1, depths), "таблица %d" % (tbl.index + 1))


def parse_blocks(blocks: List[wt.Block], file: str, mapping: Optional[Dict[str, str]] = None) -> Report:
    rep = Report(file=os.path.basename(file), path=file)
    read_header(rep, blocks)
    rep.kind = report_kind(blocks)
    last_title, section = "", ""
    sec_rx = re.compile(r"^(отбивка|определение|оценка|поиск|результаты|выводы|таблица)", re.I)
    for b in blocks:
        if isinstance(b, wt.Para):
            last_title = b.text
            if sec_rx.match(b.text) and len(b.text) < 160:
                section = b.text
            continue
        kind, nh = table_kind(b)
        if not kind:
            _check_unrecognized(rep, b)
            continue
        if kind not in ("intervals", "simple_intervals"):
            rep.tables.append({"Файл": rep.file, "Таблица": b.index + 1, "Тип": KIND_NAMES[kind], "Заголовок перед таблицей": last_title, "Раздел": section,
                               "Столбцы-замеры": "", "Строк": len(b.rows) - nh})
        if kind == "complex":
            read_complex(rep, b, nh)
        elif kind == "thermo":
            if not read_thermo_table(rep, b):
                rep.issue("warn", "thermo_empty", "Таблица термобарики найдена, но значений не извлечено", "таблица %d" % (b.index + 1))
        elif kind == "filling":
            read_filling_table(rep, b)
        elif kind == "walls":
            rep.walls += gts.read_walls(rep, b, last_title)
        elif kind == "gvk_history":
            read_gvk_history(rep, b, nh, mapping)
        elif kind == "simple_intervals":
            if read_simple_intervals(rep, b, nh, mapping, last_title, section) == 0:
                rep.issue("warn", "intervals_empty", "Таблица интервалов найдена, но строк с интервалами нет", "таблица %d" % (b.index + 1))
        elif kind == "intervals":
            title = last_title if sec_rx.match(last_title) or len(last_title) > 0 else section
            if read_intervals(rep, b, nh, mapping, title, section) == 0:
                rep.issue("warn", "intervals_empty", "Таблица интервалов найдена, но строк с интервалами нет", "таблица %d" % (b.index + 1))
    read_bottoms(rep, blocks)
    read_thermo_lines(rep, blocks)
    read_thermo_text(rep, blocks)
    read_pl_temp(rep, blocks)
    read_filling_text(rep, blocks)
    read_rpl(rep, blocks)
    read_summaries(rep, blocks)
    read_interval_text(rep, blocks)          # сначала интервалы из текста: к ним привязывается ГВК из предложения
    read_gvk_text(rep, blocks)
    read_annotations(rep, blocks)
    rep.tech = gts.read(rep, blocks)
    check_report(rep)
    return rep


def pick_report_files(files: List[str], explicit=()) -> Tuple[List[str], List[str]]:
    """Один отчёт в Word и в PDF (одно имя в одной папке) читается один раз — Word надёжнее; PDF пропускается с пояснением.

    Вывод OCR (``*content_list.json``, ``*.ocr.md``) берётся как отдельный отчёт, если рядом нет Word/PDF с тем же именем (PDF сам найдёт свой вывод OCR)."""
    from . import ocr_blocks
    have = {os.path.splitext(f)[0].lower() for f in files if f.lower().endswith((".doc", ".docx"))}
    pdfs = {os.path.splitext(f)[0].lower() for f in files if f.lower().endswith(".pdf")}
    keep, notes = [], []
    explicit = {os.path.normcase(os.path.abspath(path)) for path in explicit}
    ocr_files = {f for f in files if ocr_blocks.is_ocr_file(f, explicit=os.path.normcase(os.path.abspath(f)) in explicit)}
    preferred = {}
    for f in sorted(ocr_files):
        stem = ocr_blocks.ocr_stem(f)
        if stem not in preferred or ocr_blocks.ocr_priority(f) > ocr_blocks.ocr_priority(preferred[stem]):
            preferred[stem] = f
    # вывод OCR из отдельной папки с тем же именем, что у PDF: читается он, а PDF (часто без таблиц в текстовом слое) — нет
    ocr_dirs: Dict[str, set] = {}   # имя → папки, где лежит вывод OCR («папка__имя»: так пакетный OCR различает одноимённые файлы)
    for f in files:
        if f in ocr_files:
            ocr_dirs.setdefault(os.path.basename(ocr_blocks.ocr_stem(f)).split("__")[-1], set()).add(os.path.dirname(f))
    for f in files:
        low = f.lower()
        # вывод OCR в той же папке, что и PDF, подбирает сам PDF — там заменять нечего
        if low.endswith(".pdf") and (ocr_dirs.get(os.path.basename(os.path.splitext(f)[0]).lower(), set()) - {os.path.dirname(f)}) and os.path.splitext(f)[0].lower() not in have:
            notes.append("%s: есть вывод OCR с тем же именем — читается он, PDF пропускается" % os.path.basename(f))
            continue
        if low.endswith((".json", ".md")):
            if f not in ocr_files:
                continue
            stem = ocr_blocks.ocr_stem(f)
            if stem in have or stem in pdfs:
                notes.append("%s: вывод OCR относится к отчёту, который читается из своего файла (Word или PDF), отдельно не берётся" % os.path.basename(f))
                continue
            if preferred[stem] == f:
                keep.append(f)
        elif low.endswith(".pdf") and os.path.splitext(f)[0].lower() in have:
            notes.append("%s: рядом есть Word-версия отчёта, PDF не читается (чтобы замеры не задвоились)" % os.path.basename(f))
        else:
            keep.append(f)
    return keep, notes


OCR_NOTE = "распознано OCR: значение — подсказка, сверить с оригиналом"
_OCR_LISTS = ("complex", "bottoms", "thermo", "filling", "rpl", "intervals", "packs", "gvk_history", "summary")


def _mark_ocr(rep: Report, origin: str) -> None:
    """Значения из OCR: уверенность не выше «средней», в основании — пометка (последнее слово за инженером)."""
    for name in _OCR_LISTS:
        for rec in getattr(rep, name):
            if isinstance(rec, dict) and not str(rec.get("_kind", "")).startswith("_"):
                if rec.get("Уверенность") == HIGH:
                    rec["Уверенность"] = MID
                rec["Основание"] = "; ".join(x for x in (rec.get("Основание", ""), OCR_NOTE) if x)
    rep.issue("note", "ocr_source", "Отчёт прочитан из вывода OCR (%s): числа и таблицы могут быть распознаны с ошибками, значения помечены «средняя» уверенность" % origin)


def parse_file(path: str, mapping: Optional[Dict[str, str]] = None) -> Report:
    scans: List[str] = []
    ocr_origin = ""
    try:
        from . import ocr_blocks
        low = path.lower()
        if low.endswith((".json", ".md")):
            blocks, scans = ocr_blocks.read_ocr(path)
            ocr_origin = os.path.basename(path)
            scans = [n for n in scans]
        elif low.endswith(".pdf"):
            from . import pdf_tables
            blocks, scans = pdf_tables.read_pdf(path)
            if scans:
                alt = ocr_blocks.find_for_pdf(path)
                if alt:     # у скана есть вывод OCR: читаем его целиком, страницы без текстового слоя перестают быть дырой
                    blocks, ocr_notes = ocr_blocks.read_ocr(alt)
                    ocr_origin = os.path.basename(alt)
                    scans = ocr_notes
        else:
            blocks = wt.read_blocks(path)
    except Exception as e:      # файл не пропадает из отчёта о разборе
        rep = Report(file=os.path.basename(path), path=path, error=str(e))
        rep.issue("error", "unreadable", "Файл не прочитан: %s" % e)
        return rep
    rep = parse_blocks(blocks, path, mapping)
    if ocr_origin:
        _mark_ocr(rep, ocr_origin)
        for n in scans:
            rep.issue("warn", "ocr_note", n, n.split(":")[0])
        if not blocks:
            rep.error = "Вывод OCR пуст: значения не извлечены"
        return rep
    for n in scans:             # скан не угадываем: значения не придумываются, страница названа
        rep.issue("warn", "pdf_scan", n + " (не прочитано)", n.split(":")[0])
    if scans and not blocks:
        rep.error = "PDF без текстового слоя: нужен OCR (положите рядом вывод MinerU: <имя>_content_list.json или <имя>.ocr.md), значения не извлечены"
    return rep


# ------------------------------------------------------------------------------------------------ проверки

_IV_SRC_KEYS = ("Таблица", "Источник")


def check_intervals(rep: Report) -> None:
    """Точные дубли интервалов (совпало всё, кроме номера таблицы и строки) убираются; различия, наложения и слишком толстые интервалы — в «Проверку»."""
    seen: Dict[tuple, dict] = {}
    kept: List[dict] = []
    for r in rep.intervals:
        full = tuple((k, str(v)) for k, v in r.items() if k not in _IV_SRC_KEYS)
        if full in seen:
            rep.issue("note", "interval_dup_removed", "Интервал %g–%g (%s, %s) записан дважды (%s и %s): повтор убран" % (
                r["От, м"], r["До, м"], r["Пачка"], r["Столбец-замер"], seen[full]["Источник"], r["Источник"]), r["Источник"])
            continue
        seen[full] = r
        kept.append(r)
    rep.intervals = kept
    groups: Dict[tuple, List[dict]] = defaultdict(list)
    for r in kept:
        groups[(r["Столбец-замер"], r["Пачка"])].append(r)
    for rows in groups.values():
        rows = sorted(rows, key=lambda r: (r["От, м"], r["До, м"]))
        for a, b in zip(rows, rows[1:]):
            if (a["От, м"], a["До, м"]) == (b["От, м"], b["До, м"]):
                diff = [k for k in a if k not in _IV_SRC_KEYS and str(a[k]) != str(b.get(k))]
                rep.issue("warn", "interval_dup_diff", "Интервал %g–%g (%s, %s) встречается дважды с разными значениями: %s (%s и %s)" % (
                    a["От, м"], a["До, м"], a["Пачка"], a["Столбец-замер"], ", ".join(diff), a["Источник"], b["Источник"]), b["Источник"])
            elif b["От, м"] < a["До, м"] - 0.05:
                rep.issue("warn", "interval_overlap", "Интервалы %g–%g и %g–%g (%s, %s) перекрываются на %.2g м" % (
                    a["От, м"], a["До, м"], b["От, м"], b["До, м"], a["Пачка"], a["Столбец-замер"], a["До, м"] - b["От, м"]), b["Источник"])
    by_col: Dict[str, List[dict]] = defaultdict(list)
    for r in kept:
        if r.get("Кг") is not None and re.search(r"\d", str(r.get("Кг (как в отчёте)", ""))):      # прочерк, «заглинизирован» (Кг 0,25) в проверку не входят
            by_col[r["Столбец-замер"]].append(r)
    for col, rows in by_col.items():       # все Кг замера меньше 1 % и записаны как «0.55»: вероятно, доли единицы в столбце без «д.е.»
        raws = [str(r.get("Кг (как в отчёте)", "")).strip() for r in rows]
        if all(re.fullmatch(r"[<>~≈]?\s*[01][.,]\d+", s) and fnum(s.lstrip("<>~≈ ")) <= 1.0 for s in raws) and all(r["Кг"] <= 0.011 for r in rows):
            for r in rows:                    # Кг, прочитанный как проценты, возвращается к долям; исходная запись остаётся в «Кг (как в отчёте)»
                for key in ("Кг", "Кг мин", "Кг макс"):
                    if r.get(key) is not None:
                        r[key] = round(r[key] * 100, 4)
                r["Уверенность"] = MID
                r["Основание"] = "; ".join(x for x in (r.get("Основание", ""), "Кг записан долями (0.55), а не процентами: все значения замера меньше 1 %") if x)
            rep.issue("warn", "kg_scale_fixed", "Кг замера «%s»: все %d значений меньше 1 %% и записаны как 0.55 — приняты за доли единицы (умножены на 100); исходный текст сохранён, сверить с отчётом" % (
                col, len(rows)), rows[0]["Источник"])
    for r in kept:
        if r["До, м"] - r["От, м"] > 60:
            rep.issue("warn", "interval_thick", "Интервал %g–%g толщиной %.1f м (больше 60 м): не итог ли это по всей пачке?" % (
                r["От, м"], r["До, м"], r["До, м"] - r["От, м"]), r["Источник"])


def check_report(rep: Report) -> None:
    check_intervals(rep)
    if not rep.complex:
        rep.issue("note", "no_complex", "Таблица выполненного комплекса ГИС не найдена")
    if not rep.thermo:
        rep.issue("warn", "no_thermo", "Температура и давление по глубинам не найдены (ни в таблице, ни в тексте)")
    if not rep.filling:
        rep.issue("note", "no_filling", "Заполнение ствола не найдено")
    if rep.kind:
        rep.issue("note", "report_kind_epb", "Вид отчёта «ГИС при ЭПБ» (по тексту шапки): диагностика технического состояния скважины, таблиц интервалов насыщения может не быть")
    elif not rep.intervals:
        if not rep.tables:
            rep.issue("warn", "no_tables", "Ни одной таблицы нужного вида не найдено (таблицы без разлиновки в PDF или не распознанные OCR): значения могли потеряться")
        rep.issue("warn", "no_intervals", "Таблица результатов интерпретации (интервалы по пачкам) не найдена")
    heads = {p["Заголовок в документе"] for p in rep.packs if p.get("_kind") == "heading" and not p.get("Пачка")}
    for h in sorted(heads):
        rep.issue("warn", "pack_unknown", "Пачка не определена по заголовку «%s»: интервалы не попадут в таблицы для Атласа, пока пачка не задана в файле сопоставления" % h)
    # Нг по таблице против Нг по отчёту; ГВК против границы последнего газового интервала
    df = pd.DataFrame([{k: v for k, v in r.items()} for r in rep.intervals])
    if df.empty:
        return
    for (gl, title), part in df.groupby(["Столбец-замер", "Заголовок пачки"], sort=False):
        gv = next((p for p in rep.packs if p.get("_kind") == "gvk" and p["Столбец-замер"] == gl and p["Заголовок в документе"] == title and p.get("ГВК MD, м") is not None), None)
        gas = part[~part["Водонасыщенный"]]
        if gv is not None:
            gas = gas[gas["До, м"] <= gv["ГВК MD, м"] + 0.05]
            last = gas["До, м"].max() if len(gas) else None
            if last is not None and abs(last - gv["ГВК MD, м"]) > 0.15:
                rep.issue("warn", "gvk_boundary", "ГВК %g не совпадает с нижней границей последнего газового интервала %g («%s»)" % (gv["ГВК MD, м"], last, title), "")
        sm = next((p for p in rep.packs if p.get("_kind") == "summary" and p.get("Показатель") == "Нг по отчёту, м" and p["Столбец-замер"] == gl and p["Заголовок в документе"] == title), None)
        if sm is not None and len(gas):
            calc = round(float(gas[gas["Кг"] > gis.KG_MIN]["hi, м"].sum()), 2)
            if abs(calc - sm["Значение"]) > 0.15:
                rep.issue("warn", "hg_mismatch", "Нг по отчёту %g, сумма интервалов с Кг > 25 %% выше ГВК %g («%s», %s)" % (sm["Значение"], calc, title, gl), "")
    for r in rep.intervals:
        if r["Кг"] is not None and not 0 <= r["Кг"] <= 1:
            rep.issue("error", "kg_range", "Кг вне 0–100 %%: %s" % r["Кг (как в отчёте)"], r["Источник"])
        if r["До, м"] < r["От, м"]:
            rep.issue("error", "interval_order", "Интервал: подошва выше кровли (%g–%g)" % (r["От, м"], r["До, м"]), r["Источник"])


# ------------------------------------------------------------------------------------------------ в структуры «Базы ГИС»

def resolve_dates(reports: List[Report]) -> None:
    """Столбцы только с месяцем («РИГИС от 10.2025г») получают точную дату из таблицы «ГВК по датам», если в этом месяце ровно одна дата (подсказка)."""
    for rep in reports:
        days = defaultdict(set)
        for h in rep.gvk_history:
            days[(h["Дата"].year, h["Дата"].month)].add(h["Дата"])
        for r in rep.intervals:
            d = r["Дата замера"]
            if d is None or r["Дата точная"]:
                continue
            if rep.date and (rep.date.year, rep.date.month) == (d.year, d.month):
                r["Дата замера"], r["Дата точная"] = rep.date, True
                r["Основание"] = "; ".join(x for x in (r["Основание"], "месяц замера совпал с датой отчёта") if x)
            elif len(days[(d.year, d.month)]) == 1:
                r["Дата замера"], r["Дата точная"] = next(iter(days[(d.year, d.month)])), True
                r["Основание"] = "; ".join(x for x in (r["Основание"], "точная дата взята из таблицы «ГВК по датам»") if x)
    # столбец-замер «10.2022» из более позднего отчёта: если по этой скважине в этом месяце есть ровно одна точная дата (отчёт или замер), это она
    exact = defaultdict(set)
    for rep in reports:
        if rep.well and rep.date:
            exact[(rep.well, rep.date.year, rep.date.month)].add(rep.date)
        for r in rep.intervals:
            if r["Дата замера"] is not None and r["Дата точная"]:
                exact[(rep.well, r["Дата замера"].year, r["Дата замера"].month)].add(r["Дата замера"])
    for rep in reports:
        for r in rep.intervals:
            d = r["Дата замера"]
            if d is None or r["Дата точная"]:
                continue
            days = exact.get((rep.well, d.year, d.month), set())
            if len(days) == 1:
                r["Дата замера"], r["Дата точная"] = next(iter(days)), True
                r["Основание"] = "; ".join(x for x in (r["Основание"], "точная дата замера взята из другого отчёта по этой скважине (в месяце ровно одна дата)") if x)
    # осторожно: дата замера из таблицы или шапки («ГВК по датам», столбец «04.2025»), не являющаяся датой какого-либо отчёта, но отличающаяся от даты отчёта
    # той же скважины и месяца не больше чем на 3 суток, считается опечаткой ввода и приводится к дате отчёта. Два отчёта с разными датами — разные исследования
    rdates: Dict[Tuple[str, int, int], set] = defaultdict(set)
    for rep in reports:
        if rep.well and rep.date:
            rdates[(rep.well, rep.date.year, rep.date.month)].add(rep.date)
    for rep in reports:
        merged_seen: set = set()
        for r in rep.intervals:
            d = r["Дата замера"]
            if d is None or not r["Дата точная"]:
                continue
            key = (rep.well, d.year, d.month)
            if d in rdates.get(key, set()):
                continue
            near = sorted(x for x in rdates.get(key, set()) if abs((x - d).days) <= 3)
            if len(near) == 1:
                if (d, near[0]) not in merged_seen:
                    merged_seen.add((d, near[0]))
                    rep.issue("warn", "date_merged", "Дата замера %s приведена к дате отчёта %s (отличие %d сут., похоже на опечатку ввода); сверить" % (
                        d.strftime("%d.%m.%Y"), near[0].strftime("%d.%m.%Y"), abs((d - near[0]).days)), "дата замера")
                r["Основание"] = "; ".join(x for x in (r["Основание"], "дата замера %s приведена к дате отчёта %s" % (d.strftime("%d.%m.%Y"), near[0].strftime("%d.%m.%Y"))) if x)
                r["Дата замера"] = near[0]


def resolve_packs(reports: List[Report]) -> None:
    """Интервалу без пачки («Горизонт Щигровский (784-810 м)» не называет пачку) пачка выбирается по глубине: диапазоны пачек берутся из других интервалов
    этой же скважины, где пачка названа. Если интервал попадает ровно в один диапазон — пачка ставится (подсказка, уверенность средняя); иначе остаётся пустой."""
    ranges: Dict[str, Dict[str, List[float]]] = defaultdict(dict)
    for rep in reports:
        for r in rep.intervals:
            if r["Пачка"]:
                lo_hi = ranges[rep.well].setdefault(r["Пачка"], [r["От, м"], r["До, м"]])
                lo_hi[0], lo_hi[1] = min(lo_hi[0], r["От, м"]), max(lo_hi[1], r["До, м"])
    for rep in reports:
        n = 0
        for r in rep.intervals:
            if r["Пачка"]:
                continue
            hits = [p for p, (lo, hi) in ranges.get(rep.well, {}).items() if lo - 0.15 <= r["От, м"] and r["До, м"] <= hi + 0.15]
            if len(hits) == 1:
                r["Пачка"] = hits[0]
                r["Уверенность"] = MID
                r["Основание"] = "; ".join(x for x in (r["Основание"], "пачка определена по глубине: интервал лежит в диапазоне пачки %s по другим замерам этой скважины (заголовок «%s» пачку не называет)" % (hits[0], str(r["Заголовок пачки"])[:50])) if x)
                n += 1
        if n:
            rep.issue("note", "pack_by_depth", "Пачка определена по глубине для %d интервалов (заголовок пачку не называет): сверить" % n)


def resolve_gvk(reports: List[Report]) -> None:
    """Замеру без ГВК в самом отчёте ГВК берётся из таблиц «ГВК по датам» (любого отчёта по этой скважине): та же пачка и тот же месяц, ровно одно значение
    (разброс до 0,15 м). Два разных ГВК в месяце не выбираются. Подсказка, уверенность средняя; ГВК из самого отчёта не заменяется."""
    hist: Dict[tuple, List[dict]] = defaultdict(list)
    spans: Dict[Tuple[str, int, int], Dict[str, List[float]]] = defaultdict(dict)       # (скважина, год, месяц) -> пачка -> [кровля, подошва газовых интервалов]
    for rep in reports:
        for r in rep.intervals:
            if r["Дата замера"] is not None and r["Пачка"] and not r.get("Водонасыщенный") and (r["Кг"] is None or r["Кг"] > 0.25):
                sp = spans[(rep.well, r["Дата замера"].year, r["Дата замера"].month)].setdefault(r["Пачка"], [r["От, м"], r["До, м"]])
                sp[0], sp[1] = min(sp[0], r["От, м"]), max(sp[1], r["До, м"])
    for rep in reports:
        for h in rep.gvk_history:
            if h.get("ГВК MD, м") is None or h.get("Дата") is None:
                continue
            pack = h.get("Пачка")
            if not pack:           # в таблице «ГВК по датам» нет пачки: ГВК у нижней границы газовых интервалов ровно одной пачки (до 1 м) — её
                md = h["ГВК MD, м"]
                near = [pk for pk, (lo, hi) in spans.get((rep.well, h["Дата"].year, h["Дата"].month), {}).items() if lo - 0.15 <= md <= hi + 1.0 and abs(hi - md) <= 1.0]
                pack = near[0] if len(near) == 1 else ""
            if pack:
                hist[(rep.well, pack, h["Дата"].year, h["Дата"].month)].append(h)
    for rep in reports:
        have = {(p["Пачка"], p["Столбец-замер"]) for p in rep.packs if p.get("_kind") == "gvk"}
        done = set()
        for r in rep.intervals:
            d = r["Дата замера"]
            key = (r["Пачка"], r["Столбец-замер"])
            if d is None or not r["Пачка"] or key in have or key in done:
                continue
            cands = hist.get((rep.well, r["Пачка"], d.year, d.month), [])
            vals = [h["ГВК MD, м"] for h in cands]
            if not vals or max(vals) - min(vals) > 0.15:
                continue
            done.add(key)
            h = cands[0]
            g = Group(r["Столбец-замер"], 0, 0, d, bool(r["Дата точная"]))
            _add_gvk(rep, g, r["Пачка"], r["Заголовок пачки"], h["ГВК MD, м"], h.get("ГВК а.о., м"), h.get("ГВК (как в отчёте)", "") or "ГВК %g" % h["ГВК MD, м"],
                     "ГВК по датам (%s)" % h.get("Файл", ""), MID, "ГВК в самом отчёте не указан: взят из таблицы «ГВК по датам» за тот же месяц — сверить")


def pick_measurements(reports: List[Report]) -> Dict[Tuple[str, dt.date], str]:
    """Какой отчёт кормит замер (скважина, дата): всегда самый СВЕЖИЙ из отчётов, где замер есть (решение инженера: замер переинтерпретируется
    в последующих отчётах, и берётся последняя интерпретация, даже если она не совпадает с Excel-базой и с собственным отчётом замера).
    Остальные — дубли; расхождения между отчётами идут в «Проверку». Из выбранного отчёта в БД идут все его таблицы этого замера."""
    best: Dict[Tuple[str, dt.date], Tuple[int, str]] = {}
    for rep in reports:
        seen = {(r["Дата замера"], r["Столбец-замер"]) for r in rep.intervals if r["Дата замера"] is not None}
        for d, _label in seen:
            key = (rep.well, d)
            score = (rep.date or dt.date.min).toordinal()
            if key not in best or score > best[key][0]:
                best[key] = (score, rep.path or rep.file)
    return {k: v[1] for k, v in best.items()}


def _flag_measurement_differences(reports: List[Report], chosen: Dict[Tuple[str, dt.date], str]) -> None:
    """Замер есть в нескольких отчётах, и Кг (или границы) в них разные: в «Проверку» отчёта, взятого в БД, — какие отчёты и сколько интервалов расходятся."""
    byfile = {(r.path or r.file): r for r in reports}
    for (well, d), fkey in chosen.items():
        base = byfile.get(fkey)
        if base is None:
            continue
        mine = {(round(x["От, м"], 1), round(x["До, м"], 1)): x["Кг"] for x in base.intervals if x["Дата замера"] == d}
        others = {}
        for rep in reports:
            if rep is base or rep.well != well:
                continue
            diff = 0
            for x in rep.intervals:
                if x["Дата замера"] != d:
                    continue
                k = (round(x["От, м"], 1), round(x["До, м"], 1))
                if k in mine and x["Кг"] is not None and mine[k] is not None and abs(x["Кг"] - mine[k]) > 0.03:
                    diff += 1
            if diff:
                others[rep.file] = diff
        if others:
            base.issue("warn", "measurement_values_differ", "Замер %s есть и в других отчётах с другим Кг: %s. В БД взят этот отчёт (самый свежий); сверить" % (
                d.strftime("%m.%Y"), "; ".join("%s (%d инт.)" % (f, n) for f, n in sorted(others.items()))))


def fill_gaps(reports: List[Report], chosen: Dict[Tuple[str, dt.date], str]) -> Dict[int, str]:
    """Замер берётся из самого свежего отчёта, но свежий отчёт иногда не повторяет строку таблицы (скв. 8: заглинизированный прослой 795,0–795,7 есть
    в отчёте замера и пропал в последующих) — интервал терялся. Интервал другого отчёта того же замера, который не пересекается ни с одним интервалом
    выбранного отчёта (и ни с уже добавленным), дополняет замер. Первым идёт собственный отчёт замера (ближайший по дате), затем остальные от свежих к старым.
    Возвращает {id(строки интервала): основание}; интервалы, пересекающиеся с выбранными (переинтерпретация), не трогаются."""
    byfile = {(r.path or r.file): r for r in reports}
    out: Dict[int, str] = {}
    for (well, d), fkey in chosen.items():
        base = byfile.get(fkey)
        if base is None:
            continue
        taken = [(x["От, м"], x["До, м"]) for x in base.intervals if x["Дата замера"] == d]
        others = [rp for rp in reports if rp is not base and rp.well == well and any(x["Дата замера"] == d for x in rp.intervals)]
        others.sort(key=lambda rp: (abs(((rp.date or dt.date.min) - d).days), (rp.path or rp.file).lower().endswith((".md", ".json")),     # Word надёжнее OCR
                                    -(rp.date or dt.date.min).toordinal()))
        for rp in others:
            for x in rp.intervals:
                if x["Дата замера"] != d or x["До, м"] - x["От, м"] <= 0.05:
                    continue
                if any(min(x["До, м"], b) - max(x["От, м"], a) > 0.05 for a, b in taken):
                    continue
                taken.append((x["От, м"], x["До, м"]))
                out[id(x)] = "интервал из отчёта %s: в отчёте, взятом в БД (%s), этой строки нет" % (rp.file, base.file)
                base.issue("warn", "interval_gap_filled", "Замер %s: интервал %g–%g есть в отчёте %s, но в этом (самом свежем) отчёте его нет — добавлен в БД из %s, сверить" % (
                    d.strftime("%m.%Y"), x["От, м"], x["До, м"], rp.file, rp.file), x["Источник"])
    return out


def _empty_value(x: dict) -> bool:
    """Строка интервала с совсем пустой ячейкой Кг: нет числа, нет текста («-», «заглинизирован», «водонасыщен» — это значения, пустая ячейка — нет)."""
    txt = x.get("Кг (как в отчёте)")
    return x.get("Кг") is None and (txt is None or (isinstance(txt, float) and txt != txt) or not str(txt).strip()) and not x.get("Насыщение") and not x.get("Водонасыщенный")


def fill_empty_values(reports: List[Report], chosen: Dict[Tuple[str, dt.date], str]) -> int:
    """Скв. 447, замер 23.10.2023: самый свежий отчёт (15.10.2024) содержит столбец этого замера, но ячейки Кг в нём пустые, а в собственном отчёте
    замера (23.10.2023) и в отчёте 04.04.2024 стоят 0,50 / 0,55 / 0,35. Пустая ячейка — не интерпретация: значение берётся из другого отчёта того же замера
    для интервала с теми же границами (±0,15 м); ближайший по дате отчёт — первым. Непустые значения свежего отчёта («-», текст, число) не трогаются.
    Строка получает пометку и среднюю уверенность; в «Проверку» отчёта — предупреждение. Возвращает число заполненных строк."""
    byfile = {(r.path or r.file): r for r in reports}
    n = 0
    for (well, d), fkey in chosen.items():
        base = byfile.get(fkey)
        if base is None:
            continue
        empties = [x for x in base.intervals if x["Дата замера"] == d and _empty_value(x)]
        if not empties:
            continue
        others = [rp for rp in reports if rp is not base and rp.well == well and any(x["Дата замера"] == d for x in rp.intervals)]
        others.sort(key=lambda rp: (abs(((rp.date or dt.date.min) - d).days), (rp.path or rp.file).lower().endswith((".md", ".json")), -(rp.date or dt.date.min).toordinal()))
        for x in empties:
            for rp in others:
                src = next((y for y in rp.intervals if y["Дата замера"] == d and y.get("Пачка") == x.get("Пачка") and abs(y["От, м"] - x["От, м"]) <= 0.15
                            and abs(y["До, м"] - x["До, м"]) <= 0.15 and not _empty_value(y)), None)
                if src is None:
                    continue
                for k in ("Кг", "Кг мин", "Кг макс", "Кг (как в отчёте)", "Насыщение", "Водонасыщенный", "Нг по отчёту, м", "Нобщ по отчёту, м"):
                    if k in src:
                        x[k] = src[k]
                if x.get("Пористость") is None and src.get("Пористость") is not None:
                    x["Пористость"], x["Пористость (как в отчёте)"] = src["Пористость"], src.get("Пористость (как в отчёте)", "")
                x["Уверенность"] = MID
                x["Основание"] = "; ".join(v for v in (x.get("Основание", ""), "ячейка Кг пуста в отчёте %s (самый свежий): значение из отчёта %s — сверить" % (base.file, rp.file)) if v)
                base.issue("warn", "empty_value_filled", "Замер %s, интервал %g–%g: ячейка Кг пуста в этом отчёте — значение взято из %s, сверить" % (
                    d.strftime("%m.%Y"), x["От, м"], x["До, м"], rp.file), x.get("Источник", ""))
                n += 1
                break
    return n


def to_results(reports: List[Report], kg_min: float = 0.0) -> Tuple[Dict[str, gis.SheetResult], pd.DataFrame]:
    """Отчёты → `gis.SheetResult` по скважине (замер = дата) и таблица «Интервалы (все)» с отметкой, какой замер вошёл в БД."""
    resolve_dates(reports)
    resolve_packs(reports)
    resolve_gvk(reports)
    chosen = pick_measurements(reports)
    _flag_measurement_differences(reports, chosen)
    fill_empty_values(reports, chosen)
    gaps = fill_gaps(reports, chosen)
    by_well: Dict[str, Dict[dt.date, List[Tuple[Report, dict]]]] = defaultdict(lambda: defaultdict(list))
    allrows = []
    for rep in reports:
        for r in rep.intervals:
            d = r["Дата замера"]
            ok = d is not None and chosen.get((rep.well, d)) == (rep.path or rep.file)
            gap = not ok and id(r) in gaps
            if gap:
                r = {**r, "Основание": "; ".join(x for x in (r["Основание"], gaps[id(r)]) if x), "Уверенность": MID, "_gap": True}
            allrows.append({**{k: v for k, v in r.items() if not k.startswith("_")},
                            "В БД": "да" if ok else "да: дополнено — в свежем отчёте этой строки нет" if gap else ("нет: дубль замера из другого отчёта" if d is not None else "нет: дата замера не определена")})
            if ok or gap:
                by_well[rep.well][d].append((rep, r))
    for dates in by_well.values():
        for d in dates:
            dates[d].sort(key=lambda x: (x[1]["От, м"], x[1]["До, м"]))
    out: Dict[str, gis.SheetResult] = {}
    for well, dates in by_well.items():
        reps = [rp for dl in dates.values() for rp, _ in dl]
        alt = next((rp.alt for rp in reps if rp.alt is not None), None)
        res = gis.SheetResult(sheet=well, well=well, header_row=None, alt=alt, alt_source="шапка отчёта", hints=[], blocks=[], rows=[], legend=[], issues=[], alt_sheet=alt)
        for n, d in enumerate(sorted(dates), 1):
            items = dates[d]
            rep0, first = next(((rp, r) for rp, r in items if not r.get("_gap")), items[0])      # замер описывает отчёт, взятый в БД, а не дополнение
            exact = d if first["Дата точная"] else None
            b = gis.Block(sheet=well, well=well, block=n, xl_row=0, date_text=first["Столбец-замер"], date=d, exact=exact, season=gis.season_of(d.month),
                          quality="" if exact else "только месяц и год", note=rep0.file)
            gvk_by_pack: Dict[str, dict] = {}
            cols = {(rp.file, r["Столбец-замер"]) for rp, r in items if not r.get("_gap")}       # ГВК — только из отчёта, взятого в БД
            for rp in {id(x): x for x, _ in items}.values():
                for p in rp.packs:
                    if p.get("_kind") == "gvk" and (rp.file, p["Столбец-замер"]) in cols and p.get("ГВК MD, м") is not None:
                        gvk_by_pack[p["Пачка"] + "|" + p["Заголовок в документе"]] = p
            last_row: Dict[str, gis.Row] = {}
            for rp, r in items:
                gas = not r["Водонасыщенный"]
                hi = r["hi, м"]
                gv = gvk_by_pack.get(r["Пачка"] + "|" + r["Заголовок пачки"])
                below = gv is not None and r["От, м"] >= gv["ГВК MD, м"] - 0.05
                hef = hi if (gas and r["Кг"] is not None and r["Кг"] > (kg_min or gis.KG_MIN) and not below) else 0.0
                note = "; ".join(x for x in (r["Основание"], "ниже ГВК: hэф не считается" if below else "", "водонасыщен" if not gas else "") if x)
                row = gis.Row(sheet=well, well=well, xl_row=0, block=n, label_raw=r["Заголовок пачки"], frm=r["От, м"], to=r["До, м"], kp=r["Пористость"], kg=r["Кг"],
                              kg_text=r["Кг (как в отчёте)"] if r["Кг"] is None or r["Кг мин"] != r["Кг макс"] or _kg(r["Кг (как в отчёте)"])[3] else "",
                              pack=r["Пачка"], color="", hi=hi, hef=hef, kg_hef=hef * (r["Кг"] or 0.0), note=note, status=r["Насыщение"] if (not gas or _clay(r["Насыщение"])) else "")
                b.rows.append(row)
                res.rows.append(row)
                if r["Пачка"]:
                    last_row[r["Пачка"] + "|" + r["Заголовок пачки"]] = row if gas and not below else last_row.get(r["Пачка"] + "|" + r["Заголовок пачки"], row)
            for key, gv in gvk_by_pack.items():
                row = next((x for x in reversed(b.rows) if x.pack == gv["Пачка"] and x.label_raw == gv["Заголовок в документе"] and x.to is not None
                            and abs(x.to - gv["ГВК MD, м"]) < 0.16), None) or last_row.get(key)
                if row is not None:
                    row.gvk_label = "ГВК"
                    row.gvk_abs = gv["ГВК а.о., м"]
                    row.xl["gvk_md"] = gv["ГВК MD, м"]
            res.blocks.append(b)
        out[well] = res
    return out, pd.DataFrame(allrows)


# ------------------------------------------------------------------------------------------------ таблицы выгрузки

INTERNAL = ("_g", "_kind")


def _frame(rows: List[dict], cols: Optional[List[str]] = None) -> pd.DataFrame:
    df = pd.DataFrame([{k: v for k, v in r.items() if k not in INTERNAL} for r in rows])
    if cols:
        for c in cols:
            if c not in df.columns:
                df[c] = None
        df = df[cols + [c for c in df.columns if c not in cols]]
    return df


def templating_frame(reports: List[Report]) -> pd.DataFrame:
    """БД шаблонировок (доходов приборов): то, что дошёл шаблон/прибор, и промысловый забой того же отчёта для сравнения."""
    out = []
    for rep in reports:
        field_bottom = next((b["Глубина, м"] for b in rep.bottoms if b["Вид"] == KIND_FIELD), None)
        art = next((b["Глубина, м"] for b in rep.bottoms if b["Вид"] == KIND_ART), None)
        for b in rep.bottoms:
            if b["Вид"] not in (KIND_TEMPLATE, KIND_STOP):
                continue
            ref = field_bottom if field_bottom is not None else art
            out.append(OrderedDict([
                ("Скважина", rep.well), ("Дата", rep.date), ("Вид", b["Вид"]), ("Глубина, м", b["Глубина, м"]), ("Глубина а.о., м", b["Глубина а.о., м"]),
                ("Забой промысловый/искусственный, м", ref), ("Разница с забоем, м", None if ref is None else round(b["Глубина, м"] - ref, 2)),
                ("Прибор", b["Прибор"]), ("Примечание", b["Примечание"]), ("Источник данных", "отчёт ГИС"), ("Файл", rep.file), ("Источник", b["Источник"]),
                ("Уверенность", b["Уверенность"]), ("Основание", b["Основание"])]))
    cols = ["Скважина", "Дата", "Вид", "Глубина, м", "Глубина а.о., м", "Забой промысловый/искусственный, м", "Разница с забоем, м", "Прибор", "Примечание",
            "Источник данных", "Файл", "Источник", "Уверенность", "Основание"]
    return pd.DataFrame(out, columns=cols)


def reports_frame(reports: List[Report]) -> pd.DataFrame:
    return pd.DataFrame([{
        "Файл": r.file, "Скважина": r.well, "ПХГ": r.storage, "Дата": r.date, "Дата (примечание)": r.date_note, "Альтитуда, м": r.alt, "Категория": r.category,
        "Вид отчёта": r.kind, "Режим ПХГ": r.pxg_mode, "Исполнитель": r.executor, "Интерпретатор": r.interpreter, "Исследовано от, м": r.study_from, "Исследовано до, м": r.study_to,
        "Комплекс ГИС, строк": len(r.complex), "Забой/доход, записей": len(r.bottoms), "Термобарика, точек": len(r.thermo), "Заполнение, записей": len(r.filling),
        "Интервалов": len(r.intervals), "ГВК по датам, строк": len(r.gvk_history), "Ошибка чтения": r.error} for r in reports])


def pack_titles_frame(reports: List[Report], mapping: Optional[Dict[str, str]] = None) -> pd.DataFrame:
    """Лист «Заголовки пачек»: как программа поняла каждый заголовок. Правится и подаётся обратно как файл сопоставления."""
    seen: Dict[str, dict] = OrderedDict()
    for rep in reports:
        for p in rep.packs:
            if p.get("_kind") != "heading":
                continue
            d = seen.setdefault(p["Заголовок в документе"], {"Заголовок в документе": p["Заголовок в документе"], "Пачка": p["Пачка"], "Горизонт": p["Горизонт"],
                                                              "Источник пачки": p["Источник пачки"], "Основание": p["Основание"], "Встречается": 0, "Скважины": set()})
            d["Встречается"] += 1
            d["Скважины"].add(rep.well)
    rows = []
    for d in seen.values():
        d["Скважины"] = ", ".join(sorted(d["Скважины"]))
        rows.append(d)
    return pd.DataFrame(rows, columns=["Заголовок в документе", "Пачка", "Горизонт", "Источник пачки", "Основание", "Встречается", "Скважины"])


def build(reports: List[Report], mapping: Optional[Dict[str, str]] = None, kg_min: float = 0.0) -> Tuple[Dict[str, pd.DataFrame], Dict[str, gis.SheetResult]]:
    """Все листы выгрузки (русские названия столбцов). Ключи — названия листов книги."""
    from . import gis_qc
    good = [r for r in reports if not r.error]
    results, all_iv = to_results(good, kg_min)
    found, _dropped = gis_qc.check_results(results)
    for res in results.values():
        res.issues.extend(i for i in found if i.sheet == res.sheet)
    frames = gis.to_frames(results)
    packs = frames["Пачки"]
    gvk_md: Dict[Tuple[str, int, str], Optional[float]] = {}
    for res in results.values():
        for b in res.blocks:
            for r in b.rows:
                if r.gvk_label and not r.gvk_extra:
                    gvk_md[(res.well, b.block, r.pack)] = r.xl.get("gvk_md")
    if len(packs):
        packs["ГВК глубина, м"] = [gvk_md.get((w, bk, pk), md) for w, bk, pk, md in zip(packs["Скважина"], packs["Замер"], packs["Пачка"], packs["ГВК глубина, м"])]
    issues = pd.DataFrame([i for rep in reports for i in rep.issues])
    gvk_rows = [p for rep in good for p in rep.packs if p.get("_kind") == "gvk"]
    summ_rows = [p for rep in good for p in rep.packs if p.get("_kind") == "summary"]
    out = {
        "Комплекс ГИС": _frame([x for rep in good for x in rep.complex]),
        "Доход шаблона": _frame([x for rep in good for x in rep.bottoms]),
        "Термобарика": _frame([x for rep in good for x in rep.thermo]),
        "Заполнение ствола": _frame([x for rep in good for x in rep.filling]),
        "Пластовое давление": _frame([x for rep in good for x in rep.rpl]),
        "Интервалы": all_iv,
        "ГВК": _frame(gvk_rows),
        "Итоги пачек": _frame(summ_rows),
        "ГВК по датам": _frame([x for rep in good for x in rep.gvk_history]),
        "Выводы (текст)": _frame([x for rep in good for x in rep.summary]),
        "Техсостояние": _frame([x for rep in good for x in rep.tech], gts.COLUMNS),
        "Толщина стенок": _frame([x for rep in good for x in rep.walls], gts.WALL_COLUMNS),
        "Заголовки пачек": pack_titles_frame(good, mapping),
        "Таблицы в отчётах": pd.DataFrame([t for rep in reports for t in rep.tables]),
        "Отчёты": reports_frame(reports),
        "Проверка": issues if len(issues) else pd.DataFrame(columns=["Уровень", "Код", "Файл", "Скважина", "Где", "Сообщение"]),
        "Свод": packs, "Замеры": frames["Замеры"], "Строки БД": frames["Строки"],
    }
    out["_шаблонировки"] = templating_frame(good)
    out["Аннотации"] = annotations_frame(good)
    out["Сверка"] = reconcile_frame(good, all_iv)
    return out, results


def reconcile_frame(reports: List[Report], db_intervals: pd.DataFrame) -> pd.DataFrame:
    """Самопроверка сборки: по каждому отчёту — сколько ячеек исследований со значениями в таблицах, сколько интервалов разобрано и сколько попало в БД.
    Строка с расхождением (не взято ячеек, разобрано ≠ в БД) помечена в «Статус» — такой отчёт надо сверить с оригиналом."""
    in_db = db_intervals.groupby("Файл").size().to_dict() if len(db_intervals) and "Файл" in db_intervals else {}
    same_name: Dict[str, int] = defaultdict(int)      # один и тот же файл в двух папках: строки БД различаются только именем, сверяем по сумме
    for rep in reports:
        same_name[rep.file] += len(rep.intervals)
    rows = []
    for rep in reports:
        tabs = [t for t in rep.tables if "Ячеек со значениями" in t]
        cells, taken, lost = (sum(t[k] for t in tabs) for k in ("Ячеек со значениями", "Интервалов взято", "Не взято"))
        empty = sum(1 for i in rep.issues if i["Код"] == "study_without_intervals")
        parsed, stored = same_name[rep.file], int(in_db.get(rep.file, 0))
        bad = []
        if lost:
            bad.append("не взято ячеек исследований: %d" % lost)
        if empty:
            bad.append("замеры без интервалов: %d" % empty)
        if parsed != stored:
            bad.append("разобрано %d, в БД %d" % (parsed, stored))
        rows.append({"Файл": rep.file, "Скважина": rep.well, "Таблиц интервалов": len(tabs), "Ячеек исследований со значениями": cells, "Интервалов взято из таблиц": taken,
                     "Не взято": lost, "Замеров без интервалов": empty, "Интервалов разобрано": parsed, "Интервалов в БД": stored, "Статус": "; ".join(bad) or "сходится"})
    return pd.DataFrame(rows)


# Русское имя столбца → ключ в таблицах для Атласа/других программ (латиница, метры)
EN = {
    "gis_complex": {"Скважина": "well", "Дата": "date", "Время": "time", "Методы (как в отчёте)": "methods", "Методы (сокращения)": "methods_short", "Аппаратура": "apparatus",
                    "Аппаратура: №/калибровка/сертификат": "apparatus_cert", "Интервал от, м": "from_m", "Интервал до, м": "to_m", "Направление записи": "direction",
                    "Руст нач": "p_set_start", "Руст кон": "p_set_end", "Рзатр нач": "p_ann_start", "Рзатр кон": "p_ann_end", "Качество": "quality",
                    "Примечание": "note", "Файл": "file", "Источник": "source", "Уверенность": "confidence", "Основание": "basis"},
    "gis_templating": {"Скважина": "well", "Дата": "date", "Вид": "kind", "Глубина, м": "depth_m", "Глубина а.о., м": "depth_abs_m",
                       "Забой промысловый/искусственный, м": "field_bottom_m", "Разница с забоем, м": "diff_m", "Прибор": "tool", "Примечание": "note",
                       "Источник данных": "origin", "Файл": "file", "Источник": "source", "Уверенность": "confidence", "Основание": "basis"},
    "gis_thermobaric": {"Скважина": "well", "Дата": "date", "Глубина, м": "depth_m", "Глубина а.о., м": "depth_abs_m", "Пометка к глубине": "depth_kind",
                        "Пометка (как в отчёте)": "depth_note", "Температура, °C": "temp_c", "Давление (как в отчёте)": "pressure_raw", "Единица давления": "pressure_unit",
                        "Давление, кгс/см²": "pressure_kgs", "Файл": "file", "Источник": "source", "Уверенность": "confidence", "Основание": "basis"},
    "gis_filling": {"Скважина": "well", "Дата": "date", "Режим исследования": "regime", "От, м": "from_m", "До, м": "to_m", "Плотность от, г/см³": "density_min",
                    "Плотность до, г/см³": "density_max", "Заполнение (как в отчёте)": "fill_raw", "Заполнение": "fill", "Уровень жидкости, м": "level_m",
                    "Уровень (как в отчёте)": "level_raw", "Откуда": "origin", "Файл": "file", "Источник": "source", "Уверенность": "confidence", "Основание": "basis"},
    "gis_pressure_rpl": {"Скважина": "well", "Дата отчёта": "report_date", "Дата замера": "date", "Давление (как в отчёте)": "pressure_raw", "Единица давления": "pressure_unit",
                         "Давление, кгс/см²": "pressure_kgs", "Как в отчёте": "text", "Файл": "file", "Источник": "source", "Уверенность": "confidence", "Основание": "basis"},
    "gis_annotations": {"Скважина": "well", "Дата": "date", "Пачка": "pack", "Вид": "kind", "Текст": "text", "От, м": "from_m", "До, м": "to_m", "Файл": "file",
                        "Источник": "source", "Уверенность": "confidence"},
    "gis_gvk_history": {"Скважина": "well", "Дата": "date", "Режим ПХГ": "pxg_mode", "Заголовок пачки": "pack_title", "Пачка": "pack", "ГВК MD, м": "gvk_md_m",
                        "ГВК а.о., м": "gvk_abs_m", "Полностью газонасыщена": "fully_gas", "Δh по стволу, м": "delta_h_m", "Уровень воды/жидкости, м": "level_m",
                        "Рпл, кгс/см²": "p_res_kgs", "ГВК (как в отчёте)": "gvk_raw", "Файл": "file", "Источник": "source", "Уверенность": "confidence", "Основание": "basis"},
}
EN["gis_tech_state"] = {"Скважина": "well", "Дата": "date", "Вид": "kind", "Есть": "present", "Где": "where", "От, м": "from_m", "До, м": "to_m",
                        "Интервалы": "intervals", "Нг, м": "h_gas_m", "Кг (как в отчёте)": "kg_raw", "Насыщение": "saturation", "Колонна": "string",
                        "Толщина мин, мм": "wall_min_mm", "Толщина макс, мм": "wall_max_mm", "Метод": "method", "Текст": "text", "Файл": "file",
                        "Источник": "source", "Уверенность": "confidence"}
# толщина по трубам — не «Замеры забоя»: свои имена глубин (pipe_top_m / pipe_bottom_m), иначе импорт Атласа принимает таблицу за забой (well, date, bottom_m)
EN["gis_wall_thickness"] = {"Скважина": "well", "Дата": "date", "Колонна": "string", "№ трубы": "pipe_no", "Кровля, м": "pipe_top_m", "Подошва, м": "pipe_bottom_m",
                            "Длина, м": "pipe_length_m", "Толщина, мм": "wall_mm", "Примечание": "note", "Файл": "file", "Источник": "source"}
FORMAT_NAME, FORMAT_VERSION = "gis_report_db", 1
TEMPLATING_FORMAT = "templating_db"


def _en(frame: pd.DataFrame, names: Dict[str, str]) -> pd.DataFrame:
    out = frame.reindex(columns=list(names)).rename(columns=names)
    for c in out.columns:
        if c in ("date", "report_date"):
            out[c] = pd.to_datetime(out[c], errors="coerce")
    return out


def _write_pair(table: pd.DataFrame, out_dir: str, name: str) -> List[str]:
    pq, csv = os.path.join(out_dir, name + ".parquet"), os.path.join(out_dir, name + ".csv")
    table.to_parquet(pq, index=False)
    table.to_csv(csv, index=False, sep=";", encoding="utf-8-sig", decimal=",", date_format="%Y-%m-%d")
    return [pq, csv]


SHEET_ORDER = ("Свод", "Замеры", "Интервалы", "Комплекс ГИС", "Доход шаблона", "Термобарика", "Пластовое давление", "Заполнение ствола", "ГВК", "Итоги пачек", "ГВК по датам",
               "Выводы (текст)", "Техсостояние", "Толщина стенок", "Заголовки пачек", "Таблицы в отчётах", "Сверка", "Отчёты", "Проверка", "Строки БД", "Аннотации", "_шаблонировки")
PERCENT = ("Кг", "Пористость", "Кг мин", "Кг макс", "Кг ср.взв", "Кг ср.взв (весь замер)")


def _write_book(frames: Dict[str, pd.DataFrame], path: str, order=SHEET_ORDER) -> None:
    wide = ("Описание", "Сообщение", "Текст", "Основание", "Заголовок пачки", "Заголовок в документе", "Методы (как в отчёте)")
    with pd.ExcelWriter(path, engine="xlsxwriter", datetime_format="dd.mm.yyyy", date_format="dd.mm.yyyy") as xw:
        pct = xw.book.add_format({"num_format": "0.0%"})
        for name in order:
            frame = frames.get(name)
            if frame is None:
                continue
            frame.to_excel(xw, sheet_name=name[:31], index=False)
            sheet = xw.sheets[name[:31]]
            sheet.freeze_panes(1, 0)
            for i, col in enumerate(frame.columns):
                width = 50 if col in wide else 13
                sheet.set_column(i, i, max(width, min(len(str(col)) + 2, 26)), pct if col in PERCENT else None)


def with_methods(obs: pd.DataFrame, complex_: pd.DataFrame) -> pd.DataFrame:
    """Столбец `methods` в `gis_observations`: методы выполненного комплекса ГИС замера (по скважине и дате; нет отчёта с комплексом — пусто).
    Нужен таблице 5.3 «Авторского надзора» в Атласе; прежняя «База ГИС» этого столбца не имеет."""
    obs = obs.copy()
    if not len(complex_):
        obs["methods"] = ""
        return obs
    c = complex_.copy()
    c["_d"] = pd.to_datetime(c["Дата"], errors="coerce").dt.normalize()
    by = {k: "; ".join(OrderedDict.fromkeys(x for v in g["Методы (сокращения)"] for x in str(v).split("; ") if x)) for k, g in c.groupby(["Скважина", "_d"])}
    obs["methods"] = [by.get((w, pd.Timestamp(d).normalize()), "") if pd.notna(d) else "" for w, d in zip(obs["well"], obs["date"])]
    return obs


def _report_key(file, well, date):
    from . import ocr_blocks

    return ocr_blocks.ocr_stem(os.path.basename(str(file))), str(well), pd.Timestamp(date).date() if pd.notna(date) else None


def _previous_book(path: str) -> Dict[str, pd.DataFrame]:
    with pd.ExcelFile(path, engine="openpyxl") as book:
        required = {"Свод", "Замеры", "Строки БД", "Отчёты"}
        if not required.issubset(book.sheet_names):
            raise ValueError("Выберите книгу «БД_ГИС_из_отчётов.xlsx» с листами «Свод», «Замеры», «Строки БД» и «Отчёты».")
        tables = {name: pd.read_excel(book, sheet_name=name, dtype=object) for name in SHEET_ORDER if name in book.sheet_names}
    for frame in tables.values():
        for col in ("Скважина", "Лист"):
            if col in frame:
                frame[col] = frame[col].astype("string")
    for name in ("Свод", "Строки БД"):
        tables[name]["Пачка"] = tables[name]["Пачка"].fillna("")
    # В прежних выгрузках эти таблицы были только в сопутствующих файлах.
    folder = os.path.dirname(path)
    for book_key, table in (("Аннотации", "gis_annotations"), ("_шаблонировки", "gis_templating")):
        parquet = os.path.join(folder, table + ".parquet")
        if book_key not in tables and os.path.isfile(parquet) and os.path.isfile(os.path.join(folder, "gis_report_meta.json")):
            tables[book_key] = pd.read_parquet(parquet).rename(columns={en: ru for ru, en in EN[table].items()})
    return tables


def _append_frames(previous: Dict[str, pd.DataFrame], current: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
    # Номера замеров назначаются при разборе отчётов заново по каждой скважине.
    old = previous["Замеры"]
    last = pd.to_numeric(old["Замер"], errors="coerce").groupby(old["Скважина"]).max() if len(old) else pd.Series(dtype=float)
    for name in ("Замеры", "Свод", "Строки БД"):
        frame = current[name]
        if len(frame):
            frame["Замер"] = frame["Замер"] + frame["Скважина"].map(last).fillna(0).astype(int)
    out = {}
    for name, new in current.items():
        old = previous.get(name)
        if old is None or old.empty:
            out[name] = new
        elif new.empty:
            out[name] = old
        else:
            out[name] = pd.concat([old, new], ignore_index=True)
    titles = out["Заголовки пачек"]
    if len(titles):
        out["Заголовки пачек"] = titles.drop_duplicates("Заголовок в документе")
    return out


def export(reports: List[Report], out_dir: str, mapping: Optional[Dict[str, str]] = None, kg_min: float = 0.0,
           source: str = "", previous: str = "") -> Tuple[List[str], Dict[str, pd.DataFrame]]:
    """Выгрузка книги и таблиц Атласа, при необходимости с сохранением строк предыдущей книги."""
    import json
    from . import append_mode, gis_export
    os.makedirs(out_dir, exist_ok=True)
    prior = _previous_book(previous) if previous else None
    if prior and not prior["Отчёты"].empty:
        old_reports = prior["Отчёты"]
        old_reports = old_reports[old_reports["Ошибка чтения"].astype("string").fillna("").eq("")]
        known = {_report_key(f, w, d) for f, w, d in zip(old_reports["Файл"], old_reports["Скважина"], old_reports["Дата"])}
        new_reports = [r for r in reports if _report_key(r.file, r.well, r.date) not in known]
        if len(new_reports) < len(reports):
            print("Пропущено отчётов, уже внесённых в БД ГИС: %d" % (len(reports) - len(new_reports)))
        reports = new_reports
    frames, _results = build(reports, mapping, kg_min)
    if prior:
        frames = _append_frames(prior, frames)
    book = os.path.join(out_dir, "БД_ГИС_из_отчётов.xlsx")
    append_mode.atomic_write(book, lambda temp: _write_book(frames, temp))
    files = [book]
    atlas = gis_export.atlas_tables({"Замеры": frames["Замеры"], "Пачки": frames["Свод"], "Строки": frames["Строки БД"]})
    bottom = None
    ds = frames["Доход шаблона"]
    if len(ds):
        bottom = ds[ds["Вид"].isin([KIND_TEMPLATE, KIND_STOP])].rename(columns={"Вид": "Вид"})[["Скважина", "Дата", "Глубина, м", "Вид"]]
    atlas["gis_observations"] = with_methods(atlas["gis_observations"], frames["Комплекс ГИС"])
    files += gis_export.write_tables(atlas, out_dir, source, bottom)
    extra = {"gis_complex": frames["Комплекс ГИС"], "gis_thermobaric": frames["Термобарика"], "gis_filling": frames["Заполнение ствола"],
             "gis_pressure_rpl": frames["Пластовое давление"], "gis_gvk_history": frames["ГВК по датам"], "gis_templating": frames["_шаблонировки"],
             "gis_annotations": frames["Аннотации"], "gis_tech_state": frames["Техсостояние"], "gis_wall_thickness": frames["Толщина стенок"]}
    meta_path = os.path.join(out_dir, "gis_report_meta.json")
    meta = {"format": FORMAT_NAME, "version": FORMAT_VERSION, "created": dt.datetime.now().isoformat(timespec="seconds"), "source": source,
            "reports": len(frames["Отчёты"]), "wells": frames["Отчёты"].get("Скважина", pd.Series(dtype=str)).nunique(), "tables": {}}
    for name, fr in extra.items():
        t = _en(fr, EN[name]) if len(fr.columns) else pd.DataFrame(columns=list(EN[name].values()))
        files += _write_pair(t, out_dir, name)
        meta["tables"][name] = {"rows": int(len(t)), "columns": list(t.columns)}
    with open(meta_path, "w", encoding="utf8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    files.append(meta_path)
    # отдельная БД шаблонировок (доходов приборов): на неё потом накладывается шаблонировка из «Конструкции из Word»
    tdb = os.path.join(out_dir, "БД_шаблонировок.xlsx")
    _write_book({"Шаблонировки": frames["_шаблонировки"]}, tdb, ("Шаблонировки",))
    tmeta = os.path.join(out_dir, "templating_db_meta.json")
    with open(tmeta, "w", encoding="utf8") as f:
        json.dump({"format": TEMPLATING_FORMAT, "version": 1, "created": meta["created"], "source": source,
                   "table": "gis_templating", "rows": int(len(frames["_шаблонировки"])),
                   "note": "первоначальная база из отчётов ГИС; шаблонировка из «Конструкции из Word» накладывается поверх по скважине и дате"}, f, ensure_ascii=False, indent=2)
    files += [tdb, tmeta]
    return files, frames
