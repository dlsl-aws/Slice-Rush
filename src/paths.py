"""Resource-path resolution for both source runs and frozen (.exe) builds.

Every asset in this project is referenced by a *relative* path
(``config/config.yaml``, ``assets/sprites``, ``assets/models/…``,
``data/slice_rush.db``). Those resolve against the current working directory,
which is fine when you launch ``python -m src.main`` from the repo root but
breaks in a PyInstaller build the moment the ``.exe`` is started from a
shortcut or a different folder — sprites fall back to placeholder circles,
fonts to the default, and the hand model tries to re-download.

The fix is to pin the working directory to one *writable* application root at
startup so every existing relative path keeps working unchanged:

* source run    -> the repository root (two levels up from this file).
* frozen build  -> the directory containing ``SliceRush.exe`` when that
  directory is writable (the portable, unzip-anywhere case), otherwise
  ``%LOCALAPPDATA%\\SliceRush`` — an install under ``C:\\Program Files``
  cannot be written to without admin rights, and the game writes its score
  database, config edits and any generated assets at runtime.

When the fallback kicks in, ``config/`` and ``assets/`` are seeded from the
install directory (or from the data bundled inside the exe) on first launch so
the game finds everything it needs in the new root.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys

log = logging.getLogger(__name__)

APP_DIR_NAME = "SliceRush"

# Folders that must exist (and be writable) in the app root for a run.
_SEEDED_DIRS = ("config", "assets")


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def install_root() -> str:
    """Directory the application was launched from.

    Frozen: the folder holding ``SliceRush.exe`` (``build.ps1`` places sibling
    ``config\\`` and ``assets\\`` folders there). Source: the repo root.
    """
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    # src/paths.py -> src -> repo root
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bundle_root() -> str:
    """Directory holding data files frozen *inside* the exe (PyInstaller's
    ``_MEIPASS`` temp dir). Same as :func:`install_root` when not frozen.

    This is the last-resort source for seeding assets: it works even when the
    ``assets\\`` folder next to the exe was never copied or got deleted.
    """
    return getattr(sys, "_MEIPASS", install_root())


def local_appdata_root() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, APP_DIR_NAME)


def _is_writable(directory: str) -> bool:
    """Probe by actually creating a file — ``os.access`` lies on Windows for
    virtualised/UAC-protected locations like ``C:\\Program Files``."""
    probe = os.path.join(directory, ".write_probe")
    try:
        os.makedirs(directory, exist_ok=True)
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
    except OSError:
        return False
    finally:
        try:
            os.remove(probe)
        except OSError:
            pass
    return True


def _seed_dir(name: str, dest_root: str) -> None:
    """Copy ``name`` into ``dest_root`` from the install dir, else the bundle.
    Existing files are never overwritten — the player's edited config and any
    assets they replaced survive every launch."""
    dest = os.path.join(dest_root, name)
    for source_root in (install_root(), bundle_root()):
        src = os.path.join(source_root, name)
        if not os.path.isdir(src) or os.path.abspath(src) == os.path.abspath(dest):
            continue
        try:
            _copy_tree_no_clobber(src, dest)
        except OSError as exc:
            log.warning("could not seed %s from %s (%s)", name, src, exc)
            continue
        log.info("seeded %s from %s", dest, src)
        return


def _copy_tree_no_clobber(src: str, dest: str) -> None:
    os.makedirs(dest, exist_ok=True)
    for entry in os.scandir(src):
        target = os.path.join(dest, entry.name)
        if entry.is_dir():
            _copy_tree_no_clobber(entry.path, target)
        elif not os.path.exists(target):
            shutil.copy2(entry.path, target)


def app_root() -> str:
    """Absolute, writable directory that all relative resource paths resolve
    against. Seeds ``config/``+``assets/`` when falling back to AppData."""
    root = install_root()
    if _is_writable(root):
        return root

    fallback = local_appdata_root()
    log.warning(
        "install directory %s is not writable — using %s for config, assets and saves",
        root, fallback,
    )
    os.makedirs(fallback, exist_ok=True)
    for name in _SEEDED_DIRS:
        _seed_dir(name, fallback)
    return fallback


def chdir_to_app_root() -> str:
    """Make the app root the process working directory. Call once at the very
    start of every entry point so relative asset/config/data paths resolve the
    same way whether running from source or from a frozen build."""
    root = app_root()
    try:
        os.chdir(root)
    except OSError as exc:  # extremely unlikely; never fail startup over it
        log.warning("could not chdir to app root %r (%s)", root, exc)
    else:
        log.info("working directory set to app root: %s", root)
    return root
