"""Explicit read-only observation or one bounded native hunter continuation.

All navigation, OCR, combat, reward and first-navigation hard-stop behavior is
inherited from the official task. No resource item, purchase or coffee entry is
called. A failed/unknown single claim is never retried by a new Manager phase.
"""
from datetime import datetime, timezone
import json
import re
from hashlib import sha256
from ok import TaskDisabledException

from src.tasks.onetime.AnomalyHunter import AnomalyHunter
from src.utils.game_templates import WORLDBOSS_ITEM


class NaturalStaminaContinuation(AnomalyHunter):
    TARGET_HEADLESS_RIDER = "无首铁驭"
    CONF_MODE = '自然体力续执行模式'
    CONF_RESERVATION = '自然体力预算凭据'
    CONF_END = '自然体力原游戏日截止'
    CONF_IDENTITY = '自然体力账号摘要'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '自然体力剩余目标'
        self.visible = False

    @classmethod
    def setup_config(cls, instance, daily=False):
        # Routine schemas are lightweight dictionaries, not task instances.
        # Using the daily native schema avoids invoking task-only helpers.
        super().setup_config(instance, daily=True)
        choices = instance.config_type[cls.CONF_HUNTER_TARGET]["options"]
        if cls.TARGET_HEADLESS_RIDER not in choices:
            choices.append(cls.TARGET_HEADLESS_RIDER)
        instance.default_config.update({cls.CONF_MODE: 'observe', cls.CONF_RESERVATION: '',
            cls.CONF_END: '', cls.CONF_IDENTITY: '', cls.CONF_STAMINA_TARGET: 200,
            cls.CONF_HUNTER_TARGET: cls.TARGET_HEADLESS_RIDER,
            cls.CONF_CLAIM_REWARD_COUNT: 1, cls.CONF_DAILY_BUDGET_LIMIT: True})

    def normalize_target(self, target):
        if target not in (self.TARGET_HEADLESS_RIDER, self.TARGET_CHARGING_KNIGHT_SPARK_PLUG):
            raise ValueError("natural_stamina_contract_invalid")
        if self.TARGET_CHARGING_KNIGHT_SPARK_PLUG not in WORLDBOSS_ITEM.list_names():
            raise ValueError("natural_stamina_target_template_unavailable")
        return self.TARGET_CHARGING_KNIGHT_SPARK_PLUG

    def _contract(self):
        mode, reservation = self.config.get(self.CONF_MODE), self.config.get(self.CONF_RESERVATION)
        if (mode not in {'observe', 'consume', 'finalize'} or not isinstance(reservation, str)
                or not re.fullmatch(r'nte-resource-[0-9a-f]{64}', reservation)
                or type(self.config.get(self.CONF_STAMINA_TARGET)) is not int
                or self.config[self.CONF_STAMINA_TARGET] != 200
                or self.config.get(self.CONF_HUNTER_TARGET) not in (self.TARGET_HEADLESS_RIDER, self.TARGET_CHARGING_KNIGHT_SPARK_PLUG)
                or type(self.config.get(self.CONF_CLAIM_REWARD_COUNT)) is not int
                or self.config[self.CONF_CLAIM_REWARD_COUNT] != 1
                or self.config.get(self.CONF_DAILY_BUDGET_LIMIT) is not True
                or not isinstance(self.config.get(self.CONF_IDENTITY), str)
                or not re.fullmatch(r'[0-9a-f]{64}', self.config[self.CONF_IDENTITY])):
            raise ValueError('natural_stamina_contract_invalid')
        end = datetime.fromisoformat(self.config[self.CONF_END])
        if end.tzinfo is None or datetime.now(timezone.utc) >= end:
            raise ValueError('natural_stamina_original_period_expired')
        return mode, reservation

    def _read_allowed_activity(self):
        activity = self.read_daily_activity()
        if (type(activity.used_stamina) is not int or activity.used_stamina not in {120, 180}
                or type(activity.daily_activity) is not int or not 0 <= activity.daily_activity <= 100):
            raise ValueError('natural_stamina_current_state_unknown')
        return activity

    def _current_identity(self):
        self.ensure_main(time_out=10)
        self.openESCpanel()
        frame = self.next_frame().copy()
        ids = set()
        for box in self.ocr(frame=frame, log=False):
            match = re.fullmatch(r'UID[:：]?([0-9]{6,20})', re.sub(r'\s+', '', box.name), re.IGNORECASE)
            if match:
                ids.add(sha256(match[1].encode()).hexdigest())
        if ids != {self.config[self.CONF_IDENTITY]}:
            raise ValueError('natural_stamina_account_identity_unconfirmed')
        self.ensure_main(time_out=10)
        return next(iter(ids))

    def resolve_stamina_target(self):
        # Re-read immediately inside the inherited hunter flow, after its
        # official ensure_main. Current progress cannot be replaced by an ETA.
        self._contract()
        activity = self._read_allowed_activity()
        return self.calculate_remaining_stamina(activity, self.config[self.CONF_STAMINA_TARGET])

    def _before_hunter_reward(self):
        # The combat can cross the day boundary. Check again at the original
        # native claim action rather than relying on task entry or an ETA.
        self._contract()

    def do_run(self):
        try:
            return self._run_continuation()
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_error(str(error))
            raise TaskDisabledException('hunter_budget_claim_unconfirmed_no_retry') from error

    def _run_continuation(self):
        mode, reservation = self._contract()
        self._assert_hunter_guard_clear()
        identity = self._current_identity()
        self.ensure_main()
        activity = self._read_allowed_activity()
        complete = activity.used_stamina == 180 or activity.daily_activity == 100
        if mode == 'finalize' and not complete:
            raise ValueError('natural_stamina_zero_cost_goal_changed')
        stamina = None
        if not complete:
            self.open_hunter_page()
            self.sleep(0.5)
            stamina = self.get_stamina()
            if type(stamina) is not int or not 0 <= stamina <= 240:
                raise ValueError('natural_stamina_available_unknown')
        if self._current_identity() != identity:
            raise ValueError('natural_stamina_account_identity_changed')
        observation = {'reservationId': reservation, 'phase': mode,
            'uidSha256': identity,
            'usedStamina': activity.used_stamina, 'activity': activity.daily_activity,
            'availableStamina': stamina, 'observedAt': datetime.now(timezone.utc).isoformat()}
        self.log_info('resource-observation:' + json.dumps(observation, ensure_ascii=False, sort_keys=True))
        if mode == 'observe':
            self.ensure_main()
            return True
        if complete:
            self.log_info('resource-terminal:' + json.dumps({'reservationId': reservation,
                'uidSha256':identity, 'claims': 0, 'consumedStamina': 0, 'usedStaminaAfter': activity.used_stamina}, sort_keys=True))
            return True
        if stamina < self.TASK_COST:
            # The reservation remains consumed for dispatch purposes, even if
            # this fresh check discovers external resource consumption.
            raise ValueError('natural_stamina_no_longer_available')
        self._contract()
        self._current_identity()
        completed = super().do_run()
        if completed is not True:
            raise ValueError('natural_stamina_claim_unconfirmed')
        after = self._read_allowed_activity()
        if after.used_stamina != 180:
            raise ValueError('natural_stamina_spend_reconciliation_failed')
        if self._current_identity() != identity:
            raise ValueError('natural_stamina_account_identity_changed')
        self.log_info('resource-terminal:' + json.dumps({'reservationId': reservation,
            'uidSha256':identity, 'claims': 1, 'consumedStamina': 60, 'usedStaminaAfter': after.used_stamina}, sort_keys=True))
        return True
