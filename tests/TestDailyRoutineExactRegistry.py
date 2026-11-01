"""Use the SDK registry and real concrete tasks; do not mock its lookup."""
import ast
import inspect
from pathlib import Path
import unittest
from unittest.mock import Mock

from ok.task.TaskExecutor import TaskExecutor
from ok import TaskDisabledException
from src.tasks.AnomalyHunter import AnomalyHunter
from src.tasks.daily.NaturalStaminaContinuation import NaturalStaminaContinuation
from src.tasks.daily.DailyRoutineTask import DailyRoutineTask


class TestDailyRoutineExactRegistry(unittest.TestCase):
    def setUp(self):
        self.hunter=object.__new__(AnomalyHunter)
        self.continuation=object.__new__(NaturalStaminaContinuation)
        self.executor=object.__new__(TaskExecutor)
        self.executor.trigger_tasks=[]
        # Preserve the actual installed config order, including unrelated slots.
        path=Path(inspect.getfile(DailyRoutineTask)).parents[2]/'config.py'
        tree=ast.parse(path.read_text('utf-8'))
        registration=next(value for node in ast.walk(tree) if isinstance(node,ast.Dict)
            for key,value in zip(node.keys,node.values)
            if isinstance(key,ast.Constant) and key.value=='onetime_tasks')
        classes={'AnomalyHunter':self.hunter,'NaturalStaminaContinuation':self.continuation}
        self.executor.onetime_tasks=[classes.get(row[1],object()) for row in ast.literal_eval(registration)]
        self.routine=object.__new__(DailyRoutineTask)
        self.routine._executor=self.executor
        self.routine.routine_task_configs={}

    def test_actual_sdk_lookup_reproduces_subclass_shadowing(self):
        self.assertIs(self.executor.get_task_by_class(AnomalyHunter),self.continuation)
        self.assertIs(self.routine.get_task_by_class(AnomalyHunter),self.continuation)

    def test_routine_selects_exact_hunter_with_subclass_registered_first(self):
        self.assertIs(self.routine.task_for_id('daily_anomaly_hunter'),self.hunter)

    def test_registry_order_does_not_change_exact_routing(self):
        self.executor.onetime_tasks.reverse()
        self.assertIs(self.routine.task_for_id('daily_anomaly_hunter'),self.hunter)

    def test_subclass_only_never_substitutes_for_missing_hunter(self):
        self.executor.onetime_tasks=[self.continuation]
        self.assertIsNone(self.routine.task_for_id('daily_anomaly_hunter'))

    def test_same_name_different_class_does_not_impersonate_hunter(self):
        impostor=type('AnomalyHunter',(),{})()
        self.executor.onetime_tasks=[impostor,self.continuation,self.hunter]
        self.assertIs(self.executor.get_task_by_class_name('AnomalyHunter'),impostor)
        self.assertIs(self.routine.task_for_id('daily_anomaly_hunter'),self.hunter)

    def test_same_name_only_is_not_a_supported_task(self):
        self.executor.onetime_tasks=[type('AnomalyHunter',(),{})()]
        self.assertIsNone(self.routine.task_for_id('daily_anomaly_hunter'))

    def test_duplicate_exact_instances_are_rejected(self):
        self.executor.onetime_tasks.append(object.__new__(AnomalyHunter))
        with self.assertRaisesRegex(ValueError,'daily_task_registry_ambiguous'):
            self.routine.task_for_id('daily_anomaly_hunter')

    def test_duplicate_across_one_time_and_trigger_lists_is_rejected(self):
        self.executor.trigger_tasks=[object.__new__(AnomalyHunter)]
        with self.assertRaisesRegex(ValueError,'daily_task_registry_ambiguous'):
            self.routine.task_for_id('daily_anomaly_hunter')

    def test_unleased_continuation_remains_unavailable(self):
        self.assertIsNone(self.routine.task_for_id('natural_stamina_continuation'))

    def test_lease_selects_only_the_exact_continuation(self):
        self.routine.routine_task_configs={'natural_stamina_continuation':{
            NaturalStaminaContinuation.CONF_RESERVATION:'nte-resource-'+'a'*64}}
        self.assertIs(self.routine.task_for_id('natural_stamina_continuation'),self.continuation)
        self.assertIs(self.routine.task_for_id('daily_anomaly_hunter'),self.hunter)

    def test_unknown_id_stays_unsupported(self):
        self.assertIsNone(self.routine.task_for_id('unregistered-task'))

    def test_wrong_class_contract_fails_before_any_native_effect(self):
        # This is the actual v4 failure path: daily hunter schema has no
        # continuation reservation, identity or original-day contract.
        task=self.executor.get_task_by_class(AnomalyHunter)
        schema=self.routine.daily_task_schema('daily_anomaly_hunter',task)
        task.config=schema.default_config
        task.log_error=Mock()
        for name in ('_assert_hunter_guard_clear','_begin_hunter_guard','_current_identity',
                     'ensure_main','open_hunter_page','read_daily_activity',
                     'start_hunter_attempt','do_combat_and_claim','_click_hunter_reward'):
            setattr(task,name,Mock(side_effect=AssertionError('must not be reached')))
        with self.assertRaisesRegex(TaskDisabledException,'hunter_budget_claim_unconfirmed_no_retry'):
            task.do_run()
        task.log_error.assert_called_once_with('natural_stamina_contract_invalid')
        for name in ('_assert_hunter_guard_clear','_begin_hunter_guard','_current_identity',
                     'ensure_main','open_hunter_page','read_daily_activity',
                     'start_hunter_attempt','do_combat_and_claim','_click_hunter_reward'):
            getattr(task,name).assert_not_called()


if __name__=='__main__':
    unittest.main()
