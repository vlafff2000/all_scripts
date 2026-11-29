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
    monkeypatch.setattr(tnav_run.os.path, 'expanduser', lambda path: str(tmp_path))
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
