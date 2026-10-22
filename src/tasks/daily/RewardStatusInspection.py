"""Bounded read-only reward observations owned by the upstream task.

These inputs are diagnostics, not reward-completion decisions. No account IDs,
game dates, success flags or claim actions are manufactured by this module.
"""
from datetime import datetime
from functools import wraps
from pathlib import Path
from uuid import uuid4

import cv2
from ok import TaskDisabledException, FinishedException

from src.Labels import Labels


SETTING = "奖励状态只读检查"
PAGES = {
    "claim-mail": ("mail",),
    "claim-daily-reward": ("daily-activity",),
    "claim-period-reward": ("cycle-missions", "cycle-rewards-visible"),
}


def observe_reward_status(operation):
    """Keep the claim result/exception intact; inspection failures stay unknown."""
    def decorate(method):
        @wraps(method)
        def observed(self, *args, **kwargs):
            enabled = bool((getattr(self, "config", None) or {}).get(SETTING, False))
            if enabled:
                self.observe_reward_identity(operation, "account-before")
            result = method(self, *args, **kwargs)
            if enabled:
                # Even False is observed for diagnosis; it never becomes success.
                self.observe_reward_pages(operation)
                self.observe_reward_identity(operation, "account-after")
            return result
        return observed
    return decorate


class RewardStatusInspectionMixin:
    def inspect_reward_page(self, operation, page):
        """OCR a fresh official frame and export exactly that immutable input."""
        from src.config import config

        if operation not in PAGES or page not in {"account-before", "account-after", *PAGES[operation]}:
            raise ValueError("unsupported reward observation")
        frame = self.next_frame().copy()
        observed_at = datetime.now().astimezone().isoformat()
        # No screenshot helper: its privacy transform would remove the UID.
        # This private local input is consumed by OCR, then independently checked.
        self.ocr(frame=frame, log=False)
        folder = Path(config.get("screenshots_folder", "screenshots")) / "nte-reward-status"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (uuid4().hex + ".png")
        if not cv2.imwrite(str(path), frame):
            raise OSError("could not save reward OCR input")
        return {"operation": operation, "page": page, "imagePath": str(path.resolve()),
                "imageSize": [frame.shape[1], frame.shape[0]], "observedAt": observed_at}

    def _observe_reward_safely(self, action):
        cancelled = False
        try:
            return action()
        except (TaskDisabledException, FinishedException):
            cancelled = True
            raise
        except Exception as error:
            # Never retry claims or turn an observation failure into a pass.
            self.log_error("Reward status observation unavailable: " + type(error).__name__)
            return False
        finally:
            if not cancelled:
                try:
                    self.ensure_main(time_out=10)
                except (TaskDisabledException, FinishedException):
                    raise
                except Exception as error:
                    self.log_error("Reward status return unavailable: " + type(error).__name__)

    def observe_reward_identity(self, operation, page):
        def inspect():
            self.ensure_main(time_out=10)
            self.openESCpanel()
            self.inspect_reward_page(operation, page)
            return True
        return self._observe_reward_safely(inspect)

    def observe_reward_pages(self, operation):
        def inspect():
            self.ensure_main(time_out=10)
            if operation == "claim-mail":
                self.open_mail_panel()
                self.inspect_reward_page(operation, "mail")
            elif operation == "claim-daily-reward":
                if self.open_activity_panel():
                    self.inspect_reward_page(operation, "daily-activity")
                else:
                    return False
            elif operation == "claim-period-reward":
                self.openF2panel()
                self.operate_click(*self.pos.panels.f2.mission)
                self.sleep(0.5)
                if not self.wait_panel(Labels.f2_mission_panel):
                    return False
                self.inspect_reward_page(operation, "cycle-missions")
                # Existing official tab navigation only; no claim control.
                self.operate_click(0.0570, 0.2333)
                self.sleep(1)
                self.inspect_reward_page(operation, "cycle-rewards-visible")
                # One visible page does not establish complete tier coverage.
            return True
        return self._observe_reward_safely(inspect)

    def _inspect_reward_status(self, operation):
        """Source entry for a frozen read-only request; never call a claim."""
        before = self.observe_reward_identity(operation, "account-before")
        pages = self.observe_reward_pages(operation)
        after = self.observe_reward_identity(operation, "account-after")
        return before is True and pages is True and after is True

    def inspect_mail_status(self):
        return self._inspect_reward_status("claim-mail")

    def inspect_activity_status(self):
        return self._inspect_reward_status("claim-daily-reward")

    def inspect_cycle_status(self):
        return self._inspect_reward_status("claim-period-reward")
