import unittest
from unittest.mock import Mock

from src.Labels import Labels
from src.tasks.daily.DailyClaimTask import DailyClaimTask


class TestDailyClaim(unittest.TestCase):
    def task(self, missions, rewards):
        task = object.__new__(DailyClaimTask)
        task.is_in_team = Mock(return_value=True)
        task.ensure_main = Mock()
        task.log_info = Mock()
        task.log_error = Mock()
        task.open_activity_panel = Mock(return_value=True)
        task.box_of_screen = Mock(return_value=object())
        task.find_one = Mock(side_effect=missions)
        task.get_activity_reward_box = Mock(side_effect=rewards)
        task.operate_click = Mock()
        task.sleep = Mock()

        def wait_until(condition, time_out):
            for _ in range(6):
                if condition():
                    return True
            return False

        task.wait_until = Mock(side_effect=wait_until)
        return task

    def test_multiple_completed_missions_and_changing_reward_targets(self):
        first, second, reward60, reward80, reward100 = [object() for _ in range(5)]
        task = self.task(
            [first, second, None], [reward100, reward100, reward80, reward60, None]
        )
        self.assertTrue(task.claim_activity_rewards())
        self.assertEqual(
            [call.args[0] for call in task.operate_click.call_args_list],
            [first, second, reward100, reward80, reward60],
        )

    def test_failed_panel_never_claims_or_reads_stale_targets(self):
        task = self.task([], [])
        task.open_activity_panel.return_value = False
        self.assertFalse(task.claim_activity_rewards())
        task.find_one.assert_not_called()
        task.get_activity_reward_box.assert_not_called()
        task.operate_click.assert_not_called()

    def test_stuck_mission_does_not_advance_to_reward_bar(self):
        task = self.task([object()] * 6, [])
        self.assertFalse(task.claim_activity_rewards())
        task.get_activity_reward_box.assert_not_called()

    def test_stuck_reward_target_does_not_report_success(self):
        task = self.task([None], [object()] * 7)
        self.assertFalse(task.claim_activity_rewards())

    def test_unavailable_reward_bar_preserves_failure(self):
        task = self.task([None, None], [None])
        self.assertFalse(task.claim_activity_rewards())
        task.find_one.assert_called_with(Labels.f1_activity_claimed, box=Labels.box_f1_activity_reward)
        task.operate_click.assert_not_called()

    def test_already_claimed_activity_uses_marker_without_clicking(self):
        task = self.task([None, object()], [None])
        self.assertTrue(task.claim_activity_rewards())
        task.find_one.assert_called_with(Labels.f1_activity_claimed, box=Labels.box_f1_activity_reward)
        task.operate_click.assert_not_called()
        task.log_error.assert_not_called()

    def test_cancel_propagates_without_claiming_another_target(self):
        task = self.task([object(), object()], [])
        task.operate_click.side_effect = RuntimeError("cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            task.claim_activity_rewards()
        self.assertEqual(task.operate_click.call_count, 1)
        task.get_activity_reward_box.assert_not_called()


if __name__ == "__main__":
    unittest.main()
