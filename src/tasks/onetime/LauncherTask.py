import os
import re
import time

import psutil
import pywintypes
import win32con
import win32gui
import win32process
import win32ts
from ok import FinishedException, TaskDisabledException, og
from ok.util.color import calculate_color_percentage
from ok.util.process import is_admin

from src import GAME_EXE, LAUNCHER_EXE
from src.events import communicate
from src.interaction.NTEInteraction import NTEInteraction
from src.Labels import Labels
from src.tasks.BaseNTETask import BaseNTETask
from src.utils.screensaver import dismiss_screensaver


def _exe_name_list(exe_names):
    if isinstance(exe_names, (list, tuple, set)):
        return [str(exe_name) for exe_name in exe_names if exe_name]
    if exe_names:
        return [str(exe_names)]
    return []


def _format_exe_names(exe_names):
    names = _exe_name_list(exe_names)
    return ", ".join(names) if names else "<empty>"


class DynamicConfig(dict):
    @property
    def GAME_CAPTURE_CONFIG(self):
        return {
            "windows": {
                "exe": GAME_EXE,
                "hwnd_class": "UnrealWindow",
                "interaction": NTEInteraction,
                "capture_method": og.device_manager.config.get("capture", "WGC"),
            },
        }

    @property
    def LAUNCHER_CAPTURE_CONFIG(self):
        return {
            "windows": {
                "exe": LAUNCHER_EXE,
                "hwnd_class": "Qt51517QWindowOwnDC",
                "top_hwnd_class": ["Qt51517QWindowToolSaveBitsOwnDC"],
                "interaction": "PostMessage",
                "capture_method": og.device_manager.config.get("capture", "WGC"),
            },
        }


class LauncherTask(BaseNTETask):
    CONF_PATH = "Launcher Path"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "Start Game"
        self.default_config.update({self.CONF_PATH: ""})
        self.enable_after_start = True  # auto run after start
        self.visible = False  # False to hide from the UI
        self.capture_config = DynamicConfig()

    def run(self):
        super().run()
        try:
            self.do_run()
        except FinishedException:
            raise
        except Exception as e:
            self.log_error("LauncherTask Error", e, notify=True)
            if self._has_exit_after_task():
                self.log_info(
                    "Exiting app after LauncherTask failure because exit_after_task is enabled"
                )
                communicate.quit.emit()
                raise FinishedException() from e
            self.executor.pause()
            raise

    def _has_exit_after_task(self):
        if getattr(self, "exit_after_task", False):
            return True
        executor = getattr(self, "executor", None)
        for task in getattr(executor, "onetime_tasks", ()) or ():
            if getattr(task, "enabled", False) and getattr(task, "exit_after_task", False):
                return True
        return False

    def do_run(self):
        self.scene.set_game_capture_ready(False)
        if self.is_browser():
            self.scene.set_logged_in(False)
            self.browser_start()
            self.scene.set_game_capture_ready(True)
            return
        self.log_info("Launcher task started")
        dismiss_screensaver()

        if not self._check_admin():
            return

        game_proc = self._find_process(GAME_EXE)
        self.log_info(f"Game process check: {self._format_process(game_proc)}")
        if game_proc:
            self.log_info("Game is already running; preparing game capture")
            self._wait_for_game_and_capture(time_out=120, settle_window=False)
            return

        self.scene.set_logged_in(False)
        self._prepare_launcher()
        self._capture_launcher()
        if not self._click_start_game():
            raise TaskDisabledException("Timed out waiting for launcher to minimize")
        self._wait_for_game_and_capture()

    def _prepare_launcher(self):
        launcher_proc = self._find_process(LAUNCHER_EXE)
        configured = self.config.get(self.CONF_PATH, "").strip()
        entry = self._extract_launcher_path(configured) if configured else ""
        if configured and not entry and not launcher_proc:
            raise TaskDisabledException("Cannot resolve the configured official launcher")
        if launcher_proc:
            self.log_info("Launcher is already running")
        else:
            entry = entry or self._find_launcher_path_from_registry()
            if not entry:
                self.log_error(
                    self.tr("未在配置或注册表中找到启动器路径, 请手动启动异环启动器"), notify=True
                )
                raise TaskDisabledException(
                    "Launcher path not found. Please set Launcher Path to a launcher executable"
                )

            # Hand the verified executable directly to Windows without any registry arguments.
            try:
                os.startfile(entry, "open", cwd=os.path.dirname(entry))
            except OSError as exc:
                raise TaskDisabledException("Cannot start the official launcher") from exc

        launcher_proc = self._wait_for_process(
            LAUNCHER_EXE,
            settle_window=launcher_proc is None,
        )
        if not launcher_proc:
            self.log_error("Timed out waiting for launcher window")
            raise TaskDisabledException("Timed out waiting for launcher window")

        ui_path = launcher_proc.get("exe")
        expected_path = entry or self._configured_path(configured)
        if configured or entry:
            # Platform-managed clients may already have their own launcher running.
            allowed = self._entries_for_window(ui_path)
            if ui_path and "steamapps" in ui_path.lower().split(os.sep):
                allowed.append(ui_path)
            if not expected_path or not any(
                os.path.normcase(expected_path) == os.path.normcase(path) for path in allowed
            ):
                raise TaskDisabledException("Unexpected launcher installation")
        self._launcher_pid = launcher_proc["pid"]

    def _capture_game(self):
        self.log_info(
            f"Switching capture to game window: {self.capture_config.GAME_CAPTURE_CONFIG}"
        )
        self.executor.device_manager.ensure_capture(self.capture_config.GAME_CAPTURE_CONFIG)
        self.log_info("Game capture is ready; activating game window")

    def _capture_launcher(self):
        self.log_info(
            f"Switching capture to launcher window: {self.capture_config.LAUNCHER_CAPTURE_CONFIG}"
        )
        if not self._ensure_launcher_visible():
            raise TaskDisabledException("Launcher window is not visible")
        self._log_task_state("before launcher ensure_capture")
        self.executor.device_manager.ensure_capture(self.capture_config.LAUNCHER_CAPTURE_CONFIG)
        self._log_task_state("after launcher ensure_capture")
        self.log_info("Launcher capture is ready; activating launcher window")

    def _log_task_state(self, point):
        current_task = getattr(self.executor, "current_task", None)
        self.log_info(
            f"Launcher task state at {point}: "
            f"enabled={self._enabled}, "
            f"running={self.running}, "
            f"paused={self.paused}, "
            f"executor_paused={getattr(self.executor, 'paused', None)}, "
            f"is_current_task={current_task is self}, "
            f"current_task={current_task}"
        )

    # Preserve the normal launch timeout while a large update is active, with a hard limit.
    UPDATE_ALLOWANCE = 60 * 60
    MAX_POPUP_RETRIES = 3
    _RETRY = re.compile(r"重试|重試|retry|再試行|다시\s*시도|reintentar|tentar novamente", re.I)
    _NEUTRAL = re.compile(
        r"提示|取消|关闭|關閉|notice|cancel|close|キャンセル|閉じる|취소|닫기|cancelar|cerrar|fechar",
        re.I,
    )
    # Match the whole message, never a keyword embedded in a login or purchase prompt.
    _RETRYABLE_ERROR = re.compile(
        r"(?:(?:网络|網絡|網路)(?:连接|連接|連線)?|(?:游戏|遊戲|客户端|客戶端|资源|資源)?(?:更新|下载|下載))"
        r"(?:异常|異常|错误|錯誤|失败|失敗|超时|逾時)"
        r"|(?:network(?: connection)?|download|(?:game |client )?update) (?:failed|error|timed out)"
        r"|(?:ネットワーク|ダウンロード|アップデート)(?:エラー|に失敗しました)"
        r"|(?:네트워크|다운로드|업데이트) (?:오류|실패)"
        r"|error de (?:red|descarga|actualización)|erro de (?:rede|download|atualização)",
        re.I,
    )

    _RATE = re.compile(r"(?<![\d.-])(\d{1,3}(?:\.\d+)?)\s*[%％]")
    _SIZE = re.compile(
        r"(?<![\d.-])(\d+(?:\.\d+)?)\s*([KMGT]i?B)?\s*/\s*(\d+(?:\.\d+)?)\s*([KMGT]i?B)\b",
        re.I,
    )
    _PROGRESS_LABEL = re.compile(
        r"(?:正在)?(?:下载|下載|更新)(?:中|进度|進度)?|downloading|updating|progress|"
        r"ダウンロード中|アップデート中|다운로드 중|업데이트 중|descargando|baixando",
        re.I,
    )

    def _read_update_progress(self, frame):
        """Only unambiguous update values can extend the wait or rearm a retry."""
        lines = self.ocr(0.42, 0.68, 1.0, 1.0, frame=frame, log=False) or []
        values = []
        for line in lines:
            text = line.name.replace(",", ".")
            if not re.search(r"[%％]|\d\s*(?:[KMGT]i?B)?\s*/\s*\d", text, re.I):
                continue
            label = self._RATE.sub("", self._SIZE.sub("", text)).strip(" ()（）:：")
            if label and not self._PROGRESS_LABEL.fullmatch(label):
                return None
            values.append(text)
        text = " ".join(values)
        rates, pairs = self._RATE.findall(text), self._SIZE.findall(text)
        if len(rates) > 1 or len(pairs) > 1:
            return None
        percent = float(rates[0]) if rates else None
        if percent is not None and percent > 100:
            return None
        if pairs:
            done, unit, total, total_unit = pairs[0]
            if not float(total):
                return None

            def size(value, suffix):
                power = "KMGT".index(suffix[0].upper()) + 1
                return float(value) * (1024 if len(suffix) == 3 else 1000) ** power

            measured = size(done, unit or total_unit) / size(total, total_unit) * 100
            if not 0 <= measured <= 100 or (percent is not None and abs(percent - measured) > 1):
                return None
            return measured
        return percent

    def _launcher_target(self):
        """Bind input to the captured launcher and its own Qt windows."""
        proc, hwnd = self._find_process_window(LAUNCHER_EXE, require_title=True)
        window = self.executor.device_manager.hwnd_window
        if not hwnd or not proc or not window or window.hwnd != hwnd:
            raise TaskDisabledException("Launcher capture changed")
        if proc["pid"] != getattr(self, "_launcher_pid", proc["pid"]):
            raise TaskDisabledException("Launcher process changed")
        top = window.top_hwnd or hwnd
        interaction = self.executor.interaction.hwnd
        targets = {hwnd, top, interaction}
        # PostMessage can retarget a click to one of the captured child windows.
        targets.update(item[0] for item in (window.hwnds or ()) if win32gui.IsWindow(item[0]))
        if any(
            not h or win32process.GetWindowThreadProcessId(h)[1] != proc["pid"] for h in targets
        ):
            raise TaskDisabledException("Launcher input target changed")
        return proc["pid"], hwnd, top, interaction

    def _launcher_retry_button(self, frame):
        lines = self.ocr(0.21, 0.20, 0.79, 0.79, frame=frame, log=False) or []
        buttons, messages = [], []
        for line in lines:
            text = " ".join(line.name.split())
            if self._RETRY.fullmatch(text):
                buttons.append(line)
            elif not self._NEUTRAL.fullmatch(text):
                messages.append(line)
        if len(buttons) == len(messages) == 1:
            x, y = buttons[0].center()
            h, w = frame.shape[:2]
            reason = messages[0].name.strip().rstrip("。.!！")
            if (
                0.30 * w <= x <= 0.75 * w
                and 0.51 * h <= y <= 0.78 * h
                and messages[0].center()[1] < y
                and self._RETRYABLE_ERROR.fullmatch(reason)
            ):
                return buttons[0], reason.casefold()
        raise TaskDisabledException("Launcher popup requires review")

    def _click_start_game(self, time_out=120):
        self.log_info(f"Looking for launcher Start Game button for up to {time_out}s")
        timer = self.clock.timer(timeout=time_out)
        limit = time_out + self.UPDATE_ALLOWANCE
        sent = set()
        retries = 0
        previous = launcher = None
        progress_source = high_water = None
        advance = False
        progressed_at = next_progress_check = self.clock.now()
        while not timer.expired() and not timer.expired(limit):
            loop_start = self.clock.now()
            if self._find_process(GAME_EXE):
                return True
            if Labels.launcher_start in sent:
                if self._is_launcher_hidden_or_minimized():
                    return True
            elif not self._ensure_launcher_visible():
                previous, advance = None, False
                self.sleep(1)
                continue

            target = self._launcher_target()
            if launcher is None:
                launcher = target[:2]
            if target[:2] != launcher:
                raise TaskDisabledException("Launcher window replaced")
            frame = self.next_frame()
            if frame is None:
                previous, advance = None, False
                self.sleep(1)
                continue

            box = self.box_of_screen(0.62, 0.214, 0.784, 0.40)
            if self.find_one(Labels.launcher_popup_close, box=box, frame=frame):
                button, reason = self._launcher_retry_button(frame)
                action = "retry"
            else:
                button = self._find_launcher_button(frame)
                reason = None
                if not button or not self._launcher_button_ready(frame):
                    previous = None
                    if not button or button.name != Labels.launcher_update:
                        advance = False
                    elif loop_start >= next_progress_check:
                        progress = self._read_update_progress(frame)
                        if self._launcher_target() != target:
                            raise TaskDisabledException("Launcher changed during progress check")
                        next_progress_check = loop_start + min(5, time_out / 3)
                        source = target, frame.shape[:2]
                        if progress is None:
                            advance = False
                        elif source != progress_source:
                            progress_source = source
                            high_water, progressed_at = progress, self.clock.now()
                            advance = False
                        elif progress < high_water:
                            # A dip and return to the previous maximum must not grant a retry.
                            advance = False
                        elif progress > high_water and not timer.expired():
                            high_water = progress
                            if advance:
                                self._extend_timeout_for_update(timer, progressed_at)
                                sent.discard("retry")
                                progressed_at = self.clock.now()
                            advance = not advance
                    self.sleep(1)
                    continue
                action = button.name

            # Require a stable decision on two fresh captures, then recheck the input route.
            advance = False
            decision = (target, action, reason, frame.shape[:2])
            x, y = button.center()
            stable = (
                previous is not None
                and previous[0] == decision
                and abs(previous[1] - x) <= 4
                and abs(previous[2] - y) <= 4
            )
            if (
                action in sent
                or not stable
                or (Labels.launcher_start in sent and action != "retry")
            ):
                previous = decision, x, y
                self.sleep(1)
                continue
            if self._find_process(GAME_EXE):
                return True
            if self._launcher_target() != target:
                raise TaskDisabledException("Launcher input changed during recognition")
            self.executor.check_enabled(check_pause=False)
            if self.executor.exit_event.is_set():
                raise FinishedException()
            if self.paused or self.executor.paused:
                previous = None
                self.sleep(1)
                continue
            if timer.expired() or timer.expired(limit):
                break
            if action == "retry":
                if retries >= self.MAX_POPUP_RETRIES:
                    raise TaskDisabledException(f"Launcher failed after {retries} retries")
                # Require a new baseline and two increases after this particular input.
                progress_source = None
                next_progress_check = self.clock.now()
                retries += 1
                self.log_warning(f"Retrying launcher action ({retries}/{self.MAX_POPUP_RETRIES})")
            sent.add(action)
            previous = None
            self.click(button, after_sleep=2 if action == "retry" else 1)
        self.log_warning(f"click start game timeout ({self._format_launcher_diagnostics()})")
        self._save_launcher_timeout_screenshot()
        return False

    def _format_launcher_diagnostics(self):
        parts = []
        executor = getattr(self, "executor", None)
        device_manager = getattr(executor, "device_manager", None)
        capture_method = getattr(device_manager, "capture_method", None)
        if capture_method is not None:
            parts.append(f"capture={type(capture_method).__name__}")
        hwnd_window = getattr(device_manager, "hwnd_window", None)
        if hwnd_window is not None:
            parts.append(
                f"hwnd={getattr(hwnd_window, 'hwnd', 0)} "
                f"win={getattr(hwnd_window, 'width', 0)}x{getattr(hwnd_window, 'height', 0)}"
            )
        frame = self._current_launcher_frame()
        if frame is not None and hasattr(frame, "shape"):
            parts.append(f"frame={tuple(frame.shape)}")
        else:
            parts.append("frame=None")

        scores = []
        for feature_name in (Labels.launcher_start, Labels.launcher_update):
            try:
                match = self.find_one(
                    feature_name,
                    horizontal_variance=0.1,
                    vertical_variance=0.1,
                    threshold=0.01,
                )
            except Exception as e:
                scores.append(f"{feature_name}=err({e})")
                continue
            if match is not None and hasattr(match, "confidence"):
                scores.append(f"{feature_name}={match.confidence:.3f}")
            else:
                scores.append(f"{feature_name}=none")
        parts.append("scores=[" + ", ".join(scores) + "]")
        return ", ".join(parts)

    def _current_launcher_frame(self):
        executor = getattr(self, "executor", None)
        if executor is not None:
            frame = getattr(executor, "_frame", None)
            if frame is not None:
                return frame
            return getattr(executor, "_last_frame", None)
        return None

    def _save_launcher_timeout_screenshot(self):
        frame = self._current_launcher_frame()
        if frame is None:
            return
        try:
            self.screenshot("launcher_click_start_game_timeout", frame=frame, show_box=True)
        except Exception as e:
            self.log_warning(f"Failed to save launcher timeout screenshot: {e}")

    def _extend_timeout_for_update(self, timer, start_time):
        timer.extend(self.clock.now() - start_time)

    def _find_launcher_button(self, frame):
        to_find = [Labels.launcher_start, Labels.launcher_update]
        button = None
        for feature_name in to_find:
            if box := self.find_one(
                feature_name,
                horizontal_variance=0.1,
                vertical_variance=0.1,
                threshold=0.85,
                frame=frame,
            ):
                if button is not None:
                    raise TaskDisabledException("Ambiguous launcher action")
                button = box
        return button

    def _launcher_button_ready(self, frame):
        box = self.box_of_screen(0.8137, 0.8678, 0.8387, 0.9022, name="launcher_button")
        per = calculate_color_percentage(frame, launcher_btn_ready_color, box)
        self.log_info_gated(f"launcher_button color {per}", interval=10, changed=True)
        return per > 0.8

    def _sleep_for_window_poll(self, seconds):
        remaining = seconds
        while remaining > 0:
            self.executor.check_enabled(check_pause=False)
            if self.executor.exit_event.is_set():
                raise FinishedException()
            if self.paused or self.executor.paused:
                time.sleep(0.1)
                continue

            started = self.clock.now()
            time.sleep(min(remaining, 0.1))
            if not (self.paused or self.executor.paused):
                remaining -= self.clock.now() - started

    def _ensure_launcher_visible(self):
        _, launcher_hwnd = self._find_process_window(LAUNCHER_EXE, require_title=True)
        if not launcher_hwnd:
            return False
        return self._restore_window_if_minimized(launcher_hwnd, LAUNCHER_EXE)

    def _is_launcher_hidden_or_minimized(self):
        _, launcher_hwnd = self._find_process_window(LAUNCHER_EXE, require_title=True)
        if not launcher_hwnd:
            return False
        return bool(win32gui.IsIconic(launcher_hwnd) or not win32gui.IsWindowVisible(launcher_hwnd))

    def _wait_for_game_and_capture(self, time_out=600, settle_window=True):
        attempts = 3
        for attempt in range(attempts):
            self.log_info(f"Waiting for game process for up to {time_out}s")
            if not self._wait_for_process(GAME_EXE, time_out=time_out, settle_window=settle_window):
                self.log_error("Timed out waiting for game process")
                raise TaskDisabledException("Timed out waiting for game process")
            self.log_info("Game process found; switching capture to game")
            try:
                self._capture_game()
                break
            except Exception as e:
                if str(e) != "Cannot find window" or attempt == attempts - 1:
                    raise
                self.log_warning(
                    f"Cannot find game window, retrying capture ({attempt + 1}/{attempts})"
                )
        time_out = 10
        timer = self.clock.timer(timeout=time_out)
        while not timer.expired():
            if not self.executor.connected():
                self.log_info("executor not connected try refresh")
                self.executor.device_manager.refresh()
                self.sleep(1.5)
            else:
                break
        else:
            self.log_warning(
                f"try refresh timeout {time_out}s, executor connect {self.executor.connected()}"
            )
            raise TaskDisabledException("Timed out waiting for game capture connection")

        resolution_error = og.app.start_controller.check_resolution()
        if resolution_error:
            self.log_error(f"resolution_error: {resolution_error}")
            raise TaskDisabledException(f"Resolution Error: {resolution_error}")

        self.scene.set_game_capture_ready(True)

    def _wait_for_process(self, exe_name, time_out=120, settle_window=False):
        exe_label = _format_exe_names(exe_name)
        self.log_info(
            f"Waiting for process and window {exe_label} for up to {time_out}s "
            f"(settle_window={settle_window})"
        )
        start = self.clock.now()
        while self.clock.now() - start < time_out:
            proc, hwnd = self._find_process_window(
                exe_name,
                require_title=exe_name == LAUNCHER_EXE,
            )
            if proc and hwnd:
                self._restore_window_if_minimized(hwnd, exe_name)
                size = self._get_window_size(hwnd)
                if not self._is_usable_window_size(size):
                    elapsed = int(self.clock.now() - start)
                    self.log_info(
                        f"Window for {exe_label} exists but is too small; "
                        f"hwnd={hwnd}, size={size[0]}x{size[1]}, elapsed={elapsed}s",
                    )
                    self._sleep_for_window_poll(1)
                    continue

                if settle_window:
                    if not self._wait_for_window_size_to_settle(hwnd, exe_label, start, time_out):
                        self._sleep_for_window_poll(1)
                        continue
                    size = self._get_window_size(hwnd)

                self.log_info(
                    f"Found process and window {exe_label}: "
                    f"{self._format_process(proc)}, hwnd={hwnd}, size={size[0]}x{size[1]}",
                )
                return proc

            elapsed = int(self.clock.now() - start)
            if proc:
                self.log_info(
                    f"Process {exe_label} exists, waiting for window; elapsed={elapsed}s",
                )
            else:
                self.log_info(
                    f"Still waiting for {exe_label}; elapsed={elapsed}s",
                )
            self._sleep_for_window_poll(1)
        self.log_warning(f"Process/window {exe_label} was not found within {time_out}s")
        return None

    def _find_process(self, exe_name):
        proc, _ = self._find_process_window(exe_name)
        return proc

    def _find_process_window(self, exe_name, require_title=False):
        exe_names = {name.lower() for name in _exe_name_list(exe_name)}
        if not exe_names:
            return None, 0
        capture_config = (
            self.capture_config.GAME_CAPTURE_CONFIG
            if GAME_EXE.lower() in exe_names
            else self.capture_config.LAUNCHER_CAPTURE_CONFIG
        )["windows"]

        session_id = win32ts.ProcessIdToSessionId(os.getpid())
        first_process = None
        for process in psutil.process_iter(["pid", "name", "exe"]):
            try:
                proc = process.info
                name = (proc.get("name") or "").lower()
                if name not in exe_names:
                    continue
                if win32ts.ProcessIdToSessionId(proc["pid"]) != session_id:
                    continue
            except (psutil.NoSuchProcess, psutil.AccessDenied, pywintypes.error):
                continue

            if first_process is None:
                first_process = proc
            hwnd = self._find_window_for_process(
                proc,
                hwnd_class=capture_config["hwnd_class"],
                require_title=require_title,
            )
            if hwnd:
                return proc, hwnd

        # Keep detecting a starting process while its main window is not ready yet.
        return first_process, 0

    def _find_window_for_process(self, proc_info, hwnd_class=None, require_title=False):
        pid = proc_info.get("pid")
        if not pid:
            return 0

        matches = []

        def callback(hwnd, _):
            if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowEnabled(hwnd):
                return True
            try:
                _, window_pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                return True
            if window_pid != pid:
                return True
            if hwnd_class and win32gui.GetClassName(hwnd) != hwnd_class:
                return True
            if require_title and not win32gui.GetWindowText(hwnd):
                return True

            matches.append(hwnd)
            # EnumWindows treats False as an aborted enumeration and pywin32 raises an error.
            return True

        win32gui.EnumWindows(callback, None)
        if not matches:
            return 0

        visible = [hwnd for hwnd in matches if win32gui.IsWindowVisible(hwnd)]
        return visible[0] if visible else matches[0]

    def _get_window_size(self, hwnd):
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            return max(0, right - left), max(0, bottom - top)
        except Exception as e:
            self.log_debug_gated(
                f"Failed to get window size for hwnd={hwnd}: {e}", interval=10, changed=True
            )
            return 0, 0

    def _is_usable_window_size(self, size):
        width, height = size
        return width > 200 and height > 200

    def _wait_for_window_size_to_settle(self, hwnd, exe_name, wait_start, time_out, settle_time=8):
        self.log_info(f"Waiting for {exe_name} window size to settle for {settle_time}s")
        stable_start = self.clock.now()
        last_size = self._get_window_size(hwnd)

        while self.clock.now() - wait_start < time_out:
            if not win32gui.IsWindow(hwnd):
                self.log_warning(f"Window for {exe_name} disappeared while settling; hwnd={hwnd}")
                return False

            self._restore_window_if_minimized(hwnd, exe_name)
            size = self._get_window_size(hwnd)
            if not self._is_usable_window_size(size):
                stable_start = self.clock.now()
            elif size != last_size:
                self.log_info(
                    f"Window size for {exe_name} changed while settling: "
                    f"{last_size[0]}x{last_size[1]} -> {size[0]}x{size[1]}"
                )
                stable_start = self.clock.now()
                last_size = size
            elif self.clock.now() - stable_start >= settle_time:
                self.log_info(f"Window size for {exe_name} settled at {size[0]}x{size[1]}")
                return True

            stable_for = max(0, self.clock.now() - stable_start)
            self.log_info_gated(
                f"Waiting for {exe_name} window to settle; "
                f"size={size[0]}x{size[1]}, stable_for={stable_for:.1f}s/{settle_time}s",
                interval=2,
            )
            self._sleep_for_window_poll(0.5)

        self.log_warning(f"Timed out while waiting for {exe_name} window size to settle")
        return False

    def _restore_window_if_minimized(self, hwnd, exe_name):
        is_minimized = bool(win32gui.IsIconic(hwnd))
        is_visible = bool(win32gui.IsWindowVisible(hwnd))
        if not is_minimized and is_visible:
            return True

        state = "minimized" if is_minimized else "hidden"
        self.log_info(f"Window for {_format_exe_names(exe_name)} is {state}; restoring hwnd={hwnd}")
        if is_minimized:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

        restored = not win32gui.IsIconic(hwnd) and win32gui.IsWindowVisible(hwnd)
        if not restored:
            self.log_info(
                f"Window for {_format_exe_names(exe_name)} is still not visible after restore; "
                f"hwnd={hwnd}"
            )
        return restored

    # The Qt processes in LAUNCHER_EXE identify capture windows, never launch targets.
    _LAUNCHERS = {
        "ntegame.exe": ("NTELauncher.exe", ("launcher", "ntelauncher")),
        "nteglobalgame.exe": ("NTEGlobalLauncher.exe", ("nteglobal",)),
        "ntetwgame.exe": ("NTETWLauncher.exe", ("ntetw",)),
    }

    @staticmethod
    def _unique_launcher(paths):
        unique = {os.path.normcase(path): path for path in paths if path}
        if len(unique) == 1:
            return next(iter(unique.values()))
        return ""

    def _find_launcher_path_from_registry(self):
        try:
            import winreg
        except ImportError:
            self.log_warning("winreg is unavailable; registry lookup skipped")
            return ""

        self.log_info("Scanning Windows uninstall registry keys for NTE launcher")
        roots = [winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE]
        uninstall_keys = [
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        ]
        views = [0, winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY]

        return self._unique_launcher(
            entry
            for root in roots
            for key_path in uninstall_keys
            for view in views
            for entry in self._scan_uninstall_registry(root, key_path, view, winreg)
        )

    def _scan_uninstall_registry(self, root, key_path, view, winreg):
        try:
            with winreg.OpenKey(root, key_path, 0, winreg.KEY_READ | view) as key:
                subkey_count = winreg.QueryInfoKey(key)[0]
                for index in range(subkey_count):
                    try:
                        subkey_name = winreg.EnumKey(key, index)
                        with winreg.OpenKey(key, subkey_name) as subkey:
                            yield from self._launcher_path_from_registry_values(subkey, winreg)
                    except OSError:
                        continue
        except OSError:
            self.log_debug(f"Registry key unavailable: root={root}, key={key_path}, view={view}")

    def _launcher_path_from_registry_values(self, subkey, winreg):
        values = {}
        for name in ("DisplayName", "InstallLocation", "DisplayIcon"):
            try:
                value = winreg.QueryValueEx(subkey, name)[0]
                if isinstance(value, str):
                    values[name] = value
            except OSError:
                continue
        combined = " ".join(values.values())
        if not re.search(r"异环|異環|neverness|nte(?:global|tw)?(?:game|launcher)", combined, re.I):
            return
        if "steamapps" in combined.lower():
            return
        for key in ("InstallLocation", "DisplayIcon"):
            yield self._extract_launcher_path(values.get(key))

    @staticmethod
    def _configured_path(value):
        if not value:
            return ""
        raw = value.strip()
        # Accept an exact path, quoted commands or a DisplayIcon index. Drop all arguments.
        match = re.fullmatch(r'(?:"([^"]+)"|([^"]+?\.exe))(?:,\s*-?\d+|\s+[-/].*)?', raw, re.I)
        path = (match[1] or match[2]) if match else raw
        if not re.fullmatch(r"[a-zA-Z]:[\\/][^:\"<>|?*\r\n]+", path):
            return ""
        parts = path.replace("/", "\\").lower().split("\\")
        return "" if ".." in parts else os.path.normpath(path)

    def _entries_for_window(self, path):
        """Prefer the install root above a known UI directory, then its own folder."""
        if not path or not os.path.isfile(path) or os.path.islink(path):
            return []
        root, name = os.path.split(path)
        layout = self._LAUNCHERS.get(name.lower())
        if not layout:
            return []
        entry, subdirs = layout
        candidates = [os.path.join(root, entry)]
        if os.path.basename(root).lower() in subdirs:
            candidates.insert(0, os.path.join(os.path.dirname(root), entry))
        return [path for path in candidates if self._is_launcher_exe_path(path)]

    def _extract_launcher_path(self, value):
        """Resolve one registered install, preserving the original user setting."""
        path = self._configured_path(value)
        if not path or "steamapps" in path.lower().split(os.sep):
            return ""
        name = os.path.basename(path).lower()
        if name in self._LAUNCHERS:
            return next(iter(self._entries_for_window(path)), "")
        if not name.endswith(".exe") and os.path.isdir(path):
            return self._unique_launcher(
                os.path.join(path, entry)
                for entry, _ in self._LAUNCHERS.values()
                if self._is_launcher_exe_path(os.path.join(path, entry))
            )
        return path if self._is_launcher_exe_path(path) else ""

    def _is_launcher_exe_path(self, path):
        name = os.path.basename(path).lower()
        return (
            any(name == entry.lower() for entry, _ in self._LAUNCHERS.values())
            and os.path.isfile(path)
            and not os.path.islink(path)
        )

    def _format_process(self, proc_info):
        if not proc_info:
            return "not found"
        name = proc_info.get("name") or "<unknown>"
        exe = proc_info.get("exe") or "<path unavailable>"
        return f"name={name}, exe={exe}"

    def _check_admin(self):
        if not is_admin():
            communicate.starting_emulator.emit(
                True,
                "PC version requires admin privileges, Please restart this app with admin privileges!",  # noqa: E501
                0,
            )
            communicate.restart_admin.emit()
            return False
        return True

    def browser_start(self):
        timer = self.clock.timer(timeout=120)
        settle_time = None
        while not timer.expired():
            confirm_start_box = self.box_of_screen(0.4980, 0.5271, 0.6008, 0.6313)
            if self.find_one(Labels.browser_node, horizontal_variance=0.1, vertical_variance=0.1):
                settle_time = None
                if not self.wait_click_feature(
                    Labels.browser_node_rec,
                    vertical_variance=0.2,
                    raise_if_not_found=False,
                    time_out=5,
                ):
                    continue
                if not self.wait_click_feature(
                    Labels.browser_node_confirm,
                    horizontal_variance=0.1,
                    vertical_variance=0.1,
                    raise_if_not_found=False,
                    time_out=5,
                ):
                    continue
                self.wait_until(
                    lambda: (
                        not self.find_one(
                            Labels.browser_node, horizontal_variance=0.1, vertical_variance=0.1
                        )
                    ),
                    time_out=10,
                )
            elif confirm_start := self.find_one(
                Labels.browser_node_confirm, box=confirm_start_box, vertical_variance=0.1
            ):
                settle_time = None
                self.click(confirm_start, after_sleep=2)
            elif start_game := self.find_one(Labels.browser_start_game, horizontal_variance=0.1):
                settle_time = None
                self.click(start_game, after_sleep=2)
            else:
                if settle_time is None:
                    settle_time = self.clock.now()
                if self.clock.now() - settle_time > 2:
                    break
        else:
            raise TaskDisabledException("Timed out for browser start game")


launcher_btn_ready_color = {
    "r": (215, 225),
    "g": (215, 225),
    "b": (215, 225),
}
