"""Разрешение путей к файлам INCLUDE в модели тНавигатора."""
import os
import re


def _find_ci(base, parts):
    current = base
    for part in parts:
        if part in ('', '.'):
            continue
        if part == '..':
            current = os.path.dirname(current)
            continue
        direct = os.path.join(current, part)
        if os.path.exists(direct):
            current = direct
            continue
        try:
            matches = [name for name in os.listdir(current) if name.casefold() == part.casefold()]
        except OSError:
            return None
        if len(matches) != 1:
            return None
        current = os.path.join(current, matches[0])
    return current


def include_candidates(name, parent_dir, model_dir=None):
    """Абсолютный путь либо пути от включающего файла и корня модели, по порядку."""
    name = name.strip().strip("'\"").replace('\\', '/')
    if os.path.isabs(name) or re.match(r'^[A-Za-z]:/', name):
        return [name]
    folders = [parent_dir] if model_dir is None else [parent_dir, model_dir]
    return list(dict.fromkeys(os.path.abspath(os.path.join(folder, name)).replace('\\', '/') for folder in folders))


def find_include(name, parent_dir, model_dir=None):
    for candidate in include_candidates(name, parent_dir, model_dir):
        if os.path.isfile(candidate):
            return candidate
        if not os.path.isabs(candidate):
            continue  # например, абсолютный путь с буквой диска Windows на Linux
        drive, rest = os.path.splitdrive(candidate)
        anchor = drive + '/' if drive else '//' if candidate.startswith('//') else '/'
        hit = _find_ci(anchor, rest.lstrip('/').split('/'))
        if hit and os.path.isfile(hit):
            return hit.replace('\\', '/')
    return None


def _strip_comment(line: str) -> str:
    out, quote = [], ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "-" and line[i:i + 2] == "--":
            break
        out.append(ch)
        i += 1
    return "".join(out)


_INCLUDE_PATH = re.compile(r"""^(?:'([^']+)'|"([^"]+)"|([^'"]+?))\s*/\s*$""")


def include_record(lines, start, body):
    """Конец записи и имя файла. В body передаётся текст после ключевого слова."""
    end = start
    while True:
        path = _INCLUDE_PATH.fullmatch(body)
        if path:
            return end, next(value.strip() for value in path.groups() if value is not None)
        end += 1
        if end == len(lines):
            raise ValueError(f'В строке {start + 1} нет пути или завершающего /.')
        line = _strip_comment(lines[end]).strip()
        if not line:
            continue
        if body and line != '/':
            raise ValueError(f'В строке {start + 1} нет завершающего / после {body}.')
        body = (body + ' ' + line).strip()
