from ok import (
    Box,
    CannotFindException,
    TaskDisabledException,
    WaitFailedException,
    find_color_rectangles,
)

from src import text_white_color
from src.Labels import Labels
from src.tasks.BaseStaminaTask import BaseStaminaTask
from src.tasks.daily.RewardStatusInspection import (
    RewardStatusInspectionMixin, SETTING, observe_reward_status,
)
from src.utils import image_utils as iu


ACTIVITY_REWARD_TIERS = (20, 40, 60, 80, 100)
ACTIVITY_REWARD_CENTERS = (0.356, 0.482, 0.607, 0.733, 0.858)


class DailyClaimTask(RewardStatusInspectionMixin, BaseStaminaTask):
    CONF_CLAIM_MAIL = "邮件"
    CONF_CLAIM_ACTIVITY = "活跃度奖励"
    CONF_CLAIM_BATTLE_PASS = "环期任务奖励"
    CONF_INSPECT_ONLY = "仅查看奖励状态"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "日常领取"
        self.description = "领取每日邮件和奖励"
        self.visible = False
        self.default_config.update(
            {
                self.CONF_CLAIM_MAIL: True,
                self.CONF_CLAIM_ACTIVITY: True,
                self.CONF_CLAIM_BATTLE_PASS: True,
                SETTING: True,
                self.CONF_INSPECT_ONLY: False,
            }
        )
        self.config_description.update({
            SETTING: "在领取前后读取账号和奖励页面, 保存原始识别输入。",
            self.CONF_INSPECT_ONLY: "只查看所选奖励状态, 不调用领取操作。",
        })

    def run(self):
        super().run()
        try:
            if not self.do_run():
                raise RuntimeError("所选日常奖励未全部确认")
        except TaskDisabledException:
            raise
        except Exception as e:
            self.log_error("DailyClaimTask error", e)
            raise

    def do_run(self) -> bool:
        results = []
        tasks = {
            self.CONF_CLAIM_MAIL: self.claim_mail,
            self.CONF_CLAIM_ACTIVITY: self.claim_activity_rewards,
            self.CONF_CLAIM_BATTLE_PASS: self.claim_battle_pass_rewards,
        }
        if self.config.get(self.CONF_INSPECT_ONLY, False):
            tasks = {
                self.CONF_CLAIM_MAIL: self.inspect_mail_status,
                self.CONF_CLAIM_ACTIVITY: self.inspect_activity_status,
                self.CONF_CLAIM_BATTLE_PASS: self.inspect_cycle_status,
            }
        for key, task in tasks.items():
            if not self.config.get(key, True):
                continue
            self.ensure_main(check_exit=True)
            try:
                results.append(task())
            except (CannotFindException, WaitFailedException) as error:
                self.log_error(f"领取失败: {key}", error)
                results.append(False)

        return all(result is not False for result in results)

    def open_mail_panel(self):
        def action():
            self.openESCpanel()
            self.operate_click(*self.pos.panels.esc.mail)
            self.sleep(0.5)
            return self.wait_panel(Labels.mail_panel)

        self.log_info("正在打开邮件面板")
        result = self.retry_on_action(action, self.ensure_main)
        if not result:
            self.log_error("无法找到邮件面板", notify=True)
            raise CannotFindException("can't find mail panel")
        return result

    @observe_reward_status("claim-mail")
    def claim_mail(self):
        self.log_info("正在领取邮件奖励")
        self.open_mail_panel()
        self.operate_click(0.1289, 0.9299)
        self.sleep(1)
        # Leave mail UI so activity/F1 path sees team HUD (NTE2d: mail overlay blocked F1).
        self.ensure_main()
        if not self.is_in_team():
            self.log_warning("claim_mail: still not in team after ensure_main; retry")
            self.ensure_main()
        return bool(self.is_in_team())

    def _ensure_main_for_f1(self) -> bool:
        """Leave overlays (mail/etc.) and require team HUD before activity F1."""
        self.ensure_main()
        if self.is_in_team():
            return True
        self.log_warning("not in team before F1; recovering overlays")
        self.ensure_main()
        return bool(self.is_in_team())

    @observe_reward_status("claim-daily-reward")
    def claim_activity_rewards(self):
        self.log_info("正在领取活跃度奖励")
        if not self._ensure_main_for_f1():
            self.log_error("无法回到主界面/编队，跳过活跃度领取")
            return False
        if not self.open_activity_panel():
            # 2026-12-10：这版异环把 F1 换成「卡布罗集市」，探索指南/活跃度面板在
            # F1–F5 与 ESC 手机菜单里都找不到。缺这一个面板不该把整条日常判失败，
            # 记一条预警后跳过（返回 None 表示"跳过"而非"失败"），邮件与环期照常算完成。
            self.log_warning("本版本没找到活跃度面板，跳过活跃度奖励（其余领取照常）")
            return None
        # 上游 1.5.18：领取前先把活跃列表滚到任务区，否则任务按钮可能在框外。
        self.operate(
            lambda: self.scroll(0.2379, 0.7285, 200),
            block=True,
        )
        self.sleep(1)
        mission_buttons = self.box_of_screen(0.14, 0.72, 0.92, 0.82, name="activity claims")

        # 上游 1.5.24（#326）新增：领取前刷新当日活动 OCR 数据。
        # 保留自有按档位领取逻辑，不采纳上游的单点坐标点击。
        self.ocr_daily_activity()

        def claim_ready_mission():
            target = self.find_one(Labels.f1_activity_mission, box=mission_buttons)
            if not target:
                return True
            self.operate_click(target)
            self.sleep(0.5)
            return False

        if not self.wait_until(claim_ready_mission, time_out=20):
            self.log_error("活跃度任务积分领取未完成")
            return False

        def claim_ready_reward():
            if not self.find_one(Labels.f1_activity_panel):
                return False
            current = self.get_activity_reward_box()
            if current:
                self.operate_click(current, interval=1)
                return False
            return self.claimed_activity_reward_tiers() == ACTIVITY_REWARD_TIERS

        if not self.wait_until(claim_ready_reward, time_out=20):
            # 2026-12-10：活跃度没达到档位时这五档本来就领不了，属于"未达标"而不是"失败"。
            # 让它整条日常判失败，等于把邮件和环期的成果一起丢掉。记预警后跳过。
            self.log_warning(
                f"活跃度奖励未全部领取（已领档位 {self.claimed_activity_reward_tiers()}），按未达标跳过"
            )
            return None
        self.sleep(1)
        return True

    def claimed_activity_reward_tiers(self) -> tuple[int, ...]:
        frame = self.frame
        height, width = frame.shape[:2]
        bar = Box(round(width * .31), round(height * .18), round(width * .58), round(height * .088))
        marks = self.find_feature(Labels.f1_activity_claimed, frame=frame, box=bar)
        centers = [(mark.x + mark.width / 2) / width for mark in marks]
        return tuple(tier for tier, expected in zip(ACTIVITY_REWARD_TIERS, ACTIVITY_REWARD_CENTERS)
                     if any(abs(center - expected) <= .02 for center in centers))

    def get_activity_reward_box(self):
        box = self.get_box_by_name(Labels.box_f1_activity_reward)
        mask = iu.binarize_bgr_by_brightness(self.frame, threshold=245, to_bgr=False)
        mask = iu.morphology_mask(mask, kernel_size=7, to_bgr=True)
        reward_boxes = find_color_rectangles(
            mask, color_range=text_white_color, min_width=10, min_height=10, box=box, threshold=0.6
        )
        if reward_boxes:
            target = max(reward_boxes, key=lambda candidate: candidate.x)
            self.draw_boxes(boxes=target)
            return target
        return None

    @observe_reward_status("claim-period-reward")
    def claim_battle_pass_rewards(self):
        def action():
            self.openF2panel()
            self.operate_click(*self.pos.panels.f2.mission)
            self.sleep(0.5)
            return self.wait_panel(Labels.f2_mission_panel)

        self.log_info("正在领取环期任务奖励")
        result = self.retry_on_action(action, self.ensure_main)
        if not result:
            self.log_error("无法找到环期任务面板")
            return False
        self.operate_click(0.8777, 0.8187)
        self.sleep(1)
        self.operate_click(0.0570, 0.2333)
        self.sleep(1)
        self.operate_click(0.6934, 0.8229)
        self.sleep(1)
        return True
