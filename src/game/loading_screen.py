"""Animated startup screen shown while assets are provisioned and the camera
opens.

Startup has two unavoidably slow stretches — regenerating missing assets and
opening a DirectShow camera — that previously left a frozen splash (or nothing
at all) on screen. This screen owns both: it keeps rendering at 60 fps, names
the step in progress, shows a progress bar, and rotates gameplay tips so the
wait is useful rather than dead.

Work that must not block the animation is handed to :meth:`run_in_thread`.
Only code that never touches SDL may go there — pygame surface work stays on
the main thread (see :attr:`BootstrapStep.threadsafe`).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from typing import Callable, List, Optional, Sequence, TypeVar

import pygame

from src.assets_bootstrap import BootstrapStep
from src.game.fonts import load_game_font

log = logging.getLogger(__name__)

T = TypeVar("T")

BG = (18, 18, 24)
SLASH_RED = (210, 30, 30)
ORANGE = (255, 140, 0)
WHITE = (255, 255, 255)
MUTED = (130, 130, 145)
DIM = (78, 78, 90)

SECONDS_PER_TIP = 4.0
TIP_FADE_S = 0.4

TIPS: Sequence[str] = (
    "Slice fruit with your index fingertip — the camera tracks it.",
    "Chain 8 slices in a row to win a heart back.",
    "Bombs and rocks cost a heart. Let them fall past you.",
    "Watermelon is worth 20 points, pineapple 15, the rest 10.",
    "Press ESC during a game to pause — then resume, restart or quit.",
    "Missing a fruit only breaks your combo — it never costs a heart.",
    "Beat the round's score target before the timer runs out.",
    "Wrong camera? Main menu > Settings > Test Camera.",
    "Faster swipes leave a longer, brighter slice trail.",
    "Press F1 in-game to show the tracking debug overlay.",
    "Every round raises the target and speeds the fruit up.",
    "Only EXIT on the main menu closes the game.",
)


class LoadingScreen:
    """Owns the window for the whole of startup.

    ``logical_size`` is the game's coordinate space; the finished frame is
    scaled to the real window exactly like :class:`~src.game.renderer.Renderer`
    does, so fullscreen looks identical.
    """

    def __init__(self, display: pygame.Surface, logical_size: tuple[int, int]) -> None:
        self._display = display
        self._w, self._h = logical_size
        self._canvas = pygame.Surface((self._w, self._h))
        self._font_title = load_game_font(112)
        self._font_status = load_game_font(38)
        self._font_tip = load_game_font(32)
        self._font_small = load_game_font(28)
        self._clock = pygame.time.Clock()
        self._status = "Loading…"
        self._note: Optional[str] = None         # standing footer line, if any
        self._progress: Optional[float] = None   # None => indeterminate bar
        self._started = time.monotonic()
        self._tip_index = 0
        self._tip_started = self._started
        self._closed = False

    # ------------------------------------------------------------------ state

    def set_status(self, text: str) -> None:
        self._status = text
        log.info("loading: %s", text)

    def set_note(self, text: Optional[str]) -> None:
        """Standing footer line, under the tip. ``None`` hides it."""
        self._note = text

    def set_display(self, display: pygame.Surface) -> None:
        """Re-point at a new window surface. Toggling fullscreen calls
        ``pygame.display.set_mode`` again, which invalidates the old one."""
        self._display = display

    def set_progress(self, fraction: Optional[float]) -> None:
        self._progress = None if fraction is None else max(0.0, min(1.0, fraction))

    @property
    def closed(self) -> bool:
        """True once the player closed the window (Alt+F4 / title-bar X).

        ESC is deliberately ignored here: quitting the game is the main menu's
        EXIT item alone.
        """
        return self._closed

    # ------------------------------------------------------------------ frame loop

    def pump(self) -> bool:
        """Draw one frame and drain events. Returns False once closed."""
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self._closed = True
        self._draw()
        self._clock.tick(60)
        return not self._closed

    def hold(self, seconds: float) -> bool:
        """Keep animating for ``seconds``. Used to give a fast startup enough
        time to actually read a tip instead of flashing past."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.pump():
                return False
        return True

    def run_in_thread(self, label: str, fn: Callable[[], T]) -> T:
        """Run ``fn`` off the main thread while the screen keeps animating.

        Only for work that never touches SDL. Exceptions raised inside ``fn``
        are re-raised here, on the caller's thread.
        """
        self.set_status(label)
        result: List[T] = []
        error: List[BaseException] = []

        def target() -> None:
            try:
                result.append(fn())
            except BaseException as exc:  # re-raised on the main thread below
                error.append(exc)

        worker = threading.Thread(target=target, name="loading-worker", daemon=True)
        worker.start()
        while worker.is_alive():
            self.pump()
        worker.join()
        if error:
            raise error[0]
        return result[0]

    def run_steps(self, steps: Sequence[BootstrapStep]) -> bool:
        """Execute bootstrap steps, advancing the progress bar across them.
        Returns False if the window was closed part-way through."""
        total = len(steps)
        for i, step in enumerate(steps):
            def progress(fraction: float, _i=i) -> None:
                self.set_progress((_i + fraction) / total)

            self.set_status(step.label)
            self.set_progress(i / total)
            if not self.pump():
                return False
            try:
                if step.threadsafe:
                    self.run_in_thread(step.label, lambda s=step, p=progress: s.action(p))
                else:
                    # SDL-touching work has to block the main thread; the frame
                    # drawn above is what the player sees while it runs.
                    step.action(progress)
            except Exception as exc:
                # A failed asset step is not fatal — the game degrades to
                # placeholder sprites / silence rather than refusing to start.
                log.error("startup step %r failed: %s", step.label, exc)
            self.set_progress((i + 1) / total)
            if not self.pump():
                return False
        return True

    # ------------------------------------------------------------------ drawing

    def _draw(self) -> None:
        now = time.monotonic()
        canvas = self._canvas
        canvas.fill(BG)
        ticks = pygame.time.get_ticks()

        self._draw_slashes(ticks)

        # Title block, matching the attract screen's treatment.
        ty = self._h // 2 - 190
        title_h = self._outlined_centered(self._font_title, "SLICE  RUSH", ty, WHITE, SLASH_RED, 4)
        tw, _ = self._font_title.size("SLICE  RUSH")
        line_y = ty + title_h + 4
        lx1 = self._w // 2 - tw // 2 - 24
        lx2 = self._w // 2 + tw // 2 + 24
        pygame.draw.line(canvas, SLASH_RED, (lx1, line_y), (lx2, line_y), 3)
        pygame.draw.circle(canvas, ORANGE, (lx1, line_y), 4)
        pygame.draw.circle(canvas, ORANGE, (lx2, line_y), 4)

        # Status line
        status = self._font_status.render(self._status, True, (225, 225, 235))
        canvas.blit(status, (self._w // 2 - status.get_width() // 2, line_y + 40))

        self._draw_bar(line_y + 100, ticks)
        self._draw_tip(now)

        if self._canvas.get_size() != self._display.get_size():
            pygame.transform.scale(self._canvas, self._display.get_size(), self._display)
        else:
            self._display.blit(self._canvas, (0, 0))
        pygame.display.flip()

    def _draw_slashes(self, ticks: int) -> None:
        """Three slow diagonal streaks sweeping across the background."""
        for i in range(3):
            phase = ((ticks / 2600.0) + i / 3.0) % 1.0
            x = int(phase * (self._w + 400)) - 200
            y0 = int(self._h * (0.12 + 0.3 * i))
            alpha = int(70 * math.sin(math.pi * phase))
            if alpha <= 0:
                continue
            streak = pygame.Surface((260, 200), pygame.SRCALPHA)
            pygame.draw.line(streak, (*SLASH_RED, alpha), (0, 200), (260, 0), 3)
            self._canvas.blit(streak, (x, y0))

    def _draw_bar(self, y: int, ticks: int) -> None:
        bar_w = int(self._w * 0.52)
        bar_h = 16
        x = self._w // 2 - bar_w // 2
        track = pygame.Rect(x, y, bar_w, bar_h)
        pygame.draw.rect(self._canvas, (34, 34, 44), track, border_radius=bar_h // 2)

        if self._progress is None:
            # Indeterminate: a shuttle sliding back and forth.
            span = bar_w // 4
            t = 0.5 - 0.5 * math.cos(ticks / 620.0)
            fill = pygame.Rect(x + int(t * (bar_w - span)), y, span, bar_h)
        else:
            fill_w = max(bar_h, int(bar_w * self._progress))
            fill = pygame.Rect(x, y, fill_w, bar_h)
        pygame.draw.rect(self._canvas, SLASH_RED, fill, border_radius=bar_h // 2)
        # Hot inner edge, so the bar reads as a glowing blade rather than a slab.
        inner = fill.inflate(-6, -8)
        if inner.width > 0 and inner.height > 0:
            pygame.draw.rect(self._canvas, ORANGE, inner, border_radius=inner.height // 2)
        pygame.draw.rect(self._canvas, (60, 60, 75), track, 2, border_radius=bar_h // 2)

        if self._progress is not None:
            pct = self._font_small.render(f"{int(self._progress * 100)}%", True, MUTED)
            self._canvas.blit(pct, (self._w // 2 - pct.get_width() // 2, y + bar_h + 10))

    def _draw_tip(self, now: float) -> None:
        elapsed = now - self._tip_started
        if elapsed >= SECONDS_PER_TIP:
            self._tip_index = (self._tip_index + 1) % len(TIPS)
            self._tip_started = now
            elapsed = 0.0

        # Fade in at the start of a tip and out at the end.
        if elapsed < TIP_FADE_S:
            alpha = int(255 * elapsed / TIP_FADE_S)
        elif elapsed > SECONDS_PER_TIP - TIP_FADE_S:
            alpha = int(255 * (SECONDS_PER_TIP - elapsed) / TIP_FADE_S)
        else:
            alpha = 255
        alpha = max(0, min(255, alpha))

        label = self._font_small.render("TIP", True, ORANGE)
        body = self._font_tip.render(TIPS[self._tip_index], True, (200, 200, 212))
        label.set_alpha(alpha)
        body.set_alpha(alpha)

        base_y = self._h - 165
        self._canvas.blit(label, (self._w // 2 - label.get_width() // 2, base_y))
        self._canvas.blit(body, (self._w // 2 - body.get_width() // 2, base_y + label.get_height() + 8))

        if self._note:
            note = self._font_small.render(self._note, True, DIM)
            self._canvas.blit(note, (self._w // 2 - note.get_width() // 2, self._h - 46))

    # ------------------------------------------------------------------ helpers

    def _outlined_centered(self, font: pygame.font.Font, text: str, y: int,
                           color, outline_color, outline_px: int) -> int:
        w, h = font.size(text)
        x = self._w // 2 - w // 2
        outline = font.render(text, True, outline_color)
        for dx in range(-outline_px, outline_px + 1):
            for dy in range(-outline_px, outline_px + 1):
                if dx or dy:
                    self._canvas.blit(outline, (x + dx, y + dy))
        self._canvas.blit(font.render(text, True, color), (x, y))
        return h
