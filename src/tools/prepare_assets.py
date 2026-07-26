"""Provision every asset the game needs, headlessly.

Same work the loading screen does on first launch (see
:mod:`src.assets_bootstrap`), minus the window — sprites and sounds are
generated, the hand-tracking model is fetched. Two uses:

* ``build.ps1`` runs it before packaging, so the shipped exe always contains a
  complete ``assets\\`` folder and a first launch on the player's machine has
  nothing left to download.
* Run it by hand to rebuild assets you deleted:
  ``python -m src.tools.prepare_assets``

Existing files are left alone; pass ``--force`` to rebuild them anyway.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys

from src.assets_bootstrap import BootstrapReport, ensure_config_file, plan
from src.config_loader import HandDetectionConfig, load_config
from src.paths import chdir_to_app_root

log = logging.getLogger("prepare_assets")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    chdir_to_app_root()

    force = "--force" in sys.argv[1:]
    positional = [a for a in sys.argv[1:] if not a.startswith("-")]
    config_path = positional[0] if positional else "config/config.yaml"

    if not ensure_config_file(config_path):
        print(f"ERROR: {config_path} not found", file=sys.stderr)
        return 1
    config = load_config(config_path)

    # A package must contain the hand model whatever mode the config happens to
    # be saved in — the player can switch to hand tracking on the target
    # machine, which may have no internet. load_config only builds
    # hand_detection for detection_mode: hand, so ask for it explicitly.
    if config.hand_detection is None:
        config.hand_detection = HandDetectionConfig()

    if force:
        for directory in (config.assets.sprites_dir, config.assets.sounds_dir):
            if os.path.isdir(directory):
                print(f"removing {directory}")
                shutil.rmtree(directory)

    report = BootstrapReport()
    steps = plan(config, report)
    if not steps:
        print("All assets already present — nothing to do.")
        return 0

    for step in steps:
        print(step.label)
        step.action(lambda _fraction: None)

    print(
        f"OK — sprites: {report.generated_sprites}, sounds: {report.generated_sounds}, "
        f"hand model: {report.model_source or 'already present'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
