"""Offline probe for the Atlas 0.16.2 cockpit filter. Only detections are mocked.

Run from a source checkout with NumPy. No weights, game, capture or driver.
The speed is fixed to isolate the planner. These rows are not a vehicle replay.
"""
from pathlib import Path
import sys
from unittest.mock import Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
import around_view
from lookout import Following, Sample


def probe(left, lead=False):
    # A pillar, dashboard and two-tone windshield. No vehicle pixels.
    frame = np.full((540, 960, 3), 165, dtype=np.uint8)
    frame[180:365, 230:274] = 24
    frame[333:490, 410:555] = 40
    frame[240:320, 295:695] = 84
    assert around_view.cockpit(frame)

    # One spurious full-view detection. The positive control supplies a
    # separate close vehicle in windshield-crop coordinates on the second pass.
    detector = Mock()
    detector.detect.return_value = [("car", .91, 130, 45, 282, 130)] if lead else []
    following = Following()
    for i in range(12):
        t = 1 + i / 10
        raw = [("car", .41, left, 8, 956, 538)] if i == 0 else []
        boxes = around_view.verify_view(detector, frame, raw)
        sample = Sample(t, boxes, 960, 540, i + 4, cockpit=True)
        plan = following.evaluate(sample, t + .04, 12.5, "high", engaged=True)
        if i in (0, 1, 10, 11):
            print(f"{left:>4}  {str(lead):>5}  {i / 10:3.1f}  {detector.detect.call_count:>6}"
                  f"  {len(boxes):>5}  {plan.cap * 3.6:>7.2f}  {plan.brake:>5.2f}  {plan.mode}")


if __name__ == "__main__":
    print("left   lead    s  checks  boxes  cap_kmh  brake  mode")
    probe(34)  # inside 0.036 * 960 = 34.56 px
    probe(35)  # one pixel farther right
    probe(34, lead=True)
