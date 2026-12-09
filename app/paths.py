"""Where the app keeps its files, following the XDG Base Directory spec.

Normally ~/.config, ~/.local/share and ~/.local/state. Flatpak points the
XDG_* variables into the app's own folder (~/.var/app/<id>/...), the only
place the sandbox lets it write, so the variables win when they're set.
"""

import os
from pathlib import Path

from app import APP_ID


def _base(variable: str, default: str) -> Path:
    value = os.environ.get(variable, "")
    # The spec says to ignore a relative path.
    return Path(value) if os.path.isabs(value) else Path.home() / default


CONFIG_DIR = _base("XDG_CONFIG_HOME", ".config") / APP_ID
DATA_DIR = _base("XDG_DATA_HOME", ".local/share") / APP_ID
STATE_DIR = _base("XDG_STATE_HOME", ".local/state") / APP_ID


def runtime_dir() -> Path:
    """A folder only we can use, for files rewritten at every start (the
    ALSA device file, the notification icon).

    Normally $XDG_RUNTIME_DIR, which the login session already makes private.
    Without it the fallback is under the shared /tmp, where another local
    user could create our folder first and feed us their own ALSA config
    (which can load arbitrary plugins). So the folder is made owner-only,
    and refused if someone else owns it or it is a symlink.
    """
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not os.path.isabs(base) or not os.path.isdir(base):
        import tempfile
        base = tempfile.gettempdir()
        folder = Path(base) / f"{APP_ID}-{os.getuid()}"
    else:
        folder = Path(base) / APP_ID
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    import stat
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError(f"{folder} is not a folder owned by this user; not using it")
    if info.st_mode & 0o077:
        os.chmod(folder, 0o700)
    return folder
