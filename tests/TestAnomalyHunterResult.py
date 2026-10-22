import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from src.tasks.AnomalyHunter import AnomalyHunter


class TestAnomalyHunterResult(unittest.TestCase):
    def hunter(self, outcomes, stamina=240):
        task = object.__new__(AnomalyHunter)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        task._hunter_guard_path = lambda: Path(temporary.name) / "hunter-navigation-stop.json"
        task.config = {
            AnomalyHunter.CONF_STAMINA_TARGET: 200,
            AnomalyHunter.CONF_CLAIM_REWARD_COUNT: 0,
        }
        for name in (
            "info_set", "log_info", "log_warning", "open_hunter_page", "start_hunter_attempt",
            "wait_in_team", "exit_anomaly", "sleep", "click_nearest_map_teleport", "ensure_main",
        ):
            setattr(task, name, Mock())
        task.normalize_target = Mock(return_value=AnomalyHunter.TARGET_SOUND_KING)
        task.get_target_idx = Mock(return_value=0)
        task.get_stamina = Mock(return_value=stamina)
        task.resolve_stamina_target = Mock(return_value=200)
        task.do_combat_and_claim = Mock(side_effect=outcomes)
        return task

    def test_partial_claims_do_not_complete_the_daily_hunter(self):
        task = self.hunter([True, False, True, False, False, False])
        self.assertFalse(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count, 6)
        task.ensure_main.assert_called()

    def test_zero_claims_do_not_complete_the_daily_hunter(self):
        task = self.hunter([False, False, False])
        self.assertFalse(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count, 3)

    def test_all_planned_claims_complete_after_recoverable_failure(self):
        task = self.hunter([True, False, True, True, True])
        self.assertTrue(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count, 5)

    def test_available_stamina_limits_the_plan(self):
        task = self.hunter([True, True], stamina=120)
        self.assertTrue(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count, 2)

    def test_insufficient_stamina_does_not_enter_combat(self):
        task = self.hunter([], stamina=59)
        self.assertFalse(task.do_run())
        task.do_combat_and_claim.assert_not_called()

    def test_completed_daily_stamina_skips_without_travel_or_claims(self):
        task = self.hunter([])
        task.resolve_stamina_target.return_value = 0
        self.assertIsNone(task.do_run())
        task.open_hunter_page.assert_not_called()
        task.do_combat_and_claim.assert_not_called()


if __name__ == "__main__":
    unittest.main()
