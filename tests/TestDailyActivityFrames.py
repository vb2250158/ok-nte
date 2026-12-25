from pathlib import Path
import unittest

import cv2
import numpy as np
from ok.feature.FeatureSet import FeatureSet
from src.config import config
from src.Labels import Labels

ROOT = Path(__file__).resolve().parents[1]
# The CI checkout excludes ok_templates. Pin the original masked 1/11 frames
# from e8ab5baa and the four-card F1 frame from 48e3f874 under tests instead.
FRAMES = ROOT / "tests" / "images" / "daily_activity"


def activity_panel_matcher():
    settings = config["template_matching"]
    return FeatureSet(
        debug=False, coco_json=None,
        default_horizontal_variance=settings["default_horizontal_variance"],
        default_vertical_variance=settings["default_vertical_variance"],
        default_threshold=settings["default_threshold"],
        feature_processor=settings["feature_processor"],
        template_folder=str(ROOT / settings["template_folder"]),
    )


def read_frame(name):
    frame = cv2.imdecode(np.fromfile(FRAMES / name, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError(f"frame could not be decoded: {name}")
    return frame


class DailyActivityFrameTests(unittest.TestCase):
    def test_native_game_frames_select_only_the_activity_panel(self):
        matcher = activity_panel_matcher()
        self.assertTrue(matcher.find_feature(read_frame("11.png"), Labels.f1_activity_panel))
        self.assertFalse(matcher.find_feature(read_frame("1.png"), Labels.f1_activity_panel))

    def test_claim_region_covers_all_four_missions_and_excludes_the_go_button(self):
        matcher = activity_panel_matcher()
        frame = read_frame("9.png")
        self.assertTrue(matcher.find_feature(frame, Labels.f1_activity_panel))
        region = matcher.get_box_by_name(frame, Labels.box_f1_activity_claim)
        self.assertIsNotNone(region)
        buttons = matcher.find_feature(frame, Labels.f1_activity_mission, box=region)
        centers = sorted(button.x + button.width / 2 for button in buttons)
        self.assertEqual(4, len(centers))
        for x, expected in zip(centers, (519, 939, 1359, 1779)):
            self.assertAlmostEqual(x, expected, delta=3)
