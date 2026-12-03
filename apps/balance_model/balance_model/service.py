"""Versioned JSON contract shared by the CLI and the local HTTP service."""
from dataclasses import asdict
from datetime import date
from importlib.resources import files
from io import BytesIO
from math import fsum, sqrt

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import Calibration, DailyInput, InitialState, calculate
from .workbook import read_case


def _number(value, name: str, *, optional: bool = False) -> float | None:
    if optional and value is None:
        return None
    if type(value) not in (int, float):
        raise ValueError(f'Поле {name} должно быть числом')
    return float(value)


def _date(value) -> date:
    if not isinstance(value, str):
        raise ValueError('Укажите дату в формате ГГГГ-ММ-ДД')
    day = date.fromisoformat(value)
    if value != day.isoformat():
        raise ValueError('Укажите дату в формате ГГГГ-ММ-ДД')
    return day


def _validate_keys(data, required: set[str], optional: set[str]) -> None:
    if not isinstance(data, dict):
        raise ValueError('Ожидается объект JSON')
    if missing := required - data.keys():
        raise ValueError('Не указаны поля: ' + ', '.join(sorted(missing)))
    if unknown := data.keys() - required - optional:
        raise ValueError('Неизвестные поля: ' + ', '.join(sorted(unknown)))


def parse_case(data: dict) -> tuple[InitialState, list[DailyInput]]:
    _validate_keys(data, {'initial', 'daily'}, set())
    opening = data['initial']
    _validate_keys(opening, {'date', 'inner_pressure'}, {'gas_inventory_fact'})
    initial = InitialState(_date(opening['date']), _number(opening['inner_pressure'], 'inner_pressure'),
                           _number(opening.get('gas_inventory_fact'), 'gas_inventory_fact', optional=True))
    if not isinstance(data['daily'], list):
        raise ValueError('Поле daily должно быть списком суток')
    daily = []
    for index, row in enumerate(data['daily'], 1):
        try:
            _validate_keys(row, {'date', 'gas_rate'}, {'inner_pressure_fact', 'object_pressure_fact'})
            daily.append(DailyInput(
                _date(row['date']), _number(row['gas_rate'], 'gas_rate'),
                _number(row.get('inner_pressure_fact'), 'inner_pressure_fact', optional=True),
                _number(row.get('object_pressure_fact'), 'object_pressure_fact', optional=True),
            ))
        except (ValueError, OverflowError) as exc:
            raise ValueError(f'Запись {index}: {exc}') from exc
    return initial, daily


def _pressure_stats(errors: list[float]) -> dict:
    if not errors:
        return {'count': 0, 'bias': None, 'rmse': None}
    return {'count': len(errors), 'bias': fsum(errors) / len(errors),
            'rmse': sqrt(fsum(error**2 for error in errors) / len(errors))}


def run_case(c: Calibration, initial: InitialState, daily: list[DailyInput]) -> dict:
    rows = calculate(c, initial, daily)
    report = {}
    for key in ('inner_pressure', 'object_pressure'):
        # Начальное давление задаёт состояние и не служит проверочной точкой.
        errors = [value for row in rows[1:] if (value := getattr(row, key + '_error')) is not None]
        report[key] = _pressure_stats(errors)
    stock = initial.gas_inventory_fact
    report['initial_gas_inventory_fact'] = stock
    report['initial_gas_inventory_error'] = None if stock is None else stock - rows[0].gas_inventory
    return {'schema_version': 1, 'comparison': report,
            'rows': [dict(asdict(row), date=row.date.isoformat()) for row in rows]}




def create_app(calibration: Calibration | None, credential=None, default_case: dict | None = None, *, enroll_path=None) -> Starlette:
    state = {'calibration': calibration, 'case': default_case, 'result': None}

    async def evaluate(request: Request) -> JSONResponse:
        if state['calibration'] is None:
            return JSONResponse({'error': 'Сначала загрузите исходную книгу модели.'}, status_code=409)
        if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
            return JSONResponse({'error': 'Ожидается application/json'}, status_code=415)
        try:
            payload = await request.json()
            initial, daily = parse_case(payload)
            result = await run_in_threadpool(run_case, state['calibration'], initial, daily)
            state['result'] = result
            return JSONResponse(result)
        except (ValueError, OverflowError) as exc:
            return JSONResponse({'error': str(exc)}, status_code=422)

    async def index(request: Request) -> HTMLResponse:
        return HTMLResponse(files(__package__).joinpath('dashboard.html').read_text(encoding='utf-8'))

    async def inputs(request: Request) -> JSONResponse:
        return JSONResponse(state['case'])

    async def workbook(request: Request) -> Response:
        try:
            body = await request.body()
            if len(body) > 25 * 1024 * 1024:
                raise ValueError('Книга больше 25 МБ.')
            cal, initial, daily, _ = await run_in_threadpool(read_case, BytesIO(body))
            case = {'initial': asdict(initial), 'daily': [asdict(row) for row in daily]}
            for row in [case['initial'], *case['daily']]:
                row['date'] = row['date'].isoformat()
            state.update(calibration=cal, case=case, result=None)
            return JSONResponse(case)
        except Exception as exc:
            return JSONResponse({'error': 'Не удалось прочитать книгу: ' + str(exc)}, status_code=422)

    async def current(request: Request) -> Response:
        if state['calibration'] is None or state['case'] is None:
            return JSONResponse({'error': 'В балансовой модели не загружена книга.'}, status_code=409)
        if state['result'] is None:
            try:
                initial, daily = parse_case(state['case'])
                state['result'] = await run_in_threadpool(run_case, state['calibration'], initial, daily)
            except (ValueError, OverflowError) as exc:
                return JSONResponse({'error': str(exc)}, status_code=422)
        return JSONResponse(state['result'])

    async def local_only(request: Request, call_next):
        origin = request.headers.get('origin')
        if origin is not None and origin != f'{request.url.scheme}://{request.url.netloc}':
            return JSONResponse({'error': 'Разрешены запросы только из приложения'}, status_code=403)
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Content-Security-Policy'] = (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        return response

    app = Starlette(routes=[
        Route('/', index),
        Route('/inputs', inputs),
        Route('/workbook', workbook, methods=['POST']),
        Route('/api/v1/balance/current', current),
        Route('/api/v1/balance/calculate', evaluate, methods=['POST']),
    ])
    app.add_middleware(BaseHTTPMiddleware, dispatch=local_only)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])
    return app
