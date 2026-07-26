"""Interactive "which camera index is my camera?" screen.

Windows enumerates USB cameras in whatever order it feels like, so the index
that worked on the machine the game was built on is routinely wrong on the
machine it is installed to. The Settings screen's index picker can only report
what a background probe guessed; this screen shows the actual live feed, so the
player can flip through indexes until they see themselves and press ENTER.

The preview opens a real :class:`~src.vision.capture.CameraCapture` with the
game's own camera settings (resolution, mirroring, exposure) rather than a
bare ``cv2.VideoCapture`` — what you see here is what the game will see.

The caller must release its own capture first: Windows will not hand the same
device to two open handles.
"""
from __future__ import annotations

import dataclasses
import logging
import threading
import time
from typing import NamedTuple, Optional

import cv2
import numpy as np
import pygame

from src.config_loader import AppConfig
from src.game.fonts import load_game_font
from src.vision.capture import CameraCapture

log = logging.getLogger(__name__)

BG = (12, 12, 18)
WHITE = (255, 255, 255)
MUTED = (130, 130, 145)
DIM = (78, 78, 90)
ORANGE = (255, 140, 0)
GREEN = (80, 220, 80)
RED = (220, 80, 80)

MAX_INDEX = 5
# A camera that has produced no frame for this long is reported as dead. Long
# enough that a slow-starting DirectShow device is not libelled on open.
SIGNAL_TIMEOUT_S = 1.5


class CameraTestResult(NamedTuple):
    chosen_index: Optional[int]   # None when the player cancelled
    window_closed: bool           # True if they closed the window during the test


def _open(config: AppConfig, index: int) -> CameraCapture:
    capture = CameraCapture(dataclasses.replace(config.camera, device_index=index))
    if not capture.open():
        log.info("camera test: index %d did not open", index)
    return capture


def run_camera_test(display: pygame.Surface, logical_size: tuple[int, int],
                    config: AppConfig, start_index: int) -> CameraTestResult:
    """Blocking preview loop. Returns the index to adopt, or None if cancelled."""
    w, h = logical_size
    canvas = pygame.Surface((w, h))
    font_title = load_game_font(72)
    font_body = load_game_font(36)
    font_small = load_game_font(28)
    clock = pygame.time.Clock()

    # `index` is what the player has selected and what the UI shows; `open_index`
    # is what the background opener is working on. They differ while an open is
    # in flight, which is what keeps arrow keys responsive.
    index = max(0, min(MAX_INDEX, start_index))
    open_index: Optional[int] = None
    capture: Optional[CameraCapture] = None
    opener: Optional[threading.Thread] = None
    opened: dict = {}       # {index: CameraCapture} handed back by the opener
    opened_at = time.monotonic()
    preview: Optional[pygame.Surface] = None
    preview_frame_id = -1
    frame_size = (0, 0)
    frame_times: list[float] = []
    measured_fps = 0.0

    def draw(status: str, status_color) -> None:
        canvas.fill(BG)
        title = font_title.render("CAMERA TEST", True, (220, 220, 255))
        canvas.blit(title, (w // 2 - title.get_width() // 2, 26))
        pygame.draw.line(canvas, (60, 60, 80), (w // 4, 104), (3 * w // 4, 104), 2)

        # Preview box: 16:9, centred, with the feed letterboxed inside it.
        # Sized to leave room for the index picker and hints underneath.
        box_w = int(w * 0.55)
        box_h = int(box_w * 9 / 16)
        box = pygame.Rect(w // 2 - box_w // 2, 130, box_w, box_h)
        pygame.draw.rect(canvas, (24, 24, 32), box, border_radius=6)
        if preview is not None:
            scaled = pygame.transform.smoothscale(preview, (box.w - 8, box.h - 8))
            canvas.blit(scaled, (box.x + 4, box.y + 4))
        else:
            msg = font_body.render(status, True, status_color)
            canvas.blit(msg, (box.centerx - msg.get_width() // 2, box.centery - msg.get_height() // 2))
        pygame.draw.rect(canvas, (70, 70, 90), box, 2, border_radius=6)

        # Index picker + live signal readout
        info_y = box.bottom + 22
        idx_surf = font_body.render(f"<  Camera index {index}  >", True, (255, 210, 80))
        canvas.blit(idx_surf, (w // 2 - idx_surf.get_width() // 2, info_y))

        # Only when there is a feed — otherwise the box already says what is
        # going on and a second copy of it just adds noise.
        if preview is not None:
            detail = f"SIGNAL OK   {frame_size[0]}x{frame_size[1]}   {measured_fps:.0f} fps"
            det_surf = font_small.render(detail, True, GREEN)
            canvas.blit(det_surf, (w // 2 - det_surf.get_width() // 2, info_y + 46))

        note = font_small.render("Wave at the camera — if you can see yourself, this is the right index.",
                                 True, MUTED)
        canvas.blit(note, (w // 2 - note.get_width() // 2, info_y + 84))

        hint = font_small.render(
            "LEFT / RIGHT  try another index        ENTER  use this camera        ESC  cancel",
            True, DIM,
        )
        canvas.blit(hint, (w // 2 - hint.get_width() // 2, h - 44))

        if canvas.get_size() != display.get_size():
            pygame.transform.scale(canvas, display.get_size(), display)
        else:
            display.blit(canvas, (0, 0))
        pygame.display.flip()

    def select(new_index: int) -> None:
        """Point the UI at another index. The actual open happens in the loop
        once any in-flight open has finished — never two at once, since Windows
        does not enjoy having one device opened twice concurrently."""
        nonlocal capture, preview, preview_frame_id, frame_times, measured_fps, index
        if capture is not None:
            capture.release()
            capture = None
        index = new_index
        preview = None
        preview_frame_id = -1
        frame_times = []
        measured_fps = 0.0

    try:
        while True:
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return CameraTestResult(None, True)
                if event.type != pygame.KEYDOWN:
                    continue
                if event.key == pygame.K_LEFT:
                    select(index - 1 if index > 0 else MAX_INDEX)
                elif event.key == pygame.K_RIGHT:
                    select(index + 1 if index < MAX_INDEX else 0)
                elif event.key == pygame.K_RETURN:
                    return CameraTestResult(index, False)
                elif event.key == pygame.K_ESCAPE:
                    return CameraTestResult(None, False)

            now = time.monotonic()

            # Collect a finished open. Anything for an index the player has
            # since moved off is released rather than adopted.
            if opener is not None and not opener.is_alive():
                opener = None
                for got_index, cap in list(opened.items()):
                    del opened[got_index]
                    if got_index == index and capture is None:
                        capture = cap
                        opened_at = now
                    else:
                        cap.release()

            # Start the next open. cv2.VideoCapture blocks for seconds on some
            # DirectShow devices, so it runs off the render loop and this screen
            # keeps animating throughout.
            if opener is None and capture is None and open_index != index:
                open_index = index

                def _worker(target=index) -> None:
                    opened[target] = _open(config, target)

                opener = threading.Thread(target=_worker, daemon=True,
                                          name="camera-test-open")
                opener.start()
            if capture is not None:
                frame, frame_id = capture.read_latest()
                if frame is not None and frame_id != preview_frame_id:
                    preview_frame_id = frame_id
                    frame_size = (frame.shape[1], frame.shape[0])
                    preview = _to_surface(frame)
                    frame_times.append(now)
                    frame_times = [t for t in frame_times if now - t < 1.0]
                    measured_fps = float(len(frame_times))
                elif capture.seconds_since_last_frame() > SIGNAL_TIMEOUT_S:
                    preview = None

            if preview is None:
                if capture is None or now - opened_at < SIGNAL_TIMEOUT_S:
                    # Animated ellipsis so a slow driver still looks alive.
                    dots = "." * (1 + int(now * 2) % 3)
                    draw(f"Opening camera {index}{dots}", MUTED)
                else:
                    draw(f"No signal on index {index}", RED)
            else:
                draw("", GREEN)
            clock.tick(60)
    finally:
        # Leaving while an open is in flight would strand an open device handle
        # and the caller's own capture.open() would then fail. Wait it out and
        # release everything.
        if opener is not None and opener.is_alive():
            opener.join(timeout=10.0)
        for cap in opened.values():
            cap.release()
        opened.clear()
        if capture is not None:
            capture.release()


def _to_surface(frame_bgr: np.ndarray) -> pygame.Surface:
    rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
    # make_surface wants (width, height, 3) — camera frames are (h, w, 3).
    return pygame.surfarray.make_surface(np.transpose(rgb, (1, 0, 2)))
