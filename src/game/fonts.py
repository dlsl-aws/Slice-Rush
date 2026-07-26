"""Shared game-font loading.

The bundled display face (``assets/fonts/*.ttf``) is what gives every screen
its look; pygame's built-in default is only a fallback for installs that are
missing the folder. Both the renderer and the loading screen resolve fonts
through here so they never disagree about which face is in use.
"""
from __future__ import annotations

import logging
import os

import pygame

log = logging.getLogger(__name__)

FONTS_DIR = "assets/fonts"


def load_game_font(size: int, fonts_dir: str = FONTS_DIR) -> pygame.font.Font:
    """First ``.ttf`` in ``fonts_dir`` at ``size``, or pygame's default face."""
    if os.path.isdir(fonts_dir):
        for name in sorted(os.listdir(fonts_dir)):
            if name.lower().endswith(".ttf"):
                try:
                    return pygame.font.Font(os.path.join(fonts_dir, name), size)
                except pygame.error as exc:
                    log.warning("font %s failed to load (%s) — using default face", name, exc)
                    break
    return pygame.font.Font(None, size)
