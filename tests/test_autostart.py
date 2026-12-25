import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from musicmatch import autostart


class WindowsAutostartTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.patches = [
            mock.patch.object(autostart.sys, "platform", "win32"),
            mock.patch.object(autostart, "FROZEN", True),
            mock.patch.object(autostart, "ROOT", self.base / "install"),
            mock.patch.dict("os.environ", {"APPDATA": str(self.base / "AppData")}),
            mock.patch.object(
                autostart,
                "command",
                side_effect=lambda role="window": (
                    [str(self.base / "install" / "MusicMatch.exe")]
                    if role == "window"
                    else [str(self.base / "install" / "MusicMatch.exe"), "--background"]
                ),
            ),
            mock.patch.object(autostart, "icon_file", return_value=self.base / "MusicMatch.ico"),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        (self.base / "install").mkdir()

    def test_start_at_login_uses_startup_folder_not_run_key(self):
        written = []

        def fake_write(path, target, arguments, workdir, icon):
            written.append((path, target, arguments))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("shortcut", encoding="utf-8")

        with mock.patch.object(autostart, "_write_shortcut", side_effect=fake_write), \
             mock.patch.object(autostart, "_shortcut_target", return_value=None), \
             mock.patch.object(autostart, "_clear_legacy_run_key") as clear_run, \
             mock.patch.object(autostart, "_legacy_run_key_present", return_value=False):
            autostart.set_enabled(True)

        self.assertEqual(len(written), 1)
        path, target, arguments = written[0]
        self.assertEqual(path, autostart.startup_shortcut())
        self.assertTrue(str(path).replace("\\", "/").endswith("Start Menu/Programs/Startup/MusicMatch.lnk"))
        self.assertTrue(target.endswith("MusicMatch.exe"))
        self.assertEqual(arguments, "--background")
        clear_run.assert_called_once_with()

    def test_set_enabled_false_removes_startup_and_legacy_run(self):
        path = autostart.startup_shortcut()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("shortcut", encoding="utf-8")
        with mock.patch.object(autostart, "_clear_legacy_run_key") as clear_run:
            autostart.set_enabled(False)
        self.assertFalse(path.exists())
        clear_run.assert_called_once_with()

    def test_install_windows_app_does_not_register_uninstall_key(self):
        written = []

        def fake_write(path, target, arguments, workdir, icon):
            written.append(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("shortcut", encoding="utf-8")

        with mock.patch.object(autostart, "_write_shortcut", side_effect=fake_write), \
             mock.patch.object(autostart, "_shortcut_target", return_value=None), \
             mock.patch.dict("sys.modules", {"winreg": (winreg := mock.Mock())}):
            autostart.install_windows_app()

        self.assertTrue(any(path == autostart.start_menu_shortcut() for path in written))
        winreg.CreateKey.assert_not_called()
        winreg.SetValueEx.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "needs the Windows shell")
    def test_shortcut_round_trips_without_starting_a_process(self):
        path = self.base / "Ünï 'quoted'" / "MusicMatch.lnk"
        target = str(self.base / "install" / "MusicMatch.exe")
        with mock.patch.object(autostart.subprocess, "Popen") as popen:
            autostart._write_shortcut(path, target, "--background", str(self.base), str(self.base / "MusicMatch.ico"))
            self.assertEqual(autostart._shortcut_target(path), (target, "--background"))
        popen.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "needs the Windows shell")
    def test_unreadable_shortcut_is_replaced_not_fatal(self):
        path = self.base / "MusicMatch.lnk"
        path.write_text("not a shortcut", encoding="utf-8")
        self.assertIsNone(autostart._shortcut_target(path))


if __name__ == "__main__":
    unittest.main()
