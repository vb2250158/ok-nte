from threading import Lock
from datetime import date
import unittest
from unittest.mock import Mock, patch
from ok import TaskDisabledException
from src.tasks.daily.DailyRoutineTask import DailyRoutineEntry, DailyRoutineTask
from src.tasks.onetime.AnomalyHunter import AnomalyHunter


class TestDailyRoutinePartialFailure(unittest.TestCase):
    def routine(self, duplicate=True):
        routine = object.__new__(DailyRoutineTask)
        classes = {name: type(name, (), {}) for name in ("first", "bad", "last")}
        children = {}
        for name, task_class in classes.items():
            child = task_class()
            child.name = name
            child.enabled = False
            child.running = False
            child.info_clear = Mock()
            child.info_set = Mock()
            child.info = {}
            child.do_run = Mock(return_value=True)
            child.sleep_check_interval = 0.1
            child.config = {}
            children[name] = child
        registry = list(children.values())
        if duplicate:
            registry.append(classes["bad"]())
        routine.get_tasks = Mock(return_value=registry)
        routine.entries_by_id = Mock(return_value={
            name: DailyRoutineEntry(name, task_class) for name, task_class in classes.items()
        })
        routine.normalize_items = Mock(return_value=[
            {"id": name, "enabled": True} for name in classes
        ])
        routine.scene = Mock()
        routine.config = {}
        routine.task_status = {}
        routine._record_lock = Lock()
        routine._record = type("RoutineRecord", (dict,), {"save_file": Mock()})()
        routine.game_day = Mock(return_value=date(2026, 12, 19))
        routine.single_task_request = None
        routine._plugin_configs_checked = False
        routine.routine_task_configs = Mock()
        routine.sleep_check_interval = 1
        routine._active_routine_task = None
        routine.daily_task_config = Mock(return_value={})
        routine._app = None
        routine.is_chinese = Mock(return_value=False)
        for name in (
            "log_info", "log_warning", "log_error", "log_bot_info", "screenshot",
            "info_set", "ensure_main", "disable",
        ):
            setattr(routine, name, Mock())
        real_execute = routine._run_routine_task
        routine._run_routine_task = Mock(wraps=real_execute)
        return routine, children

    def test_normal_bad_normal_keeps_successes_and_reports_failure(self):
        routine, children = self.routine()
        self.assertFalse(routine.do_run())
        self.assertEqual(routine.task_status, {
            "first": "success", "bad": "failed", "last": "success",
        })
        self.assertEqual(
            routine._run_routine_task.call_args_list,
            [unittest.mock.call("first", children["first"]),
             unittest.mock.call("last", children["last"])],
        )
        routine.log_bot_info.assert_called_once()
        report = routine.log_bot_info.call_args.args[0]
        self.assertIn("Finished with failures", report)
        self.assertIn("• bad", report)
        routine.screenshot.assert_called_once_with("daily_routine_fail_bad")

    def test_direct_ambiguous_lookup_still_rejects(self):
        routine, _ = self.routine()
        with self.assertRaisesRegex(ValueError, "daily_task_registry_ambiguous: bad"):
            routine.task_for_id("bad")

    def test_active_valid_task_prevents_all_execution_despite_bad_item(self):
        routine, children = self.routine()
        children["last"].running = True
        self.assertFalse(routine.do_run())
        routine._run_routine_task.assert_not_called()
        routine.ensure_main.assert_not_called()

    def test_preflight_nonlocal_errors_propagate_without_execution(self):
        for error in (PermissionError("denied"), RuntimeError("registry unavailable"),
                      ValueError("unrelated"), TaskDisabledException("cancelled")):
            with self.subTest(error=type(error).__name__):
                routine, _ = self.routine()
                routine.get_tasks.side_effect = error
                with self.assertRaises(type(error)) as raised:
                    routine.do_run()
                self.assertIs(raised.exception, error)
                routine._run_routine_task.assert_not_called()

    def test_report_only_falls_back_for_known_ambiguity(self):
        routine, _ = self.routine()
        self.assertEqual(routine._task_display_name("bad"), "bad")
        error = PermissionError("denied")
        routine.get_tasks.side_effect = error
        with self.assertRaises(PermissionError) as raised:
            routine._task_display_name("first")
        self.assertIs(raised.exception, error)

    def test_cancel_and_hard_stop_do_not_run_successors(self):
        for reason in ("cancelled", "hunter_treasure_navigation_failed_no_retry"):
            with self.subTest(reason=reason):
                routine, children = self.routine(duplicate=False)
                error = TaskDisabledException(reason)
                children["bad"].do_run.side_effect = error
                with patch.object(DailyRoutineTask.__bases__[0], "run"), self.assertRaises(TaskDisabledException) as raised:
                    routine.run()
                self.assertIs(raised.exception, error)
                self.assertEqual(routine._run_routine_task.call_count, 2)
                self.assertEqual(routine.task_status, {"first": "success"})
                self.assertEqual(routine.disable.call_count, int(reason in AnomalyHunter.STOP_REASONS))

    def test_disabled_bad_item_does_not_become_failure(self):
        routine, _ = self.routine()
        routine.normalize_items.return_value[1]["enabled"] = False
        self.assertTrue(routine.do_run())
        self.assertNotIn("bad", routine.task_status)
        self.assertNotIn("failed", routine.task_status.values())

    def test_missing_task_preserves_skip_contract(self):
        routine, _ = self.routine(duplicate=False)
        routine.get_tasks.return_value.pop(1)
        self.assertTrue(routine.do_run())
        self.assertEqual(routine.task_status["bad"], "skipped")

    def test_child_failure_preserves_existing_partial_failure_contract(self):
        routine, children = self.routine(duplicate=False)
        children["bad"].do_run.side_effect = RuntimeError("child")
        self.assertFalse(routine.do_run())
        self.assertEqual(routine.task_status, {"first": "success", "bad": "failed", "last": "success"})

    def test_active_context_restores_config_and_owner_on_cancellation(self):
        routine, children = self.routine(duplicate=False)
        child = children["first"]
        original_config = {"original": True}
        child.config = original_config
        child.sleep_check_interval = 0.2
        routine._active_routine_task = None
        routine.sleep_check_interval = 1
        with self.assertRaises(TaskDisabledException):
            with routine._active_task_context("first", child, {"daily": True}):
                self.assertIs(routine._active_routine_task, child)
                self.assertEqual(child.config, {"daily": True})
                raise TaskDisabledException("cancelled")
        self.assertIs(child.config, original_config)
        self.assertIsNone(routine._active_routine_task)
        self.assertEqual(routine.sleep_check_interval, 1)


if __name__ == "__main__":
    unittest.main()
