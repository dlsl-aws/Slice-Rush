"""App-root resolution — the thing that decides where an installed build reads
and writes its config, assets and score database."""
import os

import pytest

from src import paths


def test_source_run_uses_the_repo_root():
    root = paths.install_root()
    assert os.path.isfile(os.path.join(root, "run_game.py"))
    assert paths.app_root() == root


def test_frozen_build_uses_the_exe_directory(tmp_path, monkeypatch):
    exe = tmp_path / "install" / "SliceRush.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setattr(paths.sys, "executable", str(exe))
    assert paths.install_root() == str(exe.parent)


def test_bundle_root_follows_meipass(tmp_path, monkeypatch):
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert paths.bundle_root() == str(tmp_path)


def test_unwritable_install_falls_back_to_appdata_and_seeds_it(tmp_path, monkeypatch):
    """Installing to Program Files must not silently lose saves: the app root
    moves to LOCALAPPDATA and config/assets are seeded there."""
    install = tmp_path / "program files" / "SliceRush"
    (install / "config").mkdir(parents=True)
    (install / "config" / "config.yaml").write_text("camera: {}", encoding="utf-8")
    (install / "assets" / "sprites").mkdir(parents=True)
    (install / "assets" / "sprites" / "apple.png").write_bytes(b"png")

    appdata = tmp_path / "appdata"
    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    monkeypatch.setattr(paths, "install_root", lambda: str(install))
    monkeypatch.setattr(paths, "_is_writable", lambda directory: False)

    root = paths.app_root()
    assert root == str(appdata / "SliceRush")
    assert os.path.isfile(os.path.join(root, "config", "config.yaml"))
    assert os.path.isfile(os.path.join(root, "assets", "sprites", "apple.png"))


def test_seeding_never_overwrites_player_edits(tmp_path, monkeypatch):
    install = tmp_path / "install"
    (install / "config").mkdir(parents=True)
    (install / "config" / "config.yaml").write_text("shipped", encoding="utf-8")

    appdata = tmp_path / "appdata"
    (appdata / "SliceRush" / "config").mkdir(parents=True)
    edited = appdata / "SliceRush" / "config" / "config.yaml"
    edited.write_text("edited by the player", encoding="utf-8")

    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    monkeypatch.setattr(paths, "install_root", lambda: str(install))
    monkeypatch.setattr(paths, "_is_writable", lambda directory: False)

    paths.app_root()
    assert edited.read_text(encoding="utf-8") == "edited by the player"


def test_is_writable_detects_a_writable_dir_and_cleans_up(tmp_path):
    assert paths._is_writable(str(tmp_path)) is True
    assert os.listdir(tmp_path) == [], "the write probe must not be left behind"


def test_is_writable_is_false_for_an_impossible_path():
    assert paths._is_writable("Z:\\definitely\\not\\mounted\\slicerush") is False
