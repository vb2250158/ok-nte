from pathlib import Path
import unittest

import cv2
import numpy as np
from ok.feature.FeatureSet import FeatureSet
from src.config import config
from src.Labels import Labels

ROOT = Path(__file__).resolve().parents[1]


def activity_panel_matcher():
    settings = config["template_matching"]
    return FeatureSet(
        debug=False, coco_json=str(ROOT / settings["coco_feature_json"]),
        default_horizontal_variance=settings["default_horizontal_variance"],
        default_vertical_variance=settings["default_vertical_variance"],
        default_threshold=settings["default_threshold"],
        feature_processor=settings["feature_processor"],
        template_folder=str(ROOT / "assets" / "templates"),
    )


def on_activity_panel(matcher, image):
    frame = cv2.imdecode(np.fromfile(image, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("frame could not be decoded")
    return bool(matcher.find_feature(frame, Labels.f1_activity_panel))


class DailyActivityFrameTests(unittest.TestCase):
    def test_native_game_frames_select_only_the_activity_panel(self):
        matcher = activity_panel_matcher()
        frames = ROOT / "assets" / "images"
        self.assertTrue(on_activity_panel(matcher, frames / "11.png"))
        self.assertFalse(on_activity_panel(matcher, frames / "1.png"))
