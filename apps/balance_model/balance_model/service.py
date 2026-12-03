"""Versioned JSON contract shared by the CLI and the local HTTP service."""
import base64
import binascii
from dataclasses import asdict
from datetime import date
from importlib.resources import files
from io import BytesIO
from math import fsum, sqrt
import secrets
from time import monotonic

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import Calibration, DailyInput, InitialState, calculate
from .auth import Credential, load_or_enroll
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


SESSION_COOKIE = 'pxg_balance_session'
SESSION_SECONDS = 8 * 60 * 60


def _basic_password(request: Request) -> str | None:
    scheme, _, encoded = request.headers.get('authorization', '').partition(' ')
    if scheme.lower() != 'basic' or len(encoded) > 8192:
        return None
    try:
        user, sep, password = base64.b64decode(encoded, validate=True).decode('utf-8').partition(':')
    except (binascii.Error, UnicodeError):
        return None
    return password if sep and user == 'owner' else None


def create_app(calibration: Calibration | None, credential: Credential | None, default_case: dict | None, *, enroll_path=None) -> Starlette:
    sessions: dict[str, float] = {}
    state = {'credential': credential, 'calibration': calibration, 'case': default_case, 'result': None}

    def signed_in(request: Request) -> bool:
        token = request.cookies.get(SESSION_COOKIE)
        return bool(token and sessions.get(token, 0) > monotonic())

    def denied() -> JSONResponse:
        return JSONResponse({'error': 'Требуется пароль'}, status_code=401,
                            headers={'WWW-Authenticate': 'Basic realm="PXG Balance", charset="UTF-8"'})

    async def evaluate(request: Request) -> JSONResponse:
        if not signed_in(request):
            password = _basic_password(request)
            if password is None or state['credential'] is None or not await run_in_threadpool(state['credential'].verify, password):
                return denied()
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
        filename = 'dashboard.html' if signed_in(request) else 'login.html'
        return HTMLResponse(files(__package__).joinpath(filename).read_text(encoding='utf-8'))

    async def login(request: Request) -> Response:
        try:
            payload = await request.json()
            password = payload.get('password') if isinstance(payload, dict) else None
        except ValueError:
            password = None
        if not isinstance(password, str) or state['credential'] is None or not await run_in_threadpool(state['credential'].verify, password):
            return JSONResponse({'error': 'Неверный пароль'}, status_code=401)
        now = monotonic()
        for expired in [token for token, deadline in sessions.items() if deadline <= now]:
            del sessions[expired]
        previous = request.cookies.get(SESSION_COOKIE)
        if previous:
            sessions.pop(previous, None)
        token = secrets.token_urlsafe(32)
        sessions[token] = now + SESSION_SECONDS
        response = Response(status_code=204)
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite='strict')
        return response

    async def logout(request: Request) -> Response:
        sessions.pop(request.cookies.get(SESSION_COOKIE, ''), None)
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, httponly=True, samesite='strict')
        return response

    async def inputs(request: Request) -> JSONResponse:
        return JSONResponse(state['case']) if signed_in(request) else denied()

    async def setup_status(request: Request) -> JSONResponse:
        return JSONResponse({'required': state['credential'] is None and enroll_path is not None})

    async def setup(request: Request) -> Response:
        if enroll_path is None or state['credential'] is not None:
            return JSONResponse({'error': 'Пароль уже установлен.'}, status_code=403)
        try:
            payload = await request.json()
            password = payload.get('password') if isinstance(payload, dict) else None
            if not isinstance(password, str) or not 12 <= len(password) <= 1024 or password != payload.get('confirm'):
                return JSONResponse({'error': 'Введите одинаковые пароли длиной не менее 12 символов.'}, status_code=400)
            created = await run_in_threadpool(load_or_enroll, enroll_path, lambda: password)
            if not await run_in_threadpool(created.verify, password):
                return JSONResponse({'error': 'Пароль уже установлен; войдите с ним.'}, status_code=403)
            state['credential'] = created
            return Response(status_code=204)
        except (ValueError, OSError) as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)

    async def workbook(request: Request) -> Response:
        if not signed_in(request):
            return denied()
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
        password = _basic_password(request)
        if not signed_in(request) and (password is None or state['credential'] is None or not await run_in_threadpool(state['credential'].verify, password)):
            return denied()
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
        Route('/login', login, methods=['POST']),
        Route('/setup-status', setup_status),
        Route('/setup', setup, methods=['POST']),
        Route('/logout', logout, methods=['POST']),
        Route('/inputs', inputs),
        Route('/workbook', workbook, methods=['POST']),
        Route('/api/v1/balance/current', current),
        Route('/api/v1/balance/calculate', evaluate, methods=['POST']),
    ])
    app.add_middleware(BaseHTTPMiddleware, dispatch=local_only)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])
    return app
