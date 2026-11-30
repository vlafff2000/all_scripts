import os

from schedule_pxg.gdi_adapt import runs, tnav_run


def test_latest_snapshot_is_found_beyond_three_directories(tmp_path):
    older = tmp_path / 'runs' / 'old' / 'snapshots.pkl'
    newer = tmp_path / 'other' / 'nested' / 'deep' / 'run' / 'snapshots.pkl'
    for path in (older, newer):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'test')
    os.utime(older, (100, 100))
    os.utime(newer, (200, 200))
    assert runs.find_snapshots(str(tmp_path) + os.sep) == str(newer)
    assert runs.find_snapshots(str(older)) == str(older)


def test_executable_search_finds_nested_installations_and_deduplicates(tmp_path, monkeypatch):
    first = tmp_path / 'vendor' / 'v22' / 'bin' / 'tNavigator-con'
    second = tmp_path / 'other' / 'v25' / 'tNavigator-con'
    for path in (first, second):
        path.parent.mkdir(parents=True)
        path.touch()
    real_walk = os.walk
    monkeypatch.setattr(tnav_run.os, 'walk', lambda root, **kwargs: real_walk(tmp_path, **kwargs))
    monkeypatch.setattr(tnav_run.shutil, 'which', lambda name: str(first) if name == 'tNavigator-con' else None)
    found = tnav_run.find_exe(str(first))
    assert found.count(str(first)) == 1
    assert str(second) in found


def test_linux_searches_arbitrary_mounts_and_skips_virtual_filesystems(tmp_path, monkeypatch):
    mount = tmp_path / 'mnt' / 'extra' / 'tools' / 'tNavigator-25'
    mount.parent.mkdir(parents=True)
    mount.write_text('#!/bin/sh\n')
    mount.chmod(0o755)
    excluded = []
    real_walk = os.walk

    def walk(root, **kwargs):
        if root == '/':
            dirs = ['mnt', 'proc', 'sys', 'dev']
            yield '/', dirs, []
            excluded.extend(d for d in ('proc', 'sys', 'dev') if d not in dirs)
            yield from real_walk(tmp_path / 'mnt', **kwargs)
        else:
            yield from real_walk(root, **kwargs)

    monkeypatch.setattr(tnav_run.os, 'walk', walk)
    monkeypatch.setattr(tnav_run.shutil, 'which', lambda _: None)
    assert str(mount) in tnav_run.find_exe()
    assert set(excluded) == {'proc', 'sys', 'dev'}



def test_background_search_returns_immediately_and_streams_results(tmp_path, monkeypatch):
    import threading
    import time

    started, release = threading.Event(), threading.Event()
    first = tmp_path / 'tNavigator-con'
    first.touch()
    calls = []

    def slow_search(hint='', on_found=None, cancel=None):
        calls.append(True)
        on_found(str(first))
        started.set()
        assert release.wait(5)
        return [str(first)]

    monkeypatch.setattr(tnav_run, '_search_state', {'status': 'idle', 'candidates': [], 'error': ''})
    monkeypatch.setattr(tnav_run, 'find_exe', slow_search)
    t0 = time.monotonic()
    state = tnav_run.executable_search(start=True)
    assert time.monotonic() - t0 < 1
    assert state['status'] == 'running'
    assert started.wait(2)
    for _ in range(3):
        state = tnav_run.executable_search(start=True)
        assert state['candidates'] == [str(first)]
    assert len(calls) == 1
    release.set()
    deadline = time.monotonic() + 2
    while tnav_run.executable_search()['status'] == 'running' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert tnav_run.executable_search()['status'] == 'done'


def test_defaults_does_not_wait_for_recursive_search(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from schedule_pxg import adapt_loop

    def forbidden(*args, **kwargs):
        raise AssertionError('defaults must not scan the disks')

    monkeypatch.setattr(tnav_run, 'find_exe', forbidden)
    monkeypatch.setattr(tnav_run, 'quick_executables', lambda *args: [])
    monkeypatch.setattr(tnav_run, 'executable_search', lambda **kwargs: {'status': 'running', 'candidates': [], 'error': ''})
    project = SimpleNamespace(adapt={}, results={})
    assert adapt_loop.defaults(project, str(tmp_path))['exe'] == ''



def test_search_can_be_stopped_and_restarted(monkeypatch):
    import time

    calls = []

    def scan(hint='', on_found=None, cancel=None):
        calls.append(1)
        assert cancel.wait(2)
        return []

    monkeypatch.setattr(tnav_run, '_search_state', {'status': 'idle', 'candidates': [], 'error': ''})
    monkeypatch.setattr(tnav_run, 'find_exe', scan)
    assert tnav_run.executable_search(start=True)['status'] == 'running'
    assert tnav_run.executable_search(stop=True)['status'] == 'stopping'
    deadline = time.monotonic() + 2
    while tnav_run.executable_search()['status'] == 'stopping' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert tnav_run.executable_search()['status'] == 'cancelled'
    assert tnav_run.executable_search(start=True)['status'] == 'running'
    assert tnav_run.executable_search(stop=True)['status'] == 'stopping'
    deadline = time.monotonic() + 2
    while tnav_run.executable_search()['status'] == 'stopping' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert tnav_run.executable_search()['status'] == 'cancelled'
    assert len(calls) == 2


def test_loop_info_returns_while_search_is_still_running(tmp_path, monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from schedule_pxg import adapt_loop

    started, release = threading.Event(), threading.Event()

    def scan(hint='', on_found=None, cancel=None):
        started.set()
        assert release.wait(2)
        return []

    monkeypatch.setattr(tnav_run, '_search_state', {'status': 'idle', 'candidates': [], 'error': ''})
    monkeypatch.setattr(tnav_run, 'find_exe', scan)
    monkeypatch.setattr(tnav_run, 'quick_executables', lambda *args: [])
    monkeypatch.setattr(adapt_loop, 'LOOPS', {})
    try:
        info = adapt_loop.info(SimpleNamespace(adapt={}, results={}), str(tmp_path))
        assert info['search']['status'] == 'running'
        assert started.wait(1)
        assert not release.is_set()
    finally:
        release.set()
        deadline = time.monotonic() + 2
        while tnav_run.executable_search()['status'] == 'running' and time.monotonic() < deadline:
            time.sleep(.01)



def test_disk_search_stops_between_directories(monkeypatch):
    import threading

    cancel = threading.Event()
    visits = []

    def walk(root, **kwargs):
        visits.append('first')
        yield root, [], []
        cancel.set()
        visits.append('second')
        yield os.path.join(root, 'next'), [], []
        visits.append('third')

    monkeypatch.setattr(tnav_run.os, 'walk', walk)
    monkeypatch.setattr(tnav_run.shutil, 'which', lambda name: None)
    monkeypatch.delenv('TNAV_EXE', raising=False)
    assert tnav_run.find_exe(cancel=cancel) == []
    assert visits == ['first', 'second']
