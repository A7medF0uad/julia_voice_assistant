from __future__ import annotations

import unittest
from unittest.mock import patch

import assistant as a
import julia as j


class TestJuliaRouting(unittest.TestCase):
    def setUp(self) -> None:
        for name in ("speak", "shutdown"):
            patch.object(a, name).start()
        patch.object(a.threading, "Timer").start()
        self.addCleanup(patch.stopall)
        self.julia = j.Julia()

    def test_is_builtin_matches_gg_and_close_commands(self) -> None:
        for key in ("gg", "g g", "gee gee", "lock laptop", "close music", "close laptop"):
            with self.subTest(key=key):
                self.assertTrue(j.Julia.is_builtin(key))

    def test_julia_voice_gg_locks_without_ollama(self) -> None:
        with (
            patch.object(a, "lock_laptop") as mock_lock,
            patch.object(self.julia, "ask_model") as mock_model,
        ):
            self.assertTrue(self.julia.handle("voice", "julia GG"))
        mock_lock.assert_called_once_with()
        mock_model.assert_not_called()

    def test_gg_keyboard_routes_to_lock_laptop(self) -> None:
        with patch.object(a, "lock_laptop") as mock_lock, patch.object(a, "speak"):
            keep_running = self.julia.handle("keyboard", "GG")
        self.assertTrue(keep_running)
        mock_lock.assert_called_once_with()

    def test_gg_voice_variants_route_to_lock_laptop(self) -> None:
        for phrase in ("g g", "gee gee", "jeejee", "lock laptop", "lock screen"):
            with self.subTest(phrase=phrase):
                with patch.object(a, "lock_laptop") as mock_lock, patch.object(a, "speak"):
                    self.assertTrue(self.julia.handle("voice", f"julia {phrase}"))
                mock_lock.assert_called_once_with()

    def test_julia_close_app_routes_to_close_app(self) -> None:
        with (
            patch.object(a, "close_app") as mock_close,
            patch.object(self.julia, "ask_model") as mock_model,
        ):
            self.assertTrue(self.julia.handle("keyboard", "close music"))
        mock_close.assert_called_once_with("music")
        mock_model.assert_not_called()

    def test_goodbye_and_lock_without_name_first(self) -> None:
        with patch.object(a, "lock_laptop", return_value=True) as lock:
            for said in ("Goodbye.", "goodbye Julia", "GG", "Good night, Julia.", "Lock the screen"):
                keeps_running = "oodbye" not in said
                self.assertEqual(self.julia.handle("voice", said), keeps_running, said)
            self.assertTrue(self.julia.handle("voice", "stop"))  # too common without her name
        self.assertEqual(lock.call_count, 3)

    def test_answer_is_spoken_sentence_by_sentence(self) -> None:
        pieces = ["Hi the", "re. I am", " fine. Bye"]
        lines = [j.json.dumps({"message": {"content": p}}).encode() for p in pieces]
        with (
            patch.object(j.urllib.request, "urlopen") as urlopen,
            patch.object(a, "speak") as speak,
        ):
            urlopen.return_value.__enter__.return_value = lines
            self.julia.ask_model("how are you")
        self.assertEqual([c.args[0] for c in speak.call_args_list],
                         ["Hi there.", "I am fine.", "Bye"])

    def test_misheard_name(self) -> None:
        for said in ("Julie open Firefox", "hey July open Firefox", "Yulia, open Firefox"):
            self.assertTrue(j.fix_name(said).lower().startswith(("julia", "hey julia")), said)
        for said in ("July is hot", "insert hello Julie"):
            self.assertEqual(j.fix_name(said), said)

    def test_insert_types_text_and_runs_nothing(self) -> None:
        with (
            patch.object(j, "insert_text", return_value=True) as insert,
            patch.object(a, "close_app") as close,
        ):
            self.julia.handle("voice", "Julia insert close Firefox")
        insert.assert_called_once_with("close Firefox")
        close.assert_not_called()

    def test_backspace_counts_words(self) -> None:
        with patch.object(j, "delete_words", return_value=True) as delete:
            for said in ("Julia backspace", "Julia, back space three.", "Julia backspace 2 words"):
                self.julia.handle("voice", said)
        self.assertEqual([c.args[0] for c in delete.call_args_list], [1, 3, 2])

    def test_julia_shutdown_confirmation_flow(self) -> None:
        with patch.object(a, "speak"):
            self.assertTrue(self.julia.handle("keyboard", "close laptop"))
        self.assertEqual(self.julia.pending_action, "shutdown")

        with (
            patch.object(a, "close_laptop") as mock_close_laptop,
            patch.object(a, "speak"),
        ):
            self.assertFalse(self.julia.handle("keyboard", "yes"))
        mock_close_laptop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()