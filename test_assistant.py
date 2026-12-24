from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import assistant as a


class TestAssistantLockAndClose(unittest.TestCase):
    def setUp(self) -> None:
        patch.object(a.threading, "Timer").start()
        self.addCleanup(patch.stopall)
        self.bot = a.Assistant()

    def test_gg_keyboard_routes_to_lock_laptop(self) -> None:
        with patch.object(a, "lock_laptop") as mock_lock:
            keep_running = self.bot.handle("keyboard", "GG")
        self.assertTrue(keep_running)
        mock_lock.assert_called_once_with()

    def test_gg_voice_variants_route_to_lock_laptop(self) -> None:
        for phrase in ("g g", "gee gee", "jeejee", "lock laptop", "lock screen"):
            with self.subTest(phrase=phrase):
                with patch.object(a, "lock_laptop") as mock_lock:
                    self.assertTrue(self.bot.handle("voice", phrase))
                mock_lock.assert_called_once_with()

    def test_close_app_alias_music_maps_to_cliamp(self) -> None:
        with patch.object(a, "close_app") as mock_close:
            self.assertTrue(self.bot.handle("keyboard", "close music"))
        mock_close.assert_called_once_with("music")

    def test_close_app_linux_graceful_then_pkill(self) -> None:
        sample_apps = [
            a.DesktopApp("com.example.Music.desktop", "Cliamp", "cliamp", terminal=True),
        ]
        with (
            patch.object(a, "SYSTEM", "Linux"),
            patch.dict(a.os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": ""}),
            patch.object(a, "get_desktop_apps", return_value=sample_apps),
            patch.object(a.shutil, "which", return_value="/usr/bin/pkill"),
            patch.object(a.subprocess, "run",
                         side_effect=[MagicMock(returncode=c) for c in (0, 1, 1, 1)]) as mock_run,
            patch.object(a.time, "sleep"),
            patch.object(a, "speak") as mock_speak,
        ):
            a.close_app("music")

        self.assertTrue(mock_run.called)
        mock_speak.assert_called_once_with("Closed Cliamp.")

    def test_close_app_not_running_speaks_message(self) -> None:
        with (
            patch.object(a, "SYSTEM", "Linux"),
            patch.dict(a.os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": ""}),
            patch.object(a, "get_desktop_apps", return_value=[]),
            patch.object(a.shutil, "which", return_value="/usr/bin/pkill"),
            patch.object(a.subprocess, "run", return_value=MagicMock(returncode=1)),
            patch.object(a, "speak") as mock_speak,
        ):
            a.close_app("firefox")

        mock_speak.assert_called_once_with("firefox doesn't appear to be running.")

    def test_lock_falls_back_when_a_command_fails(self) -> None:
        with (
            patch.object(a, "SYSTEM", "Linux"),
            patch.object(a.shutil, "which", return_value="/usr/bin/x"),
            patch.object(a, "_launch", side_effect=[False, True]) as launch,
        ):
            self.assertTrue(a.lock_laptop())
        self.assertEqual(launch.call_count, 2)

    def test_screen_locked_follows_compositor(self) -> None:
        with (
            patch.object(a, "SYSTEM", "Linux"),
            patch.object(a, "_lock_sent_at", float("-inf")),
            patch.object(a.shutil, "which", return_value="/usr/bin/x"),
            patch.object(a.subprocess, "run") as run,
        ):
            run.return_value = MagicMock(returncode=0, stdout="")
            self.assertTrue(a.screen_locked())
            run.return_value = MagicMock(returncode=1, stdout="")
            self.assertFalse(a.screen_locked())

    def test_lock_laptop_no_locker_available(self) -> None:
        with (
            patch.object(a, "SYSTEM", "Linux"),
            patch.object(a.shutil, "which", return_value=None),
            patch.object(a, "speak"),
        ):
            self.assertFalse(a.lock_laptop())

    def test_close_never_uses_loose_matching_or_sigkill(self) -> None:
        with (
            patch.object(a, "SYSTEM", "Linux"),
            patch.dict(a.os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": ""}),
            patch.object(a, "get_desktop_apps", return_value=[]),
            patch.object(a.shutil, "which", return_value="/usr/bin/pkill"),
            patch.object(a.subprocess, "run", return_value=MagicMock(returncode=1)) as run,
            patch.object(a, "speak"),
        ):
            a.close_app("code")
            a.close_app("python")
        for call in run.call_args_list:
            self.assertNotIn("-f", call.args[0])
            self.assertNotIn("-9", call.args[0])
            self.assertNotIn("python", call.args[0])

    def test_spoken_commands(self) -> None:
        cases = {"LS.": "ls", "L S dash L A": "ls -la", "cat notes dot txt": "cat notes.txt",
                 "cd dot dot": "cd ..", "cd slash home": "cd /home", "ls slash tmp": "ls /tmp",
                 "git log dash dash oneline": "git log --oneline", "ls pipe wc": "ls | wc"}
        for said, typed in cases.items():
            self.assertEqual(a.spoken_to_shell(said), typed, said)

    def test_closes_hyprland_window_but_not_own_terminal(self) -> None:
        windows = [{"address": "0x1", "class": "org.omarchy.btop", "pid": 1234567},
                   {"address": "0x2", "class": "btop", "pid": a.os.getpid()}]

        def fake_run(cmd, **_):
            out = a.json.dumps(windows) if cmd[1] == "clients" else "ok"
            return MagicMock(returncode=0, stdout=out)

        with (
            patch.dict(a.os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}),
            patch.object(a.shutil, "which", return_value="/usr/bin/hyprctl"),
            patch.object(a.subprocess, "run", side_effect=fake_run) as run,
        ):
            self.assertEqual(a.close_windows("btop"), 1)
        self.assertIn("0x1", run.call_args.args[0][-1])

    def test_window_names_for_vs_code_and_terminal(self) -> None:
        code = a.DesktopApp("code.desktop", "Visual Studio Code", "/usr/bin/code %F")
        self.assertIn("code", a._window_queries("vs code", "visual studio code", code))
        self.assertIn("ghostty", a._window_queries("terminal", "terminal", None))

    def test_speak_sends_notification(self) -> None:
        with (
            patch.object(a, "notify") as mock_notify,
            patch.object(a, "neural_speak", return_value=True),
        ):
            a.speak("Hello there.")
        mock_notify.assert_called_once_with("Hello there.")


if __name__ == "__main__":
    unittest.main()