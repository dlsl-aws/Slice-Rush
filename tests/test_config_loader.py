import pytest
import yaml

from src.config_loader import ConfigError, load_config, save_config

CONFIG_PATH = "config/config.yaml"


def test_shipped_config_loads():
    cfg = load_config(CONFIG_PATH)
    assert cfg.game.timers.round_duration_seconds == 10
    assert cfg.camera.backend == "dshow"
    assert cfg.camera.fourcc == "MJPG"
    assert cfg.game.score_target.base == 40
    assert cfg.game.scoring.fruit_points["watermelon"] == 20
    assert cfg.persistence.leaderboard_top_n == 10
    assert cfg.detection_mode in ("hsv", "hand")
    if cfg.detection_mode == "hsv":
        assert any(m.name == "tip" for m in cfg.detection.markers)
    else:
        assert cfg.hand_detection is not None


def test_missing_required_camera_key_fails_fast(tmp_path):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    del raw["camera"]["device_index"]
    p = tmp_path / "broken.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="camera.device_index"):
        load_config(str(p))


def test_missing_gameplay_section_uses_defaults(tmp_path):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    del raw["game"]
    del raw["effects"]
    p = tmp_path / "partial.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    cfg = load_config(str(p))
    assert cfg.game.timers.round_duration_seconds == 10
    assert cfg.effects.particles_per_slice == 14


def test_missing_tip_marker_fails_hsv_mode(tmp_path):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    raw["detection_mode"] = "hsv"
    raw["detection"]["markers"][0]["name"] = "not_tip"
    p = tmp_path / "no_tip.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="tip"):
        load_config(str(p))


def test_invalid_detection_mode_fails(tmp_path):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    raw["detection_mode"] = "laser"
    p = tmp_path / "bad_mode.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ConfigError, match="detection_mode"):
        load_config(str(p))


def test_hand_detection_mode_loads(tmp_path):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    raw["detection_mode"] = "hand"
    p = tmp_path / "hand_mode.yaml"
    p.write_text(yaml.safe_dump(raw), encoding="utf-8")
    cfg = load_config(str(p))
    assert cfg.detection_mode == "hand"
    assert cfg.hand_detection is not None
    # Previously this asserted `cfg.detection is None`. Dropping the inactive
    # mode's settings is what let the settings screen overwrite calibrated HSV
    # bounds with a default preset on the next mode switch, so both sections
    # are now kept whenever they are present in the file.
    assert cfg.detection is not None


def _write_config(tmp_path, **overrides):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    raw.update(overrides)
    path = tmp_path / "config.yaml"
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(raw, fh, sort_keys=False)
    return str(path)


def test_both_detection_sections_survive_hand_mode(tmp_path):
    """A config carries settings for BOTH modes. Dropping the inactive one made
    the settings screen rebuild it from a default preset on the next mode
    switch, silently destroying a calibration."""
    cfg = load_config(_write_config(tmp_path, detection_mode="hand"))
    assert cfg.detection_mode == "hand"
    assert cfg.hand_detection is not None
    assert cfg.detection is not None, "HSV settings must not be dropped in hand mode"
    tip = next(m for m in cfg.detection.markers if m.name == "tip")
    assert tuple(tip.hsv_lower) and tuple(tip.hsv_upper)


def test_both_detection_sections_survive_hsv_mode(tmp_path):
    cfg = load_config(_write_config(tmp_path, detection_mode="hsv"))
    assert cfg.detection_mode == "hsv"
    assert cfg.detection is not None
    assert cfg.hand_detection is not None, "hand settings must not be dropped in HSV mode"
    assert cfg.hand_detection.model_path.endswith("hand_landmarker.task")


def test_hsv_values_round_trip_unchanged_through_a_mode_switch(tmp_path):
    """Load in hand mode, save only the mode back, reload: the HSV bounds the
    player calibrated must be byte-identical."""
    path = _write_config(tmp_path, detection_mode="hand")
    before = load_config(path)
    original = [(tuple(m.hsv_lower), tuple(m.hsv_upper)) for m in before.detection.markers]

    save_config(path, {"detection_mode": "hsv"})

    after = load_config(path)
    assert [(tuple(m.hsv_lower), tuple(m.hsv_upper)) for m in after.detection.markers] == original


def test_missing_hand_section_still_defaults_in_hand_mode(tmp_path):
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    raw["detection_mode"] = "hand"
    raw.pop("hand_detection", None)
    path = tmp_path / "config.yaml"
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(raw, fh, sort_keys=False)

    cfg = load_config(str(path))
    assert cfg.hand_detection is not None
    assert cfg.hand_detection.landmark_index == 8
