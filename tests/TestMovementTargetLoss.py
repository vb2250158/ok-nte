import unittest
from unittest.mock import Mock, patch

from src.tasks.mixin.MovementMixin import MovementMixin


class TestMovementTargetLoss(unittest.TestCase):
    def walker(self, targets, directions=None):
        task = object.__new__(MovementMixin)
        clock = {"now": 0.0}
        held = set()
        observed_keys = []

        def next_frame():
            clock["now"] += 0.25
            if clock["now"] > 12:
                raise RuntimeError("navigation exceeded its deadline")
            observed_keys.append(set(held))

        task.next_frame = Mock(side_effect=next_frame)
        task.send_key_down = Mock(side_effect=held.add)
        task.send_key_up = Mock(side_effect=held.discard)
        task.send_key = Mock()
        task.sleep = Mock(side_effect=lambda seconds: clock.__setitem__("now", clock["now"] + seconds))
        task.middle_click = Mock()
        task.log_info = Mock()
        task._calc_walk_direction = Mock(side_effect=directions, return_value=("d", False))
        probe = Mock(side_effect=targets)
        return task, probe, clock, held, observed_keys

    def test_target_loss_releases_movement_before_next_frame(self):
        task, probe, clock, held, observed_keys = self.walker([object(), None, None, None])
        with patch("src.tasks.mixin.MovementMixin.time.time", side_effect=lambda: clock["now"]), patch("src.tasks.mixin.MovementMixin.time.monotonic", side_effect=lambda: clock["now"]):
            self.assertFalse(task._walk_to_box_loop(probe, time_out=1, end_condition=lambda: False))
        self.assertFalse(observed_keys[2], "stale target must not hold movement into another frame")
        self.assertFalse(held)

    def test_camera_recovery_does_not_extend_the_navigation_deadline(self):
        task, probe, clock, held, _ = self.walker([object()] * 50, [(key, False) for key in ("a", "d") * 25])
        with patch("src.tasks.mixin.MovementMixin.time.time", side_effect=lambda: clock["now"]), patch("src.tasks.mixin.MovementMixin.time.monotonic", side_effect=lambda: clock["now"]):
            self.assertFalse(task._walk_to_box_loop(probe, time_out=2, end_condition=lambda: False))
        self.assertLessEqual(clock["now"], 2.01)
        self.assertFalse(held)

    def test_cancel_releases_only_current_movement_key(self):
        task, probe, clock, held, _ = self.walker([object()] * 4)
        task.next_frame.side_effect = [None, RuntimeError("cancelled")]
        with patch("src.tasks.mixin.MovementMixin.time.time", side_effect=lambda: clock["now"]), patch("src.tasks.mixin.MovementMixin.time.monotonic", side_effect=lambda: clock["now"]):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                task._walk_to_box_loop(probe, time_out=2, end_condition=lambda: False)
        self.assertFalse(held)
        task.send_key_up.assert_called_once_with("d")


if __name__ == "__main__":
    unittest.main()
