"""The Arbiter icon on the Omarchy bar.

Omarchy's shell loads plugins from a directory in the user's config and reloads one whose files
change. Arbiter copies a small plugin there: a pair of scales that brings up the board.
"""
import os
import shutil
import subprocess
from pathlib import Path

PLUGIN_ID = "arbiter.board"
MARKER = ".arbiter-plugin"          # names the directory as one Arbiter wrote, so uninstall removes only that
FILES = ("manifest.json", "BarWidget.qml", "open-board")
NEIGHBOUR = "omarchy.agents"        # the icon goes beside the agents widget on a bar that has one


def config_dir():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "omarchy"


def present():
    """Whether this machine runs the Omarchy shell."""
    return os.name != "nt" and bool(shutil.which("omarchy-shell")) and config_dir().is_dir()


def plugin_source():
    return Path(__file__).resolve().parent / "omarchy_plugin"


def plugin_target(directory=None):
    return Path(directory or config_dir() / "plugins") / PLUGIN_ID


def ours(target):
    return (target / MARKER).is_file()


def install_plugin(directory=None):
    """Copy the plugin into the shell's plugin directory. Returns the target and whether it is new there."""
    target = plugin_target(directory)
    fresh = not target.exists()
    if not fresh and not ours(target):
        raise RuntimeError(f"{target} exists and was not written by Arbiter; move it aside to install the bar icon")
    target.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        shutil.copyfile(plugin_source() / name, target / name)
    (target / "open-board").chmod(0o755)
    (target / MARKER).write_text("Written by `arbiter install`. `arbiter uninstall` removes this directory.\n", encoding="utf-8")
    return target, fresh


def place(run=subprocess.run):
    """Put the icon on the bar. `omarchy bar put` leaves a widget that is already there where it is."""
    try:
        run(["omarchy-shell", "shell", "rescanPlugins"], capture_output=True, text=True, timeout=15)
        result = run(["omarchy", "bar", "put", PLUGIN_ID, "--after", NEIGHBOUR], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and "is on the bar" in result.stdout


def remove_plugin(directory=None, run=subprocess.run):
    """Take the icon off the bar and delete the plugin, when Arbiter wrote it. Returns what was removed."""
    target = plugin_target(directory)
    if not (target.is_dir() and ours(target)):
        return None
    try:
        run(["omarchy-shell", "shell", "setPluginEnabled", PLUGIN_ID, "false"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass  # no shell to tell; the files still go
    shutil.rmtree(target)
    return target
