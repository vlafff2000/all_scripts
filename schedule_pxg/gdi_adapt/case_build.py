"""Рабочая папка тестового прогона: копия .data с расписанием, обрезанным на дату ГДИ, режимами ГДИ и мультами.

Оригинал модели не меняется никогда. Большие файлы сетки и свойств не копируются: пути INCLUDE в копии абсолютные
(указывают на оригинал, только чтение). Копируется только то, что tNavigator перезаписывает при рестарте: папка RESULTS
(десятки ГБ, копируется один раз и переиспользуется всеми итерациями).
Расписание: INCLUDE секции SCHEDULE до файла с датой ГДИ остаются прежними, файл с датой ГДИ заменяется своей обрезанной
копией с тестовым блоком, все INCLUDE после него убираются. Расписание прямо в .data (не в include) и вложенные include
после даты ГДИ не поддерживаются: понятная ошибка, а не молчаливо неверный прогон.
"""
from __future__ import annotations

import os
import re
import shutil
from datetime import datetime
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from tnav_results.include_paths import _strip_comment, find_include, include_candidates, include_record

from . import regime_run as rr
from .data_patch import _clean, _date, _read, scan_dates
from .outputs import MONTHS

_START_RE = re.compile(r'^\s*START\b', re.I)
_SECTIONS = ('RUNSPEC', 'GRID', 'EDIT', 'PROPS', 'REGIONS', 'SOLUTION', 'SUMMARY', 'SCHEDULE')


class CaseError(ValueError):
    pass


def model_start(text: str) -> datetime:
    """Дата START модели (нужна для дней от начала расчёта в RSM)."""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if _START_RE.match(_clean(ln) or ''):
            for nxt in lines[i + 1:i + 4]:
                toks = _clean(nxt).replace('/', ' ').split()
                d = _date(toks)
                if d:
                    return d
    raise CaseError('в .data не найдена дата START')


def _include_name(line: str) -> str:
    """Имя файла из строки INCLUDE: в кавычках (внутри могут быть «/», например 'inc/sch.inc' /) или без кавычек до завершающего « /»."""
    m = re.match(r"""^\s*(['"])(.*?)\1""", line)
    if m:
        return m.group(2)
    return re.split(r'\s+/|/\s*$', line.strip(), maxsplit=1)[0].strip()


_INCLUDE = re.compile(r'^INCLUDE(?=\s|$)\s*(.*)$', re.I)


def include_records(lines: Sequence[str]) -> List[Tuple[int, int, str]]:
    """Начальная и последняя строки INCLUDE и путь."""
    out = []
    i = 0
    while i < len(lines):
        line = lines[i].lstrip()
        match = _INCLUDE.fullmatch(_strip_comment(line).strip()) if line[:7].upper() == 'INCLUDE' else None
        if not match:
            i += 1
            continue
        try:
            last, name = include_record(lines, i, match.group(1))
        except ValueError as exc:
            raise CaseError(f'Некорректный INCLUDE: {exc}') from exc
        out.append((i, last, name))
        i = last + 1
    return out


def _abs(name: str, src_dir: str, model_dir: Optional[str] = None) -> str:
    """Разрешает INCLUDE от текущего файла с запасным поиском от исходного .DATA."""
    return find_include(name, src_dir, model_dir) or include_candidates(name, src_dir, model_dir)[0]


def require_include(name: str, folder: str, model_dir: str) -> str:
    path = find_include(name, folder, model_dir)
    if path:
        return path
    candidates = ' · '.join(include_candidates(name, folder, model_dir))
    raise CaseError(f'Не найден INCLUDE «{name}». Проверены пути {candidates}.')


def _rewrite_include(lines: List[str], first: int, last: int, new_name: str) -> None:
    quote = '"' if "'" in new_name else "'"
    record = f'{quote}{new_name}{quote} /'
    if first == last:
        lines[first] = 'INCLUDE ' + record
        return
    lines[first] = 'INCLUDE'
    for i in range(first + 1, last):
        if _strip_comment(lines[i]).strip():
            lines[i] = ''
    lines[last] = record


def abs_includes(lines: Sequence[str], orig_dir: str, model_dir: Optional[str] = None) -> List[str]:
    """В рабочей копии INCLUDE указывают на файлы исходной модели."""
    out = list(lines)
    for i, j, name in include_records(out):
        _rewrite_include(out, i, j, _abs(name, orig_dir, model_dir))
    return out


def expand_includes(lines: Sequence[str], folder: str, model_dir: str, seen=(), check=None):
    """Чтение вложенных файлов по порядку исполнения, с сохранением корня .DATA."""
    cursor = 0
    for i, j, name in include_records(lines):
        yield from lines[cursor:i]
        path = require_include(name, folder, model_dir)
        canonical = os.path.normcase(os.path.realpath(path))
        if canonical in seen:
            raise CaseError('Циклический INCLUDE: ' + path)
        text, _ = _read(path)
        child = text.splitlines()
        if check:
            check(path, child, len(seen))
        yield from expand_includes(child, os.path.dirname(path), model_dir, (*seen, canonical), check)
        cursor = j + 1
    yield from lines[cursor:]


def _split_sections(lines: List[str]) -> Tuple[int, int]:
    """Индекс строки SCHEDULE и конца секции (строка END или конец файла)."""
    sched = next((i for i, ln in enumerate(lines) if _clean(ln).upper() == 'SCHEDULE'), None)
    if sched is None:
        raise CaseError('в .data нет секции SCHEDULE')
    end = next((i for i in range(len(lines) - 1, sched, -1) if _clean(lines[i]).upper() == 'END'), len(lines))
    return sched, end


_RU_MONTHS = {'ЯНВ': 1, 'ФЕВ': 2, 'МАР': 3, 'АПР': 4, 'МАЙ': 5, 'ИЮН': 6, 'ИЮЛ': 7, 'АВГ': 8, 'СЕН': 9, 'ОКТ': 10, 'НОЯ': 11, 'ДЕК': 12,
              'JAN': 1, 'FEB': 2, 'MAR': 3, 'APR': 4, 'MAY': 5, 'JUN': 6, 'JUL': 7, 'AUG': 8, 'SEP': 9, 'OCT': 10, 'NOV': 11, 'DEC': 12}
_REPORT_DATE = re.compile(r'(?:ОТЧ[ЕЁ]Т N|FINISH REPORT N)\s+\d+\s+(?:ДЕНЬ|FOR DAY)\s+[0-9.]+\s+(?:ДАТА|ON)\s+(\d{1,2})\s+([A-Za-zА-Яа-я]{3})\w*\s+(\d{4})')


def report_dates(path: str) -> List[datetime]:
    """Даты всех отчётных шагов расчёта модели (result.log): tNavigator сам вставляет шаги между DATES, и номера шагов рестарта
    считаются вместе с ними."""
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError:
        return []
    text = raw.decode('utf-8', 'replace')
    out: List[datetime] = []
    for m in _REPORT_DATE.finditer(text):
        mon = _RU_MONTHS.get(m.group(2).upper())
        if mon:
            try:
                out.append(datetime(int(m.group(3)), mon, int(m.group(1))))
            except ValueError:
                pass
    return out


def add_report_dates(files: Sequence[List[str]], extra: Sequence[datetime]) -> Tuple[List[List[str]], int]:
    """Вставляет в расписание (список файлов по порядку, строки) записи DATES на даты отчётных шагов, которых там нет, перед первой
    более поздней датой. Файлы без вставок возвращаются тем же объектом. Возвращает (файлы, число вставок)."""
    files = [list(f) for f in files]
    items = []
    for fi, lines in enumerate(files):
        for b in scan_dates(lines):
            items += [(fi, i, d) for i, d in b['items']]
    have = {d for _, _, d in items}
    todo = sorted(d for d in set(extra) if d not in have)
    ins: Dict[Tuple[int, int], List[datetime]] = {}
    n = 0
    for d in todo:
        nxt = next(((fi, i) for fi, i, x in items if x > d), None)
        if nxt is None or not any(x < d for _, _, x in items):
            continue                                                  # до первой или после последней даты расписания - не трогаем
        ins.setdefault(nxt, []).append(d)
        n += 1
    for (fi, i), ds in sorted(ins.items(), key=lambda kv: (kv[0][0], -kv[0][1])):
        files[fi][i:i] = [f'{d.day:02d} {MONTHS[d.month - 1]} {d.year}\t/' for d in ds]
    return files, n


def read_schedule_file(path: str, model_dir: str) -> Tuple[str, str]:
    text, encoding = _read(path)
    lines = text.splitlines()
    if not scan_dates(lines) and include_records(lines):
        expanded = list(expand_includes(lines, os.path.dirname(path), model_dir,
                                        (os.path.normcase(os.path.realpath(path)),)))
        if scan_dates(expanded):
            # Файл-обёртка календаря: разрезать нужно по датам его содержимого.
            return '\n'.join(expanded), 'utf-8'
    return text, encoding


def _check_day_include(path, lines, depth):
    if scan_dates(lines) or any(_clean(line).upper() in ('TSTEP', 'TIME', 'END') for line in lines):
        raise CaseError('Вложенный INCLUDE на дату ГДИ содержит изменение времени модели: ' + path)


def build_case(src_data: str, workdir: str, start: datetime, regimes: Dict[str, Sequence[float]], mults: Optional[list] = None,
               wells: Optional[Sequence[str]] = None, name: str = 'T', step_days: int = 1, extra_lines: Sequence[str] = (), work_min: float = 60.0,
               rest_min: float = 30.0, work_steps: int = 1, prefix_only: bool = False) -> dict:
    """Пишет в workdir копию модели под тестовый прогон. Возвращает {data, include, steps, model_start, hist_rates, notes}."""
    src_data = os.path.abspath(src_data)
    src_dir = os.path.dirname(src_data)
    workdir = os.path.abspath(workdir)
    if os.path.normcase(workdir) == os.path.normcase(src_dir):
        raise CaseError('рабочая папка не может совпадать с папкой модели: оригинал менять нельзя')
    text, enc = _read(src_data)
    nl = '\r\n' if '\r\n' in text else '\n'
    lines = [ln.rstrip('\r') for ln in text.split('\n')]
    m_start = model_start(text)
    sched, end = _split_sections(lines)
    head, body = lines[:sched + 1], lines[sched + 1:end]
    notes: List[str] = []

    # --- до SCHEDULE: пути include абсолютные, SUMMARY - свой ---
    wells = list(wells) if wells else list(regimes)
    head = abs_includes(head, src_dir)
    head_text = rr.set_summary(nl.join(head), rr.summary_block(wells))

    # --- SCHEDULE: include по порядку до файла с датой ГДИ ---
    recs = include_records(body)
    inline_dates = [k for k, ln in enumerate(body) if _clean(ln).upper() == 'DATES']
    if inline_dates:
        raise CaseError('в секции SCHEDULE файла .data есть DATES вне include: такое расписание пока не поддерживается')
    if not recs:
        raise CaseError('в секции SCHEDULE нет INCLUDE: расписание прямо в .data пока не поддерживается')
    prior: List[str] = []
    kept: List[Tuple[int, int, str]] = []
    kept_files: List[Tuple[List[str], str]] = []
    cut = None
    cursor = 0
    for i, j, nm in recs:
        prior.extend(body[cursor:i])
        cursor = j + 1
        try:
            path = require_include(nm, src_dir, src_dir)
        except CaseError as exc:
            raise CaseError(f'Нет файла расписания: в .data записано «{nm}». {exc}') from exc
        t, e = read_schedule_file(path, src_dir)
        lns = [ln.rstrip('\r') for ln in t.split('\n')]
        if any(d >= start for b in scan_dates(lns) for _, d in b['items']):
            cut = (i, j, nm, t, e)
            break
        kept.append((i, j, nm))
        kept_files.append((lns, e))
        prior.extend(expand_includes(lns, os.path.dirname(path), src_dir, (os.path.normcase(os.path.realpath(path)),)))
    if cut is None:
        raise CaseError(f'в расписании нет дат не раньше {start:%d.%m.%Y}: на дату ГДИ модель не считана')
    i, j, nm, t, e = cut
    # отчётные шаги, которые tNavigator добавил при расчёте оригинала: в рабочем расписании они нужны, иначе номера шагов расходятся
    # с картами рестарта оригинала («рестарт с шага N невозможен»)
    kept_names = {k: _abs(n, src_dir) for k, (_, _, n) in enumerate(kept)}
    base = os.path.splitext(os.path.basename(src_data))[0]
    extra = [d for d in report_dates(os.path.join(src_dir, 'RESULTS', base, 'result.log')) if d < start]
    if extra:
        cut_lines = [ln.rstrip('\r') for ln in t.split('\n')]
        patched, n_extra = add_report_dates([f for f, _ in kept_files] + [cut_lines], extra)
        if n_extra:
            os.makedirs(workdir, exist_ok=True)
            for k, (lns, enc_k) in enumerate(kept_files):
                if patched[k] != lns:
                    name_k = f'sch_k{k}.inc'
                    with open(os.path.join(workdir, name_k), 'w', encoding=enc_k if enc_k != 'utf-8-sig' else 'utf-8', newline='') as f:
                        f.write(nl.join(abs_includes(patched[k], os.path.dirname(kept_names[k]), src_dir)))
                    kept_names[k] = name_k
            t = nl.join(patched[-1])
            notes.append(f'в расписание добавлено отчётных шагов оригинала: {n_extra} (номера шагов рестарта совпадут с картами модели)')
    t = nl.join(abs_includes([ln.rstrip('\r') for ln in t.split('\n')], os.path.dirname(path), src_dir))   # вложенные include - абсолютными путями на оригинал
    inc_name = f'sch_{name}.inc'
    if prefix_only:
        sched_text, steps, rep = nl.join(rr.cut_schedule(t, start, preserve_mults=True)), [], {'hist_rates': {}}
    else:
        # Команды даты могут лежать в следующем INCLUDE, после файла, заканчивающегося DATES.
        # Забираем только начало последующих файлов до следующей даты, сохраняя исходные пути.
        continuation = []
        blocks = scan_dates(t.splitlines())
        if blocks and blocks[-1]['items'] and blocks[-1]['items'][-1][1] == start:
            for _, _, following_name in recs[len(kept) + 1:]:
                following_path = require_include(following_name, src_dir, src_dir)
                following, _ = read_schedule_file(following_path, src_dir)
                following_lines = abs_includes(following.splitlines(), os.path.dirname(following_path), src_dir)
                following_dates = scan_dates(following_lines)
                prefix = following_lines[:following_dates[0]['start']] if following_dates else following_lines
                if any(_clean(line).upper() in ('TSTEP', 'TIME', 'END') for line in prefix):
                    raise CaseError(f'На дату ГДИ {start:%d.%m.%Y} исходное расписание содержит TSTEP, TIME или END. '
                                    'Невозможно безопасно совместить его с режимами ГДИ.')
                continuation.extend(prefix)
                if following_dates:
                    break
        previous = rr.cut_schedule(t, start, preserve_mults=True)
        prior.extend(expand_includes(previous, src_dir, src_dir))
        original_day = rr.events_on_date(t, start, preserve_mults=True) + continuation
        history_on_day = list(expand_includes(original_day, src_dir, src_dir, check=_check_day_include))
        sched_text, steps, rep = rr.build_test_schedule(t, start, regimes, mults, step_days, extra_lines,
                                                       work_min=work_min, rest_min=rest_min, work_steps=work_steps,
                                                       day_lines=continuation, day_history=history_on_day, preserve_mults=True, history_before=prior)
    os.makedirs(workdir, exist_ok=True)
    with open(os.path.join(workdir, inc_name), 'w', encoding=e if e != 'utf-8-sig' else 'utf-8', newline='') as f:
        f.write(sched_text)
    new_body = body[:j + 1]
    for k, (ii, jj, nn) in enumerate(kept):
        _rewrite_include(new_body, ii, jj, kept_names[k])
    _rewrite_include(new_body, i, j, inc_name)
    data_name = os.path.basename(src_data)
    data_text = head_text + nl + nl.join(new_body + ['', 'END', ''])
    dest = os.path.join(workdir, data_name)
    with open(dest, 'w', encoding=enc if enc != 'utf-8-sig' else 'utf-8', newline='') as f:
        f.write(data_text)
    if len(recs) > len(kept) + 1:
        notes.append(f'include после даты ГДИ ({len(recs) - len(kept) - 1} шт.) в копию не включены')
    return {'data': dest, 'include': os.path.join(workdir, inc_name), 'steps': steps, 'model_start': m_start,
            'hist_rates': rep['hist_rates'], 'notes': notes}


def _link_dir(src: str, dst: str) -> str:
    """Ссылка dst -> src на папку: символическая (Linux, РЕД ОС), на Windows junction (mklink /J, права администратора не нужны).
    Возвращает 'ссылка' или 'копия' (копируется только если ссылку создать нельзя, например junction на сетевой диск)."""
    try:
        if os.name == 'nt':
            import subprocess
            r = subprocess.run(['cmd', '/c', 'mklink', '/J', dst, src], capture_output=True)
            if r.returncode != 0 or not os.path.isdir(dst):
                raise OSError(r.stderr.decode('cp866', 'replace') or 'mklink не удался')
        else:
            os.symlink(src, dst, target_is_directory=True)
        return 'ссылка'
    except OSError:
        shutil.copytree(src, dst)
        return 'копия'


TEXT_EXT = ('.txt', '.inc', '.include', '.dat', '.data', '.sch', '.tab', '.ev', '.grdecl', '.prop', '.props', '.pvt', '.vfp', '.csv', '.tsv',
            '.ini', '.cfg', '.json', '.xml')            # текстовые файлы модели: из прочих папок копируются только они (настраивается)
FULL_DIRS = ('include', 'user')                         # папки, имя которых начинается так (без учёта регистра), подключаются целиком: INCLUDE, USER, user_data


def _full_dir(name: str, full_dirs: Sequence[str]) -> bool:
    n = name.casefold()
    return any(n.startswith(str(p).strip().casefold()) for p in full_dirs if str(p).strip())


def _copy_text_tree(src: str, dst: str, exts: Sequence[str]) -> int:
    """Копирует из src в dst (с сохранением иерархии) только файлы с текстовыми расширениями; уже совпадающие по размеру не трогает.
    Возвращает число скопированных файлов. Ссылки на папки не раскрываются."""
    ext = {e.casefold() if e.startswith('.') else '.' + e.casefold() for e in exts if str(e).strip()}
    n = 0
    for root, _, files in os.walk(src):
        for f in files:
            if os.path.splitext(f)[1].casefold() not in ext:
                continue
            s_f = os.path.join(root, f)
            d_f = os.path.join(dst, os.path.relpath(s_f, src))
            if os.path.exists(d_f) and os.path.getsize(d_f) == os.path.getsize(s_f):
                continue
            os.makedirs(os.path.dirname(d_f), exist_ok=True)
            shutil.copy2(s_f, d_f)
            n += 1
    return n


def link_model_folders(src_dir: str, workdir: str, data_name: str = '', text_ext: Optional[Sequence[str]] = None,
                       full_dirs: Optional[Sequence[str]] = None) -> List[str]:
    """Папки модели рядом с .data. INCLUDE, USER и близкие по имени (full_dirs) подключаются в рабочую папку ссылкой на оригинал целиком
    (tNavigator ищет относительные файлы рядом с рабочим .data, читать их можно прямо из оригинала). Из остальных папок (GRID, PVT и т.п.)
    копируются с сохранением иерархии только текстовые файлы (text_ext), остальные, часто тяжёлые, не берутся. RESULTS здесь не трогаем
    (ensure_results копирует только нужную модель). Уже существующие в workdir ссылки и папки не перезаписываются, в папку-копию
    недостающие текстовые файлы добавляются. Возвращает записи о сделанном."""
    src_dir, workdir = os.path.abspath(src_dir), os.path.abspath(workdir)
    exts = TEXT_EXT if text_ext is None else text_ext
    fulls = FULL_DIRS if full_dirs is None else full_dirs
    notes: List[str] = []
    os.makedirs(workdir, exist_ok=True)
    for name in sorted(os.listdir(src_dir)):
        full = os.path.join(src_dir, name)
        dst = os.path.join(workdir, name)
        if name.casefold() == 'results' or not os.path.isdir(full):
            continue
        if os.path.normcase(workdir).startswith(os.path.normcase(os.path.abspath(full) + os.sep)) or os.path.normcase(full) == os.path.normcase(workdir):
            continue
        if _full_dir(name, fulls):
            if not os.path.lexists(dst):
                notes.append(f'{name}: {_link_dir(full, dst)}')
        elif not os.path.islink(dst):
            n = _copy_text_tree(full, dst, exts)
            if n:
                notes.append(f'{name}: скопировано текстовых файлов {n}')
    return notes


def results_files(src_dir: str, base: str) -> List[str]:
    """Файлы результатов ТОЛЬКО модели base (имя .data без расширения): подпапка RESULTS/<base> и файлы RESULTS/<base>.* (журнал запуска).
    В RESULTS могут лежать результаты многих моделей, остальные не копируются. Имя подпапки сверяется без учёта регистра; если подпапки
    нет или подходит несколько - ошибка с перечнем найденного (какую брать, решает инженер: молча копировать всё нельзя)."""
    res = os.path.join(src_dir, 'RESULTS')
    subs = sorted(n for n in os.listdir(res) if os.path.isdir(os.path.join(res, n)))
    hit = [n for n in subs if n == base] or [n for n in subs if n.casefold() == base.casefold()]
    if not hit:
        raise CaseError(f'в RESULTS нет подпапки «{base}» (имя .data без расширения): рестарт невозможен. Найдены подпапки: '
                        f'{", ".join(subs) or "нет"}. Укажите .data, для которого модель была посчитана, или переименуйте подпапку.')
    if len(hit) > 1:
        raise CaseError(f'в RESULTS несколько подпапок, подходящих под «{base}» по имени: {", ".join(hit)}. Оставьте одну.')
    sub = os.path.join(res, hit[0])
    files = [os.path.join(r, f) for r, _, fs in os.walk(sub) for f in fs]
    pre = hit[0].casefold() + '.'
    files += [os.path.join(res, n) for n in sorted(os.listdir(res)) if os.path.isfile(os.path.join(res, n)) and n.casefold().startswith(pre)]
    return files


def ensure_results(src_dir: str, workdir: str, progress: Optional[Callable[[int, int], None]] = None, min_free_gb: float = 20.0,
                   data_name: str = '') -> str:
    """Копия результатов модели (restart-файлы) в workdir/RESULTS; уже есть - не копируется. Нужен запас свободного места.
    data_name - имя .data (с расширением или без): копируются только результаты этой модели, а не вся папка RESULTS."""
    src = os.path.join(src_dir, 'RESULTS')
    dst = os.path.join(workdir, 'RESULTS')
    if not os.path.isdir(src):
        if os.path.isdir(dst):
            return dst
        raise CaseError(f'нет папки результатов модели «{src}»: рестарт невозможен')
    base = os.path.splitext(os.path.basename(data_name))[0] if data_name else ''
    # копия уже есть - сверяем с оригиналом: её могли сделать, пока модель ещё считалась, тогда в ней нет поздних шагов рестарта
    files = results_files(src_dir, base) if base else [os.path.join(r, f) for r, _, fs in os.walk(src) for f in fs]
    todo = []
    for f in files:
        d = os.path.join(dst, os.path.relpath(f, src))
        if os.path.exists(d) and os.path.samefile(f, d):
            raise CaseError('RESULTS рабочей папки указывает на оригинал. Выберите отдельную папку.')
        original = os.stat(f)
        try:
            copy = os.stat(d)
        except FileNotFoundError:
            copy = None
        if copy is None or (copy.st_size, copy.st_mtime_ns) != (original.st_size, original.st_mtime_ns):
            todo.append(f)
    if not todo:
        return dst
    total = sum(os.path.getsize(f) for f in todo)
    os.makedirs(workdir, exist_ok=True)
    free = shutil.disk_usage(workdir).free
    if free < total + min_free_gb * 2 ** 30:
        raise CaseError(f'мало места: для копии RESULTS нужно {total / 2**30:.0f} ГБ и запас {min_free_gb:g} ГБ, свободно {free / 2**30:.0f} ГБ')
    done = 0
    for f in todo:
        d = os.path.join(dst, os.path.relpath(f, src))
        os.makedirs(os.path.dirname(d), exist_ok=True)
        part = d + '.part'                                  # под своим именем файл появляется только целым: обрыв не оставит «готовую» обрезанную копию
        try:
            shutil.copyfile(f, part)
            shutil.copystat(f, part)
            if os.path.getsize(part) != os.path.getsize(f):
                raise OSError(f'копия «{os.path.basename(f)}» неполная')
            os.replace(part, d)
        except BaseException:
            if os.path.exists(part):
                os.remove(part)
            raise
        done += os.path.getsize(f)
        if progress:
            progress(done, total)
    return dst


def restart_step_from_times(times: Sequence[float], t: float) -> int:
    """Номер шага рестарта для отчётного времени t (дни от START): индекс t в списке времён отчёта (с нуля, строка t=0 - шаг 0)."""
    ts = list(times)
    if t in ts:
        return ts.index(t)
    before = [k for k, x in enumerate(ts) if x <= t]
    if not before:
        raise CaseError('время расчёта раньше первого шага')
    return before[-1]


_META_DATE = re.compile(r'(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})[./](\d{1,2})[./](\d{4})')


def restart_steps_from_meta(path: str) -> List[Tuple[int, datetime]]:
    """Шаги, на которых tNavigator сохранил карты рестарта: секция [timesteps] файла RESULTS/<имя>/outsol_ts_maps.meta,
    записи «дата = номер шага» (в 21.3-22.3 карты пишутся не на каждом отчётном шаге, рестарт возможен только с них)."""
    with open(path, 'rb') as f:
        raw = f.read()
    text = ''
    for enc in ('utf-8', 'cp1251'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    out: List[Tuple[int, datetime]] = []
    inside = False
    for ln in text.splitlines():
        t = ln.strip()
        if t.startswith('['):
            inside = t.lower().startswith('[timesteps')
            continue
        if not inside or '=' not in t:
            continue
        left, right = (x.strip() for x in t.split('=', 1))
        for date_s, step_s in ((left, right), (right, left)):
            m = _META_DATE.search(date_s)
            if m and step_s.split()[:1] and step_s.split()[0].isdigit():
                g = m.groups()
                try:
                    d = datetime(int(g[0]), int(g[1]), int(g[2])) if g[0] else datetime(int(g[5]), int(g[4]), int(g[3]))
                except ValueError:
                    break
                out.append((int(step_s.split()[0]), d))
                break
    return out


def restart_step_from_meta(steps: Sequence[Tuple[int, datetime]], when: datetime) -> int:
    """Наибольший сохранённый шаг рестарта, дата которого не позже начала даты ГДИ."""
    before = [n for n, d in steps if d <= when]
    if not before:
        raise CaseError('среди сохранённых карт рестарта нет шага не позже даты ГДИ')
    return max(before)


_LOG_STEP = re.compile(r'(?:ОТЧ[ЕЁ]Т N|FINISH REPORT N)\s+(\d+)\s+(?:ДЕНЬ|FOR DAY)\s+([0-9.]+)')


def steps_from_job_log(path: str) -> List[Tuple[int, float]]:
    """Шаги отчёта и время (дни от START) из журнала расчёта модели (<имя>.job.log в RESULTS; русская и английская версии tNavigator)."""
    out: List[Tuple[int, float]] = []
    with open(path, 'rb') as f:
        raw = f.read()
    for enc in ('utf-8', 'cp1251'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            text = ''
    for m in _LOG_STEP.finditer(text or raw.decode('latin-1')):
        out.append((int(m.group(1)), float(m.group(2))))
    return out


def restart_step_from_log(steps: Sequence[Tuple[int, float]], t: float) -> int:
    """Наибольший номер шага отчёта, время которого не позже t (состояние модели на начало даты ГДИ); tNavigator сам откатится
    к ближайшему шагу, с которого возможен рестарт."""
    before = [n for n, d in steps if d <= t]
    if not before:
        raise CaseError('в журнале расчёта нет шага не позже даты ГДИ')
    return max(before)


def last_saved_restart(root: str, model: str):
    directory = os.path.join(root, "RESULTS")
    stem = os.path.splitext(os.path.basename(model))[0].casefold()
    if not os.path.isdir(directory):
        return None
    matches = [name for name in os.listdir(directory) if name.casefold() == stem]
    if len(matches) != 1:
        return None
    meta = os.path.join(directory, matches[0], "outsol_ts_maps.meta")
    try:
        return max(restart_steps_from_meta(meta), key=lambda step: step[1], default=None)
    except OSError:
        return None
