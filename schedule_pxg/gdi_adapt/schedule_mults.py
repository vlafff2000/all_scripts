"""Действующие команды SCHEDULE и поправки адаптации по соединениям."""
from collections import defaultdict
from datetime import time, timedelta
from fnmatch import fnmatchcase
from math import isfinite
import os
import re

from . import case_build as cb
from .data_patch import _date, _keywords

_COMMANDS = {'DATES', 'TIME', 'TSTEP', 'WELSPECS', 'COMPDAT', 'COMPDATMD', 'COMPDATL', 'COMPDATM',
             'WPIMULT', 'WPIMULTL', 'WDFAC'}
_TOKEN = re.compile(r"""'[^']*'|"[^"]*"|/|[^\s/]+""")


def expanded(lines, folder, stack):
    cursor = 0
    for i, j, name in cb.include_records(lines):
        yield from lines[cursor:i]
        path = os.path.realpath(cb._abs(name, folder))
        if path in stack:
            raise cb.CaseError('Циклический INCLUDE в расписании: ' + path)
        body, _ = cb._read(path)
        yield from expanded(body.splitlines(), os.path.dirname(path), (*stack, path))
        cursor = j + 1
    yield from lines[cursor:]


def _expand_defaults(tokens):
    for token in tokens:
        match = re.fullmatch(r'(\d+)\*(.*)', token)
        if match:
            yield from [match[2] or None] * int(match[1])
        else:
            yield token.strip("'\"")


def records(lines):
    block = None
    row = []
    for line in lines:
        tokens = _TOKEN.findall(cb._clean(line))
        if not tokens:
            continue
        key = tokens[0].upper()
        if key in _COMMANDS and not row:
            block = key
            tokens = tokens[1:]
        elif not row and len(tokens) == 1 and re.fullmatch(r'[A-Z][A-Z0-9_]+', tokens[0]):
            block = None
        if not block:
            continue
        for token in tokens:
            if token == '/':
                if row:
                    yield block, list(_expand_defaults(row))
                    row.clear()
                else:
                    block = None
                    break
            else:
                row.append(token)


def read_events(model):
    model = os.path.realpath(model)
    text, _ = cb._read(model)
    lines = text.splitlines()
    start, end = cb._split_sections(lines)
    origin = now = cb.model_start(text)
    for key, row in records(expanded(lines[start + 1:end], os.path.dirname(model), (model,))):
        if key == 'DATES':
            date = _date(row)
            if date is None:
                raise cb.CaseError(f'Некорректная запись DATES: {row}')
            now = date
            if len(row) > 3 and row[3]:
                at = time.fromisoformat(row[3])
                now = date.replace(hour=at.hour, minute=at.minute, second=at.second, microsecond=at.microsecond)
        elif key in ('TIME', 'TSTEP'):
            for value in row:
                if value is not None:
                    now = (origin if key == 'TIME' else now) + timedelta(days=_number(value))
        else:
            yield now, key, row


def _number(value):
    out = float(value.upper().replace('D', 'E'))
    if not isfinite(out):
        raise ValueError(f'Некорректное число в расписании: {value}')
    return out


class WellSchedule:
    def __init__(self):
        self.ij = None
        self.pi = {}
        self.applied = {}
        self.target = 1.0
        self.d = 0.0
        self.adjusted_d = False
        self.reset = None
        self.unsupported = None
        self.unspecified_pi = 1.0
        self.unscoped_applied = 1.0
        self.unknown_change = False

    def event(self, when, key, args):
        if key == 'WELSPECS':
            if len(args) >= 3 and all(args[1:3]):
                self.ij = tuple(map(int, args[1:3]))
        elif key == 'COMPDAT':
            if self.unsupported and self.target != 1.0:
                self.unknown_change = True
            i, j, first, last = (args + [None] * 4)[:4]
            i = int(i) if i else (self.ij or (0, 0))[0]
            j = int(j) if j else (self.ij or (0, 0))[1]
            if not (i and j and first):
                self.unsupported = key
                self.unknown_change = self.target != 1.0
                return
            for k in range(int(first), int(last or first) + 1):
                cell = (i, j, k)
                if cell in self.pi:
                    self.reset = when
                self.pi[cell] = self.applied[cell] = 1.0
        elif key == 'WPIMULT' and args and args[0]:
            factor = _number(args[0])
            scope = [int(x) if x else 0 for x in args[1:6]]
            i, j, k_layer, first, last = (scope + [0] * 5)[:5]
            for index, (a, b, k) in enumerate(self.pi, 1):
                if ((not i or a == i) and (not j or b == j) and (not k_layer or k == k_layer)
                        and (not first or index >= first) and (not last or index <= last)):
                    self.pi[a, b, k] *= factor
            if not self.pi:
                if any(scope):
                    self.unsupported = 'WPIMULT по соединениям без COMPDAT'
                else:
                    self.unspecified_pi *= factor
        elif key == 'WDFAC' and args:
            self.d = _number(args[0]) if args[0] else 0.0
            self.adjusted_d = False
        elif key in ('COMPDATMD', 'COMPDATL', 'COMPDATM', 'WPIMULTL'):
            self.unsupported = key
            self.reset = when
            self.unknown_change = self.unscoped_applied != 1.0 or any(v != 1.0 for v in self.applied.values())

    def summary(self):
        values = list(self.pi.values()) or [self.unspecified_pi]
        return dict(pi_min=None if self.unsupported else min(values), pi_max=None if self.unsupported else max(values),
                    dfac=self.d, reset=self.reset.isoformat(sep=' ') if self.reset else None, unsupported=self.unsupported)

    def correction(self, well, pair):
        if pair is not None:
            self.target = pair['inc']
        if self.unknown_change:
            raise cb.CaseError(f'{well}: нельзя однозначно пересчитать WPIMULT для {self.unsupported}.')
        ratios = {cell: self.target / applied for cell, applied in self.applied.items()}
        if self.unsupported or not ratios:
            ratios = {None: self.target / self.unscoped_applied}
            self.unscoped_applied = self.target
        self.applied.update({cell: self.target for cell in self.pi})
        if len(set(ratios.values())) == 1:
            factor = next(iter(ratios.values()))
            pi_rows = [f'{well}\t{factor:.8g}\t/'] if factor != 1 else []
        else:
            pi_rows = [f'{well}\t{factor:.8g}\t{i} {j} {k} /'
                       for (i, j, k), factor in sorted(ratios.items()) if factor != 1]
        d = None
        if pair is not None:
            d = pair.get('d')
            if d is None and self.adjusted_d:
                d = self.d
            self.adjusted_d = pair.get('d') is not None
        return pi_rows, d


def apply_event(states, names, when, key, row):
    if not row or not row[0]:
        return []
    pattern = row[0].upper()
    affected = ([well for name, well in names.items() if fnmatchcase(name, pattern)]
                if '*' in pattern or '?' in pattern else [names[pattern]] if pattern in names else [])
    for well in affected:
        states[well].event(when, key, row[1:])
    return affected


def baseline(events, studies):
    states = {w: WellSchedule() for _, w in studies}
    names = {w.upper(): w for w in states}
    out = {}
    days = defaultdict(list)
    for date, well in studies:
        days[date].append(well)
    events = iter(events)
    event = next(events, None)
    for day, wells in sorted(days.items()):
        while event is not None and event[0] <= day:
            apply_event(states, names, *event)
            event = next(events, None)
        for well in wells:
            out[day, well] = states[well].summary()
    return out


def correction_blocks(events, changes, until=None):
    """Блоки после исходных команд даты, в том числе повторная установка после COMPDAT."""
    states = {w: WellSchedule() for _, w in changes}
    names = {w.upper(): w for w in states}
    days = defaultdict(list)
    pairs = defaultdict(dict)
    for (date, well), pair in changes.items():
        pairs[date][well] = pair
    for date, key, row in events:
        if until is None or date <= until:
            days[date].append((key, row))
    out = {}
    for date in sorted(days.keys() | pairs.keys()):
        dirty = set(pairs[date])
        for key, row in days[date]:
            affected = apply_event(states, names, date, key, row)
            if key.startswith('COMPDAT'):
                dirty.update(w for w in affected if states[w].target != 1.0 or states[w].unknown_change)
        pi_rows, d_rows = [], []
        for well in sorted(dirty):
            pi, d = states[well].correction(well, pairs[date].get(well))
            pi_rows.extend(pi)
            if d is not None:
                d_rows.append((well, 1.0, d))
        if pi_rows or d_rows:
            # Стандартный формат блока, с адресацией WPIMULT по ячейкам при частичной реперфорации.
            block = _keywords(date, d_rows, False)
            end_pi = block.index('/')
            block[1:end_pi + 1] = ['WPIMULT', *pi_rows, '/'] if pi_rows else []
            out[date] = block
    return out
