"""Kiểm thử cho bản 6: gương, bảng Nói hộ, trò Hái quả, gợi ý từ và cửa sổ chính."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sense import look  # noqa: E402
from sense.config import SenseProfile, apply_profile_preset  # noqa: E402
from sense.fruit_game import ROUND, FruitGame, Score, advise  # noqa: E402
from sense.hud import SenseHUD  # noqa: E402
from sense.mirror import STYLES, Look, draw_mirror, eye_openness, sample_looks  # noqa: E402
from sense.os_controller import SafeOSController  # noqa: E402
from sense.panel import describe_action, describe_state  # noqa: E402
from sense.speak_board import GROUPS, SpeakBoard  # noqa: E402
from sense.speech import cached_wav, wav_seconds  # noqa: E402
from sense.virtual_keyboard import AssistiveVirtualKeyboard  # noqa: E402
from sense.vision_tracker import SyntheticDemoTracker  # noqa: E402
from sense.words import WordGuess, plain  # noqa: E402

SCREEN = (0, 0, 1920, 1080)


class TestLook(unittest.TestCase):
    def test_every_button_kind_is_readable(self) -> None:
        for name, (base, hover, press, _line, ink) in look.KINDS.items():
            for ground in (base, hover, press):
                self.assertGreaterEqual(look.contrast(ink, ground), 4.5, f"{name} {ground}")
        for ink in (look.INK, look.MUTED, look.GREEN, look.CORAL):
            self.assertGreaterEqual(look.contrast(ink, look.PAPER), 4.5, ink)

    def test_shapes_stay_inside_the_board(self) -> None:
        board = look.Board(40, 30, "#ffffff")
        board.circle(0, 0, 12, look.CORAL)
        board.ring(20, 15, 40, 4, look.INK, sweep=0.4)
        board.sector(20, 15, 4, 60, 10, 80, 2, 2, look.SUN)
        self.assertEqual(board.a.shape, (30, 40, 3))
        self.assertTrue(board.ppm().startswith(b"P6 40 30 255\n"))
        self.assertEqual(len(board.ppm()), 13 + 40 * 30 * 3)

    def test_seconds_are_written_the_vietnamese_way(self) -> None:
        self.assertEqual([look.seconds(v) for v in (0.95, 1.0, 1.2)], ["0,95", "1", "1,2"])


class TestMirror(unittest.TestCase):
    def test_every_pose_draws_without_warnings(self) -> None:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            for name, pose in sample_looks():
                self.assertEqual(draw_mirror(96, pose).a.shape, (96, 96, 3), name)
        for i in range(len(STYLES)):
            draw_mirror(64, Look(style=i))

    def test_eye_follows_the_blink_threshold(self) -> None:
        self.assertEqual(eye_openness(0.15, 0.21), 0.0)
        self.assertEqual(eye_openness(0.35, 0.21), 1.0)
        self.assertEqual(eye_openness(float("nan"), 0.21), 1.0)


class TestWords(unittest.TestCase):
    def test_unaccented_typing_finds_accented_words(self) -> None:
        guess = WordGuess()
        self.assertEqual(guess.suggest("khong")[0], "không")
        self.assertIn("nước", guess.suggest("nuo"))
        self.assertEqual(guess.suggest("Xi"), ["Xin"])
        self.assertEqual(plain("Đường"), "duong")

    def test_typed_accents_must_match(self) -> None:
        self.assertTrue(all(w.startswith("đ") for w in WordGuess().suggest("đ")))

    def test_used_words_come_first(self) -> None:
        guess = WordGuess()
        for _ in range(3):
            guess.learn("khát")
        self.assertEqual(guess.suggest("kh")[0], "khát")

    def test_long_unknown_text_is_not_remembered(self) -> None:
        guess = WordGuess()
        guess.learn("matkhaucuatoi")
        self.assertEqual(guess.suggest("matkhau"), [])


class TestAdvice(unittest.TestCase):
    def test_steady_hand_may_click_faster(self) -> None:
        words, hold, steady = advise(Score([1.0] * ROUND, [0] * ROUND), 0.95)
        self.assertEqual((hold, steady), (0.85, False))
        self.assertIn("0,85", words)

    def test_shaky_head_gets_the_steady_preset(self) -> None:
        self.assertTrue(advise(Score([3.0] * ROUND, [2] * ROUND), 0.95)[2])

    def test_already_quick_is_left_alone(self) -> None:
        self.assertEqual(advise(Score([1.0] * ROUND, [0] * ROUND), 0.6)[1], None)


class TestStateWords(unittest.TestCase):
    def test_most_urgent_state_wins(self) -> None:
        self.assertEqual(describe_state(paused=True, scrolling=True)[0], "Đang nghỉ")
        self.assertEqual(describe_state(seen=False, ever_seen=False)[0], "Đang tìm khuôn mặt")
        self.assertEqual(describe_state(camera_problem="Hỏng dây.", paused=True)[1], "Hỏng dây.")
        self.assertIn("1,15", describe_state(hold_sec=1.15)[1])

    def test_actions_are_told_in_plain_words(self) -> None:
        self.assertEqual(describe_action("left_click"), "Đã nhấp chuột.")
        self.assertIn("cửa sổ này", describe_action("left_click", ok=False, blocked=True))
        self.assertIn("Tiếp tục", describe_action("copy", ok=False, paused=True))


class TestPanelsWithTk(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self) -> None:
        look.Nut.forget(self.root)
        self.root.destroy()

    def test_keyboard_replaces_the_word_being_typed(self) -> None:
        out: list = []
        keyboard = AssistiveVirtualKeyboard(
            self.root, out.append, lambda a: out.append(("act", a)), on_replace=lambda n, t: out.append((n, t))
        )
        for ch in "nuo":
            keyboard.press_key(f"char:{ch}")
        self.assertEqual(keyboard.guesses[0], "nước")
        keyboard.take_guess(0)
        self.assertEqual(out[-1], (3, "nước "))
        self.assertEqual(keyboard.word, "")

    def test_keyboard_keeps_track_of_tones_and_backspace(self) -> None:
        keyboard = AssistiveVirtualKeyboard(self.root, lambda t: None, lambda a: None)
        for code in ("char:t", "char:ô", "char:i"):
            keyboard.press_key(code)
        keyboard.press_key("act:backspace")
        keyboard.press_key("tone:nang")
        self.assertEqual(keyboard.word, "tộ")

    def test_speak_board_speaks_keeps_and_drops_phrases(self) -> None:
        said, kept = [], []
        board = SpeakBoard(self.root, said.append, on_phrases=lambda p: kept.append(list(p)))
        board.show(SCREEN)
        board._press("say:1")
        self.assertEqual(said, [GROUPS[0][1][1]])
        board._press("write")
        self.assertTrue(board.composing)
        board.type_text("Mở cửa sổ")
        board.erase_word()
        self.assertEqual(board.text, "Mở cửa ")
        board.type_text("ra")
        board._press("keep")
        self.assertEqual(kept[-1], ["Mở cửa ra"])
        self.assertFalse(board.composing)
        board._press("keep")
        board._press("say:0")
        self.assertEqual(kept[-1], [])
        self.assertEqual(len(said), 1)
        board.destroy()

    def test_fruit_game_counts_slips_and_finishes(self) -> None:
        finished = []
        game = FruitGame(self.root, dwell_hold_sec=0.5, on_finish=lambda: finished.append(1), seed=3)
        game.show(SCREEN)
        game.begin()
        first = game.fruits[0]
        game.aim(first.x, first.y, 10.0)
        game.aim(5, 5, 10.2)
        self.assertEqual(len(game.fruits), ROUND)
        now = 11.0
        while game.phase == "play":
            fruit = game.fruits[0]
            game.aim(fruit.x, fruit.y, now)
            game.aim(fruit.x, fruit.y, now + 0.6)
            now += 1.0
        self.assertEqual(len(game.score.times), ROUND)
        self.assertEqual(game.score.slipped, 1)
        self.assertEqual(finished, [1])
        game.destroy()

    def test_panel_hover_must_be_held_and_does_not_repeat(self) -> None:
        said = []
        board = SpeakBoard(self.root, said.append, dwell_hold_sec=0.5)
        board.show(SCREEN)
        self.root.update()
        nut = board._nuts["say:0"]
        x, y = nut.winfo_rootx() + 20, nut.winfo_rooty() + 20
        board.update_cursor(x, y, 1.0)
        self.assertEqual(board.update_cursor(x, y, 1.3)[0], None)
        self.assertEqual(board.update_cursor(x, y, 1.6)[0], "say:0")
        for t in (1.7, 2.5, 4.0):
            self.assertEqual(board.update_cursor(x, y, t), (None, 0.0))
        self.assertEqual(len(said), 1)
        board.destroy()


class BrokenCamera(SyntheticDemoTracker):
    def __init__(self) -> None:
        super().__init__()
        self.broken = True

    def start(self) -> None:
        if self.broken:
            raise RuntimeError("Không mở được camera. Kiểm tra dây cắm.")
        super().start()


class TestMainWindow(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        profile = SenseProfile().validate()
        profile.voice.enabled = False
        profile.safety.audio_feedback = False
        self.path = Path(self.folder.name) / "ho_so.json"
        self.hud = SenseHUD(
            profile=profile,
            tracker=SyntheticDemoTracker(),
            controller=SafeOSController(dry_run=True),
            profile_path=self.path,
            enable_overlay=False,
            enable_tray=False,
        )
        self.hud.root.withdraw()
        self.said: list = []
        self.hud._say_aloud = lambda text, started: self.said.append(text)  # type: ignore[method-assign]

    def tearDown(self) -> None:
        self.hud._on_close()
        self.folder.cleanup()

    def test_missing_camera_keeps_the_window_and_can_retry(self) -> None:
        camera = BrokenCamera()
        self.hud.tracker = camera
        self.assertFalse(self.hud._start_camera())
        self.assertEqual(self.hud.btn_recenter.cget("text"), "Mở lại camera")
        self.hud._last_label_update_ts = 0.0
        self.hud._tick_body()
        self.assertEqual(self.hud.lbl_state.cget("text"), "Chưa mở được camera")
        camera.broken = False
        self.assertTrue(self.hud._start_camera())
        self.assertEqual(self.hud.btn_recenter.cget("text"), "Lấy giữa")

    def test_chosen_hold_time_survives_app_rules_and_saving(self) -> None:
        self.hud._set_dwell_hold(1.3)
        self.hud.profile.accessibility.per_app_rules = {}
        self.hud._last_app_rule_check_ts = -10.0
        self.hud._apply_per_app_rules_if_needed(100.0)
        self.assertEqual(self.hud.dwell.cfg.hold_sec, 1.3)
        self.hud.profile.dwell.hold_sec = 0.5  # quy tắc của một ứng dụng đang tạm giữ mức khác
        self.assertTrue(self.hud._save_profile_safe("test"))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["dwell"]["hold_sec"], 1.3)
        self.assertEqual(self.hud.profile.dwell.hold_sec, 0.5)

    def test_writing_a_phrase_borrows_the_keyboard(self) -> None:
        self.hud._toggle_speak_board()
        self.hud.speak_board._press("write")
        self.assertTrue(self.hud.virtual_keyboard.is_visible)
        self.hud.virtual_keyboard.press_key("char:o")
        self.hud.virtual_keyboard.press_key("act:backspace")
        self.hud.virtual_keyboard.press_key("char:a")
        self.assertEqual(self.hud.speak_board.text, "a")
        self.hud.speak_board._press("again")
        self.assertEqual(self.said, ["a"])
        self.assertFalse(self.hud.virtual_keyboard.is_visible)

    def test_typed_text_never_reaches_the_log(self) -> None:
        self.hud._on_vk_type_text("matkhau")
        self.assertNotIn("matkhau", self.hud.log_text.get("1.0", "end"))

    def test_presets_and_simple_mode_change_the_window(self) -> None:
        self.hud._choose_preset("tremor_assist")
        self.assertEqual(self.hud._preset_nuts["tremor_assist"].kind, "on")
        self.assertIn("1,15", self.hud.lbl_dwell_sec.cget("text"))
        self.assertEqual(self.hud.fruit_game.pick_hold, 1.15)
        self.hud._open_tab("so_lieu")
        self.hud._toggle_simple_mode()
        self.assertNotIn("so_lieu", self.hud._tab_nuts)
        self.assertEqual(self.hud.tab, "dieu_khien")

    def test_head_calibration_guides_all_four_directions(self) -> None:
        import time

        self.hud._start_head_calibration()
        words = []
        for part in (0.1, 0.35, 0.6, 0.9):
            self.hud._calib_started = time.perf_counter() - part * self.hud.HEAD_CALIB_SEC
            words.append(self.hud._calib_words()[0])
        self.assertEqual(tuple(words), self.hud.HEAD_CALIB_STEPS)


class TestProfileExtras(unittest.TestCase):
    def test_new_fields_are_cleaned(self) -> None:
        profile = SenseProfile()
        profile.accessibility.portrait = 99
        profile.accessibility.preset = "la_lung"
        profile.accessibility.phrases = ["  Mở nhạc  ", "", None, "x" * 500]  # type: ignore[list-item]
        profile.validate()
        self.assertEqual(profile.accessibility.portrait, 5)
        self.assertEqual(profile.accessibility.preset, "balanced")
        self.assertEqual([len(p) for p in profile.accessibility.phrases], [7, 120])
        apply_profile_preset(profile, "limited_neck")
        self.assertEqual(profile.accessibility.preset, "limited_neck")

    def test_same_sentence_uses_one_sound_file(self) -> None:
        self.assertEqual(cached_wav("Tôi  khát nước"), cached_wav("Tôi khát nước "))
        self.assertEqual(wav_seconds(Path("khong_co.wav")), 0.0)

    def test_packaged_exe_can_start(self) -> None:
        # PyInstaller chạy __main__.py như một tệp rời, nên import tương đối sẽ hỏng ngay lúc mở.
        self.assertNotIn("from .", (ROOT / "src" / "sense" / "__main__.py").read_text(encoding="utf-8"))

    def test_fonts_travel_with_the_package(self) -> None:
        folder = ROOT / "src" / "sense" / "data" / "fonts"
        self.assertTrue((folder / "SenseChu-OFL.txt").is_file())
        self.assertIn("data/fonts", (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("fonts", (ROOT / "packaging" / "sense.spec").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
