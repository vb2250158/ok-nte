from types import MethodType
import unittest
from unittest.mock import Mock
from tests import TestAnomalyHunterResult as native_fixture
from src.tasks.onetime.AnomalyHunter import AnomalyHunter
from src.tasks.BaseStaminaTask import DailyActivity
from src.tasks.daily.NaturalStaminaContinuation import NaturalStaminaContinuation
from ok import TaskDisabledException
from src.tasks.daily.DailyRoutineTask import DailyRoutineTask
from pathlib import Path
import ast


class NativeBudgetLimitTests(unittest.TestCase):
    def hunter(self, *, available=240, used=0, activity=0, limit=True):
        task=native_fixture.TestAnomalyHunterResult.hunter(self,[True]*4,stamina=available)
        task.config[task.CONF_DAILY_BUDGET_LIMIT]=limit
        task.read_daily_activity=Mock(return_value=DailyActivity(used,activity))
        task.resolve_stamina_target=MethodType(AnomalyHunter.resolve_stamina_target,task)
        return task

    def test_reserved_target_maps_to_exact_current_template_without_fallback(self):
        from unittest.mock import patch
        task = object.__new__(NaturalStaminaContinuation)
        target = task.TARGET_CHARGING_KNIGHT_SPARK_PLUG
        with patch("src.tasks.daily.NaturalStaminaContinuation.WORLDBOSS_ITEM.list_names", return_value=("Other", target)):
            self.assertEqual(task.normalize_target("无首铁驭"), target)
            self.assertEqual(task.normalize_target(target), target)
            with self.assertRaisesRegex(ValueError, "contract_invalid"):
                task.normalize_target("Other")
        with patch("src.tasks.daily.NaturalStaminaContinuation.WORLDBOSS_ITEM.list_names", return_value=("Other",)):
            with self.assertRaisesRegex(ValueError, "template_unavailable"):
                task.normalize_target("无首铁驭")

    def test_original_threshold_semantics_remain_explicit(self):
        task=self.hunter(limit=False)
        self.assertTrue(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count,4)

    def test_normal_new_day_200_hard_budget_stops_at_180(self):
        task=self.hunter()
        self.assertTrue(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count,3)
        task.info_set.assert_any_call('计划次数',3)

    def test_normal_same_day_120_only_adds_60(self):
        task=self.hunter(used=120,activity=40)
        self.assertTrue(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count,1)

    def test_hard_budget_remaining_under_60_does_not_start(self):
        task=self.hunter(used=150,activity=40)
        self.assertFalse(task.do_run())
        task.start_hunter_attempt.assert_not_called()

    def test_unknown_daily_progress_raises_without_combat(self):
        task=self.hunter(used=None,activity=40)
        with self.assertRaises(ValueError):task.do_run()
        task.do_combat_and_claim.assert_not_called()

    def continuation(self, *, mode='observe', available=60, used=120, activity=40):
        task=self.hunter(available=available,used=used,activity=activity)
        task.__class__=NaturalStaminaContinuation
        task.log_error=Mock()
        task._current_identity=Mock(return_value='c'*64)
        task.config.update({task.CONF_MODE:mode,task.CONF_RESERVATION:'nte-resource-'+'a'*64,
            task.CONF_END:'2099-10-24T05:00:00+08:00',task.CONF_CLAIM_REWARD_COUNT:1,
            task.CONF_IDENTITY:'c'*64,
            task.CONF_HUNTER_TARGET:'无首铁驭'})
        task.normalize_target.return_value='无首铁驭'
        task.resolve_stamina_target=MethodType(NaturalStaminaContinuation.resolve_stamina_target,task)
        return task

    def test_observation_240_never_combat_or_claim(self):
        task=self.continuation(available=240)
        self.assertTrue(task.do_run())
        task.do_combat_and_claim.assert_not_called()
        self.assertTrue(any('resource-observation:' in c.args[0] for c in task.log_info.call_args_list))

    def test_observation_unknown_stamina_fails_without_combat(self):
        task=self.continuation(available=None)
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.do_combat_and_claim.assert_not_called()

    def test_consume_rechecks_then_exactly_one_claim(self):
        task=self.continuation(mode='consume',available=240)
        task.read_daily_activity.side_effect=[DailyActivity(120,40),DailyActivity(120,40),DailyActivity(180,40)]
        self.assertTrue(task.do_run())
        self.assertEqual(task.do_combat_and_claim.call_count,1)
        self.assertEqual(task.read_daily_activity.call_count,3)

    def test_consume_low_current_resource_does_not_use_potion(self):
        task=self.continuation(mode='consume',available=31)
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.do_combat_and_claim.assert_not_called()

    def test_already_complete_does_not_open_resource_page(self):
        for used,activity in ((180,40),(120,100)):
            task=self.continuation(mode='consume',used=used,activity=activity)
            self.assertTrue(task.do_run())
            task.open_hunter_page.assert_not_called();task.do_combat_and_claim.assert_not_called()

    def test_expired_original_day_stops_before_navigation(self):
        task=self.continuation(mode='consume')
        task.config[task.CONF_END]='2026-01-01T05:00:00+08:00'
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.ensure_main.assert_not_called();task.do_combat_and_claim.assert_not_called()

    def test_unknown_second_daily_read_stops_before_combat(self):
        task=self.continuation(mode='consume')
        task.read_daily_activity.side_effect=[DailyActivity(120,40),DailyActivity(None,40)]
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.do_combat_and_claim.assert_not_called()

    def test_uncertain_claim_never_retries_and_keeps_native_guard(self):
        task=self.continuation(mode='consume')
        task.do_combat_and_claim.side_effect=[None,True]
        with self.assertRaisesRegex(TaskDisabledException,'hunter_budget_claim_unconfirmed_no_retry'):
            task.do_run()
        self.assertEqual(task.do_combat_and_claim.call_count,1)
        self.assertTrue(task._hunter_guard_path().exists())

    def test_real_routine_schema_preserves_resource_fields(self):
        from types import SimpleNamespace

        routine = object.__new__(DailyRoutineTask)
        routine._executor = SimpleNamespace(onetime_tasks=[])
        candidate=self.continuation(mode='consume')
        schema=routine.daily_task_schema('natural_stamina_continuation',candidate)
        self.assertEqual(schema.default_config[candidate.CONF_STAMINA_TARGET],200)
        self.assertEqual(schema.default_config[candidate.CONF_CLAIM_REWARD_COUNT],1)
        self.assertEqual(schema.default_config[candidate.CONF_HUNTER_TARGET],'无首铁驭')
        self.assertIn(candidate.CONF_RESERVATION,schema.default_config)
        candidate.config_type=schema.config_type
        candidate.default_config=schema.default_config
        routine.routine_task_configs={'natural_stamina_continuation':dict(candidate.config)}
        view=routine.daily_task_config('natural_stamina_continuation',candidate)
        self.assertEqual(view[candidate.CONF_RESERVATION],candidate.config[candidate.CONF_RESERVATION])
        self.assertEqual(view[candidate.CONF_MODE],'consume')
        self.assertEqual(view[candidate.CONF_IDENTITY],'c'*64)

    def test_native_registration_is_present_and_unleased_task_is_unavailable(self):
        config=Path(__import__('inspect').getfile(NaturalStaminaContinuation)).parents[2]/'config.py'
        tree=ast.parse(config.read_text(encoding='utf-8'))
        self.assertTrue(any(isinstance(node,ast.List) and len(node.elts)==2 and
            all(isinstance(v,ast.Constant) for v in node.elts) and
            [v.value for v in node.elts]==['src.tasks.daily.NaturalStaminaContinuation','NaturalStaminaContinuation']
            for node in ast.walk(tree)))
        from types import SimpleNamespace

        routine = object.__new__(DailyRoutineTask)
        routine._executor = SimpleNamespace(onetime_tasks=[])
        routine.routine_task_configs={}
        registered=object.__new__(NaturalStaminaContinuation)
        routine.get_tasks=Mock(return_value=[registered])
        self.assertIsNone(routine.task_for_id('natural_stamina_continuation'))
        routine.routine_task_configs={'natural_stamina_continuation':{'自然体力预算凭据':'nte-resource-'+'a'*64}}
        self.assertIs(routine.task_for_id('natural_stamina_continuation'),registered)

    def test_game_error_is_a_hard_stop_before_followup_claims(self):
        task=self.continuation(mode='consume');task.read_daily_activity.side_effect=RuntimeError('frame unavailable')
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.do_combat_and_claim.assert_not_called()

    def test_day_boundary_is_checked_at_actual_native_claim_action(self):
        task=self.continuation(mode='consume');task.config[task.CONF_END]='2026-01-01T05:00:00+08:00'
        task.operate_click=Mock()
        with self.assertRaises(ValueError):AnomalyHunter._click_hunter_reward(task)
        task.operate_click.assert_not_called()

    def test_identity_change_between_resource_read_and_action_stops_without_cost(self):
        task=self.continuation(mode='consume');task._current_identity.side_effect=['c'*64,'d'*64]
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.do_combat_and_claim.assert_not_called()

    def test_zero_cost_finalization_never_battles_and_rejects_changed_goal(self):
        for used,activity in ((180,40),(120,100)):
            task=self.continuation(mode='finalize',used=used,activity=activity)
            self.assertTrue(task.do_run());task.do_combat_and_claim.assert_not_called()
            task.open_hunter_page.assert_not_called()
        task=self.continuation(mode='finalize',used=120,activity=40)
        with self.assertRaises(TaskDisabledException):task.do_run()
        task.do_combat_and_claim.assert_not_called();task.open_hunter_page.assert_not_called()


if __name__=='__main__':unittest.main()
