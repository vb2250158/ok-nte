from datetime import datetime, timezone
import json
import os
from pathlib import Path
import uuid

import cv2
import numpy as np
from ok import Box, CannotFindException, TaskDisabledException
from ok.util.config import Config

from src.combat.BaseCombatTask import BaseCombatTask, TeamSurvivalStatus
from src.Labels import Labels
from src.tasks.BaseNTETask import BaseNTETask
from src.tasks.BaseStaminaTask import BaseStaminaTask
from src.ui.icons import task_icon
from src.utils.game_templates import WORLDBOSS_ITEM


class _KeepRewardDungeonError(RuntimeError):
    pass


class HunterTargetConfig(Config):
    """Validate a saved choice before the SDK substitutes a dropdown default."""

    def verify_config(self, current, default_config):
        if not current:  # A new daily profile has no saved fields.
            return super().verify_config(current, default_config)

        key = AnomalyHunter.CONF_HUNTER_TARGET
        original = current.get(key)
        target = AnomalyHunter.migrate_target(original)
        if key in default_config and isinstance(target, str) and target in WORLDBOSS_ITEM.list_names():
            changed = super().verify_config({**current, key: target}, default_config)
            return changed or AnomalyHunter.should_migrate(original, target)

        # Keep the unrecognized choice editable, while still validating other fields.
        values, defaults = current.copy(), default_config.copy()
        values.pop(key, None)
        defaults.pop(key, None)
        changed = super().verify_config(values, defaults)
        if key in current or key in default_config:
            dict.__setitem__(self, key, original)
        return changed


class AnomalyHunter(BaseStaminaTask, BaseCombatTask):
    # --- 配置项键名 ---
    CONF_HUNTER_TARGET = "追猎目标"
    CONF_DAILY_BUDGET_LIMIT = "目标消耗为每日硬上限"
    CONF_KEEP_DUNGEON = "领奖失败时留在副本"

    # --- 追猎目标选项 ---
    TARGET_CHARGING_KNIGHT_SPARK_PLUG = "Charging Knight Spark Plug"
    TARGET_COLORFUL_TICKET_STUB = "Colorful Ticket Stub"

    LEGACY_TARGET_MAP = {
        "音霸魔王": "Water Moon Pick",
        "无首铁驭": TARGET_CHARGING_KNIGHT_SPARK_PLUG,
        "塞润尼缇": "Confessional Flower Seed",
        "黑之书": "A Page from Delusion's Shore",
        "海囚": "Tear of the Sea",
        "护巢残片": "Nest Guard Fragment",
        "囿巢鸟": "Nest Guard Fragment",
        "囿巢鳥": "Nest Guard Fragment",
        "Nestbound Bird": "Nest Guard Fragment",
        "Ave de nido": "Nest Guard Fragment",
        "巣囚鳥": "Nest Guard Fragment",
        "둥지새": "Nest Guard Fragment",
        "围巢鸟": "Nest Guard Fragment",
        "斑蝶": TARGET_COLORFUL_TICKET_STUB,
    }

    WALK_METHOD = {
        TARGET_CHARGING_KNIGHT_SPARK_PLUG: [["w", 0.5], ["w", "d"]],
        TARGET_COLORFUL_TICKET_STUB: [["s"]],
    }

    DEFAULT_TREASURE_FEATURES = [
        Labels.boss_treasure,
    ]
    BOSS_TREASURE_THRESHOLD = 0.7
    BOSS_TREASURE_ONCE_SEARCH_TIME = 2
    BOSS_TREASURE_WALK_TIMEOUT = 15

    TASK_COST = 60
    MAX_CONSECUTIVE_FAILURES = 3
    STOP_REASONS = frozenset({
        "hunter_treasure_navigation_failed_no_retry",
        "hunter_previous_attempt_requires_reconciliation",
        "hunter_stop_guard_unavailable",
        "hunter_budget_claim_unconfirmed_no_retry",
    })
    MAX_LIST_SCROLLS = 20
    SCROLL_STEP = 20
    SCROLL_SETTLE_TIME = 0.3
    MATCH_THRESHOLD = 0.8

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "异象追猎"
        self.description = "自动进行异象追猎任务"
        self.icon = task_icon("anomaly_hunt")
        self.group_name = "体力本"
        self.group_icon = task_icon("stam")
        self.setup_config(self)

    @classmethod
    def setup_config(cls, instance: "BaseNTETask", daily=False):
        """初始化异象追猎配置。"""
        if daily:
            instance.default_config[cls.CONF_DAILY_BUDGET_LIMIT] = False

        options = list(WORLDBOSS_ITEM.list_names())
        instance.default_config[cls.CONF_HUNTER_TARGET] = options[0] if options else ""
        instance.config_type[cls.CONF_HUNTER_TARGET] = {
            "type": "drop_down",
            "options": options,
        }
        if not daily:
            instance.add_claim_reward_count_config()
            instance.default_config[cls.CONF_KEEP_DUNGEON] = False
            instance.config_description[cls.CONF_KEEP_DUNGEON] = "领奖失败时停留在副本并通知"

    @classmethod
    def migrate_target(cls, target: str | None) -> str | None:
        replacement = cls.LEGACY_TARGET_MAP.get(target) if isinstance(target, str) else None
        if replacement is not None and replacement in WORLDBOSS_ITEM.list_names():
            return replacement
        return target

    @staticmethod
    def should_migrate(original, target):
        # Preserve the selected label on disk until the user edits the profile.
        return target != original and target != "Nest Guard Fragment"

    def load_config(self):
        self.config = HunterTargetConfig(
            self.__class__.__name__, self.default_config, validator=self.validate
        )

    def run(self):
        self.normalize_target(self.config.get(self.CONF_HUNTER_TARGET))
        super().run()
        exit_anomaly = True
        try:
            self.do_run()
        except _KeepRewardDungeonError:
            exit_anomaly = False
            raise
        except TaskDisabledException as error:
            if len(error.args) == 1 and isinstance(error.args[0], str) and error.args[0] in self.STOP_REASONS:
                exit_anomaly = not self.config.get(self.CONF_KEEP_DUNGEON)
                self.disable()
            raise
        finally:
            if exit_anomaly:
                self.exit_anomaly()

    def resolve_stamina_target(self) -> int | None:
        # Bounded continuations and existing daily profiles retain their per-hunter ceiling.
        if self.CONF_STAMINA_TARGET in self.config and (
            self.daily_stamina_config is None or self.config.get(self.CONF_DAILY_BUDGET_LIMIT) is True
        ):
            cap = self.config[self.CONF_STAMINA_TARGET]
            if type(cap) is not int or cap < 0:
                raise ValueError("invalid daily stamina budget")
            if self.daily_stamina_config is not None:
                cap = min(cap, self.daily_stamina_config[self.CONF_STAMINA_TARGET])
            return self._remaining_for_target({self.CONF_STAMINA_TARGET: cap})
        return super().resolve_stamina_target()

    def _plan_on_hunter_tab(self):
        return self.config.get(self.CONF_DAILY_BUDGET_LIMIT, False) or (
            self.daily_stamina_config is None and self.CONF_STAMINA_TARGET in self.config
        )

    def do_run(self) -> bool | None:
        self._assert_hunter_guard_clear()
        target = self.normalize_target(self.config.get(self.CONF_HUNTER_TARGET))
        self.info_set("追猎目标", target)
        self.log_info(f"开始异象追猎任务: {target}")

        self.ensure_main()
        stamina_target = self.resolve_stamina_target()
        if stamina_target == 0:
            return None

        hard_limit = self.config.get(self.CONF_DAILY_BUDGET_LIMIT, False)
        if type(hard_limit) is not bool:
            raise ValueError("daily stamina budget mode must be boolean")
        if self._plan_on_hunter_tab():
            self.open_hunter_page()
        else:
            self.ensure_main(check_exit=True)
            self.open_f1_domain()
        self.sleep(0.5)
        try:
            stamina_units = self.prepare_reward_count(stamina_target, self.TASK_COST, hard_limit=hard_limit)
        except CannotFindException:
            if self.daily_stamina_config is not None:
                raise
            self.log_warning("无法识别当前体力, 退出异象追猎任务", notify=True)
            return False
        if stamina_units == 0:
            self.log_warning("体力不足, 退出异象追猎任务", notify=True)
            return False

        self.info_set("计划次数", stamina_units)
        self._begin_hunter_guard(target, stamina_target, stamina_units)
        success_count = 0
        failed_count = 0
        consecutive_failures = 0
        attempt_count = 0
        while success_count < stamina_units:
            self._hunter_ordinal = success_count + 1
            attempt_count += 1
            self.info_set("当前目标", target)
            self.info_set("当前次数", f"{success_count + 1} / {stamina_units}")
            self.info_set("尝试次数", attempt_count)
            self.log_info(f"准备挑战异象追猎目标: {target}")

            self.start_hunter_attempt(target, reopen_page=attempt_count > 1)
            self.wait_in_team(settle_time=0.25)
            self.sleep(1)

            if self.do_combat_and_claim():
                success_count += 1
                consecutive_failures = 0
            else:
                if self.config.get(self.CONF_DAILY_BUDGET_LIMIT, False):
                    # A return other than True cannot prove no claim cost.
                    # Keep the existing durable hunter latch and stop once.
                    raise TaskDisabledException("hunter_budget_claim_unconfirmed_no_retry")
                failed_count += 1
                consecutive_failures += 1
                self.log_warning(
                    f"异象追猎连续失败 {consecutive_failures}/{self.MAX_CONSECUTIVE_FAILURES}"
                )

            self.exit_anomaly()

            if consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                self.log_warning("连续失败已达上限，将传送最近的电话亭传送点", notify=True)
                break

        self.log_info("异象追猎任务完成，尝试传送到最近的电话亭")
        self.sleep(0.5)
        self.click_nearest_map_teleport()
        self.sleep(0.5)
        self.ensure_main()
        self.log_warning(
            f"异象追猎执行结果: 成功次数: {success_count},"
            f"失败次数: {failed_count}，共计消耗体力: {success_count * self.TASK_COST}"
        )
        completed = success_count == stamina_units
        if completed:
            self._complete_hunter_guard()
        return completed

    def _hunter_guard_path(self):
        return Path(self.executor.config_folder) / "hunter-navigation-stop.json"

    def _assert_hunter_guard_clear(self):
        # An unfinished native attempt cannot be replayed from daily points.
        # Keep this latch across process restarts until explicitly reconciled.
        path = self._hunter_guard_path()
        if path.exists() or path.is_symlink():
            raise TaskDisabledException("hunter_previous_attempt_requires_reconciliation")

    def _begin_hunter_guard(self, target, stamina_target, planned_claims):
        self._hunter_guard = {
            "schemaVersion": 1,
            "attemptToken": uuid.uuid4().hex,
            "state": "running",
            "target": target,
            "staminaTarget": stamina_target,
            "plannedClaims": planned_claims,
            "startedAt": datetime.now(timezone.utc).isoformat(),
        }
        try:
            # Exclusive creation and fsync precede the first challenge. A
            # partial file also blocks replay, including a lost stop write.
            with self._hunter_guard_path().open("x", encoding="utf-8") as stream:
                json.dump(self._hunter_guard, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception as error:
            raise TaskDisabledException("hunter_stop_guard_unavailable") from error

    def _complete_hunter_guard(self):
        try:
            path = self._hunter_guard_path()
            if path.is_symlink() or json.loads(path.read_text(encoding="utf-8")) != self._hunter_guard:
                raise ValueError("native hunter guard changed")
            path.unlink()
        except Exception as error:
            raise TaskDisabledException("hunter_stop_guard_unavailable") from error

    def _stop_failed_treasure_navigation(self):
        # The already durable running latch is sufficient to forbid replay.
        # A diagnostic write failure must never turn this into a retry.
        temporary = None
        try:
            path = self._hunter_guard_path()
            if path.is_symlink() or json.loads(path.read_text(encoding="utf-8")) != self._hunter_guard:
                raise ValueError("native hunter guard changed")
            stopped = {
                **self._hunter_guard,
                "state": "navigation_failed",
                "failedOrdinal": self._hunter_ordinal,
                "reason": "hunter_treasure_navigation_failed_no_retry",
                "stoppedAt": datetime.now(timezone.utc).isoformat(),
            }
            temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(stopped, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except Exception:
            # Even an empty/partial original latch remains a replay barrier.
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            self.log_error("首次宝箱寻路失败, 停止任务并保留原生停止记录")
        finally:
            raise TaskDisabledException("hunter_treasure_navigation_failed_no_retry")

    def start_hunter_attempt(self, target: str, reopen_page=False):
        if reopen_page:
            self.open_hunter_page()
        elif not self._plan_on_hunter_tab():
            self._select_hunter_tab()
        self.travel_to_hunter_target(target)
        self.enter_hunter(target)

    def open_hunter_page(self):
        self.ensure_main(check_exit=True)
        self.log_info("打开F1面板并切换至异象追猎页签")
        self.open_f1_domain()
        self._select_hunter_tab()

    def _select_hunter_tab(self):
        self.operate_click(*self.pos.panels.f1.domain.hunter, after_sleep=1.5)

    def normalize_target(self, target: str | None) -> str:
        if target is None or target == "":
            raise ValueError("未设置追猎目标, 请先选择追猎素材")
        names = WORLDBOSS_ITEM.list_names()
        if not names:
            raise ValueError("没有可用的追猎素材, 请检查资源是否完整")
        target = self.migrate_target(target)
        if not isinstance(target, str) or target not in names:
            raise ValueError("未知追猎目标或素材缺失, 请检查追猎配置")
        return target

    def get_target_list_box(self) -> Box:
        """Keep icon matching within the worldboss material search region."""
        return self.pos.panels.f1.hunter.search_area.to_box()

    def scroll_target_list(self, box: Box, count: int) -> bool:
        """Return whether the list stopped moving, using the existing UI helper."""
        x, y = self.pos.panels.f1.hunter.scroll_area.to_box().center()
        return self.scroll_and_is_end(
            x,
            y,
            count,
            snap_box=box,
            check_box=box,
            after_sleep=self.SCROLL_SETTLE_TIME,
        )

    def reset_target_list(self, box: Box) -> None:
        """Start each search at the top, even after returning from another boss."""
        for _ in range(self.MAX_LIST_SCROLLS):
            if self.scroll_target_list(box, self.SCROLL_STEP):
                return
        raise CannotFindException("无法将追猎列表滚动到顶部")

    def find_hunter_target(self, target: str) -> Box:
        """Match before scrolling and check the last view too."""
        return self.find_domain_target(WORLDBOSS_ITEM, target, label="追猎")

    def travel_to_hunter_target(self, target: str):
        self.log_info(f"正在选择异象追猎目标并前往传送: {target}")
        match = self.find_hunter_target(target)
        _, y = match.center()
        x, _ = self.pos.panels.f1.hunter.goto
        self.operate_click(x, y / self.height, after_sleep=0.5)
        self.click_traval_button()
        self.wait_in_team_after_teleport(keep_phase_armed=True)

    def enter_hunter(self, target: str):
        try:
            # Finish OpenVINO compile before movement so it cannot race WGC/4K GPU.
            self.ensure_openvino_ready()
            self.sleep(3)
            self.walk_until_interac_or_combat(script=self.WALK_METHOD.get(target, ["w"]))
        except BaseException as e:
            self.disarm_post_teleport_watchdog(f"exception:{type(e).__name__}")
            raise
        if self.is_in_team() and self.find_interac():
            self.wait_until(
                lambda: not self.is_in_team(),
                pre_action=lambda: self.send_interac(handle_claim=False),
                time_out=5,
                raise_if_not_found=False,
            )

    def walk_until_interac_or_combat(
        self, script=[["w"]], time_out=10, run=False, raise_if_not_found=False
    ):
        def cond():
            if self.is_game_app_hang():
                from ok import TaskDisabledException

                raise TaskDisabledException(
                    f"FAIL_CLOSED game_app_hang during hunt: {self.game_window_title()}"
                )
            age = self.capture_frame_age_seconds()
            if age is not None and age > 5.0:
                from ok import TaskDisabledException

                raise TaskDisabledException(
                    f"FAIL_CLOSED hunt_no_frames age={age:.1f}s"
                )
            if not self.is_hwnd_present_and_visible():
                from ok import TaskDisabledException

                raise TaskDisabledException("FAIL_CLOSED hwnd_not_visible during hunt")
            return self.find_interac() or self.in_combat()

        # hang1048: post-teleport phase WD (armed in wait_in_team_after_teleport)
        # stays armed until interac/combat is confirmed here; closed on any exit.
        reason = "exception"
        try:
            if cond():
                reason = "interac_or_combat_confirmed"
                return True
            ready, gate_reason = self.ensure_capture_ready_for_walk()
            if not ready:
                self.log_warning(
                    f"walk gated fail-closed before key-down: {gate_reason}",
                    notify=True,
                )
                reason = f"walk_gate:{gate_reason}"
                if "hang" in gate_reason:
                    from ok import TaskDisabledException

                    raise TaskDisabledException(f"FAIL_CLOSED {gate_reason}")
                return False
            ret = self._walk_until_interac_or_combat_body(
                cond, script, time_out, run, raise_if_not_found
            )
            reason = "interac_or_combat_confirmed" if ret else "walk_timeout"
            return ret
        finally:
            self.disarm_post_teleport_watchdog(reason)

    def _walk_until_interac_or_combat_body(
        self, cond, script, time_out, run, raise_if_not_found
    ):
        direction = script[-1]
        ret = False
        try:
            self.middle_click(after_sleep=0.2)
            for step in script[:-1]:
                key = step[0]
                down_time = step[1]
                if isinstance(key, str) and isinstance(down_time, float):
                    self.send_key(key, down_time=down_time)
                    self.sleep(0.1)
            for key in direction:
                self.send_key_down(key)
            if run:
                self.sleep(0.1)
                self.send_key("lshift")
            ret = bool(
                self.wait_until(
                    cond,
                    time_out=time_out,
                    raise_if_not_found=raise_if_not_found,
                )
            )
        finally:
            for key in direction:
                self.send_key_up(key)
        return ret

    def find_boss_treasure(self):
        for feature_name in self.DEFAULT_TREASURE_FEATURES:
            mat = self.get_feature_by_name(feature_name).mat
            mat = cv2.cvtColor(mat, cv2.COLOR_BGR2GRAY)
            mat_h, mat_w = mat.shape[:2]
            start_scale = 1.0
            template = mat
            for scale in np.arange(start_scale, 0.8, -0.1):
                if scale < start_scale:
                    template = cv2.resize(
                        mat,
                        (int(mat_w * scale), int(mat_h * scale)),
                        interpolation=cv2.INTER_NEAREST,
                    )
                if result := self.find_one(
                    feature_name=feature_name,
                    template=template,
                    box=self.pos.screen.main_viewport.to_box(),
                    threshold=self.BOSS_TREASURE_THRESHOLD,
                    frame_processor=lambda frame: cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY),
                ):
                    return result

    def rotate_and_find_treasure(self):
        def find():
            interacs = self.find_interac()
            return interacs[0] if interacs else self.find_boss_treasure()

        return self.rotate_and_find(find, self.is_boss)

    def walk_to_boss_treasure(self):
        if self.find_interac():
            return True
        if self.rotate_and_find_treasure():
            self.log_warning("前往BOSS宝箱中")
            if self.walk_to_box(
                self.find_boss_treasure,
                time_out=self.BOSS_TREASURE_WALK_TIMEOUT,
                end_condition=self.find_interac,
                y_offset=0.1,
                x_threshold=0.15,
            ):
                return True
            self.log_warning("前往BOSS宝箱超时, 判定为失败")
        return False

    def is_claim_btn_ready(self):
        return self.find_confirm(
            box=self.pos.screen.main_viewport.to_box(),
            threshold=0.7,
        )

    def exit_reward_interaction(self):
        self.send_key("esc")
        self.sleep(1)
        self.operate_click(0.609, 0.659, after_sleep=2)

    def _restore_heading(self, initial_angle: float | None) -> None:
        if initial_angle is None:
            return
        for remaining in range(3, -1, -1):
            current_angle = self.world_angle()
            delta = (
                self._normalize_angle(initial_angle - current_angle)
                if current_angle is not None
                else None
            )
            if delta is not None and abs(delta) <= 45:
                return
            if not remaining:
                break
            if delta is None:
                self.sleep(0.2)
            else:
                key = "s" if abs(delta) > 135 else ("a" if delta > 0 else "d")
                self.send_key(key)
                self.sleep(0.3)
                self.middle_click()
                self.sleep(0.75)
            self.next_frame()
        self.log_warning("未能确认朝向恢复, 继续战斗流程")

    def do_combat_and_claim(self):
        self.log_info("战斗前检查是否有上次未领取的BOSS宝箱")
        initial_angle = self.world_angle()
        if self.rotate_and_find_treasure():
            self.log_info("发现BOSS宝箱, 跳过战斗")
        else:
            self.log_info("未发现BOSS宝箱, 调用战斗模块")
            self._restore_heading(initial_angle)
            if self.walk_until_combat(run=True, delay=1):
                if self.combat_once(retarget_turn=False) is TeamSurvivalStatus.WIPED:
                    self.log_warning("检测到团灭")
                    self.operate_click(0.5008, 0.7757)
                    self.wait_in_team(time_out=60)
                    return False
            else:
                return False

        self.log_info("调用领取BOSS宝箱模块")

        if not self.walk_to_boss_treasure():
            self._stop_failed_treasure_navigation()

        self.log_info("正在领取交互中")

        if self.wait_until(
            self.is_claim_btn_ready,
            pre_action=lambda: self.send_interac(handle_claim=False),
            raise_if_not_found=False,
            time_out=5,
        ):
            self.log_info("发现奖励领取页面，领取奖励")
            if self.wait_until(
                self.is_in_team,
                pre_action=self._click_hunter_reward,
                time_out=12,
            ):
                return True
        return self._handle_claim_failure()

    def _handle_claim_failure(self):
        if not self.config.get(self.CONF_KEEP_DUNGEON):
            return
        raise _KeepRewardDungeonError("领奖失败已留在当前副本, 请确认并手动领取")

    def _click_hunter_reward(self):
        self._before_hunter_reward()
        self.operate_click(0.609, 0.659, after_sleep=2)

    def _before_hunter_reward(self):
        """Optional bounded-continuation guard; ordinary hunter behavior is unchanged."""
        pass
