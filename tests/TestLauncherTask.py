import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok import Box, FinishedException, TaskDisabledException

from src import LAUNCHER_EXE
from src.Labels import Labels
from src.tasks.onetime.LauncherTask import LauncherTask


class TestLauncherTask(unittest.TestCase):
    def test_update_wait_extends_timeout_by_elapsed_seconds(self):
        task = object.__new__(LauncherTask)
        with patch("src.utils.clock._read_monotonic", return_value=100) as read_clock:
            started = task.clock.now()
            timer = task.clock.timer(timeout=10)
            read_clock.return_value = 103
            task._extend_timeout_for_update(timer, started)
            read_clock.return_value = 110
            self.assertFalse(timer.expired())
            read_clock.return_value = 113
            self.assertTrue(timer.expired())

    def _make_task(self):
        task = object.__new__(LauncherTask)
        task.log_info = Mock()
        task.log_warning = Mock()
        task.log_info_gated = Mock()
        task.sleep = Mock()
        task.capture_config = Mock()
        task.capture_config.GAME_CAPTURE_CONFIG = {"windows": {"hwnd_class": "UnrealWindow"}}
        task.capture_config.LAUNCHER_CAPTURE_CONFIG = {
            "windows": {"hwnd_class": "Qt51517QWindowOwnDC"}
        }
        return task

    def _simulate(self, *frames):
        task = self._make_task()
        task._paused = False
        task._executor = Mock(paused=False)
        task.executor.exit_event.is_set.return_value = False
        task._launcher_target = Mock(return_value=(81, 123, 123))
        task._find_process = Mock(return_value=None)
        task._ensure_launcher_visible = Mock(return_value=True)
        task._is_launcher_hidden_or_minimized = Mock(return_value=False)
        task._format_launcher_diagnostics = Mock(return_value="simulation")
        task._save_launcher_timeout_screenshot = Mock()
        task.box_of_screen = Mock()
        task.elapsed = 0
        clock = patch("src.utils.clock._read_monotonic", side_effect=lambda: task.elapsed)
        clock.start()
        self.addCleanup(clock.stop)

        def tick(seconds):
            task.elapsed += seconds
            self.assertLess(task.elapsed, 300, "unbounded launcher loop")

        stream = iter(frames)

        def capture():
            state = next(stream, frames[-1])
            if state == "running":
                task._find_process.return_value = {"pid": 1}
                return None
            if state is not None:
                return SimpleNamespace(shape=(900, 1600, 3), state=state)

        def match(label, *, frame, **kwargs):
            if isinstance(frame.state, tuple):
                if label == Labels.launcher_popup_close:
                    return Box(1065, 285, 30, 31, name=label)
            elif label in (Labels.launcher_start, Labels.launcher_update) and (
                frame.state == "both"
                or (frame.state == "start") == (label == Labels.launcher_start)
            ):
                return Box(1243, 776, 40, 40, name=label)

        def read(*args, frame, log):
            self.assertFalse(log)
            if isinstance(frame.state, tuple):
                return [
                    Box(780, 375 if i == 0 else 510, 90, 20, name=text)
                    for i, text in enumerate(frame.state)
                ]
            return [Box(870, 720, 90, 20, name=frame.state)]

        task.sleep = Mock(side_effect=tick)
        task.next_frame = Mock(side_effect=capture)
        task.find_one = Mock(side_effect=match)
        task._launcher_button_ready = Mock(
            side_effect=lambda frame: frame.state in ("start", "update", "both")
        )
        task.ocr = Mock(side_effect=read)
        task.click = Mock(side_effect=lambda button, after_sleep: tick(after_sleep))
        return task

    def test_start_or_update_once_without_popup_skips_ocr(self):
        for label in ("start", "update"):
            task = self._simulate(*([label] * 5), "running")
            self.assertTrue(task._click_start_game())
            task.ocr.assert_not_called()
            task.click.assert_called_once()
            self.assertEqual(
                task.click.call_args.args[0].name, getattr(Labels, "launcher_" + label)
            )

    def test_stale_popup_retries_only_once(self):
        for reason, button in (
            ("网络异常", "重试"),
            ("下載失敗", "重試"),
            ("Download failed.", " RETRY "),
            ("アップデートエラー", "再試行"),
            ("네트워크 오류", "다시 시도"),
            ("Error de red", "Reintentar"),
            ("Erro de rede", "Tentar novamente"),
        ):
            with self.subTest(reason=reason):
                task = self._simulate((reason, button, "Cancel"))
                self.assertFalse(task._click_start_game(8))
                task.click.assert_called_once()
                self.assertEqual(task.click.call_args.args[0].name, button)

    def test_ambiguous_or_sensitive_actions_are_never_clicked(self):
        for state in (
            "both",
            (),
            ("重试",),
            ("登录失败", "重试"),
            ("网络异常", "请重试"),
            ("网络异常", "重试", "重试"),
            ("网络异常", "重试", "账号在其他设备登录"),
            ("支付异常", "重试"),
            ("网络异常", "重试", "同意协议"),
            ("Network error", "Retry", "Payment failed"),
            ("Login failed", "Retry"),
        ):
            with self.subTest(state=state):
                task = self._simulate(state)
                with self.assertRaises(TaskDisabledException):
                    task._click_start_game(8)
                task.click.assert_not_called()
                if state == "both":
                    task.ocr.assert_not_called()

    def test_launcher_retries_require_new_progress_and_stop_after_three(self):
        retry = ("下载失败", "重试")
        stream = []
        for progress in (0, 20, 40):
            stream.extend([retry, retry])
            for offset in (0, 5, 10):
                stream.extend([f"{progress + offset}%"] * 5)
        task = self._simulate(*stream, retry, retry)
        with self.assertRaisesRegex(TaskDisabledException, "after 3 retries"):
            task._click_start_game(45)
        self.assertEqual(task.click.call_count, 3)

        task = self._simulate(*stream, "running")
        self.assertTrue(task._click_start_game(45))
        self.assertEqual(task.click.call_count, 3)

    def test_static_update_and_unreliable_progress_do_not_extend_wait(self):
        for state in ("", "0%", "1% 3/4 MB", "5% 7%", "19% 3 MB/4 MB", "sale 75%", "29.2%"):
            with self.subTest(state=state):
                task = self._simulate(*(["0%"] * 5), state)
                self.assertFalse(task._click_start_game(15))
                self.assertEqual(task.elapsed, 15)
                task.click.assert_not_called()

    def test_moving_update_can_extend_wait_but_has_a_total_limit(self):
        stream = [f"{i // 5} MB/100 MB" for i in range(60)]
        task = self._simulate(*stream, "running")
        self.assertTrue(task._click_start_game(15))
        task = self._simulate(*stream, "running")
        task.UPDATE_ALLOWANCE = 10
        self.assertFalse(task._click_start_game(15))
        self.assertEqual(task.elapsed, 25)

    def test_retry_cannot_inherit_previously_observed_progress(self):
        retry = ("下载失败", "重试")
        for readings in (
            ("10%", "20%", "20%"),
            ("0%", "sale 25%", "sale 30%"),
            ("10%", "20% 3/4 MB", "30% 4/4 MB"),
            ("10%", "25%", "24%"),
            ("10%", "25%", "24%", "25%"),
        ):
            stream = [value for value in readings for _ in range(5)]
            task = self._simulate("0%", retry, retry, *stream, retry, retry, "running")
            self.assertTrue(task._click_start_game(30))
            task.click.assert_called_once()

    def test_missing_capture_and_changed_decision_break_confirmation(self):
        task = self._simulate("start", None, "start", "update", "running")
        self.assertTrue(task._click_start_game(8))
        task.click.assert_not_called()

    def test_stop_pause_or_game_appearing_during_recognition_prevent_input(self):
        task = self._simulate("start")
        task.executor.check_enabled.side_effect = TaskDisabledException()
        with self.assertRaises(TaskDisabledException):
            task._click_start_game(8)
        task.click.assert_not_called()
        task = self._simulate("start")
        task.executor.exit_event.is_set.return_value = True
        with self.assertRaises(FinishedException):
            task._click_start_game(8)
        task.click.assert_not_called()
        task = self._simulate("start")
        task.executor.paused = True
        self.assertFalse(task._click_start_game(8))
        task.click.assert_not_called()
        task = self._simulate("start")
        task._find_process.side_effect = [None, None, {"pid": 1}]
        self.assertTrue(task._click_start_game(8))
        task.click.assert_not_called()

    def test_capture_replaced_during_recognition_prevents_input(self):
        task = self._simulate("update")
        task._launcher_target.side_effect = [(81, 123, 123)] * 2 + [(81, 123, 456)]
        with self.assertRaises(TaskDisabledException):
            task._click_start_game(8)
        task.click.assert_not_called()

    def test_launcher_accepts_own_qt_children_but_rejects_foreign_input(self):
        task = self._make_task()
        task._find_process_window = Mock(return_value=({"pid": 81}, 123))
        task._executor = Mock()
        task.executor.device_manager.hwnd_window = SimpleNamespace(
            hwnd=123, top_hwnd=124, hwnds=[(125,)]
        )
        task.executor.interaction.hwnd = 125
        with (
            patch("src.tasks.onetime.LauncherTask.win32gui.IsWindow", return_value=True),
            patch(
                "src.tasks.onetime.LauncherTask.win32process.GetWindowThreadProcessId",
                side_effect=lambda h: (1, 81 if h in (123, 124, 125) else 82),
            ),
        ):
            self.assertEqual(task._launcher_target()[:3], (81, 123, 124))
            task.executor.interaction.hwnd = 126
            with self.assertRaises(TaskDisabledException):
                task._launcher_target()

    def test_launch_only_exact_official_entries_and_preserve_legacy_setting(self):
        task = self._make_task()
        task._find_process = Mock(return_value=None)
        for directory, ui, official in (
            ("NTELauncher", "NTEGame.exe", "NTELauncher.exe"),
            ("launcher", "NTEGame.exe", "NTELauncher.exe"),
            ("NTEGlobal", "NTEGlobalGame.exe", "NTEGlobalLauncher.exe"),
            ("NTETW", "NTETWGame.exe", "NTETWLauncher.exe"),
        ):
            root = r"Q:\Example Games"
            host = rf"{root}\{directory}\{ui}"
            entry = rf"{root}\{official}"
            inner = rf"{root}\{directory}\{official}"
            files = {host, entry, inner}
            task._wait_for_process = Mock(return_value={"pid": 81, "exe": host})
            with (
                patch("os.path.isfile", side_effect=files.__contains__),
                patch("os.path.islink", return_value=False),
                patch("os.startfile") as start,
            ):
                for original in (host, entry, f'"{host}" --ignored', f'"{entry}",0'):
                    with self.subTest(setting=original):
                        task.config = {task.CONF_PATH: original}
                        task._prepare_launcher()
                        start.assert_called_once_with(entry, "open", cwd=root)
                        start.reset_mock()
                        self.assertEqual(task.config[task.CONF_PATH], original)

                task.config = {task.CONF_PATH: inner}
                task._prepare_launcher()
                start.assert_called_once_with(inner, "open", cwd=rf"{root}\{directory}")
                start.reset_mock()
                files.remove(entry)
                task.config = {task.CONF_PATH: host}
                task._prepare_launcher()
                start.assert_called_once_with(inner, "open", cwd=rf"{root}\{directory}")

    def test_platform_managed_install_can_only_attach_to_its_own_window(self):
        task = self._make_task()
        root = r"Q:\SteamApps\common\Game\NTEGlobal"
        ui = root + r"\NTEGlobalGame.exe"
        entry = root + r"\NTEGlobalLauncher.exe"
        proc = {"pid": 81, "exe": ui}
        task._wait_for_process = Mock(return_value=proc)
        with (
            patch("os.path.isfile", side_effect={ui, entry}.__contains__),
            patch("os.path.islink", return_value=False),
            patch("os.startfile") as start,
        ):
            for config in (f'"{ui}",0', f'"{entry}" /launcher'):
                task.config = {task.CONF_PATH: config}
                task._find_process = Mock(return_value=None)
                with self.assertRaises(TaskDisabledException):
                    task._prepare_launcher()
                task._find_process.return_value = proc
                task._prepare_launcher()
            task.config = {task.CONF_PATH: root + r"\NTETWGame.exe"}
            with self.assertRaises(TaskDisabledException):
                task._prepare_launcher()
            start.assert_not_called()

    def test_invalid_or_ambiguous_install_never_launches_or_falls_back(self):
        task = self._make_task()
        task._find_process = Mock(return_value=None)
        task._find_launcher_path_from_registry = Mock()
        with (
            patch("os.path.isfile", return_value=True),
            patch("os.path.islink", return_value=False),
            patch("os.path.isdir", side_effect=lambda p: p == r"Q:\Games"),
            patch("os.startfile") as start,
        ):
            for path in (
                r"Q:\Games",
                r"Q:\Games\HTGame.exe",
                r"Q:\Games\OtherNTEGame.exe",
                r"Q:\Games\OtherNTELauncher.exe",
                r"Q:\Games\NTELauncher.exe.bak",
                r"Q:\Games\..\Elsewhere\NTELauncher.exe",
                r"NTELauncher.exe",
                r"Q:\SteamApps\common\NTEGlobal\NTEGlobalGame.exe",
                r'"Q:\Games\Other.exe" --target "Q:\Games\NTELauncher.exe"',
            ):
                task.config = {task.CONF_PATH: path}
                with self.subTest(path=path), self.assertRaises(TaskDisabledException):
                    task._prepare_launcher()
                self.assertEqual(task.config[task.CONF_PATH], path)
            task._find_launcher_path_from_registry.assert_not_called()
            start.assert_not_called()

    def test_registry_and_existing_windows_must_identify_one_install(self):
        task = self._make_task()
        root = r"Q:\Games"
        entry = root + r"\NTELauncher.exe"
        alt = r"Q:\Other\NTELauncher.exe"
        registry = Mock()
        values = {"DisplayName": "异环", "InstallLocation": root, "DisplayIcon": f'"{entry}",0'}
        registry.QueryValueEx.side_effect = lambda key, name: (values[name], 1)
        with (
            patch("os.path.isfile", side_effect={entry, alt, r"Q:\Other\NTEGame.exe"}.__contains__),
            patch("os.path.islink", return_value=False),
            patch("os.path.isdir", side_effect=lambda p: p == root),
            patch("os.startfile") as start,
        ):
            paths = task._launcher_path_from_registry_values(1, registry)
            self.assertEqual(task._unique_launcher(paths), entry)
            values["DisplayIcon"] = alt
            paths = task._launcher_path_from_registry_values(1, registry)
            self.assertFalse(task._unique_launcher(paths))
            task.config = {task.CONF_PATH: entry}
            task._find_process = Mock(return_value={"pid": 1})
            task._wait_for_process = Mock(return_value={"pid": 1, "exe": r"Q:\Other\NTEGame.exe"})
            with self.assertRaises(TaskDisabledException):
                task._prepare_launcher()
            start.assert_not_called()

    def test_existing_client_uses_capture_without_launch_or_config_changes(self):
        task = self._make_task()
        task.scene = Mock()
        task.is_browser = Mock(return_value=False)
        task._check_admin = Mock(return_value=True)
        task._find_process = Mock(return_value={"pid": 81, "exe": r"Q:\Games\Client\HTGame.exe"})
        task._wait_for_game_and_capture = Mock()
        task._prepare_launcher = Mock()
        task._click_start_game = Mock()
        task.config = {task.CONF_PATH: "original"}
        with patch("src.tasks.onetime.LauncherTask.dismiss_screensaver"):
            task.do_run()
        task._wait_for_game_and_capture.assert_called_once_with(time_out=120, settle_window=False)
        task._prepare_launcher.assert_not_called()
        task._click_start_game.assert_not_called()
        self.assertEqual(task.config[task.CONF_PATH], "original")

    def test_hidden_launcher_is_shown_before_capture(self):
        task = self._make_task()

        with (
            patch("src.tasks.onetime.LauncherTask.win32gui.IsIconic", side_effect=[False, False]),
            patch(
                "src.tasks.onetime.LauncherTask.win32gui.IsWindowVisible", side_effect=[False, True]
            ),
            patch("src.tasks.onetime.LauncherTask.win32gui.ShowWindow") as show_window,
        ):
            self.assertTrue(task._restore_window_if_minimized(123, "NTEGame.exe"))

        show_window.assert_called_once_with(123, 5)

    def test_capture_stops_when_launcher_cannot_be_shown(self):
        task = self._make_task()
        task.capture_config = Mock()
        task._ensure_launcher_visible = Mock(return_value=False)

        with self.assertRaisesRegex(TaskDisabledException, "Launcher window is not visible"):
            task._capture_launcher()

    def test_find_process_window_uses_launcher_capture_window_class(self):
        task = self._make_task()
        proc = {"pid": 1, "name": LAUNCHER_EXE[0]}
        task._find_window_for_process = Mock(return_value=123)

        with (
            patch(
                "src.tasks.onetime.LauncherTask.psutil.process_iter", return_value=[Mock(info=proc)]
            ),
            patch("src.tasks.onetime.LauncherTask.win32ts.ProcessIdToSessionId", return_value=2),
        ):
            self.assertEqual(task._find_process_window(LAUNCHER_EXE), (proc, 123))

        task._find_window_for_process.assert_called_once_with(
            proc,
            hwnd_class="Qt51517QWindowOwnDC",
            require_title=False,
        )

    def test_find_process_window_only_detects_processes_in_current_session(self):
        task = self._make_task()
        other_process = {"pid": 101, "name": LAUNCHER_EXE[0]}
        local_process = {"pid": 102, "name": LAUNCHER_EXE[0]}
        task._find_window_for_process = Mock(return_value=0)
        sessions = {100: 2, 101: 1, 102: 2}

        with (
            patch("src.tasks.onetime.LauncherTask.os.getpid", return_value=100),
            patch(
                "src.tasks.onetime.LauncherTask.win32ts.ProcessIdToSessionId",
                side_effect=sessions.__getitem__,
            ),
            patch("src.tasks.onetime.LauncherTask.psutil.process_iter") as process_iter,
        ):
            process_iter.return_value = [Mock(info=other_process)]
            self.assertEqual(task._find_process_window(LAUNCHER_EXE), (None, 0))

            process_iter.return_value.append(Mock(info=local_process))
            self.assertEqual(task._find_process_window(LAUNCHER_EXE), (local_process, 0))

    def test_find_window_callback_continues_after_visible_match(self):
        task = self._make_task()

        def enum_windows(callback, _):
            self.assertTrue(callback(101, None))
            self.assertTrue(callback(102, None))

        with (
            patch("src.tasks.onetime.LauncherTask.win32gui.EnumWindows", side_effect=enum_windows),
            patch("src.tasks.onetime.LauncherTask.win32gui.IsWindow", return_value=True),
            patch("src.tasks.onetime.LauncherTask.win32gui.IsWindowEnabled", return_value=True),
            patch(
                "src.tasks.onetime.LauncherTask.win32process.GetWindowThreadProcessId",
                return_value=(0, 1),
            ),
            patch(
                "src.tasks.onetime.LauncherTask.win32gui.IsWindowVisible", side_effect=[True, False]
            ),
        ):
            self.assertEqual(task._find_window_for_process({"pid": 1}), 101)

    def test_run_exits_app_on_error_when_exit_after_task_is_enabled(self):
        task = self._make_task()
        task.log_error = Mock()
        task._executor = Mock(onetime_tasks=[Mock(exit_after_task=True)])
        task.do_run = Mock(side_effect=TaskDisabledException("Timed out"))

        with (
            patch("src.tasks.onetime.LauncherTask.BaseNTETask.run", return_value=None),
            patch("src.tasks.onetime.LauncherTask.communicate.quit.emit") as quit_emit,
        ):
            with self.assertRaises(FinishedException):
                task.run()

        quit_emit.assert_called_once()
        task.executor.pause.assert_not_called()

    def test_run_pauses_executor_on_error_without_exit_after_task(self):
        task = self._make_task()
        task.log_error = Mock()
        task._executor = Mock(onetime_tasks=[Mock(exit_after_task=False)])
        task.do_run = Mock(side_effect=TaskDisabledException("Timed out"))

        with (
            patch("src.tasks.onetime.LauncherTask.BaseNTETask.run", return_value=None),
            patch("src.tasks.onetime.LauncherTask.communicate.quit.emit") as quit_emit,
        ):
            with self.assertRaisesRegex(TaskDisabledException, "Timed out"):
                task.run()

        quit_emit.assert_not_called()
        task.executor.pause.assert_called_once()

    def test_format_launcher_diagnostics_and_timeout_screenshot(self):
        task = self._make_task()
        frame = Mock(shape=(720, 1280, 3))
        capture_method = type("BitBltCaptureMethod", (), {})()
        hwnd_window = Mock(hwnd=263218, width=1280, height=720)
        task._executor = Mock(
            _frame=frame,
            _last_frame=None,
            device_manager=Mock(capture_method=capture_method, hwnd_window=hwnd_window),
        )
        task.find_one = Mock(side_effect=[Mock(confidence=0.612), None])
        task.screenshot = Mock()

        summary = task._format_launcher_diagnostics()
        self.assertIn("capture=BitBltCaptureMethod", summary)
        self.assertIn("hwnd=263218 win=1280x720", summary)
        self.assertIn("frame=(720, 1280, 3)", summary)
        self.assertIn("0.612", summary)
        self.assertIn("=none", summary)

        task._save_launcher_timeout_screenshot()
        task.screenshot.assert_called_once_with(
            "launcher_click_start_game_timeout",
            frame=frame,
            show_box=True,
        )
