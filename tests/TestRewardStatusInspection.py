import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
from ok import TaskDisabledException, FinishedException
from src.tasks.daily.DailyClaimTask import DailyClaimTask
from src.tasks.daily.RewardStatusInspection import RewardStatusInspectionMixin, SETTING


class TestRewardStatusInspection(unittest.TestCase):
    def task(self):
        task = object.__new__(DailyClaimTask)
        task.config = {SETTING: True}
        for name in ("ensure_main", "openESCpanel", "open_mail_panel", "openF2panel", "sleep",
                     "operate_click", "log_info", "log_warning", "log_error"):
            setattr(task, name, Mock())
        task.is_in_team = Mock(return_value=True)
        task.pos = Mock()
        task.pos.panels.f2.mission = (0.1, 0.2)
        task.wait_panel = Mock(return_value=True)
        task.open_activity_panel = Mock(return_value=True)
        task.inspect_reward_page = Mock()
        return task

    def test_mail_claim_once_then_readonly_identity_and_page(self):
        task = self.task()
        self.assertIs(task.claim_mail(), True)
        self.assertEqual([c.args for c in task.operate_click.call_args_list], [(0.1289, 0.9299)])
        self.assertEqual([c.args for c in task.inspect_reward_page.call_args_list], [
            ("claim-mail", "account-before"), ("claim-mail", "mail"), ("claim-mail", "account-after")])

    def test_period_claim_clicks_unchanged_and_inspection_only_selects_tabs(self):
        task = self.task()
        task.retry_on_action = lambda action, recovery: action()
        self.assertIs(task.claim_battle_pass_rewards(), True)
        self.assertEqual([c.args for c in task.operate_click.call_args_list], [
            (0.1, 0.2), (0.8777, 0.8187), (0.0570, 0.2333), (0.6934, 0.8229),
            (0.1, 0.2), (0.0570, 0.2333)])
        self.assertEqual([c.args[1] for c in task.inspect_reward_page.call_args_list],
                         ["account-before", "cycle-missions", "cycle-rewards-visible", "account-after"])

    def test_false_remains_false_when_observation_has_no_proof(self):
        task = self.task()
        task.open_activity_panel.return_value = False
        self.assertIs(task.claim_activity_rewards(), False)
        task.operate_click.assert_not_called()

    def test_observation_io_failure_does_not_repeat_claim(self):
        task = self.task()
        task.inspect_reward_page.side_effect = OSError("fixture")
        self.assertIs(task.claim_mail(), True)
        self.assertEqual(task.operate_click.call_count, 1)
        self.assertEqual(task.inspect_reward_page.call_count, 3)

    def test_official_error_never_advances_to_post_claim_or_next_operation(self):
        task = self.task()
        failure = RuntimeError("official")
        task.operate_click.side_effect = failure
        with self.assertRaises(RuntimeError) as raised:
            task.claim_mail()
        self.assertIs(raised.exception, failure)
        self.assertEqual(task.inspect_reward_page.call_count, 1)

    def test_cancellation_does_not_navigate_or_claim_after_signal(self):
        for kind in (TaskDisabledException, FinishedException):
            task = self.task()
            task.inspect_reward_page.side_effect = kind()
            with self.assertRaises(kind):
                task.claim_mail()
            task.operate_click.assert_not_called()
            self.assertEqual(task.ensure_main.call_count, 1)

    def test_disabled_observation_preserves_original_mail_path(self):
        task = self.task()
        task.config[SETTING] = False
        self.assertIs(task.claim_mail(), True)
        task.inspect_reward_page.assert_not_called()
        task.ensure_main.assert_called_once()

    def test_export_is_exact_input_and_one_fresh_frame(self):
        task = object.__new__(RewardStatusInspectionMixin)
        frame = np.arange(96 * 128 * 3, dtype=np.uint8).reshape((96, 128, 3))
        task.next_frame = Mock(return_value=frame)
        task.ocr = Mock(return_value=[])
        with tempfile.TemporaryDirectory() as folder, patch("src.config.config", {"screenshots_folder": folder}):
            result = task.inspect_reward_page("claim-mail", "mail")
            saved = cv2.imread(result["imagePath"])
            self.assertTrue(np.array_equal(saved, task.ocr.call_args.kwargs["frame"]))
            self.assertTrue(np.array_equal(saved, frame))
            self.assertEqual(result["imageSize"], [128, 96])
            self.assertEqual(set(result), {"operation", "page", "imagePath", "imageSize", "observedAt"})
        task.next_frame.assert_called_once()
        task.ocr.assert_called_once()

    def test_failed_ocr_has_no_exported_success_frame(self):
        task = object.__new__(RewardStatusInspectionMixin)
        task.next_frame = Mock(return_value=np.zeros((96, 128, 3), np.uint8))
        task.ocr = Mock(side_effect=RuntimeError("ocr"))
        with tempfile.TemporaryDirectory() as folder, patch("src.config.config", {"screenshots_folder": folder}):
            with self.assertRaises(RuntimeError):
                task.inspect_reward_page("claim-mail", "mail")
            self.assertEqual(list(Path(folder).rglob("*.png")), [])

    def test_readonly_routine_never_calls_claim_methods(self):
        task = self.task()
        task.config.update({task.CONF_INSPECT_ONLY: True, task.CONF_CLAIM_MAIL: True,
                            task.CONF_CLAIM_ACTIVITY: True, task.CONF_CLAIM_BATTLE_PASS: False})
        for name in ("claim_mail", "claim_activity_rewards", "claim_battle_pass_rewards"):
            setattr(task, name, Mock(side_effect=AssertionError("claim entered")))
        task.inspect_mail_status = Mock(return_value=True)
        task.inspect_activity_status = Mock(return_value=True)
        task.inspect_cycle_status = Mock(side_effect=AssertionError("unselected inspection"))
        self.assertTrue(task.do_run())
        task.inspect_mail_status.assert_called_once()
        task.inspect_activity_status.assert_called_once()
        task.inspect_cycle_status.assert_not_called()

    def test_readonly_cycle_only_selects_existing_tabs(self):
        task = self.task()
        self.assertIs(task.inspect_cycle_status(), True)
        self.assertEqual([call.args for call in task.operate_click.call_args_list], [(0.1, 0.2), (0.0570, 0.2333)])
        self.assertEqual([call.args[1] for call in task.inspect_reward_page.call_args_list],
                         ["account-before", "cycle-missions", "cycle-rewards-visible", "account-after"])

    def test_readonly_missing_page_is_false(self):
        task = self.task()
        task.open_activity_panel.return_value = False
        self.assertIs(task.inspect_activity_status(), False)
        task.operate_click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
