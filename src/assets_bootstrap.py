"""First-run asset provisioning.

A fresh install (or a repo clone) may be missing everything the game draws and
plays with. Rather than fall back to placeholder circles and silence, startup
checks each asset group and rebuilds whatever is absent:

* sprites  -> regenerated deterministically by ``src.tools.generate_sprites``
* sounds   -> resynthesised by ``src.tools.generate_sounds``
* hand model -> copied out of the exe bundle, else downloaded (~9 MB)

Nothing here touches files that already exist, so a player who dropped in
their own sprites keeps them. Every step is exposed as a
:class:`BootstrapStep` with a human label; the loading screen runs them one at
a time so it can name what it is doing and stay animated meanwhile.
"""
from __future__ import annotations

import logging
import os
import shutil
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from src.config_loader import AppConfig
from src.game.audio import MANIFEST as SOUND_MANIFEST
from src.paths import bundle_root
from src.tools.generate_sprites import expected_files as expected_sprite_files

log = logging.getLogger(__name__)

# Kept in sync with src.vision.detection — duplicated deliberately so the
# bootstrap never has to import mediapipe just to know where the model lives.
HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"
)

# Progress is reported as a fraction; a step that cannot measure itself
# (generation) simply jumps from 0 to 1 when it returns.
ProgressFn = Callable[[float], None]


@dataclass
class BootstrapStep:
    label: str
    action: Callable[[ProgressFn], None]
    # Long network steps run off the main thread so the loading screen keeps
    # animating; pure-pygame steps must stay on it (SDL is not thread-safe).
    threadsafe: bool = False


@dataclass
class BootstrapReport:
    generated_sprites: int = 0
    generated_sounds: int = 0
    model_source: Optional[str] = None  # "bundle" | "download" | None
    failures: List[str] = field(default_factory=list)

    @property
    def did_work(self) -> bool:
        return bool(self.generated_sprites or self.generated_sounds or self.model_source)


def ensure_config_file(path: str) -> bool:
    """Make sure ``path`` exists before :func:`~src.config_loader.load_config`
    reads it, restoring it from the exe bundle if the install lost it.

    Returns True if the config is now present. This runs before pygame is up,
    so it cannot report progress on screen — it is a file copy either way.
    """
    if os.path.isfile(path):
        return True
    src = os.path.join(bundle_root(), path.replace("\\", "/"))
    if os.path.isfile(src) and os.path.abspath(src) != os.path.abspath(path):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        shutil.copy2(src, path)
        log.warning("config %s was missing — restored from bundle", path)
        return True
    log.error("config %s is missing and no bundled copy was found", path)
    return False


def _missing_sprites(sprites_dir: str) -> List[str]:
    return [f for f in expected_sprite_files() if not os.path.isfile(os.path.join(sprites_dir, f))]


def _missing_sounds(sounds_dir: str) -> List[str]:
    return [f"{n}.wav" for n in SOUND_MANIFEST
            if not os.path.isfile(os.path.join(sounds_dir, f"{n}.wav"))]


def _bundled_copy(relative_path: str, dest: str) -> bool:
    """Copy ``relative_path`` out of the frozen bundle to ``dest``."""
    src = os.path.join(bundle_root(), relative_path)
    if not os.path.isfile(src) or os.path.abspath(src) == os.path.abspath(dest):
        return False
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    shutil.copy2(src, dest)
    return True


def _download(url: str, dest: str, progress: ProgressFn) -> None:
    """Download to a temp file and rename, so an interrupted download can never
    leave a truncated model that mediapipe would then fail to parse."""
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    tmp = dest + ".part"

    def hook(blocks: int, block_size: int, total: int) -> None:
        if total > 0:
            progress(min(1.0, blocks * block_size / total))

    urllib.request.urlretrieve(url, tmp, reporthook=hook)
    os.replace(tmp, dest)


def plan(config: AppConfig, report: BootstrapReport) -> List[BootstrapStep]:
    """Inspect the app root and return only the steps that are actually needed.
    An install with all its assets in place yields an empty list."""
    steps: List[BootstrapStep] = []

    sprites_dir = config.assets.sprites_dir
    missing_sprites = _missing_sprites(sprites_dir)
    if missing_sprites:
        log.info("%d sprite(s) missing from %s — will generate", len(missing_sprites), sprites_dir)

        def make_sprites(progress: ProgressFn, _dir=sprites_dir, _n=len(missing_sprites)) -> None:
            from src.tools.generate_sprites import generate
            generate(_dir)
            report.generated_sprites = _n
            progress(1.0)

        steps.append(BootstrapStep(f"Drawing {len(missing_sprites)} fruit sprites…", make_sprites))

    sounds_dir = config.assets.sounds_dir
    missing_sounds = _missing_sounds(sounds_dir)
    if missing_sounds:
        log.info("%d sound(s) missing from %s — will generate", len(missing_sounds), sounds_dir)

        def make_sounds(progress: ProgressFn, _dir=sounds_dir, _n=len(missing_sounds)) -> None:
            from src.tools.generate_sounds import generate
            generate(_dir)
            report.generated_sounds = _n
            progress(1.0)

        steps.append(BootstrapStep(f"Synthesising {len(missing_sounds)} sound effects…", make_sounds,
                                   threadsafe=True))

    hand_cfg = config.hand_detection
    if hand_cfg is not None and not os.path.isfile(hand_cfg.model_path):
        model_path = hand_cfg.model_path
        relative = model_path.replace("\\", "/")

        def get_model(progress: ProgressFn, _dest=model_path, _rel=relative) -> None:
            if _bundled_copy(_rel, _dest):
                report.model_source = "bundle"
                progress(1.0)
                return
            _download(HAND_MODEL_URL, _dest, progress)
            report.model_source = "download"
            progress(1.0)

        steps.append(BootstrapStep("Preparing hand-tracking model…", get_model, threadsafe=True))

    # The score database lives under data/; SQLite will not create the folder.
    db_dir = os.path.dirname(config.persistence.db_path)
    if db_dir and not os.path.isdir(db_dir):
        def make_data_dir(progress: ProgressFn, _dir=db_dir) -> None:
            os.makedirs(_dir, exist_ok=True)
            progress(1.0)

        steps.append(BootstrapStep("Creating save folder…", make_data_dir, threadsafe=True))

    return steps
