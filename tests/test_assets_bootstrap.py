"""First-run provisioning: what gets planned, and that it actually produces
the files. The download branch is never exercised — a test that hits the
network would be flaky and slow, so the bundle-copy branch stands in for it.
"""
import os
import shutil

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pytest

from src.assets_bootstrap import (
    BootstrapReport, ensure_config_file, plan,
)
from src.config_loader import HandDetectionConfig, load_config
from src.game.audio import MANIFEST as SOUND_MANIFEST
from src.tools.generate_sprites import expected_files

CONFIG_PATH = "config/config.yaml"
REAL_MODEL = "assets/models/hand_landmarker.task"


def _noop(_fraction):
    pass


@pytest.fixture
def app_tree(tmp_path, monkeypatch):
    """An install with config and the hand model, but no sprites or sounds."""
    (tmp_path / "config").mkdir()
    shutil.copy(CONFIG_PATH, tmp_path / "config" / "config.yaml")
    (tmp_path / "assets" / "models").mkdir(parents=True)
    if os.path.isfile(REAL_MODEL):
        shutil.copy(REAL_MODEL, tmp_path / "assets" / "models" / "hand_landmarker.task")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_plan_is_empty_when_everything_is_present():
    # The repo itself is a fully provisioned tree.
    assert plan(load_config(CONFIG_PATH), BootstrapReport()) == []


def test_missing_sprites_and_sounds_are_generated(app_tree):
    config = load_config("config/config.yaml")
    report = BootstrapReport()
    steps = plan(config, report)
    assert steps, "a tree with no sprites/sounds must plan work"

    for step in steps:
        step.action(_noop)

    for name in expected_files():
        assert (app_tree / "assets" / "sprites" / name).is_file(), f"missing {name}"
    for name in SOUND_MANIFEST:
        assert (app_tree / "assets" / "sounds" / f"{name}.wav").is_file(), f"missing {name}"
    assert report.generated_sprites == len(expected_files())
    assert report.generated_sounds == len(SOUND_MANIFEST)

    # Provisioning is idempotent: a second launch has nothing left to do.
    assert plan(config, BootstrapReport()) == []


def test_save_folder_is_created(app_tree):
    config = load_config("config/config.yaml")
    for step in plan(config, BootstrapReport()):
        step.action(_noop)
    assert os.path.isdir(os.path.dirname(config.persistence.db_path))


def test_missing_model_is_copied_from_bundle_not_downloaded(app_tree, monkeypatch):
    """A frozen build must never need the network: the model comes out of the
    exe bundle. If this regresses, first launch on an offline machine hangs on
    a 9 MB download."""
    model = app_tree / "assets" / "models" / "hand_landmarker.task"
    if not model.is_file():
        pytest.skip("hand model not present in the repo to copy from")
    bundle = app_tree / "bundle"
    (bundle / "assets" / "models").mkdir(parents=True)
    shutil.move(str(model), str(bundle / "assets" / "models" / "hand_landmarker.task"))
    monkeypatch.setattr("src.assets_bootstrap.bundle_root", lambda: str(bundle))

    def fail_download(*args, **kwargs):
        raise AssertionError("bootstrap tried to download a bundled model")
    monkeypatch.setattr("urllib.request.urlretrieve", fail_download)

    # Force hand mode rather than trusting the shipped config: the settings
    # screen rewrites detection_mode at runtime, and load_config only builds
    # hand_detection when the mode is "hand".
    config = load_config("config/config.yaml")
    config.detection_mode = "hand"
    config.hand_detection = HandDetectionConfig()
    report = BootstrapReport()
    for step in plan(config, report):
        step.action(_noop)

    assert report.model_source == "bundle"
    assert model.is_file()


def test_a_failing_step_is_reported_not_raised(app_tree, monkeypatch):
    """The loading screen swallows step failures; make sure they surface as a
    normal exception rather than something that kills the interpreter."""
    monkeypatch.setattr(
        "src.tools.generate_sprites.generate",
        lambda _dir: (_ for _ in ()).throw(OSError("disk full")),
    )
    steps = plan(load_config("config/config.yaml"), BootstrapReport())
    sprite_step = next(s for s in steps if "sprite" in s.label.lower())
    with pytest.raises(OSError):
        sprite_step.action(_noop)


def test_ensure_config_file_restores_from_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    (bundle / "config").mkdir(parents=True)
    shutil.copy(CONFIG_PATH, bundle / "config" / "config.yaml")
    monkeypatch.setattr("src.assets_bootstrap.bundle_root", lambda: str(bundle))
    monkeypatch.chdir(tmp_path)

    assert not os.path.exists("config/config.yaml")
    assert ensure_config_file("config/config.yaml") is True
    assert load_config("config/config.yaml").camera.backend == "dshow"


def test_ensure_config_file_reports_failure_when_nothing_to_restore(tmp_path, monkeypatch):
    monkeypatch.setattr("src.assets_bootstrap.bundle_root", lambda: str(tmp_path / "empty"))
    monkeypatch.chdir(tmp_path)
    assert ensure_config_file("config/config.yaml") is False
