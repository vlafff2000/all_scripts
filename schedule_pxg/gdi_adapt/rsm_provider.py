"""Чтение снимков напрямую из исходной сводки RSM модели."""
from datetime import timedelta
from pathlib import Path

import numpy as np

from .case_build import _read, model_start
from .errors import ModelDataError
from .regime_run import snapshot_from_rsm
from .rsm import parse_rsm


class RsmProvider:
    live = False

    def __init__(self, model, max_shift_days):
        from schedule_pxg.results import find_files

        self.model = str(model)
        self.origin = model_start(_read(self.model)[0])
        self.max_shift_days = float(max_shift_days)
        files = find_files(self.model)
        anchor = files.get('SMSPEC') or files.get('EGRID') or next(iter(files.values()), '')
        if not anchor:
            raise ValueError('Не найдены результаты выбранной модели. Проверьте папку RESULTS.')
        anchor = Path(anchor)
        matches = [p for p in anchor.parent.iterdir() if p.is_file() and p.suffix.upper() == '.RSM'
                   and p.stem.casefold() == anchor.stem.casefold()]
        if len(matches) != 1:
            raise ValueError('Для автоматического чтения нужен RSM выбранного расчёта рядом с его результатами: %s. '
                             'В RSM требуются WBHP, WBP, WGPR и векторы соединений CEKH, CTFAC, CDFAC, CDRD, CGPR.' % anchor.parent)
        self.path = str(matches[0])
        self.series = parse_rsm(self.path, ['WBHP', 'WBP', 'WGPR', 'CEKH', 'CTFAC', 'CDFAC', 'CDRD', 'CGPR', 'CPR', 'CWPR', 'COPR'])

    def __call__(self, gdi):
        key = ('WBP', gdi.wname)
        if key not in self.series:
            raise ModelDataError('В RSM нет WBP скважины %s.' % gdi.wname)
        desired = (gdi.date - self.origin).total_seconds() / 86400
        times = np.asarray(self.series[key][0], dtype=float)
        candidates = sorted((float(t) for t in times if np.isfinite(t) and abs(t - desired) <= self.max_shift_days),
                            key=lambda t: (abs(t - desired), t < desired))
        for t in candidates:
            try:
                snapshot = snapshot_from_rsm(self.series, gdi.wname, t)
                fields = (snapshot.cbp, snapshot.cdrd, snapshot.cgpr, snapshot.cdfac, snapshot.cekh,
                          snapshot.ctfac, snapshot.wbp, snapshot.wgpr, snapshot.wbhp)
                if not all(np.isfinite(x).all() for x in fields):
                    continue
                snapshot.shift_days = t - desired
                snapshot.substituted = abs(t - desired) > 1e-6
                snapshot.t_date = (self.origin + timedelta(days=t)).strftime('%d.%m.%Y')
                snapshot.t_requested = gdi.date.strftime('%d.%m.%Y')
                return snapshot
            except (ValueError, KeyError, IndexError, OverflowError):
                continue
        raise ModelDataError('Для скважины %s нет пригодного шага в RSM в пределах %.0f суток. '
                             'Нужны значения WBHP, WBP, WGPR, CEKH, CTFAC, CDFAC, CDRD и CGPR по соединениям.' %
                             (gdi.wname, self.max_shift_days))
