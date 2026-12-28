import unittest
from unittest.mock import Mock

from src.Labels import Labels
from src.tasks.daily.DailyClaimTask import ACTIVITY_REWARD_TIERS, DailyClaimTask


class TestDailyClaim(unittest.TestCase):
    def task(self, missions, rewards, *, panels=None, claimed=()):
        task = object.__new__(DailyClaimTask)
        task.is_in_team = Mock(return_value=True)
        task.ensure_main = Mock()
        task.log_info = Mock()
        task.log_error = Mock()
        task.log_warning = Mock()
        task.ocr_daily_activity = Mock()
        task.logger = Mock()
        task.info = {}
        task.open_activity_panel = Mock(return_value=True)
        task.box_of_screen = Mock(return_value=object())
        detections = {
            Labels.f1_activity_mission: iter(missions),
        }
        if panels is not None:
            detections[Labels.f1_activity_panel] = iter(panels)

        def find_one(label, **_):
            if label == Labels.f1_activity_panel and panels is None:
                return True
            return next(detections[label], None)

        task.find_one = Mock(side_effect=find_one)
        claim_frames = iter(claimed)
        task.claimed_activity_reward_tiers = Mock(side_effect=lambda: next(claim_frames, ()))
        reward_frames = iter(rewards)
        task.get_activity_reward_box = Mock(side_effect=lambda: next(reward_frames, None))
        task.operate_click = Mock()
        task.operate = Mock()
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
            [first, second, None], [reward100, reward80, reward60, None], claimed=[ACTIVITY_REWARD_TIERS]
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

    def test_waits_for_reward_bar_then_requires_a_claimed_marker(self):
        reward = object()
        task = self.task([None], [None, reward, None, None], claimed=[(), (), ACTIVITY_REWARD_TIERS])
        self.assertTrue(task.claim_activity_rewards())
        task.operate_click.assert_called_once_with(reward, interval=2)

    def test_rechecks_reward_panel_before_every_target(self):
        first, second = object(), object()
        task = self.task(
            [None], [first, second, None], panels=[True, True, False, True, True],
            claimed=[ACTIVITY_REWARD_TIERS],
        )
        self.assertTrue(task.claim_activity_rewards())
        panels = [call for call in task.find_one.call_args_list if call.args[0] == Labels.f1_activity_panel]
        self.assertEqual([call.kwargs.get("threshold", 0) for call in panels], [0, 0.85, 0.85, 0.85, 0.85])
        self.assertEqual(task.get_activity_reward_box.call_count, 3)
        self.assertEqual([call.args[0] for call in task.operate_click.call_args_list], [first, second])
        self.assertEqual([call.kwargs["interval"] for call in task.operate_click.call_args_list], [2, 2])

    def test_reward_panel_lost_after_click_ignores_same_position(self):
        reward = object()
        task = self.task([None], [reward] * 6, panels=[True, True] + [False] * 5)
        self.assertFalse(task.claim_activity_rewards())
        task.operate_click.assert_called_once_with(reward, interval=2)
        task.get_activity_reward_box.assert_called_once()
        task.claimed_activity_reward_tiers.assert_not_called()

    def test_off_panel_frame_never_clicks_a_bright_rectangle(self):
        task = self.task([None], [object()], panels=[False] * 6)
        self.assertFalse(task.claim_activity_rewards())
        task.get_activity_reward_box.assert_not_called()
        task.operate_click.assert_not_called()

    def test_reward_box_disappearance_alone_does_not_complete(self):
        reward = object()
        task = self.task([None], [reward, reward])
        self.assertFalse(task.claim_activity_rewards())
        self.assertGreaterEqual(task.operate_click.call_count, 1)

    def test_unavailable_reward_bar_preserves_failure(self):
        task = self.task([None], [None])
        self.assertFalse(task.claim_activity_rewards())
        task.claimed_activity_reward_tiers.assert_called()
        task.operate_click.assert_not_called()

    def test_already_claimed_activity_uses_marker_without_clicking(self):
        task = self.task([None], [None], claimed=[ACTIVITY_REWARD_TIERS])
        self.assertTrue(task.claim_activity_rewards())
        task.claimed_activity_reward_tiers.assert_called()
        task.operate_click.assert_not_called()
        task.log_error.assert_not_called()

    def test_only_20_claimed_does_not_complete_daily_reward(self):
        task = self.task([None], [None], claimed=[(20,)] * 6)
        self.assertFalse(task.claim_activity_rewards())
        task.operate_click.assert_not_called()

    def test_cancel_propagates_without_claiming_another_target(self):
        task = self.task([object(), object()], [])
        task.operate_click.side_effect = RuntimeError("cancelled")
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            task.claim_activity_rewards()
        self.assertEqual(task.operate_click.call_count, 1)
        task.get_activity_reward_box.assert_not_called()

    def test_unavailable_or_unconfirmed_activity_keeps_other_claims(self):
        for result in (None, False):
            with self.subTest(result=result):
                task = self.task([], [])
                task.config = {}
                task.claim_mail = Mock(return_value=True)
                task.claim_activity_rewards = Mock(return_value=result)
                task.claim_battle_pass_rewards = Mock(return_value=True)
                self.assertIs(task.do_run(), False)
                task.claim_mail.assert_called_once_with()
                task.claim_activity_rewards.assert_called_once_with()
                task.claim_battle_pass_rewards.assert_called_once_with()

    def test_no_selected_reward_is_not_a_receipt(self):
        task = self.task([], [])
        task.config = {
            task.CONF_CLAIM_MAIL: False,
            task.CONF_CLAIM_ACTIVITY: False,
            task.CONF_CLAIM_BATTLE_PASS: False,
        }
        self.assertIs(task.do_run(), False)
        task.ensure_main.assert_not_called()

    def test_activity_timeout_with_incomplete_tiers_is_explicitly_unconfirmed(self):
        task = self.task([None], [], claimed=[(20, 40, 60, 80)] * 6)
        self.assertIs(task.claim_activity_rewards(), False)
        task.operate_click.assert_not_called()

    def test_unavailable_panel_does_not_mark_the_batch_complete(self):
        task = self.task([], [])
        task.config = {}
        task.claim_mail = Mock(return_value=True)
        task.open_activity_panel.return_value = False
        task.claim_battle_pass_rewards = Mock(return_value=True)
        self.assertIs(task.do_run(), False)
        task.claim_battle_pass_rewards.assert_called_once_with()
        task.operate_click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
