"""Synthetic forward views only. No EVO, capture, device or local profile."""
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from road_paint import detect


WHITE = (218, 221, 217)
YELLOW = (25, 176, 221)


def road():
    img = np.full((540, 960, 3), (73, 74, 78), np.uint8)
    img[:253] = (170, 167, 135)
    return img


def mark(img, side, color=WHITE, spans=((286, 451),)):
    for a, b in spans:
        def pt(y, k):
            return (round(480 + side*(y-245)*1.07 + k*(y-245)*.042), y)
        cv2.fillConvexPoly(img, np.array([pt(a, -1), pt(a, 1), pt(b, 1), pt(b, -1)]), color)
    return img


def night(left=True, right=True, width=8):
    img = np.full((1440, 2560, 3), (28, 32, 33), np.uint8)
    img[930:] = (241, 248, 248)
    if left:
        cv2.line(img, (1240, 745), (1060, 905), WHITE, width, cv2.LINE_AA)
    if right:
        cv2.line(img, (1310, 740), (1620, 921), WHITE, width, cv2.LINE_AA)
    return img


class RoadPaint(unittest.TestCase):
    def test_glare_far_pair(self):
        for width in (4, 8, 12):
            img = night(width=width)
            self.assertTrue(detect(img), width)
            self.assertTrue(detect(cv2.resize(img, (960, 540))), width)
            self.assertFalse(detect(img, [('car', .83, 1200, 683, 1350, 814)]))
            self.assertFalse(detect(img, [('truck', .9, 1460, 733, 1730, 923)]))

    def test_glare_rejects_single_and_false_pairs(self):
        for left, right in ((True, False), (False, True), (False, False)):
            img = night(left, right)
            self.assertFalse(detect(img))
            cv2.rectangle(img, (1430, 707), (1690, 858), WHITE, 11)
            cv2.line(img, (1558, 856), (1558, 941), WHITE, 10)
            cv2.line(img, (913, 846), (1710, 910), WHITE, 8)
            self.assertFalse(detect(img))
        img = night(True, False)
        cv2.line(img, (1480, 740), (1800, 921), WHITE, 8)
        self.assertFalse(detect(img))
        img = night(False, False)
        sign = np.array([[1280, 718], [1060, 905], [1500, 905]])
        cv2.polylines(img, [sign], True, WHITE, 9)
        self.assertFalse(detect(img))

    def test_individual_stripes_and_scale(self):
        for side in (1, -1):
            for color in (YELLOW, WHITE):
                img = mark(road(), side, color)
                for size in ((960, 540), (640, 360), (960, 440), (1280, 720)):
                    self.assertTrue(detect(cv2.resize(img, size)), (side, color, size))

    def test_dashed_and_noisy(self):
        for color in (WHITE, YELLOW):
            img = mark(road(), -1, color, ((290, 306), (325, 348), (389, 425)))
            noise = np.random.default_rng(42).normal(0, 4, img.shape)
            self.assertTrue(detect(np.clip(img+noise, 0, 255).astype(np.uint8)))

    def test_pair_of_shorter_segments(self):
        img = mark(road(), -1, spans=((310, 393),))
        self.assertFalse(detect(img))
        self.assertTrue(detect(mark(img, 1, spans=((310, 393),))))

    def test_obstruction_and_scale(self):
        img = mark(mark(road(), 1), -1)
        self.assertFalse(detect(img, [('car', .9, 420, 257, 557, 318)]))
        self.assertFalse(detect(cv2.resize(img, (640, 360)), [('bus', .87, 300, 155, 400, 300)]))
        self.assertTrue(detect(img, [('car', .8, 80, 235, 265, 339)]))
        self.assertFalse(detect(mark(road(), 1), [('truck', .88, 530, 275, 765, 450)]))

    def test_no_marking(self):
        self.assertFalse(detect(road()))
        self.assertFalse(detect(mark(road(), -1, (25, 25, 223))))
        self.assertFalse(detect(mark(road(), 1, (106, 108, 110))))
        img = mark(road(), -1)
        cv2.fillConvexPoly(img, np.array([[0, 245], [467, 245], [146, 540], [0, 540]]), (22, 96, 27))
        self.assertFalse(detect(img))

    def test_hud_rails_buildings_lights(self):
        img = road()
        for x in range(15, 915, 65):
            cv2.rectangle(img, (x, 185), (x+61, 360), WHITE, 4)
        for y in range(315, 405, 30):
            cv2.line(img, (90, y+45), (900, y-25), WHITE, 6)
        cv2.putText(img, '65 km/h', (360, 490), cv2.FONT_HERSHEY_SIMPLEX, 1, WHITE, 3)
        cv2.circle(img, (807, 418), 92, WHITE, 5)
        cv2.circle(img, (421, 371), 12, YELLOW, -1)
        cv2.circle(img, (547, 371), 12, YELLOW, -1)
        self.assertFalse(detect(img))

    def test_bad_input(self):
        for bad in (None, np.zeros((0, 0, 3), np.uint8), road()[:, :, 1], road().astype(float)):
            self.assertFalse(detect(bad))
        for boxes in (None, [('car', 1, 52)], [('car', .8, 0, 0, 965, 300)]):
            self.assertFalse(detect(mark(road(), 1), boxes))


if __name__ == '__main__':
    unittest.main()
