"""Faults at the filesystem generation switch and reporting receipt."""
import errno
import sqlite3
from pathlib import Path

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
