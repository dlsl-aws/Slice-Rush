"""Every character the game puts on screen must exist in the bundled font.

The display face (Bangers) covers ASCII plus a handful of punctuation, but not
arrows, geometric shapes or symbols — those render as an empty box ("tofu").
Two shipped strings hit this before anyone noticed: a "▸" in a settings hint
and the "♥" in the heart-restore popup. This test sweeps the UI source for
non-ASCII characters in string literals and fails on any the font cannot draw.

If this fails, don't add the glyph — spell the word out ("+1 LIFE") or use an
ASCII equivalent (">"). Swapping the font would need a licence check too.
"""
import ast
import io
import os

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import numpy as np
import pygame
import pytest

# Modules whose string literals can reach the screen.
UI_SOURCES = [
    "src/main.py",
    "src/game/renderer.py",
    "src/game/loading_screen.py",
    "src/game/camera_test.py",
    "src/game/effects.py",
    "src/game/game_state.py",
    "src/tools/calibrate.py",
]


@pytest.fixture(scope="module")
def font():
    pygame.init()
    pygame.display.set_mode((16, 16))
    from src.game.fonts import load_game_font
    yield load_game_font(64)
    pygame.quit()


def _renders_as_tofu(font, char: str) -> bool:
    """A missing glyph draws the same box as an unassigned private-use
    codepoint, so compare against one."""
    missing = ""[:1]  # private use area — never in a display face
    a = pygame.surfarray.array3d(font.render(char, True, (255, 255, 255)))
    b = pygame.surfarray.array3d(font.render(missing, True, (255, 255, 255)))
    return a.shape == b.shape and np.array_equal(a, b)


def _string_literals(path: str):
    """Real string literals only. Comments and docstrings are skipped: prose
    explaining *why* a glyph is unusable must not itself trip the test."""
    tree = ast.parse(io.open(path, encoding="utf-8").read(), filename=path)

    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    docstrings.add(id(body[0].value))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings:
                yield node.value, node.lineno


def test_bundled_font_covers_every_character_the_ui_draws(font):
    offenders = []
    for path in UI_SOURCES:
        if not os.path.isfile(path):
            continue
        for literal, line in _string_literals(path):
            for char in literal:
                if ord(char) > 127 and _renders_as_tofu(font, char):
                    offenders.append(f"{path}:{line}  {char!r} (U+{ord(char):04X})")

    assert not offenders, (
        "these characters render as empty boxes in the bundled font:\n  "
        + "\n  ".join(sorted(set(offenders)))
    )


@pytest.mark.parametrize("char", ["—", "…", "·"])
def test_punctuation_the_ui_relies_on_is_present(font, char):
    """Guards the reverse direction: if the font is ever swapped, the dashes
    and ellipses used throughout the UI must survive."""
    assert not _renders_as_tofu(font, char)
