import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ok import TaskDisabledException

from src.tasks.onetime.AnomalyHunter import AnomalyHunter
from src.tasks.daily.DailyRoutineTask import DailyRoutineTask


class TestHunterNavigationStop(unittest.TestCase):
    def hunter(self, failed_ordinal=1):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        task = object.__new__(AnomalyHunter)
        task._executor = SimpleNamespace(config_folder=temporary.name)
        task.config = {"目标消耗体力": 200, "追猎目标": "无首铁驭", "领取奖励次数": 0}
        for name in ("info_set", "log_info", "log_warning", "log_error", "ensure_main",
                     "open_hunter_page", "start_hunter_attempt", "wait_in_team",
                     "exit_anomaly", "sleep", "click_nearest_map_teleport", "send_interac"):
            setattr(task, name, Mock())
        task.resolve_stamina_target = Mock(return_value=200)
        task.get_stamina = Mock(return_value=240)
        task.check_mini_map_arrow = Mock(return_value=[])
        task.rotate_and_find_treasure = Mock(return_value=True)
        task.find_interac = Mock(side_effect=lambda: task.start_hunter_attempt.call_count < failed_ordinal)
        task.walk_to_box = Mock(return_value=False)
        task.is_claim_btn_ready = Mock(return_value=True)
        task.is_in_team = Mock(return_value=True)
        task.operate_click = Mock()

        def wait_until(condition, pre_action=None, **kwargs):
            if pre_action:
                pre_action()
            return condition()

        task.wait_until = wait_until
        return task

    def test_missing_treasure_restores_heading_before_combat_approach(self):
        task = self.hunter()
        task.check_mini_map_arrow.side_effect = [[{"angle": 10}], [{"angle": 100}], [{"angle": 10}]]
        task.rotate_and_find_treasure.return_value = False
        task.send_key = Mock()
        task.middle_click = Mock()
        task.next_frame = Mock()
        task.walk_until_combat = Mock(return_value=False)

        self.assertFalse(task.do_combat_and_claim())
        task.send_key.assert_called_once_with("d")
        task.middle_click.assert_called_once()
        task.walk_until_combat.assert_called_once()
        task.operate_click.assert_not_called()

    def test_first_navigation_failure_stops_without_exit_teleport_or_claim(self):
        task = self.hunter()
        with self.assertRaisesRegex(TaskDisabledException, "hunter_treasure_navigation_failed_no_retry"):
            task.do_run()
        self.assertEqual(task.start_hunter_attempt.call_count, 1)
        self.assertEqual(task.walk_to_box.call_count, 1)
        task.exit_anomaly.assert_not_called()
        task.click_nearest_map_teleport.assert_not_called()
        task.operate_click.assert_not_called()
        stop = json.loads(task._hunter_guard_path().read_text(encoding="utf-8"))
        self.assertEqual((stop["state"], stop["plannedClaims"], stop["failedOrdinal"]),
                         ("navigation_failed", 4, 1))
        routine = object.__new__(DailyRoutineTask)
        routine._executor = SimpleNamespace(onetime_tasks=[])
        routine._plugin_configs_checked = True
        marker = TaskDisabledException("hunter_treasure_navigation_failed_no_retry")
        routine.single_task_request = None
        routine.task_status = {}
        # Inject at the task boundary so the real do_run stop handler is exercised.
        from threading import Lock

        routine.scene = Mock()
        routine.monthly_card_config = {"Monthly Card Time": 5}
        routine.screenshot = Mock()
        routine._record_lock = Lock()
        routine._record = Mock()
        routine.normalize_items = Mock(return_value=[
            {"id": "daily_anomaly_hunter", "enabled": True},
            {"id": "daily_claim", "enabled": True},
        ])
        routine.task_for_id = Mock(return_value=SimpleNamespace(enabled=False, running=False))
        routine._results_for_day = Mock(return_value={})
        routine.log_info = Mock()
        routine._run_routine_task = Mock(side_effect=marker)
        routine.disable = Mock()
        with patch.object(DailyRoutineTask.__bases__[0], "run", return_value=None):
            with self.assertRaises(TaskDisabledException) as caught:
                routine.run()
        self.assertIs(caught.exception, marker)
        routine.disable.assert_called_once()
        routine._run_routine_task.assert_called_once()
        self.assertEqual(routine._run_routine_task.call_args.args[0], "daily_anomaly_hunter")
        routine._record.save_file.assert_not_called()

    def test_failed_fourth_does_not_retry_or_count_as_four_claims(self):
        task = self.hunter(failed_ordinal=4)
        with self.assertRaisesRegex(TaskDisabledException, "hunter_treasure_navigation_failed_no_retry"):
            task.do_run()
        self.assertEqual(task.start_hunter_attempt.call_count, 4)
        self.assertEqual(task.operate_click.call_count, 3)
        self.assertEqual(task.exit_anomaly.call_count, 3)
        task.click_nearest_map_teleport.assert_not_called()
        self.assertEqual(json.loads(task._hunter_guard_path().read_text())["failedOrdinal"], 4)

    def test_restart_with_daily_180_still_stops_before_any_navigation(self):
        task = self.hunter()
        task._begin_hunter_guard("无首铁驭", 200, 4)
        task.resolve_stamina_target.return_value = 0
        with self.assertRaisesRegex(TaskDisabledException, "hunter_previous_attempt_requires_reconciliation"):
            task.do_run()
        task.ensure_main.assert_not_called()
        task.resolve_stamina_target.assert_not_called()
        task.start_hunter_attempt.assert_not_called()

    def test_partial_guard_blocks_restart(self):
        task = self.hunter()
        task._hunter_guard_path().write_bytes(b"{")
        with self.assertRaisesRegex(TaskDisabledException, "hunter_previous_attempt_requires_reconciliation"):
            task.do_run()
        task.ensure_main.assert_not_called()

    def test_guard_write_failure_stops_before_first_challenge(self):
        task = self.hunter()
        with patch("os.fsync", side_effect=OSError("disk failed")):
            with self.assertRaisesRegex(TaskDisabledException, "hunter_stop_guard_unavailable"):
                task.do_run()
        task.start_hunter_attempt.assert_not_called()
        self.assertTrue(task._hunter_guard_path().exists())

    def test_stop_write_failure_keeps_running_latch_and_does_not_retry(self):
        task = self.hunter()
        with patch("os.replace", side_effect=OSError("disk failed")):
            with self.assertRaisesRegex(TaskDisabledException, "hunter_treasure_navigation_failed_no_retry"):
                task.do_run()
        self.assertEqual(task.start_hunter_attempt.call_count, 1)
        self.assertEqual(json.loads(task._hunter_guard_path().read_text())["state"], "running")
        with self.assertRaisesRegex(TaskDisabledException, "hunter_previous_attempt_requires_reconciliation"):
            task.do_run()
        self.assertEqual(task.start_hunter_attempt.call_count, 1)

    def test_complete_four_claims_releases_only_own_guard(self):
        task = self.hunter(failed_ordinal=5)
        self.assertTrue(task.do_run())
        self.assertEqual(task.operate_click.call_count, 4)
        self.assertFalse(task._hunter_guard_path().exists())

    def test_changed_guard_is_not_deleted(self):
        task = self.hunter()
        task._begin_hunter_guard("无首铁驭", 200, 4)
        other = {"attemptToken": "another"}
        task._hunter_guard_path().write_text(json.dumps(other), encoding="utf-8")
        with self.assertRaisesRegex(TaskDisabledException, "hunter_stop_guard_unavailable"):
            task._complete_hunter_guard()
        self.assertEqual(json.loads(task._hunter_guard_path().read_text()), other)


if __name__ == "__main__":
    unittest.main()
