"""Снимки выбранного расчёта из исходной текстовой или бинарной сводки."""
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from .case_build import _read, model_start
from .errors import ModelDataError
from .regime_run import snapshot_from_rsm
from .rsm import parse_rsm, value_at

WELL = ('WBHP', 'WBP', 'WGPR')
CONNECTION = ('CEKH', 'CTFAC', 'CDFAC', 'CDRD', 'CGPR')
OPTIONAL = ('CPR', 'CWPR', 'COPR')
VECTORS = (*WELL, *CONNECTION, *OPTIONAL)


def _rsm_file(deck, anchor, run):
    """В каталоге запуска встречаются result.RSM и <модель>.RSM, рядом — только одноимённая модели сводка."""
    locations = []
    if anchor:
        locations.append((anchor.parent, (anchor.stem, deck.stem, 'result')))
    locations.append((run, (deck.stem, 'result')))
    locations.extend((folder, (deck.stem,)) for folder in (deck.parent / 'RESULTS', deck.parent))
    for folder, stems in locations:
        if not folder.is_dir():
            continue
        files = [p for p in folder.iterdir() if p.is_file() and p.suffix.casefold() == '.rsm']
        for stem in stems:
            matches = [p for p in files if p.stem.casefold() == stem.casefold()]
            if len(matches) == 1:
                return matches[0]
    return None


def _binary_series(spec_path, summary_path, origin, wells, *, connections, rejected=None):
    """Потоково читаем PARAMS, сохраняя только векторы нужных скважин в единицах модели METRIC."""
    from tnav_results.ecl import iter_blocks, read_all

    spec = {block.keyword: values for block, values in read_all(
        spec_path, ('KEYWORDS', 'WGNAMES', 'NAMES', 'NUMS', 'UNITS', 'STARTDAT', 'DIMENS'))}
    keys = [key.strip().upper() for key in spec['KEYWORDS']]
    ix_time = keys.index('TIME')
    units = spec.get('UNITS', ())
    time_unit = units[ix_time].strip().upper()
    if time_unit not in ('DAY', 'DAYS', 'HOUR', 'HOURS'):
        raise ValueError('SMSPEC: неизвестная единица TIME (%s).' % time_unit)
    time_scale = 1 / 24 if time_unit.startswith('HOUR') else 1
    start = list(spec['STARTDAT'])
    offset = (datetime(start[2], start[1], start[0], *(start[3:5])) - origin).total_seconds() / 86400
    dims = spec.get('DIMENS', ())[1:4]
    cell_count = int(np.prod(dims)) if len(dims) == 3 and min(dims) > 0 else 0
    numbers = spec.get('NUMS', ())
    names = spec.get('WGNAMES') or spec.get('NAMES') or ()
    columns = {}
    for i, (vector, name, unit) in enumerate(zip(keys, names, units)):
        name = name.strip()
        if not name or name.startswith(':+:') or (wells is not None and name not in wells):
            continue
        if vector not in WELL and (not connections or vector not in (*CONNECTION, *OPTIONAL)):
            continue
        unit = unit.strip().upper()
        if ((vector in ('WBHP', 'WBP', 'CPR', 'CDRD') and unit not in ('BAR', 'BARS', 'BARA', 'BARSA', 'BAR(SA)'))
                or (vector in ('WGPR', 'CGPR', 'CWPR', 'COPR') and unit not in ('SM3/DAY', 'SM3/D', 'M3/DAY', 'M3/D'))):
            if rejected is not None:
                rejected.setdefault((name, vector), set()).add(f'единица {unit or "не задана"}')
            continue
        key = (vector, name)
        if vector not in WELL:
            if i >= len(numbers) or not 1 <= numbers[i] <= cell_count:
                if rejected is not None:
                    rejected.setdefault((name, vector), set()).add('не определены координаты соединения из SMSPEC')
                continue
            nx, ny, _ = dims
            z, xy = divmod(numbers[i] - 1, nx * ny)
            y, x = divmod(xy, nx)
            key += (f'{x+1} {y+1} {z+1}',)
        columns[key] = i
    if not columns:
        return {}
    indices = list(columns.values())
    rows = {}
    with open(summary_path, 'rb') as stream:
        for _, values in iter_blocks(stream, lambda block: block.keyword == 'PARAMS'):
            if values is not None and len(values) == len(keys) and np.isfinite(values[ix_time]):
                rows[offset + time_scale * values[ix_time]] = np.take(values, indices)
    if not rows:
        return {}
    times = np.array(sorted(rows))
    values = np.stack([rows[t] for t in times], axis=1)
    return {key: (times, row) for key, row in zip(columns, values)}


class RsmProvider:
    live = False

    def __init__(self, model, max_shift_days, wells=None, history=False):
        from schedule_pxg.results import deck_results_folder, find_files, _child_directory

        self.model = str(model)
        self.origin = model_start(_read(self.model)[0])
        self.max_shift_days = float(max_shift_days)
        self.history = history
        self.wells = set(wells) if wells is not None else None
        deck = Path(model)
        expected = Path(deck_results_folder(model))
        output = _child_directory(str(deck.parent), 'RESULTS')
        run = _child_directory(output, deck.stem) if output else ''
        files = find_files(self.model)
        binary = next((found for found in (files, find_files(str(Path(output) / (deck.stem + '.SMSPEC'))) if output else {},
                                           find_files(str(deck.with_suffix('.SMSPEC'))))
                       if {'SMSPEC', 'UNSMRY'} <= found.keys()), None)
        anchor = files.get('SMSPEC') or next(iter(files.values()), '')
        self._rsm = _rsm_file(deck, Path(anchor) if anchor else None, Path(run) if run else expected)
        self._binary = (binary['SMSPEC'], binary['UNSMRY']) if binary else None
        if not self._binary and not self._rsm:
            raise ValueError(f'Для {deck.name} не найдены сводки RSM или пара SMSPEC/UNSMRY. '
                             f'Проверена папка расчёта {expected} и одноимённые сводки рядом с моделью.')
        self._loaded = {}
        self.rejected = {}
        self.source_files = {
            'SMSPEC/UNSMRY': [str(path) for path in self._binary] if self._binary else [],
            'RSM': [str(self._rsm)] if self._rsm else [],
        }

    def _series(self, source):
        if source not in self._loaded:
            try:
                if source == 'SMSPEC/UNSMRY':
                    data = _binary_series(*self._binary, self.origin, self.wells, connections=not self.history, rejected=self.rejected)
                else:
                    data = parse_rsm(str(self._rsm), WELL if self.history else VECTORS, self.wells)
                self._loaded[source] = (data, '')
            except (OSError, ValueError, KeyError, IndexError, OverflowError) as exc:
                self._loaded[source] = ({}, f'ошибка чтения сводки ({exc})')
        return self._loaded[source]

    def _snapshot(self, series, gdi, source):
        well = gdi.wname
        required = WELL if self.history else (*WELL, *CONNECTION)
        present = {key[0] for key in series if key[1] == well}
        missing = [name for name in required if name not in present]
        if missing:
            unavailable = []
            for name in missing:
                reasons = self.rejected.get((well, name), ()) if source == 'SMSPEC/UNSMRY' else ()
                unavailable.append(f'{name} ({", ".join(sorted(reasons))})' if reasons else name)
            message = 'нет пригодных векторов ' + ', '.join(unavailable)
            if not self.history and set(WELL) <= present:
                message += ' по соединениям. Можно выбрать «Депрессия при дебите модели»'
            raise ModelDataError(message)

        if not self.history:
            # Наличие вектора в любой ячейке скважины ещё не даёт полного набора
            # для каждой ячейки, которую использует восстановление притока.
            cells = {key[2] for key in series if key[:2] == ('CEKH', well) and len(key) == 3}
            missing_cells = [(cell, vector) for cell in sorted(cells) for vector in CONNECTION
                             if (vector, well, cell) not in series]
            if missing_cells:
                details = ', '.join(f'{vector} (IJK {cell})' for cell, vector in missing_cells[:8])
                extra = f' и ещё {len(missing_cells) - 8}' if len(missing_cells) > 8 else ''
                raise ModelDataError('неполный набор по соединениям: ' + details + extra)

        desired = (gdi.date - self.origin).total_seconds() / 86400
        times = series[('WBP', well)][0]
        candidates = sorted((float(t) for t in times if np.isfinite(t) and abs(t - desired) <= self.max_shift_days),
                            key=lambda t: (abs(t - desired), t < desired))
        reason = ''
        for t in candidates:
            try:
                if self.history:
                    wbhp, wbp, wgpr = (value_at(series[(key, well)], t) for key in WELL)
                    if not all(np.isfinite((wbhp, wbp, wgpr))) or wgpr <= 0 or not 0 < wbhp < wbp:
                        reason = 'требуются конечные значения, WGPR > 0 и WBP > WBHP > 0'
                        continue
                    snapshot = SimpleNamespace(wbp=wbp, wbhp=wbhp, wgpr=wgpr)
                else:
                    snapshot = snapshot_from_rsm(series, well, t)
                    fields = (snapshot.cbp, snapshot.cdrd, snapshot.cgpr, snapshot.cdfac, snapshot.cekh,
                              snapshot.ctfac, snapshot.wbp, snapshot.wgpr, snapshot.wbhp)
                    if not all(np.isfinite(x).all() for x in fields):
                        reason = 'в рабочем шаге есть пропуски или неконечные значения'
                        continue
                snapshot.shift_days = t - desired
                snapshot.substituted = abs(t - desired) > 1e-6
                snapshot.t_date = (self.origin + timedelta(days=t)).strftime('%d.%m.%Y')
                snapshot.t_requested = gdi.date.strftime('%d.%m.%Y')
                return snapshot
            except (ValueError, KeyError, IndexError, OverflowError) as exc:
                reason = reason or str(exc)
        detail = f' ({reason})' if reason else ''
        raise ModelDataError(f'нет пригодного шага в пределах {self.max_shift_days:g} суток{detail}')

    def __call__(self, gdi):
        errors = []
        for source, path in (('SMSPEC/UNSMRY', self._binary), ('RSM', self._rsm)):
            if not path:
                continue
            data, error = self._series(source)
            if not error:
                try:
                    snapshot = self._snapshot(data, gdi, source)
                    snapshot.source = source
                    return snapshot
                except ModelDataError as exc:
                    error = str(exc)
            errors.append(f'{source}: {error}')
        raise ModelDataError(f'Скважина {gdi.wname}. ' + ' · '.join(errors) + '.')
