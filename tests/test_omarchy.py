"""The Omarchy bar icon: what `arbiter install` copies, and what a click on it does."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from arbiter import omarchy

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "arbiter/omarchy_plugin"
LINK = "http://127.0.0.1:7483/?k=one-time"


class PluginTests(unittest.TestCase):
    # Traces: INSTALL-OMARCHY-ICON
    def test_the_manifest_names_a_bar_widget_that_ships_with_its_files(self):
        manifest = json.loads((SOURCE / "manifest.json").read_text())
        self.assertEqual((manifest["id"], manifest["kinds"]), (omarchy.PLUGIN_ID, ["bar-widget"]))
        self.assertEqual(manifest["barWidget"]["defaultSection"], "right")
        self.assertEqual(sorted(p.name for p in SOURCE.iterdir()), sorted(omarchy.FILES))
        self.assertIn(manifest["entryPoints"]["barWidget"], omarchy.FILES)
        widget = (SOURCE / "BarWidget.qml").read_text()
        self.assertIn(f'moduleName: "{omarchy.PLUGIN_ID}"', widget)
        self.assertIn('text: "\\uf24e"', widget)  # a pair of scales in the bar's icon font
        self.assertIn('Qt.resolvedUrl("open-board")', widget)

    # Traces: INSTALL-OMARCHY-ICON
    def test_install_copies_the_plugin_and_an_upgrade_is_not_a_first_install(self):
        with tempfile.TemporaryDirectory() as directory:
            target, fresh = omarchy.install_plugin(directory)
            self.assertEqual((target, fresh), (Path(directory) / omarchy.PLUGIN_ID, True))
            self.assertEqual(sorted(p.name for p in target.iterdir()), sorted([*omarchy.FILES, omarchy.MARKER]))
            for name in omarchy.FILES:
                self.assertEqual((target / name).read_bytes(), (SOURCE / name).read_bytes())
            if os.name != "nt":
                self.assertTrue(os.access(target / "open-board", os.X_OK))
            (target / "BarWidget.qml").write_text("// an older release\n")
            self.assertEqual(omarchy.install_plugin(directory), (target, False))
            self.assertEqual((target / "BarWidget.qml").read_bytes(), (SOURCE / "BarWidget.qml").read_bytes())
            calls = []
            self.assertEqual(omarchy.remove_plugin(directory, run=lambda argv, **_: calls.append(argv)), target)
            self.assertEqual(calls, [["omarchy-shell", "shell", "setPluginEnabled", omarchy.PLUGIN_ID, "false"]])
            self.assertFalse(target.exists())

    # Traces: INSTALL-OMARCHY-ICON
    def test_a_directory_arbiter_did_not_write_is_left_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            foreign = Path(directory) / omarchy.PLUGIN_ID
            foreign.mkdir()
            (foreign / "manifest.json").write_text("{}\n")
            with self.assertRaisesRegex(RuntimeError, "not written by Arbiter"):
                omarchy.install_plugin(directory)
            calls = []
            self.assertIsNone(omarchy.remove_plugin(directory, run=lambda argv, **_: calls.append(argv)))
            self.assertEqual((calls, (foreign / "manifest.json").read_text()), ([], "{}\n"))

    # Traces: INSTALL-OMARCHY-ICON
    def test_placing_asks_the_shell_to_rescan_and_then_puts_the_icon_beside_the_agents(self):
        calls = []

        def run(argv, **_):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=f"{omarchy.PLUGIN_ID} is on the bar\n")

        self.assertTrue(omarchy.place(run))
        self.assertEqual(calls, [["omarchy-shell", "shell", "rescanPlugins"],
                                 ["omarchy", "bar", "put", omarchy.PLUGIN_ID, "--after", "omarchy.agents"]])
        # `omarchy bar put` exits 0 without placing anything when no shell is running.
        self.assertFalse(omarchy.place(lambda argv, **_: SimpleNamespace(returncode=0, stdout="")))

        def missing(argv, **_):
            raise FileNotFoundError(argv[0])

        self.assertFalse(omarchy.place(missing))

    # Traces: BOARD-LAUNCH-LINK
    def test_open_can_print_the_link_without_a_browser(self):
        from arbiter.cli import main

        client = SimpleNamespace(board_link=lambda: LINK)
        for argv, opened in ((["open", "--no-browser"], []), (["open"], [LINK])):
            calls, output = [], io.StringIO()
            with patch("arbiter.cli.Client", return_value=client), patch("webbrowser.open", calls.append), redirect_stdout(output):
                main(argv)
            self.assertEqual((output.getvalue(), calls), (LINK + "\n", opened))


@unittest.skipUnless(os.name != "nt" and shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class OpenBoardTests(unittest.TestCase):
    """Runs the click script with stand-ins on PATH that record what it asked for."""

    BOARD = {"address": "0xb0a4d", "class": "chrome-127.0.0.1__-Default", "title": "Arbiter"}
    OTHERS = [{"address": "0x1", "class": "foot", "title": "arbiter: a terminal in the repository"},
              {"address": "0x2", "class": "chrome-127.0.0.1__-Default", "title": "Another local web app"},
              {"address": "0x3", "class": "firefox", "title": "Arbiter — Mozilla Firefox"}]

    def click(self, clients, arbiter="echo %s" % LINK):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "clients.json").write_text(json.dumps(clients))
            stubs = {
                "hyprctl": 'if [[ $1 == clients ]]; then cat "$RECORD/clients.json"; else echo "$*" >> "$RECORD/hyprctl"; fi',
                "arbiter": f'echo "$*" >> "$RECORD/arbiter"; {arbiter}',
                "omarchy-launch-webapp": 'echo "$*" >> "$RECORD/launch"',
                "omarchy-notification-send": 'echo "$5" >> "$RECORD/notify"',  # after -u <urgency> -g <glyph>
            }
            (root / "bin").mkdir()
            for name, body in stubs.items():
                (root / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
                (root / "bin" / name).chmod(0o755)
            env = {**os.environ, "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}", "RECORD": str(root), "HOME": str(root)}
            done = subprocess.run(["bash", str(SOURCE / "open-board")], env=env, capture_output=True, text=True, timeout=30)
            record = {p.name: p.read_text().splitlines() for p in root.iterdir() if p.is_file() and p.name != "clients.json"}
            return done.returncode, record

    # Traces: BOARD-OMARCHY-CLICK
    def test_a_click_opens_the_board_as_a_web_app_with_a_fresh_link(self):
        self.assertEqual(self.click(self.OTHERS), (0, {"arbiter": ["open --no-browser"], "launch": [LINK]}))

    # Traces: BOARD-OMARCHY-CLICK
    def test_a_click_focuses_the_board_when_its_window_is_open(self):
        focus = 'dispatch hl.dsp.focus({ window = "address:%s" })'
        self.assertEqual(self.click([*self.OTHERS, self.BOARD]), (0, {"hyprctl": [focus % "0xb0a4d"]}))
        signed_out = {**self.BOARD, "address": "0x51", "title": "Sign in to Arbiter"}
        self.assertEqual(self.click([signed_out]), (0, {"hyprctl": [focus % "0x51"]}))

    # Traces: BOARD-OMARCHY-CLICK
    def test_a_click_says_so_when_the_daemon_is_down(self):
        code, record = self.click([], arbiter="exit 1")
        self.assertEqual((code, record), (1, {"arbiter": ["open --no-browser"], "notify": ["Arbiter is not running"]}))


if __name__ == "__main__":
    unittest.main()
