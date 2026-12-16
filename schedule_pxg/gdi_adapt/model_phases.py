"""Фазовые данные модели для диагностики применимости газового притока."""
from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path
import re

from .errors import PhaseMismatch
from .pvt import PVT, RegionalPVT


def deck_path(anchor: str) -> str:
    """Привязка к выбранному сценарию без выбора произвольного соседнего .data."""
    from tnav_results.perforations import find_data_files

    if not anchor:
        return ''
    if Path(anchor).suffix.lower() == '.data':
        return anchor
    candidates = find_data_files(anchor)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise ValueError('Найдено несколько .data. Укажите входной файл модели явно.')
    return ''


def model_pvt(path: str, warn=print) -> PVT:
    """Сухой газ METRIC: PVDG или PVZG, PVTW и DENSITY из PROPS и INCLUDE."""
    from .data_patch import _read
    from tnav_results.include_paths import _strip_comment, find_include, include_candidates
    from tnav_results.perforations import _values

    tables = {}
    sources = {}
    section = keyword = None
    field = False
    stopped = False
    tokens = []
    record_at = None
    properties = {'PVDG', 'PVTW', 'DENSITY', 'PVTG', 'PVTGWO', 'PVZG', 'STCOND'}
    sections = {'RUNSPEC', 'GRID', 'EDIT', 'PROPS', 'REGIONS', 'SOLUTION', 'SUMMARY', 'SCHEDULE'}
    include_pattern = re.compile(r"""^(?:'([^']+)'|"([^"]+)"|([^'"]+?))\s*/\s*$""")

    model_dir = str(Path(path).resolve().parent)

    def read(path, ancestors=()):
        nonlocal field, section, keyword, record_at, stopped
        file = Path(path).resolve()
        if file in ancestors:
            raise ValueError(f'Цикл INCLUDE: {file}')
        include_at = None
        include_text = ''
        skip_title = False
        text, _ = _read(str(file))
        for line_no, raw in enumerate(text.splitlines(), 1):
            if stopped:
                return
            line = _strip_comment(raw).strip()
            if not line:
                continue
            at = f'{file}:{line_no}'
            if skip_title:
                skip_title = False
                continue
            parts = line.split(maxsplit=1)
            key = parts[0].upper()
            rest = parts[1] if len(parts) == 2 else ''
            if include_at is not None or key == 'INCLUDE':
                if include_at is None:
                    include_at, include_text = at, ''
                else:
                    rest = line
                include_text = (include_text + ' ' + rest).strip()
                match = include_pattern.fullmatch(include_text)
                if not match:
                    continue
                name = next(v.strip() for v in match.groups() if v is not None)
                if section not in ('GRID', 'EDIT', 'REGIONS') or keyword in properties:
                    child = find_include(name, str(file.parent), model_dir)
                    if child:
                        read(child, (*ancestors, file))
                    elif section == 'PROPS' or keyword in properties:
                        candidates = ' · '.join(include_candidates(name, str(file.parent), model_dir))
                        raise ValueError(f'INCLUDE в {include_at}: не найден файл «{name}». Проверены пути {candidates}.')
                include_at = None
                continue
            if re.fullmatch(r'[A-Z][A-Z_0-9-]*', key):
                if tokens:
                    raise ValueError(f'{keyword} в {record_at}: нет завершающего / перед {at}')
                keyword = None
                if key in sections:
                    section = key
                    if key in ('SOLUTION', 'SUMMARY', 'SCHEDULE'):
                        stopped = True
                        return
                elif key in ('FIELD', 'LAB', 'PVT-M') and section in (None, 'RUNSPEC'):
                    field = True
                elif key == 'TITLE':
                    skip_title = not rest
                elif key in properties:
                    keyword, line = key, rest
                    sources.setdefault(key, at)
            if keyword is None:
                continue
            for token in re.findall(r'/|[^\s/]+', line):
                if token == '/':
                    if tokens:
                        tables.setdefault(keyword, []).append((_values(tokens), record_at))
                        tokens.clear()
                else:
                    if not tokens:
                        record_at = at
                    tokens.append(token)
        if include_at is not None:
            raise ValueError(f'INCLUDE в {include_at}: ожидался путь и завершающий /')

    read(path)
    if tokens:
        raise ValueError(f'{keyword} в {record_at}: нет завершающего / в конце входных данных')
    if field:
        raise ValueError('PVT модели: поддерживается система METRIC. Другие системы требуют пересчёта единиц.')
    for unsupported in ('PVTG', 'PVTGWO'):
        if unsupported in sources:
            raise ValueError(f'{unsupported} в {sources[unsupported]}: эта форма таблицы газа не поддерживается. '
                             'Адаптация сухого газа использует PVDG или PVZG.')

    def number(value):
        if value is None:
            raise ValueError('отсутствует обязательное значение')
        number = float(value.replace('D', 'E').replace('d', 'e'))
        if not isfinite(number):
            raise ValueError('значения таблицы должны быть конечными')
        return number

    def kelvin(value):
        temperature = number(value) + 273.15
        if temperature <= 0:
            raise ValueError('температура должна быть выше абсолютного нуля')
        return temperature

    gas_keyword = 'PVZG' if 'PVZG' in sources else 'PVDG'
    records = tables.get(gas_keyword, [])
    if not records:
        location = sources.get(gas_keyword, str(Path(path).resolve()))
        raise ValueError(f'{gas_keyword}: в {location} не найдены данные сухого газа. '
                         'Проверьте, что выбран нужный .data и его PROPS/INCLUDE содержит PVDG или PVZG.')
    if 'PVZG' in sources and 'PVDG' in sources:
        raise ValueError(f'Найдены одновременно PVZG ({sources["PVZG"]}) и PVDG ({sources["PVDG"]}). '
                         'Для адаптации нужна одна форма таблицы газа.')

    if gas_keyword == 'PVZG':
        if len(records) % 2:
            raise ValueError(f'PVZG в {sources["PVZG"]}: для каждого региона ожидается запись температуры / '
                             'и отдельная таблица давления, Z и вязкости /.')
        # Единицы METRIC. При отсутствии STCOND действуют стандартные условия Eclipse.
        surface = tables.get('STCOND', [])
        if len(surface) > 1 or (surface and len(surface[0][0]) > 2):
            raise ValueError(f'STCOND в {sources["STCOND"]}: ожидается одна запись температуры и давления.')
        st = surface[0][0] if surface else []
        values = [value if value is not None else default for value, default in
                  zip([*st, None, None], ('15.56', '1.01325'))]
        try:
            surface_temp, surface_pressure = kelvin(values[0]), number(values[1])
            if surface_pressure <= 0:
                raise ValueError('стандартное давление должно быть положительным')
        except ValueError as e:
            raise ValueError(f'STCOND в {sources.get("STCOND", path)}: {e}') from e
        dry = []
        for i, ((temperature, at), (table, table_at)) in enumerate(zip(records[::2], records[1::2]), 1):
            if len(temperature) != 1:
                raise ValueError(f'PVZG, регион {i}, {at}: ожидается одно значение температуры в °C перед /.')
            try:
                scale = surface_pressure * kelvin(temperature[0]) / surface_temp
            except ValueError as e:
                raise ValueError(f'PVZG, регион {i}, {at}: {e}') from e
            dry.append((table, table_at, scale, number(temperature[0])))
        if warn is not None:
            warn(f'PVZG: стандартные условия для Bg — {surface_pressure:g} бар, {surface_temp - 273.15:g} °C.')
    else:
        dry = [(table, at, None, None) for table, at in records]
    density = [values for values, _ in tables.get('DENSITY', [])]
    water = [values for values, _ in tables.get('PVTW', [])]
    regions = []
    for i, (table, at, scale, temperature_c) in enumerate(dry):
        location = f'{gas_keyword}, регион {i + 1}, {at}'
        if len(table) < 6 or len(table) % 3:
            middle = 'Z' if scale is not None else 'Bg'
            raise ValueError(f'{location}: прочитано значений {len(table)}. '
                             f'Ожидаются не менее двух строк по три значения (давление, {middle}, вязкость) и / в конце таблицы.')
        den = density[i] if len(density) == len(dry) else density[0] if len(density) == 1 else ()
        rho = number(den[2]) if len(den) >= 3 and den[2] is not None else 0.6792
        try:
            gas = [[number(v) for v in table[j:j + 3]] for j in range(0, len(table), 3)]
            if any(row[0] <= 0 for row in gas) or rho <= 0:
                raise ValueError('давление и плотность газа должны быть положительными')
            pvzg = None
            if scale is not None:
                pvzg = sorted(tuple(row) for row in gas)
                # Bg = (Pст/P) × (T/Tст) × Z, стандартный газ принят идеальным.
                gas = [(p, scale * z / p, mu) for p, z, mu in gas]
            pvt = PVT(*zip(*gas), ro_std=rho, warn=warn if len(dry) == 1 else None)
            pvt.pvzg = pvzg   # исходные (абсолютное P, Z, вязкость), при наличии явного PVZG
            pvt.pvzg_temperature_c = temperature_c
        except ValueError as e:
            raise ValueError(f'{location}: {e}') from e
        wet = water[i] if len(water) == len(dry) else water[0] if len(water) == 1 else ()
        pvt.water = tuple(number(v) for v in wet[:3]) if len(wet) >= 3 and all(v is not None for v in wet[:3]) else None
        if pvt.water and (pvt.water[0] <= 0 or pvt.water[1] <= 0 or pvt.water[2] < 0):
            raise ValueError('PVTW: некорректные опорное давление, Bw или сжимаемость.')
        regions.append(pvt)
    result = regions[0] if len(regions) == 1 else RegionalPVT(regions, warn)
    result.source = str(Path(path))
    return result


def summary_rates(spec_path, summary_path, grid, dates):
    """Дебиты C*PR из бинарной сводки METRIC. NUMS — глобальный номер ячейки с 1."""
    from tnav_results.ecl import iter_blocks, read_all

    spec = {block.keyword: values for block, values in read_all(
        str(spec_path), ('KEYWORDS', 'WGNAMES', 'NAMES', 'NUMS', 'UNITS', 'STARTDAT'))}
    keys = spec.get('KEYWORDS', ())
    if 'TIME' not in keys or 'NUMS' not in spec or 'STARTDAT' not in spec:
        return {}
    ix_time = keys.index('TIME')
    units = spec.get('UNITS', ())
    if ix_time >= len(units) or units[ix_time].strip().upper() not in ('DAY', 'DAYS', 'HOUR', 'HOURS'):
        return {}
    hour = units[ix_time].strip().upper().startswith('HOUR')
    start = spec['STARTDAT']
    origin = datetime(start[2], start[1], start[0], start[3] if len(start) > 3 else 0,
                      start[4] if len(start) > 4 else 0)
    names = spec.get('WGNAMES') or spec.get('NAMES') or ()
    columns = []
    for i, (key, well, number, unit) in enumerate(zip(keys, names, spec['NUMS'], units)):
        if key not in ('CGPR', 'CWPR', 'COPR') or not 1 <= number <= grid.ni * grid.nj * grid.nk:
            continue
        if unit.strip().upper() not in ('SM3/DAY', 'M3/DAY', 'SM3/D'):
            continue
        layer, horizontal = divmod(number - 1, grid.ni * grid.nj)
        row, col = divmod(horizontal, grid.ni)
        columns.append((i, (well, col + 1, row + 1, layer + 1, key)))
    if not columns:
        return {}
    selected = set(dates)
    data = {}
    with Path(summary_path).open('rb') as stream:
        for _, values in iter_blocks(stream, lambda block: block.keyword == 'PARAMS'):
            if values is None or len(values) != len(keys) or not isfinite(values[ix_time]):
                continue
            date = origin + timedelta(days=round(float(values[ix_time]) * (3600 if hour else 86400)) / 86400)
            if date in selected:
                data[date] = {key: float(values[i]) for i, key in columns if isfinite(values[i])}
    return data


class ModelCells:
    """Состояние открытых ячеек на ближайшем шаге UNRST с кубом насыщенности."""

    def __init__(self, path, results_path=None):
        from tnav_results.files import iter_restart_steps, read_egrid, read_init
        from tnav_results.indicators import CellModel
        from tnav_results.perforations import read_perforations

        deck = Path(path)
        files = [p for folder in (deck.parent, deck.parent / 'RESULTS') if folder.is_dir()
                 for p in folder.iterdir() if p.is_file() and p.stem.casefold() == deck.stem.casefold()]
        files = {p.suffix.upper(): p for p in files}
        from schedule_pxg.results import find_files
        if results_path or deck.is_file():
            selected = {'.' + key: Path(value) for key, value in find_files(results_path or str(deck)).items()}
            if selected:
                anchor = next(iter(selected.values()))
                rsm = next((p for p in anchor.parent.iterdir()
                            if p.stem.casefold() == anchor.stem.casefold() and p.suffix.upper() == '.RSM'), None)
                files = {**selected, **({'.RSM': rsm} if rsm else {})}
        self.grid = self.steps = None
        self._rates = {}
        self._static = {}
        self._summary = {}
        if '.RSM' in files:
            from .rsm import parse_rsm
            self._rates = parse_rsm(str(files['.RSM']), ('CGPR', 'CWPR', 'COPR'))
        if '.EGRID' in files:
            self.grid = CellModel(read_egrid(str(files['.EGRID'])))
            self.perforations = read_perforations(str(deck))
            if '.INIT' in files and not self.grid.grid.lgr and not self.grid.coarse:
                for name, values in read_init(str(files['.INIT']), ('PVTNUM', 'SGCR', 'SWCR', 'PORV', 'PORO', 'PERMX', 'PERMY', 'PERMZ')).items():
                    parts = self.grid.to_units(values, name)
                    if len(parts) == 1:
                        self._static[name] = parts[0]
        if self.grid is not None and '.UNRST' in files:
            self.restart = files['.UNRST']
            self.steps = [s for s in iter_restart_steps(str(self.restart)) if s.date and (s.find('SGAS') or s.find('SWAT'))]
            if self.steps and {'.SMSPEC', '.UNSMRY'} <= files.keys() and not self.grid.grid.lgr and not self.grid.coarse:
                self._summary = summary_rates(files['.SMSPEC'], files['.UNSMRY'], self.grid.grid, [step.date for step in self.steps])
        self._cubes = None
        pvtnum = self._static.get('PVTNUM')
        regions = set(pvtnum) if pvtnum is not None else set()
        self._uniform_region = next(iter(regions)) if len(regions) == 1 else None

    def read(self, well, date, max_days):
        from tnav_results.files import read_restart_keyword
        from tnav_results.perforations import perforations_at

        if not self.steps:
            return [], 'Нет EGRID/UNRST либо в рестарте нет кубов SGAS и SWAT.'
        step = min(self.steps, key=lambda s: (abs(s.date - date), s.date))
        if abs((step.date - date).total_seconds()) > max_days * 86400:
            return [], f'Ближайший куб {step.date:%d.%m.%Y} вне допустимого сдвига {max_days:g} сут.'
        if self._cubes is None or self._cubes[0] != step:
            cubes = {}
            for key in ('SGAS', 'SWAT', 'SOIL', 'PRESSURE', 'KRG', 'KRGAS'):
                values = read_restart_keyword(str(self.restart), step, key)
                if values is not None:
                    parts = self.grid.to_units(values, key)
                    if len(parts) == 1 and not self.grid.grid.lgr and not self.grid.coarse:
                        cubes[key] = parts[0]
            self._cubes = (step, cubes)
        cubes = self._cubes[1]
        from .rsm import value_at

        summary = self._summary.get(step.date, {})
        start = self.perforations.start
        day = (step.date - start).total_seconds() / 86400 if start else None
        rows = []
        unresolved = any('не открыт' in note or 'зациклен' in note for note in self.perforations.notes)
        for perf in perforations_at(self.perforations, step.date, wells=[well]):
            if None in (perf.i, perf.j, perf.k1, perf.k2) or perf.status != 'OPEN':
                unresolved = True
                continue
            for k in range(perf.k1, perf.k2 + 1):
                unit = self.grid.unit_at((perf.i - 1, perf.j - 1, k - 1))
                if unit >= 0:
                    row = {'well': well, 'date': step.date.isoformat(), 'i': perf.i, 'j': perf.j, 'k': k}
                    for key, values in {**self._static, **cubes}.items():
                        value = float(values[unit])
                        if isfinite(value):
                            row[key] = value
                    for vector in ('CGPR', 'CWPR', 'COPR'):
                        value = summary.get((well, perf.i, perf.j, k, vector))
                        key = (vector, well, f'{perf.i} {perf.j} {k}')
                        if value is None and day is not None and key in self._rates:
                            value = value_at(self._rates[key], day)
                        if value is not None and isfinite(value):
                            row[vector] = value
                    rows.append(row)
        note = f'Куб {step.date:%d.%m.%Y}: прочитано ячеек {len(rows)}.'
        if unresolved or any('SGAS' not in row or 'SWAT' not in row for row in rows) or not rows:
            note += ' Фазовые данные неполные.'
        if rows and any('CGPR' not in row or 'CWPR' not in row for row in rows):
            note += ' CGPR/CWPR на дату куба доступны не для всех ячеек.'
        return rows, note

    def _regions(self, connections):
        values = self._static.get('PVTNUM')
        if values is None or not connections:
            return None
        regions = []
        for connection in connections:
            try:
                xyz = tuple(int(v) - 1 for v in connection.split())
                if len(xyz) != 3 or min(xyz) < 0:
                    return None
                unit = self.grid.unit_at(xyz)
            except (IndexError, ValueError):
                return None
            if unit < 0:
                return None
            regions.append(values[unit])
        return regions

    def attach(self, snap, gdi, cfg):
        rows, note = self.read(gdi.wname, gdi.date, cfg.max_step_shift_days)
        snap.model_cells, snap.phase_notes = rows, [note]
        snap.pvt_regions = self._regions(getattr(snap, 'connections', ()))
        snap.phase_pvt_regions = self._regions(getattr(snap, 'phase_connections', ()))
        # Снимки калькулятора могут не содержать IJK. Без координат допустим
        # только один регион для всех соединений на дату снимка.
        values = self._static.get('PVTNUM')
        if not getattr(snap, 'connections', ()) and values is not None and len(values):
            regions = ({self._uniform_region} if self._uniform_region is not None else
                       self._well_regions(gdi.wname, getattr(snap, 't_date', ''), len(snap.cbp)))
            if len(regions) == 1:
                snap.pvt_regions = [next(iter(regions))] * len(snap.cbp)

    def _well_regions(self, well, date, count):
        from tnav_results.perforations import perforations_at

        if not date or any('не открыт' in note or 'зациклен' in note for note in self.perforations.notes):
            return set()
        try:
            when = datetime.strptime(date, '%d.%m.%Y')
        except ValueError:
            return set()
        connections = []
        for perf in perforations_at(self.perforations, when, wells=[well]):
            if None in (perf.i, perf.j, perf.k1, perf.k2) or perf.status != 'OPEN':
                return set()
            connections.extend(f'{perf.i} {perf.j} {k}' for k in range(perf.k1, perf.k2 + 1))
        if len(connections) != count:
            return set()
        return set(self._regions(connections) or ())


def check_cells(cells, note):
    if not cells or 'неполные' in note:
        return
    if all(0.99 <= row.get('SWAT', -1) <= 1.001 and 0 <= row.get('SGAS', -1) <= 0.01 for row in cells):
        raise PhaseMismatch(note + ' Все прочитанные открытые ячейки практически полностью водонасыщены (Sw ≥ 99%, Sg ≤ 1%).')
    krg = [row.get('KRG', row.get('KRGAS')) for row in cells]
    if all(value is not None and value <= 0 for value in krg):
        raise PhaseMismatch(note + ' ОФП газа равна нулю во всех прочитанных открытых ячейках.')
    for key, label in (('PORV', 'поровый объём'), ('PORO', 'пористость')):
        if all(key in row and row[key] <= 0 for row in cells):
            raise PhaseMismatch(note + f' Во всех прочитанных открытых ячейках {label} неположителен.')


def assess_snapshot(snap, pvt) -> list[str]:
    import numpy as np

    notes = list(getattr(snap, 'phase_notes', ()))
    cells = getattr(snap, 'model_cells', ())
    if notes:
        check_cells(cells, notes[0])
    gas = np.asarray(snap.cgpr, dtype=float)
    if not np.any((gas > 0) & (np.asarray(snap.cdrd) > 0)):
        raise PhaseMismatch('Нет соединений с положительным газовым дебитом и депрессией.')
    well_rate = getattr(snap, 'wgpr', None)
    if well_rate and abs(gas.sum() - well_rate) > 0.05 * well_rate:
        notes.append('Сумма CGPR отличается от WGPR более чем на 5%. Проверьте состав соединений и единицы.')
    if np.any(gas < 0):
        notes.append('Обнаружен переток газа: часть соединений принимает газ.')
    if cells and all('SGCR' in row and 'SGAS' in row and row['SGAS'] <= row['SGCR'] for row in cells):
        notes.append('Во всех прочитанных ячейках Sg не превышает SGCR из INIT. Проверьте подвижность газа.')
    for key, label, unit in (('PORV', 'поровый объём', ' м³'), ('PORO', 'пористость', ''),
                             ('PERMX', 'проницаемость X', ' мД'), ('PERMY', 'проницаемость Y', ' мД'),
                             ('PERMZ', 'проницаемость Z', ' мД')):
        values = [row[key] for row in cells if key in row]
        if values and len(values) == len(cells):
            count = sum(value <= 0 for value in values)
            suffix = f', неположительных ячеек {count} из {len(values)}' if count else ''
            notes.append(f'Вскрытые ячейки, {label}: {min(values):.3g}–{max(values):.3g}{unit}{suffix}.')
    krg = [row.get('KRG', row.get('KRGAS')) for row in cells]
    if krg and all(value is not None for value in krg):
        notes.append(f'Относительная проницаемость газа во вскрытых ячейках: {min(krg):.3g}–{max(krg):.3g}.')
    water = getattr(snap, 'cwpr', None)
    oil = getattr(snap, 'copr', None)
    pressure = snap.cbp
    regions = getattr(snap, 'pvt_regions', None)
    phase_rates = getattr(snap, 'phase_rates', None)
    if phase_rates is not None and len(phase_rates):
        pressure, gas, water, oil = phase_rates.T
        regions = getattr(snap, 'phase_pvt_regions', None)
        notes.append(f'Фазовые дебиты рабочего шага RSM: {snap.t_name}.')
    if cells and all({'CGPR', 'CWPR', 'PRESSURE'} <= row.keys() for row in cells):
        gas = np.asarray([row['CGPR'] for row in cells])
        water = np.asarray([row['CWPR'] for row in cells])
        pressure = np.asarray([row['PRESSURE'] for row in cells])
        oil = [row.get('COPR', np.nan) for row in cells]
        regions = [row.get('PVTNUM', np.nan) for row in cells]
        notes.append('Доля воды рассчитана по фазовым дебитам сводки на дату куба.')
    if oil is not None and np.any(np.asarray(oil) > 0):
        raise PhaseMismatch('В модели есть приток нефти по соединениям. Требуется многофазная модель притока.')
    if water is None or not all(np.isfinite(values).all() for values in (pressure, gas, water)):
        notes.append('CWPR или давление по соединениям недоступны полностью. Доля воды не проверена.')
    elif np.any(np.asarray(water) > 0):
        notes.append(f'Модельный дебит воды по соединениям {np.maximum(water, 0).sum():.3g} м³/сут.')
        pressure = np.asarray(pressure)
        water_pvt = getattr(pvt, 'water', None)
        bw_at = None
        gas_pvt = pvt
        if isinstance(pvt, RegionalPVT):
            try:
                gas_pvt = pvt.for_connections(regions, len(pressure))
            except PhaseMismatch:
                notes.append('PVTNUM фазовых дебитов не определён полностью. Доля воды не проверена.')
                return notes
            if gas_pvt.has_water:
                bw_at = gas_pvt.get_bw(pressure)
        elif water_pvt:
            p_ref, bw, comp = water_pvt
            x = comp * (pressure - p_ref)
            bw_at = bw / (1 + x + x * x / 2)
        if bw_at is not None:
            water_volume = np.sum(np.maximum(water, 0) * bw_at)
            gas_volume = np.sum(np.maximum(gas, 0) * gas_pvt.get_bg(pressure))
            share = water_volume / (water_volume + gas_volume)
            if share >= 0.5:
                raise PhaseMismatch(f'Вода даёт {share:.0%} объёма притока при пластовых условиях. Однофазная газовая адаптация пропущена.')
        else:
            notes.append('PVTW недоступна. Объёмная доля воды при пластовых условиях не рассчитана.')
    return notes
