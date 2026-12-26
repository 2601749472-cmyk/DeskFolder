"""Atomic JSON storage shared by the three processes."""
import json
import os
import tempfile


def _read(path, required):
    with open(path, encoding='utf-8-sig') as stream:
        data = json.load(stream)
    if not isinstance(data, dict) or any(key not in data for key in required):
        raise ValueError(path)
    if 'folders' in required:
        if (not isinstance(data['folders'], list)
                or not all(isinstance(f, dict) and {'name', 'col', 'row'} <= f.keys()
                           for f in data['folders'])
                or not isinstance(data.get('memo', {}), dict)):
            raise ValueError(path)
    return data


def read_json(path, required=()):
    for candidate in (path, path + '.bak'):
        try:
            return _read(candidate, required)
        except (FileNotFoundError, ValueError):
            continue
    if any(os.path.exists(p) for p in (path, path + '.bak')):
        raise ValueError(f'配置及备份无法读取，已停止覆盖。请检查 {path}')
    return {}


def _replace(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path, data, required=()):
    old = read_json(path, required)
    if old or not os.path.exists(path + '.bak'):
        _replace(path + '.bak', old or data)
    _replace(path, data)
