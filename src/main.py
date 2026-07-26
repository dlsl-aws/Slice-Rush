"""Slice Rush orchestration — main.py wires modules together and contains
no detection or game-rule logic itself.

Run: python -m src.main
Volunteer keys: SPACE start · ESC pause/resume (in-game) · R abort to idle ·
F1 debug overlay. The game only exits via EXIT on the main menu (or closing
the window) — ESC never quits.
"""
from __future__ import annotations

import logging
import os
import random
import subprocess
import sys
import time

# Booth robustness: SDL minimizes fullscreen windows on focus loss by
# default, which makes the game "vanish" when launched from a terminal.
os.environ.setdefault("SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0")

import cv2
import numpy as np
import pygame

from src.assets_bootstrap import BootstrapReport, ensure_config_file, plan as plan_bootstrap
from src.config_loader import (
    AppConfig, DetectionConfig, HandDetectionConfig, MarkerConfig, MorphologyConfig,
    load_config, save_config,
)
from src.game.audio import AudioPlayer
from src.game.camera_test import run_camera_test
from src.game.difficulty import spawn_interval
from src.game.effects import EffectsSystem
from src.game.entities import EntitySpawner, EntityType, FallingEntity
from src.game.fonts import load_game_font
from src.game.game_state import (
    PAUSABLE_PHASES, PAUSE_MENU_ITEMS, PAUSE_RESTART, PAUSE_RESUME,
    GamePhase, GameStateMachine,
)
from src.game.loading_screen import LoadingScreen
from src.game.renderer import Renderer
from src.game.slice_logic import SliceTrail, resolve_slices
from src.paths import chdir_to_app_root
from src.persistence.leaderboard import Leaderboard
from src.vision.capture import CameraCapture
from src.vision.detection import ColorBlobDetector, HandDetector
from src.vision.tracking import MarkerTracker

log = logging.getLogger("slice_rush")

ATTRACT_SPAWN_INTERVAL_S = 1.5
CAMERA_STALE_AFTER_S = 1.0
MUTED_GREY = (150, 150, 160)

# Shown over the attract screen when no camera has ever opened, in place of the
# renderer's default "reconnecting" banner (there is nothing to reconnect to).
NO_CAMERA_BANNER = "NO CAMERA — OPEN SETTINGS > TEST CAMERA"

_SETTINGS_ITEMS = ["Camera Index", "Test Camera", "Detection Mode", "Color Preset", "Window Mode",
                   "Fine-tune Calibration", "Player History", "Reset Leaderboard", "Back"]
(_SETTINGS_CAMERA, _SETTINGS_TEST_CAMERA, _SETTINGS_MODE, _SETTINGS_PRESET, _SETTINGS_WINDOW,
 _SETTINGS_CALIBRATE, _SETTINGS_HISTORY, _SETTINGS_RESET, _SETTINGS_BACK) = range(9)

# History overlay: how many rows are visible at once (drives scroll clamping)
_HISTORY_VISIBLE_ROWS = 12

# Red is simplified (one range); users needing precise dual-range red should use Fine-tune
_COLOR_PRESETS = [
    ("White/Bright",  [0,   0,   200], [179, 50,  255]),
    ("Neon Green",    [35,  100, 100], [85,  255, 255]),
    ("Bright Yellow", [22,  160, 160], [38,  255, 255]),
    ("Pink/Magenta",  [140, 100, 100], [170, 255, 255]),
    ("Blue",          [100, 100, 100], [130, 255, 255]),
    ("Red",           [0,   120, 100], [10,  255, 255]),
]


def _probe_cameras(progress=None) -> list:
    """Blocking scan of indices 0-5 on dshow+msmf. Call once and cache.

    Takes tens of seconds on a machine with few cameras (every miss waits out
    the driver), so it reports a 0..1 fraction through ``progress`` for the
    loading screen's bar.
    """
    results = []
    for idx in range(6):
        found, label = False, f"{idx}: not found"
        for bname, flag in [("dshow", cv2.CAP_DSHOW), ("msmf", cv2.CAP_MSMF)]:
            cap = cv2.VideoCapture(idx, flag)
            if not cap.isOpened():
                cap.release()
                continue
            frame = None
            for _ in range(15):
                ok, f = cap.read()
                if ok and f is not None:
                    frame = f
                    break
            cap.release()
            if frame is not None:
                h, w = frame.shape[:2]
                label = f"{idx}: {w}x{h} ({bname})"
                found = True
                break
        results.append((idx, found, label))
        if progress is not None:
            progress((idx + 1) / 6)
    return results


def _first_available_camera(preferred_index: int = 0) -> tuple[int, str] | None:
    """Scan indices 0-5 on dshow+msmf for the first camera that actually
    delivers a frame. Returns ``(index, backend_name)`` or ``None``.

    The configured index is tried first so a working camera is used as-is; only
    when it fails do we fall through to the other indices. Booth/build machines
    routinely enumerate the USB camera at a different index than the dev box,
    so the shipped ``device_index`` cannot be trusted blindly.
    """
    order = [preferred_index] + [i for i in range(6) if i != preferred_index]
    for idx in order:
        for bname, flag in (("dshow", cv2.CAP_DSHOW), ("msmf", cv2.CAP_MSMF)):
            cap = cv2.VideoCapture(idx, flag)
            if not cap.isOpened():
                cap.release()
                continue
            frame = None
            for _ in range(15):
                ok, f = cap.read()
                if ok and f is not None:
                    frame = f
                    break
            cap.release()
            if frame is not None:
                return idx, bname
    return None


def _draw_settings_screen(
    screen: pygame.Surface,
    renderer,
    settings_cursor: int,
    cam_index: int,
    cam_probe_cache: list,
    detect_mode: str,
    preset_idx: int,
    fullscreen: bool,
) -> None:
    sw, sh = screen.get_size()
    screen.fill((12, 12, 18))

    title = renderer._font_banner.render("SETTINGS", True, (220, 220, 255))
    screen.blit(title, (sw // 2 - title.get_width() // 2, 40))
    pygame.draw.line(screen, (60, 60, 80), (sw // 4, 118), (3 * sw // 4, 118), 2)

    DIM = (90, 90, 100)
    HI = (255, 255, 255)
    VAL = (255, 210, 80)
    ITEM_Y = 148
    SPACING = 58

    for i, item_label in enumerate(_SETTINGS_ITEMS):
        y = ITEM_Y + i * SPACING
        selected = (i == settings_cursor)
        text_color = HI if selected else DIM

        if selected:
            backing = pygame.Surface((sw - 200, 54), pygame.SRCALPHA)
            backing.fill((80, 80, 120, 70))
            screen.blit(backing, (100, y - 8))
            arr = renderer._font_hud.render(">", True, (255, 200, 80))
            screen.blit(arr, (72, y + 10))

        lbl = renderer._font_hud.render(item_label, True, text_color)
        screen.blit(lbl, (120, y))

        vx = sw * 3 // 4
        if i == _SETTINGS_CAMERA:
            cam_label = next((lb for ix, ok, lb in cam_probe_cache if ix == cam_index), f"{cam_index}: ?")
            avail = next((ok for ix, ok, lb in cam_probe_cache if ix == cam_index), None)
            col = (80, 220, 80) if avail else (220, 80, 80) if avail is False else VAL
            v = renderer._font_hud.render(f"< {cam_label} >", True, col)
        elif i == _SETTINGS_TEST_CAMERA:
            v = renderer._font_hud.render("ENTER to preview", True, DIM)
        elif i == _SETTINGS_MODE:
            v = renderer._font_hud.render(f"< {detect_mode.upper()} >", True, VAL)
        elif i == _SETTINGS_PRESET:
            if detect_mode == "hsv":
                v = renderer._font_hud.render(f"< {_COLOR_PRESETS[preset_idx][0]} >", True, VAL)
            else:
                v = renderer._font_hud.render("(HSV mode only)", True, DIM)
        elif i == _SETTINGS_WINDOW:
            label_str = "Fullscreen (borderless)" if fullscreen else "Windowed"
            v = renderer._font_hud.render(f"< {label_str} >", True, VAL)
        elif i == _SETTINGS_CALIBRATE:
            v = renderer._font_hud.render("ENTER to launch", True, DIM)
        elif i == _SETTINGS_HISTORY:
            v = renderer._font_hud.render("ENTER to view", True, DIM)
        elif i == _SETTINGS_RESET:
            v = renderer._font_hud.render("ENTER to reset", True, (220, 120, 120))
        else:
            v = renderer._font_hud.render("ENTER / ESC", True, DIM)
        screen.blit(v, (vx - v.get_width(), y))

    hint = renderer._font_board.render(
        "UP/DOWN  navigate    LEFT/RIGHT  change value    ENTER  confirm    ESC  back",
        True, (70, 70, 85),
    )
    screen.blit(hint, (sw // 2 - hint.get_width() // 2, sh - 44))


def _draw_history_screen(
    screen: pygame.Surface,
    renderer,
    rows: list,
    scroll: int,
) -> None:
    """Scrollable table of past sessions (newest first). `rows` are the raw
    tuples returned by Leaderboard.get_history()."""
    sw, sh = screen.get_size()
    screen.fill((12, 12, 18))

    title = renderer._font_banner.render("PLAYER HISTORY", True, (220, 220, 255))
    screen.blit(title, (sw // 2 - title.get_width() // 2, 30))
    pygame.draw.line(screen, (60, 60, 80), (sw // 8, 116), (7 * sw // 8, 116), 2)

    if not rows:
        empty = renderer._font_hud.render("No games played yet.", True, (150, 150, 160))
        screen.blit(empty, (sw // 2 - empty.get_width() // 2, sh // 2 - 20))
        hint = renderer._font_board.render("ESC  back", True, (70, 70, 85))
        screen.blit(hint, (sw // 2 - hint.get_width() // 2, sh - 44))
        return

    left = sw // 8 + 10
    columns = [
        ("#", left),
        ("PLAYER", left + 70),
        ("SCORE", left + 380),
        ("ROUNDS", left + 540),
        ("COMBO", left + 700),
        ("WHEN", left + 850),
    ]
    header_y = 130
    for label, x in columns:
        h = renderer._font_board.render(label, True, (120, 120, 140))
        screen.blit(h, (x, header_y))

    total = len(rows)
    shown_from = scroll + 1
    shown_to = min(scroll + _HISTORY_VISIBLE_ROWS, total)
    pos = renderer._font_board.render(f"{shown_from}-{shown_to} of {total}", True, (100, 100, 120))
    screen.blit(pos, (7 * sw // 8 - pos.get_width(), header_y))

    row_y = 168
    spacing = 40
    visible = rows[scroll:scroll + _HISTORY_VISIBLE_ROWS]
    for i, row in enumerate(visible):
        name, score, rounds, combo, played_at = row
        rank = scroll + i + 1
        y = row_y + i * spacing
        color = (235, 235, 245) if i % 2 == 0 else (195, 195, 210)
        when = str(played_at)[:16]  # 'YYYY-MM-DD HH:MM'
        cells = [
            (f"{rank}", columns[0][1]),
            (str(name)[:18], columns[1][1]),
            (str(score), columns[2][1]),
            (str(rounds), columns[3][1]),
            (f"x{combo}", columns[4][1]),
            (when, columns[5][1]),
        ]
        for text, x in cells:
            surf = renderer._font_board.render(text, True, color)
            screen.blit(surf, (x, y))

    hint = renderer._font_board.render("UP / DOWN  scroll        ESC  back", True, (70, 70, 85))
    screen.blit(hint, (sw // 2 - hint.get_width() // 2, sh - 44))


def _draw_confirm_reset_screen(
    screen: pygame.Surface,
    renderer,
    yes_selected: bool,
) -> None:
    """Two-button confirmation before wiping the leaderboard/history."""
    sw, sh = screen.get_size()
    screen.fill((12, 12, 18))

    title = renderer._font_banner.render("RESET LEADERBOARD", True, (255, 120, 120))
    screen.blit(title, (sw // 2 - title.get_width() // 2, sh // 2 - 170))

    msg1 = renderer._font_hud.render("Delete ALL saved games and history?", True, (230, 230, 235))
    screen.blit(msg1, (sw // 2 - msg1.get_width() // 2, sh // 2 - 60))
    msg2 = renderer._font_board.render("This cannot be undone.", True, (210, 150, 150))
    screen.blit(msg2, (sw // 2 - msg2.get_width() // 2, sh // 2 - 16))

    btn_w, btn_h, gap = 240, 60, 40
    bx = sw // 2 - (btn_w * 2 + gap) // 2
    by = sh // 2 + 50
    for label, is_yes in (("YES, RESET", True), ("CANCEL", False)):
        rect = pygame.Rect(bx, by, btn_w, btn_h)
        selected = (is_yes == yes_selected)
        if selected:
            pygame.draw.rect(screen, (180, 60, 60) if is_yes else (70, 70, 105), rect, border_radius=8)
            text_color = (255, 255, 255)
        else:
            pygame.draw.rect(screen, (60, 60, 75), rect, 2, border_radius=8)
            text_color = (150, 150, 165)
        surf = renderer._font_hud.render(label, True, text_color)
        screen.blit(surf, (rect.centerx - surf.get_width() // 2, rect.centery - surf.get_height() // 2))
        bx += btn_w + gap

    hint = renderer._font_board.render(
        "LEFT / RIGHT  choose        ENTER  confirm        ESC  cancel", True, (70, 70, 85)
    )
    screen.blit(hint, (sw // 2 - hint.get_width() // 2, sh - 44))


def _camera_notice_screen(screen: pygame.Surface, device_index: int) -> bool:
    """Tell the player no camera was found, then let them into the game anyway.

    A dead camera is no longer fatal: the menu, leaderboard and settings all
    work without one, and Settings ▸ Test Camera is how they fix the index. So
    this screen informs and continues — the only way out of the game is the
    main menu's EXIT item. Returns False only if the window was closed.
    """
    font = load_game_font(48)
    small = load_game_font(30)
    lines = [
        (font, f"No working camera found (tried index {device_index}).", (255, 190, 80)),
        (small, "", MUTED_GREY),
        (small, "Slice Rush needs a webcam to track your hand.", (225, 225, 235)),
        (small, "Check the USB cable and close anything else using the camera", MUTED_GREY),
        (small, "(Teams, Zoom, the Windows Camera app), then pick the right index in:", MUTED_GREY),
        (small, "SETTINGS  >  TEST CAMERA", (255, 210, 80)),
        (small, "", MUTED_GREY),
        (small, "Press ENTER to continue to the menu.", (200, 200, 212)),
    ]
    clock = pygame.time.Clock()
    while True:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return False
            if event.type == pygame.KEYDOWN and event.key in (
                pygame.K_RETURN, pygame.K_SPACE, pygame.K_ESCAPE,
            ):
                return True
        screen.fill((18, 18, 24))
        y = screen.get_height() // 2 - 150
        for f, text, color in lines:
            surf = f.render(text, True, color)
            screen.blit(surf, (screen.get_width() // 2 - surf.get_width() // 2, y))
            y += f.get_height() + 8
        pygame.display.flip()
        clock.tick(30)


def run(config: AppConfig) -> None:
    # A leaked SDL_VIDEODRIVER=dummy (used by tests/asset generators) makes
    # SDL "create" an invisible window and report success — strip it.
    driver_env = os.environ.get("SDL_VIDEODRIVER", "")
    if driver_env.lower() in ("dummy", "offscreen"):
        log.warning("SDL_VIDEODRIVER=%s found in environment — unsetting it so a real window opens", driver_env)
        os.environ.pop("SDL_VIDEODRIVER")
        pygame.display.quit()  # re-init picks up the corrected environment
    pygame.init()
    # `size` is the game's logical coordinate space (all gameplay, detection
    # scaling, and rendering happen at this resolution). In fullscreen we open
    # a borderless window at desktop resolution and upscale the logical canvas
    # to it — exclusive fullscreen and SCALED both proved unreliable here
    # (hidden window without focus / "no fast renderer available").
    size = (config.display.window_width, config.display.window_height)
    if config.display.fullscreen:
        os.environ["SDL_VIDEO_WINDOW_POS"] = "0,0"
        try:
            screen = pygame.display.set_mode((0, 0), pygame.NOFRAME)
        except pygame.error as exc:
            log.warning("borderless fullscreen failed (%s) — falling back to windowed", exc)
            screen = pygame.display.set_mode(size)
    else:
        screen = pygame.display.set_mode(size)
    pygame.display.set_caption("Slice Rush")
    log.info(
        "display window: %dx%d (logical canvas %dx%d), SDL driver: %s",
        *screen.get_size(), *size, pygame.display.get_driver(),
    )

    # Best-effort: bring the window to the front (Windows won't give a
    # terminal-launched process foreground on its own).
    try:
        import ctypes

        hwnd = pygame.display.get_wm_info().get("window")
        if hwnd:
            NOSIZE_NOMOVE = 0x0003
            ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, NOSIZE_NOMOVE)  # topmost
            ctypes.windll.user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, NOSIZE_NOMOVE)  # release topmost
            ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception:  # purely cosmetic — never fail startup over this
        pass

    sw, sh = screen.get_size()
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config/config.yaml"

    # ---------------------------------------------------------------- loading
    # One animated screen owns the whole of startup: generating any assets this
    # install is missing, then opening the camera (DirectShow can take several
    # seconds). It keeps rendering throughout, so the window is never a frozen
    # rectangle and the player gets gameplay tips instead of a blank wait.
    loading = LoadingScreen(screen, size)
    report = BootstrapReport()
    steps = plan_bootstrap(config, report)
    if steps:
        log.info("first-run asset provisioning: %d step(s)", len(steps))
        loading.set_note("Setting up the game's assets — this only happens once.")
        if not loading.run_steps(steps):
            pygame.quit()
            return
    loading.set_note(None)
    loading.set_progress(None)

    leaderboard = Leaderboard(config.persistence.db_path)
    audio = AudioPlayer(config.audio, config.assets.sounds_dir)

    capture = CameraCapture(config.camera)
    camera_ok = loading.run_in_thread("Starting camera…", capture.open)
    if not camera_ok:
        # The shipped device_index/backend didn't open. Scan every index and
        # backend for a camera that actually streams — the machine this was
        # installed on may enumerate it differently than the one it was built
        # on. Only when nothing is found do we fall through to the notice.
        log.warning(
            "camera %d (%s) failed to open — scanning all indexes for a working camera",
            config.camera.device_index, config.camera.backend,
        )
        found = loading.run_in_thread(
            "Searching for a camera…",
            lambda: _first_available_camera(config.camera.device_index),
        )
        if found is not None:
            idx, bname = found
            log.info("using discovered camera at index %d (%s)", idx, bname)
            config.camera.device_index = idx
            config.camera.backend = bname
            capture = CameraCapture(config.camera)
            camera_ok = loading.run_in_thread(f"Opening camera {idx}…", capture.open)
            if camera_ok:
                # Persist so the next launch opens this camera directly.
                try:
                    save_config(config_path, {"camera": {"device_index": idx, "backend": bname}})
                except Exception as exc:  # never fail startup over a config write
                    log.warning("could not persist discovered camera settings (%s)", exc)

    if loading.closed:
        capture.release()
        pygame.quit()
        return
    if report.did_work:
        # Give the player a beat to read the tip rather than strobing the
        # screen when provisioning finished quickly.
        loading.set_status("Ready!")
        loading.set_progress(1.0)
        loading.hold(1.0)

    if not camera_ok:
        # Not fatal any more: menu, leaderboard and settings all work without a
        # camera, and Settings ▸ Test Camera is how the player fixes the index.
        if not _camera_notice_screen(screen, config.camera.device_index):
            capture.release()
            pygame.quit()
            return

    dt_camera = 1.0 / config.camera.target_fps
    if config.detection_mode == "hand":
        detector = HandDetector(config.hand_detection)
        trackers = {"tip": MarkerTracker(config.tracking.kalman, dt_camera)}
    else:
        detector = ColorBlobDetector(config.detection)
        trackers = {m.name: MarkerTracker(config.tracking.kalman, dt_camera) for m in config.detection.markers}
    trail = SliceTrail(config.game.slice.trail_max_points)
    rng = random.Random()
    spawner = EntitySpawner(config.game, config.assets, size[0], size[1], rng)
    effects = EffectsSystem(config.effects, config.game.physics, rng)
    effects.set_screen_height(size[1])
    state = GameStateMachine(config.game)
    renderer = Renderer(config, screen)
    renderer.leaderboard_rows = leaderboard.get_top(config.persistence.leaderboard_top_n)
    if not camera_ok:
        renderer.camera_banner_text = NO_CAMERA_BANNER

    # Settings screen state
    settings_cursor: int = 0
    settings_cam_index: int = config.camera.device_index
    settings_detect_mode: str = config.detection_mode
    settings_preset_idx: int = 0
    # Only a deliberate Color Preset change may overwrite calibrated HSV bounds.
    settings_preset_touched: bool = False
    settings_fullscreen: bool = config.display.fullscreen
    cam_probe_cache: list = []
    cam_probe_done: bool = False
    # Settings sub-screens: None (menu) | "history" | "confirm_reset"
    settings_overlay: str | None = None
    history_rows: list = []
    history_scroll: int = 0
    reset_confirm_yes: bool = False

    def _apply_settings() -> None:
        nonlocal detector, trackers, settings_cam_index, settings_detect_mode, screen, sw, sh
        updates: dict = {}

        if settings_cam_index != config.camera.device_index:
            config.camera.device_index = settings_cam_index
            updates["camera"] = {"device_index": settings_cam_index}
            capture.release()
            # Opening a camera blocks for seconds on DirectShow — animate.
            if not loading.run_in_thread(f"Switching to camera {settings_cam_index}…", capture.open):
                log.warning("camera %d failed to open — reverting to previous index", settings_cam_index)
                config.camera.device_index = settings_cam_index  # already set; user must fix via settings

        if settings_detect_mode != config.detection_mode:
            config.detection_mode = settings_detect_mode
            updates["detection_mode"] = settings_detect_mode

        if settings_detect_mode == "hsv":
            # Ensure config.detection exists (it's None when launched in hand mode)
            if config.detection is None:
                _, lower, upper = _COLOR_PRESETS[settings_preset_idx]
                config.detection = DetectionConfig(
                    markers=[MarkerConfig(
                        name="tip",
                        hsv_lower=tuple(lower),
                        hsv_upper=tuple(upper),
                        min_area_px=200,
                        max_area_px=30000,
                    )],
                    blur_kernel=5,
                    morphology=MorphologyConfig(
                        open_kernel=3, open_iterations=1,
                        close_kernel=7, close_iterations=2,
                    ),
                )
            # Apply a preset ONLY when the player actually moved the Color
            # Preset row. Doing it unconditionally overwrote HSV bounds set by
            # the calibration tool every time Settings was closed in HSV mode,
            # since the row always sits on some preset.
            if settings_preset_touched:
                _, lower, upper = _COLOR_PRESETS[settings_preset_idx]
                tip = next((m for m in config.detection.markers if m.name == "tip"), None)
                if tip is not None:
                    tip.hsv_lower = tuple(lower)
                    tip.hsv_upper = tuple(upper)
            updates.setdefault("detection", {})["markers"] = [
                {"name": m.name, "hsv_lower": list(m.hsv_lower), "hsv_upper": list(m.hsv_upper),
                 "min_area_px": m.min_area_px, "max_area_px": m.max_area_px}
                for m in config.detection.markers
            ]
            detector = ColorBlobDetector(config.detection)
            trackers = {m.name: MarkerTracker(config.tracking.kalman, dt_camera)
                        for m in config.detection.markers}
        else:
            if config.hand_detection is None:
                config.hand_detection = HandDetectionConfig()
            # Switching into hand mode is the one path that can need the ~8 MB
            # model at runtime — startup only provisions it when the game was
            # already in hand mode. Fetch it behind the loading screen rather
            # than letting HandDetector block on a silent download.
            model_steps = plan_bootstrap(config, BootstrapReport())
            if model_steps:
                loading.run_steps(model_steps)
            detector = loading.run_in_thread(
                "Starting hand tracking…", lambda: HandDetector(config.hand_detection)
            )
            trackers = {"tip": MarkerTracker(config.tracking.kalman, dt_camera)}

        if settings_fullscreen != config.display.fullscreen:
            config.display.fullscreen = settings_fullscreen
            updates.setdefault("display", {})["fullscreen"] = settings_fullscreen
            if settings_fullscreen:
                os.environ["SDL_VIDEO_WINDOW_POS"] = "0,0"
                try:
                    screen = pygame.display.set_mode((0, 0), pygame.NOFRAME)
                except pygame.error:
                    screen = pygame.display.set_mode((config.display.window_width, config.display.window_height))
            else:
                screen = pygame.display.set_mode((config.display.window_width, config.display.window_height))
            renderer._display = screen
            loading.set_display(screen)
            sw, sh = screen.get_size()

        if updates:
            save_config(config_path, updates)
            log.info("settings saved: %s", list(updates.keys()))

    log.info(
        "game running — %s window is up (attract screen). SPACE starts, ESC pauses, F1 debug.",
        "fullscreen" if config.display.fullscreen else "windowed",
    )
    clock = pygame.time.Clock()
    entities: list[FallingEntity] = []
    next_entity_id = 1
    last_spawn_time = 0.0
    last_seen_frame_id = 0
    last_tip_detection_time = time.monotonic()
    name_buffer = ""
    session_written = False
    prev_phase = state.phase
    smoothed_tip: tuple[float, float] | None = None
    last_countdown_int = -1
    measured_cam_fps = 0.0
    cam_frame_times: list[float] = []

    def write_session(name: str) -> None:
        nonlocal session_written, name_buffer
        if session_written:
            return
        record = state.finalize_session(name.strip() or "Player")
        leaderboard.insert_session(record)
        session_written = True
        name_buffer = ""

    render_frame: np.ndarray | None = None
    running = True
    while running:
        dt = clock.tick(config.display.fps_cap) / 1000.0
        now = time.monotonic()

        # ---------------------------------------------------------- events
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False

            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_F1:
                    renderer.show_debug = not renderer.show_debug

                # ---- Main menu ----
                elif state.phase is GamePhase.IDLE_ATTRACT:
                    if event.key == pygame.K_UP:
                        state.menu_cursor = (state.menu_cursor - 1) % 3
                    elif event.key == pygame.K_DOWN:
                        state.menu_cursor = (state.menu_cursor + 1) % 3
                    elif event.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if state.menu_cursor == 0:          # Start
                            state.start_new_game()
                            entities.clear()
                            trail.clear()
                            session_written = False
                            name_buffer = ""
                            last_tip_detection_time = now
                            last_countdown_int = -1
                        elif state.menu_cursor == 1:        # Settings
                            if not cam_probe_done:
                                # Tens of seconds of blocking driver calls —
                                # same loading screen as startup, so the wait
                                # is animated and shows tips instead of a
                                # frozen line of text.
                                loading.set_note(
                                    "Checking indexes 0-5 on both DirectShow and Media Foundation."
                                )
                                loading.set_progress(0.0)
                                cam_probe_cache[:] = loading.run_in_thread(
                                    "Scanning for cameras…",
                                    lambda: _probe_cameras(loading.set_progress),
                                )
                                loading.set_note(None)
                                loading.set_progress(None)
                                cam_probe_done = True
                            settings_cam_index = config.camera.device_index
                            settings_detect_mode = config.detection_mode
                            settings_fullscreen = config.display.fullscreen
                            settings_cursor = 0
                            settings_overlay = None
                            settings_preset_touched = False
                            state.enter_settings()
                        elif state.menu_cursor == 2:        # Exit
                            running = False
                    # ESC does nothing here: EXIT is the one way out of the game.

                # ---- Settings: player-history overlay ----
                elif state.phase is GamePhase.SETTINGS_MENU and settings_overlay == "history":
                    if event.key == pygame.K_UP:
                        history_scroll = max(0, history_scroll - 1)
                    elif event.key == pygame.K_DOWN:
                        max_scroll = max(0, len(history_rows) - _HISTORY_VISIBLE_ROWS)
                        history_scroll = min(max_scroll, history_scroll + 1)
                    elif event.key in (pygame.K_ESCAPE, pygame.K_RETURN, pygame.K_BACKSPACE):
                        settings_overlay = None

                # ---- Settings: reset-confirmation overlay ----
                elif state.phase is GamePhase.SETTINGS_MENU and settings_overlay == "confirm_reset":
                    if event.key in (pygame.K_LEFT, pygame.K_RIGHT):
                        reset_confirm_yes = not reset_confirm_yes
                    elif event.key == pygame.K_ESCAPE:
                        settings_overlay = None
                    elif event.key == pygame.K_RETURN:
                        if reset_confirm_yes:
                            leaderboard.clear()
                            renderer.leaderboard_rows = leaderboard.get_top(
                                config.persistence.leaderboard_top_n
                            )
                            log.info("leaderboard reset by operator")
                        settings_overlay = None

                # ---- Settings screen ----
                elif state.phase is GamePhase.SETTINGS_MENU:
                    if event.key == pygame.K_UP:
                        settings_cursor = (settings_cursor - 1) % len(_SETTINGS_ITEMS)
                    elif event.key == pygame.K_DOWN:
                        settings_cursor = (settings_cursor + 1) % len(_SETTINGS_ITEMS)
                    elif event.key == pygame.K_LEFT:
                        if settings_cursor == _SETTINGS_CAMERA:
                            settings_cam_index = max(0, settings_cam_index - 1)
                        elif settings_cursor == _SETTINGS_MODE:
                            settings_detect_mode = "hand" if settings_detect_mode == "hsv" else "hsv"
                        elif settings_cursor == _SETTINGS_PRESET and settings_detect_mode == "hsv":
                            settings_preset_idx = (settings_preset_idx - 1) % len(_COLOR_PRESETS)
                            settings_preset_touched = True
                        elif settings_cursor == _SETTINGS_WINDOW:
                            settings_fullscreen = not settings_fullscreen
                    elif event.key == pygame.K_RIGHT:
                        if settings_cursor == _SETTINGS_CAMERA:
                            settings_cam_index = min(5, settings_cam_index + 1)
                        elif settings_cursor == _SETTINGS_MODE:
                            settings_detect_mode = "hand" if settings_detect_mode == "hsv" else "hsv"
                        elif settings_cursor == _SETTINGS_PRESET and settings_detect_mode == "hsv":
                            settings_preset_idx = (settings_preset_idx + 1) % len(_COLOR_PRESETS)
                            settings_preset_touched = True
                        elif settings_cursor == _SETTINGS_WINDOW:
                            settings_fullscreen = not settings_fullscreen
                    elif event.key == pygame.K_RETURN:
                        if settings_cursor == _SETTINGS_TEST_CAMERA:
                            # Windows hands a device to one process at a time —
                            # the game's own capture has to let go first.
                            capture.release()
                            result = run_camera_test(screen, size, config, settings_cam_index)
                            if result.window_closed:
                                running = False
                            if result.chosen_index is not None:
                                settings_cam_index = result.chosen_index
                                config.camera.device_index = result.chosen_index
                                save_config(config_path,
                                            {"camera": {"device_index": result.chosen_index}})
                                log.info("camera index set to %d via test screen", result.chosen_index)
                                # The player just saw this index work; the cached
                                # probe may still call it "not found".
                                cam_probe_cache[:] = [
                                    (ix, True, f"{ix}: selected") if ix == result.chosen_index
                                    else (ix, ok, lb)
                                    for ix, ok, lb in cam_probe_cache
                                ]
                            camera_ok = loading.run_in_thread(
                                "Reopening camera…", capture.open
                            )
                            renderer.camera_banner_text = (
                                "CAMERA DISCONNECTED — reconnecting…" if camera_ok else NO_CAMERA_BANNER
                            )
                        elif settings_cursor == _SETTINGS_CALIBRATE:
                            if getattr(sys, "frozen", False):
                                # Frozen: sys.executable is SliceRush.exe; re-launch
                                # it with --calibrate. cwd = exe dir so config/ resolves.
                                subprocess.Popen(
                                    [sys.executable, "--calibrate"],
                                    cwd=os.path.dirname(sys.executable),
                                )
                            else:
                                root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                                subprocess.Popen([sys.executable, "-m", "src.tools.calibrate"], cwd=root)
                        elif settings_cursor == _SETTINGS_HISTORY:
                            history_rows = leaderboard.get_history(200)
                            history_scroll = 0
                            settings_overlay = "history"
                        elif settings_cursor == _SETTINGS_RESET:
                            reset_confirm_yes = False
                            settings_overlay = "confirm_reset"
                        elif settings_cursor == _SETTINGS_BACK:
                            _apply_settings()
                            state.exit_settings_to_idle()
                            settings_cursor = 0
                    elif event.key == pygame.K_ESCAPE:
                        _apply_settings()
                        state.exit_settings_to_idle()
                        settings_cursor = 0

                # ---- Pause menu ----
                elif state.phase is GamePhase.PAUSED:
                    if event.key == pygame.K_UP:
                        state.pause_cursor = (state.pause_cursor - 1) % len(PAUSE_MENU_ITEMS)
                    elif event.key == pygame.K_DOWN:
                        state.pause_cursor = (state.pause_cursor + 1) % len(PAUSE_MENU_ITEMS)
                    elif event.key == pygame.K_ESCAPE:
                        state.resume()
                        last_spawn_time = now
                        last_tip_detection_time = now
                    elif event.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if state.pause_cursor == PAUSE_RESUME:
                            state.resume()
                            # Re-anchor the wall-clock timers so we don't burst-
                            # spawn or trip the idle timeout for time spent paused.
                            last_spawn_time = now
                            last_tip_detection_time = now
                        elif state.pause_cursor == PAUSE_RESTART:
                            # Abandon this run and start a fresh one from round 1.
                            # The abandoned score is never written, same as R.
                            state.start_new_game()
                            entities.clear()
                            trail.clear()
                            effects.clear()
                            session_written = False
                            name_buffer = ""
                            last_spawn_time = now
                            last_tip_detection_time = now
                            last_countdown_int = -1
                        else:                                # Quit to Menu
                            state.abort_to_idle()
                            entities.clear()
                            trail.clear()

                # ---- In-game ----
                else:
                    if event.key == pygame.K_ESCAPE:
                        # ESC pauses an active run. In the terminal phases there
                        # is nothing to pause, so it skips ahead to the menu —
                        # banking the score first, exactly as the timeout would.
                        if state.phase in PAUSABLE_PHASES:
                            state.pause()
                        elif state.phase is GamePhase.SCORE_SUBMIT:
                            write_session(name_buffer)
                        elif state.phase is GamePhase.GAME_OVER:
                            state.phase = GamePhase.SCORE_SUBMIT
                            state.submit_timer = config.game.timers.score_submit_timeout_seconds
                    elif event.key == pygame.K_r:
                        state.abort_to_idle()
                        entities.clear()
                        trail.clear()
                    elif state.phase is GamePhase.SCORE_SUBMIT and config.persistence.name_entry:
                        if event.key == pygame.K_RETURN:
                            write_session(name_buffer)
                        elif event.key == pygame.K_BACKSPACE:
                            name_buffer = name_buffer[:-1]

            elif event.type == pygame.TEXTINPUT and state.phase is GamePhase.SCORE_SUBMIT:
                if config.persistence.name_entry and len(name_buffer) < config.persistence.name_max_chars:
                    if event.text.isprintable():
                        name_buffer += event.text

        # The loading screen drains the event queue while it animates, so a
        # window close during a mid-session load (camera scan, camera switch)
        # lands on it rather than in the loop above.
        if loading.closed:
            running = False

        # ---------------------------------------------------------- camera + vision (camera clock)
        capture.maintain()
        frame, frame_id = capture.read_latest()
        camera_stale = capture.seconds_since_last_frame() > CAMERA_STALE_AFTER_S
        state.set_timer_paused(camera_stale)

        if frame is not None and frame_id != last_seen_frame_id:
            last_seen_frame_id = frame_id
            cam_frame_times.append(now)
            cam_frame_times = [t for t in cam_frame_times if now - t < 2.0]
            measured_cam_fps = len(cam_frame_times) / 2.0

            detections = detector.detect(frame)
            # Detection coords are in camera-frame pixels; the game world is in
            # window pixels. Cameras may negotiate a different resolution than
            # requested (e.g. 1080p instead of 720p), so scale every frame.
            sx = size[0] / frame.shape[1]
            sy = size[1] / frame.shape[0]
            for name, tracker in trackers.items():
                det = detections.get(name)
                measurement = None
                if det is not None and det.found:
                    measurement = (det.center[0] * sx, det.center[1] * sy)
                smoothed = tracker.update(measurement)
                if name == "tip":
                    smoothed_tip = smoothed
                    if measurement is not None:
                        last_tip_detection_time = now

            tip_tracker = trackers["tip"]
            if state.phase in (GamePhase.PLAYING, GamePhase.ROUND_TRANSITION):
                if not tip_tracker.is_lost() and smoothed_tip is not None:
                    trail.add_point(smoothed_tip)
                    segment = trail.get_last_segment()
                    if segment is not None and tip_tracker.speed_px_s() >= config.game.slice.min_speed_px_s:
                        hits = resolve_slices(segment, entities)
                        for e in hits:
                            if e.entity_type is EntityType.FRUIT:
                                heart_restored = state.register_fruit_hit(e.points)
                                effects.spawn_fruit_slice(e, state.combo)
                                audio.play("slice")
                                if heart_restored:
                                    # FallingEntity carries `position`, not x/y.
                                    effects.spawn_heart_restore(
                                        float(e.position[0]), float(e.position[1]) - 40
                                    )
                            else:
                                state.register_bad_hit()
                                effects.spawn_bad_hit(e)
                                audio.play("bomb")
                        if hits:
                            entities = [e for e in entities if not e.sliced]
                else:
                    trail.clear()

            if config.detection_mode == "hand":
                ov = detector.get_last_overlay()
                render_frame = ov if ov is not None else frame
                renderer.debug_mask = cv2.cvtColor(ov, cv2.COLOR_BGR2GRAY) if (renderer.show_debug and ov is not None) else None
            else:
                render_frame = frame
                renderer.debug_mask = detector.get_last_mask("tip") if renderer.show_debug else None

        # ---------------------------------------------------------- game tick (render clock)
        state.tick(dt)

        # phase-entry sounds / bookkeeping
        if state.phase is not prev_phase:
            if state.phase is GamePhase.PLAYING and prev_phase is GamePhase.COUNTDOWN:
                audio.play("go")
            elif state.phase is GamePhase.ROUND_TRANSITION:
                audio.play("round_clear")
            elif state.phase is GamePhase.GAME_OVER:
                audio.play("game_over")
            elif state.phase is GamePhase.IDLE_ATTRACT:
                renderer.leaderboard_rows = leaderboard.get_top(config.persistence.leaderboard_top_n)
                entities.clear()
                trail.clear()
            prev_phase = state.phase
        if state.phase is GamePhase.COUNTDOWN:
            current_int = int(state.countdown_timer)
            if current_int != last_countdown_int:
                audio.play("beep")
                last_countdown_int = current_int

        # spawning: real rounds while PLAYING, ambient fruit while idle
        if state.phase is GamePhase.PLAYING:
            interval = spawn_interval(
                state.round_number,
                config.game.difficulty.base_spawn_interval_seconds,
                config.game.difficulty.spawn_interval_decay_per_round,
                config.game.difficulty.min_spawn_interval_seconds,
            )
            if now - last_spawn_time >= interval:
                for _ in range(config.game.difficulty.spawn_count_per_interval):
                    entities.append(spawner.spawn(state.round_number, next_entity_id))
                    next_entity_id += 1
                last_spawn_time = now
        elif state.phase is GamePhase.IDLE_ATTRACT:
            if now - last_spawn_time >= ATTRACT_SPAWN_INTERVAL_S:
                entities.append(spawner.spawn(1, next_entity_id, fruit_only=True))
                next_entity_id += 1
                last_spawn_time = now
        elif state.phase is GamePhase.SETTINGS_MENU:
            pass  # no spawning during settings

        # Freeze the world while paused — entities keep their positions and
        # effects hold, so resuming continues exactly where it stopped.
        if state.phase is not GamePhase.PAUSED:
            spawner.update(entities, dt)
            for e in entities:
                if e.missed and state.phase in (GamePhase.PLAYING, GamePhase.ROUND_TRANSITION):
                    state.register_miss()
            entities = [e for e in entities if not e.missed and not spawner.is_off_screen(e)]
            effects.update(dt)

        # idle timeout: unattended COUNTDOWN/PLAYING with no tip detections
        if state.phase in (GamePhase.COUNTDOWN, GamePhase.PLAYING):
            if now - last_tip_detection_time > config.persistence.idle_timeout_seconds:
                log.info("idle timeout — returning to attract mode (no session written)")
                state.abort_to_idle()

        # score submit: auto-finalize on timeout or when name entry disabled
        if state.phase is GamePhase.SCORE_SUBMIT and not session_written:
            if not config.persistence.name_entry or state.submit_timer <= 0:
                write_session(name_buffer)
        if state.phase is GamePhase.GAME_OVER:
            session_written = False  # armed for the upcoming SCORE_SUBMIT

        # ---------------------------------------------------------- render
        if state.phase is GamePhase.SETTINGS_MENU:
            if settings_overlay == "history":
                _draw_history_screen(screen, renderer, history_rows, history_scroll)
            elif settings_overlay == "confirm_reset":
                _draw_confirm_reset_screen(screen, renderer, reset_confirm_yes)
            else:
                _draw_settings_screen(
                    screen, renderer, settings_cursor,
                    settings_cam_index, cam_probe_cache,
                    settings_detect_mode, settings_preset_idx,
                    settings_fullscreen,
                )
            pygame.display.flip()
            continue

        if renderer.show_debug:
            tip_tracker = trackers["tip"]
            renderer.debug_lines = [
                f"cam fps: {measured_cam_fps:.1f}  render fps: {clock.get_fps():.1f}",
                f"tip lost: {tip_tracker.is_lost()}  speed: {tip_tracker.speed_px_s():.0f}/{config.game.slice.min_speed_px_s} px/s",
            ]
        renderer.draw(
            render_frame,
            frame_id,
            entities,
            trail.points(),
            state,
            effects,
            camera_stale,
            name_buffer=name_buffer,
            tip_pos=smoothed_tip,
            dt=dt,
        )
        pygame.display.flip()

    capture.release()
    leaderboard.close()
    pygame.quit()


def _setup_logging() -> None:
    """Log to the console when there is one, and always to a file.

    A ``--windowed`` build has no console at all (PyInstaller sets stdout and
    stderr to None), so without the file handler a player on another machine
    has nothing to send back when something goes wrong. Call after
    :func:`chdir_to_app_root` so the path lands in the writable app root.
    """
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        root.addHandler(console)

    try:
        os.makedirs("logs", exist_ok=True)
        from logging.handlers import RotatingFileHandler

        # Small and capped: this ships to other people's machines.
        file_handler = RotatingFileHandler(
            os.path.join("logs", "slice_rush.log"),
            maxBytes=1_000_000, backupCount=2, encoding="utf-8",
        )
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
    except OSError as exc:  # read-only dir, locked file — never block startup
        log.warning("could not open the log file (%s) — console only", exc)


def main() -> int:
    # Pin the working directory to the app root so relative asset/config/data
    # paths resolve identically from source and from a frozen .exe (regardless
    # of where the exe was launched from).
    chdir_to_app_root()
    _setup_logging()
    log.info("Slice Rush starting (frozen=%s, root=%s)", getattr(sys, "frozen", False), os.getcwd())
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config/config.yaml"
    # An install can arrive without config/ (folder not copied, antivirus, a
    # partial unzip). Restore it from the exe bundle before parsing.
    ensure_config_file(config_path)
    config = load_config(config_path)
    try:
        run(config)
    except Exception:
        # A windowed build would otherwise die silently; make sure whatever
        # killed it reaches the log file the player can send back.
        log.exception("Slice Rush crashed")
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
