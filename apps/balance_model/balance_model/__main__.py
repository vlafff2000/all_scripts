import argparse
from dataclasses import asdict
from pathlib import Path
import sqlite3
import sys
import webbrowser
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException
import uvicorn

from .auth import credential_path, load_existing, load_or_enroll
from .service import create_app
from .workbook import read_case


def main():
    parser = argparse.ArgumentParser(description='Балансовая модель объекта')
    parser.add_argument('workbook', type=Path, nargs='?', help='Исходная книга Excel с настроенной моделью')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true', help='Не открывать окно браузера')
    parser.add_argument('--hub', action='store_true', help='Первоначальная настройка в браузере')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Порт должен быть от 1 до 65535')
    try:
        calibration, initial, daily, _ = read_case(args.workbook) if args.workbook else (None, None, [], None)
        credential = load_existing(credential_path()) if args.hub else load_or_enroll(credential_path())
    except (ValueError, OSError, BadZipFile, InvalidFileException, sqlite3.Error) as exc:
        parser.exit(1, f'{exc}\n')
    except (EOFError, KeyboardInterrupt):
        parser.exit(1, 'Настройка пароля прервана.\n')

    case = {'initial': asdict(initial), 'daily': [asdict(row) for row in daily]} if initial else None
    if case:
        for row in [case['initial'], *case['daily']]:
            row['date'] = row['date'].isoformat()
    url = f'http://127.0.0.1:{args.port}'
    print(f'Балансовая модель: {url}', flush=True)

    class LocalServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and not args.no_browser:
                try:
                    webbrowser.open(url)
                except (OSError, webbrowser.Error):
                    print(f'Откройте {url} в браузере.', file=sys.stderr)

    app = create_app(calibration, credential, case, enroll_path=credential_path() if args.hub else None)
    LocalServer(uvicorn.Config(app, host='127.0.0.1', port=args.port, proxy_headers=False)).run()


if __name__ == '__main__':
    main()
