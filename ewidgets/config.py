"""Settings from ~/.config/ewidgets/ewidgets.conf, a key file such as:

[gesture]
fingers=4

[power]
url=https://bezsvitla.com.ua/kyiv/cherha-1-1
"""

from pathlib import Path

from gi.repository import GLib

CONFIG_PATH = Path(GLib.get_user_config_dir()) / "ewidgets" / "ewidgets.conf"


def _load() -> GLib.KeyFile | None:
    keyfile = GLib.KeyFile()
    try:
        keyfile.load_from_file(str(CONFIG_PATH), GLib.KeyFileFlags.NONE)
    except GLib.Error:
        return None
    return keyfile


def get_int(group: str, key: str, default: int) -> int:
    keyfile = _load()
    if not keyfile:
        return default
    try:
        return keyfile.get_integer(group, key)
    except GLib.Error:
        return default


def get_string(group: str, key: str, default: str) -> str:
    keyfile = _load()
    if not keyfile:
        return default
    try:
        return keyfile.get_string(group, key)
    except GLib.Error:
        return default
