"""Faults at the filesystem generation switch and reporting receipt."""
import errno
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from rep0rter import cli
from rep0rter.config import Config
from rep0rter.publishers import site
from rep0rter.store import Store


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("switched", [False, True])
def test_interrupted_site_switch_keeps_a_complete_generation(tmp_path, monkeypatch, legacy, switched):
    cfg = Config(data_dir=tmp_path)
    releases = tmp_path / ".site-releases"
    old = cfg.site_dir if legacy else releases / "previous"
    old.mkdir(parents=True)
    if not legacy:
        cfg.site_dir.symlink_to(old.relative_to(tmp_path), target_is_directory=True)
    (old / "index.html").write_text("old")

    def render(store, staged, limit):
        site._write(staged.site_dir / "index.html", "new")

    replace, rename = Path.replace, Path.rename

    def low_space(path, target):
        # The failed candidate must give up its space before recovery can write.
        if target == cfg.site_dir and any(item != path for item in releases.iterdir()):
            raise OSError(errno.ENOSPC, "restore failed")
        return rename(path, target)

    def interrupt(path, target):
        if target != cfg.site_dir:
            return replace(path, target)
        if switched:
            replace(path, target)
            raise KeyboardInterrupt
        raise OSError(errno.ENOSPC, "switch failed")

    monkeypatch.setattr(site, "_build", render)
    monkeypatch.setattr(Path, "rename", low_space)
    monkeypatch.setattr(Path, "replace", interrupt)
    with Store(cfg.db_path) as store, pytest.raises(KeyboardInterrupt if switched else OSError):
        site.build(store, cfg)

    assert (cfg.site_dir / "index.html").read_text() == ("new" if switched else "old")
    assert not any(path.is_symlink() for path in tmp_path.glob(".site-*"))
    if switched:
        assert any(page.read_text() == "old" for page in releases.glob("*/index.html"))
    else:
        assert cfg.site_dir.resolve() == old
        assert list(releases.iterdir()) == ([] if legacy else [old])


@pytest.fixture
def legacy_switch(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path)
    cfg.ensure_dirs()
    (cfg.site_dir / "index.html").write_text("old")
    failure = OSError(errno.ENOSPC, "switch failed")

    def render(store, staged, limit):
        (staged.site_dir / "index.html").write_text("new")

    def run(during_switch=lambda: None, *, switched=False, keep_pointer=False):
        replace = Path.replace

        def fail(path, target):
            assert target == cfg.site_dir and not target.exists()
            if switched:
                replace(path, target)
            during_switch()
            raise failure

        monkeypatch.setattr(Path, "replace", fail)
        with pytest.raises((OSError, KeyboardInterrupt, RuntimeError)) as caught:
            site.build(store, cfg)
        assert caught.value is failure
        pointers = [path for path in tmp_path.glob(".site-*") if path.is_symlink()]
        if keep_pointer:
            pointer, = pointers
            assert (pointer / "index.html").read_text() == "new"
        else:
            assert not pointers
        return caught.value

    monkeypatch.setattr(site, "_build", render)
    with Store(cfg.db_path) as store:
        yield cfg, run


@pytest.mark.parametrize("fault", [OSError(errno.EIO, "cleanup failed"), KeyboardInterrupt()])
def test_staging_cleanup_failure_still_restores_legacy(legacy_switch, monkeypatch, fault):
    cfg, run = legacy_switch
    remove = Mock(side_effect=fault)
    monkeypatch.setattr(site.shutil, "rmtree", remove)
    failure = run()
    remove.assert_called_once()
    assert (cfg.site_dir / "index.html").read_text() == "old"
    assert failure.__cause__ is fault


@pytest.mark.parametrize("entry", ["missing", "empty", "published"])
@pytest.mark.parametrize("interrupt", [False, True])
def test_failed_site_probe_preserves_both_generations(legacy_switch, monkeypatch, entry, interrupt):
    cfg, run = legacy_switch
    fault = KeyboardInterrupt() if interrupt else OSError(errno.EIO, "probe failed")
    lstat = Path.lstat

    def fail_once(path):
        if path == cfg.site_dir:
            monkeypatch.setattr(Path, "lstat", lstat)
            raise fault
        return lstat(path)

    def arm_probe():
        if entry == "empty":
            cfg.ensure_dirs()
        monkeypatch.setattr(Path, "lstat", fail_once)

    published = entry == "published"
    failure = run(arm_probe, switched=published, keep_pointer=not published)
    if published:
        assert cfg.site_dir.is_symlink()
        assert (cfg.site_dir / "index.html").read_text() == "new"
        previous, = (cfg.data_dir / ".site-releases").glob("legacy-*")
    else:
        previous = cfg.site_dir
        assert not previous.is_symlink()
    assert (previous / "index.html").read_text() == "old"
    assert failure.__cause__ is fault


@pytest.mark.parametrize("explicit", [False, True])
def test_recovery_preserves_existing_error_chain(tmp_path, monkeypatch, caplog, explicit):
    cfg = Config(data_dir=tmp_path)
    root = ValueError("original error")
    failure = RuntimeError("build failed")

    def fail_build(store, staged, limit):
        if explicit:
            raise failure from root
        try:
            raise root
        except ValueError:
            raise failure

    monkeypatch.setattr(site, "_build", fail_build)
    monkeypatch.setattr(site.shutil, "rmtree", Mock(side_effect=PermissionError("cleanup failed")))
    with Store(cfg.db_path) as store, pytest.raises(RuntimeError) as caught:
        site.build(store, cfg)
    assert caught.value is failure
    assert failure.__cause__ is (root if explicit else None)
    assert failure.__context__ is (None if explicit else root)
    assert "PermissionError" in caplog.text
    if hasattr(failure, "add_note"):
        assert failure.__notes__ == ["Site generation recovery failed (PermissionError)"]


def test_native_abort_failure_still_recovers_files(legacy_switch):
    cfg, run = legacy_switch
    runtime = Mock()
    fault = RuntimeError("native discard failed")
    runtime.abort_site_generation.side_effect = fault
    token = site.services.set(runtime)
    try:
        failure = run()
    finally:
        site.services.reset(token)
    runtime.abort_site_generation.assert_called_once_with()
    assert (cfg.site_dir / "index.html").read_text() == "old"
    assert not list((cfg.data_dir / ".site-releases").iterdir())
    assert failure.__cause__ is fault


def test_restore_over_empty_site_recreated_by_cli(legacy_switch):
    cfg, run = legacy_switch
    original = cfg.site_dir.stat()
    run(cfg.ensure_dirs)
    assert cfg.site_dir.stat().st_ino == original.st_ino
    assert (cfg.site_dir / "index.html").read_text() == "old"
    assert not list((cfg.data_dir / ".site-releases").iterdir())


@pytest.mark.parametrize("entry", ["nonempty", "symlink", "dangling"])
def test_restore_preserves_occupied_site(legacy_switch, entry):
    cfg, run = legacy_switch
    other = cfg.data_dir / "other"

    def occupy():
        if entry == "nonempty":
            cfg.ensure_dirs()
            (cfg.site_dir / "index.html").write_text("other")
        else:
            if entry == "symlink":
                other.mkdir()
            cfg.site_dir.symlink_to(other, target_is_directory=True)

    run(occupy)
    if entry == "nonempty":
        assert (cfg.site_dir / "index.html").read_text() == "other"
    else:
        assert cfg.site_dir.readlink() == other
    legacy, = (cfg.data_dir / ".site-releases").glob("legacy-*")
    assert (legacy / "index.html").read_text() == "old"


@pytest.mark.parametrize("entry", ["missing", "symlink", "file", "directory"])
def test_restore_requires_the_moved_legacy_directory(legacy_switch, entry, caplog):
    cfg, run = legacy_switch
    saved = cfg.data_dir / "saved"

    def displace():
        legacy, = (cfg.data_dir / ".site-releases").glob("legacy-*")
        legacy.rename(saved)
        if entry == "symlink":
            legacy.symlink_to(saved, target_is_directory=True)
        elif entry == "file":
            legacy.write_text("other")
        elif entry == "directory":
            legacy.mkdir()

    run(displace)
    assert not cfg.site_dir.exists() and not cfg.site_dir.is_symlink()
    assert (saved / "index.html").read_text() == "old"
    if entry == "missing":
        assert "FileNotFoundError" not in caplog.text


def test_failed_receipt_preserves_site_write_error(tmp_path, monkeypatch, caplog):
    cfg = Config(data_dir=tmp_path)
    monkeypatch.setattr(cli, "collect_all", lambda *a, **kw: 0)
    monkeypatch.setattr(cli, "draft_posts", lambda *a, **kw: [])
    failure = OSError(errno.ENOSPC, "site write failed")

    def fail(store, cfg):
        raise failure

    def reject_update(*args, **kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(site, "build", fail)
    monkeypatch.setattr(Store, "finish_run", reject_update)
    with pytest.raises(OSError) as caught:
        cli.run_once(cfg, no_llm=True)
    assert caught.value is failure
    assert "OperationalError" in caplog.text
    with Store(cfg.db_path) as store:
        assert store.last_run()["finished_at"] is None
