import unittest
from unittest.mock import Mock

from src.tasks.onetime.AnomalyHunter import AnomalyHunter


class TestHunterReadyInteraction(unittest.TestCase):
    def task(self, interaction=False):
        task = object.__new__(AnomalyHunter)
        task.find_interac = Mock(return_value=interaction)
        task.rotate_and_find_treasure = Mock(return_value=False)
        task.walk_to_box = Mock(return_value=False)
        task.log_warning = Mock()
        return task

    def test_ready_reward_interaction_does_not_move_away_searching_marker(self):
        task = self.task(interaction=True)
        self.assertTrue(task.walk_to_boss_treasure())
        task.rotate_and_find_treasure.assert_not_called()
        task.walk_to_box.assert_not_called()

    def test_world_without_interaction_keeps_existing_marker_search(self):
        task = self.task()
        self.assertFalse(task.walk_to_boss_treasure())
        task.rotate_and_find_treasure.assert_called_once()
        task.walk_to_box.assert_not_called()

    def test_distant_marker_still_requires_successful_interaction_approach(self):
        task = self.task()
        task.rotate_and_find_treasure.return_value = object()
        self.assertFalse(task.walk_to_boss_treasure())
        self.assertEqual(task.walk_to_box.call_count, 1)
        self.assertIs(task.walk_to_box.call_args.kwargs['end_condition'], task.find_interac)


if __name__ == '__main__':
    unittest.main()
