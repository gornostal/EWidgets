"""Settings from ~/.config/ewidgets/ewidgets.conf, a key file such as:

[gesture]
fingers=4

[power]
url=https://bezsvitla.com.ua/kyiv/cherha-1-1

Addresses that shouldn't end up in the public repo come from the environment,
or from .env in the repo's root, which git ignores:

SENSORS_URL=http://raspberrypi:8081
"""

import os
from pathlib import Path

from gi.repository import GLib

CONFIG_PATH = Path(GLib.get_user_config_dir()) / "ewidgets" / "ewidgets.conf"
ENV_PATH = Path(__file__).parent.parent / ".env"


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


def get_env(key: str, default: str) -> str:
    if key in os.environ:
        return os.environ[key]
    try:
        lines = ENV_PATH.read_text().splitlines()
    except OSError:
        return default
    for line in lines:
        name, separator, value = line.partition("=")
        if separator and name.strip() == key:
            return value.strip().strip("\"'")
    return default
