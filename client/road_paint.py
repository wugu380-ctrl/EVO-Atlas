"""Single-frame evidence of road paint, not a lane, clearance or control decision."""
import math

import cv2
import numpy as np


def _stripes(roi, excluded, far=False):
    # Look for the full width of a stripe surrounded by darker asphalt on BOTH
    # sides. A single light/dark edge (curb, verge, building) is insufficient.
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (0, 0, 95 if far else 115), (179, 62, 255))
    mask |= cv2.inRange(hsv, (16, 82, 112 if far else 132), (38, 255, 255))
    mask[excluded != 0] = 0
    transitions = np.diff(np.pad(mask != 0, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    y, left = np.where(transitions > 0)
    right = np.where(transitions < 0)[1] - 1
    width = right - left + 1
    x = (left + right) // 2
    valid = ((left > 14) & (right < roi.shape[1]-15) & (width >= 2) &
             (width <= 13 + y*.12) & (np.abs(x-340) <= 124 + 1.48*y))
    y, x, left, right, width = (a[valid] for a in (y, x, left, right, width))
    if y.size < 40 or y.size > 2400:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.int16)
    light = gray[y, x]
    valid = np.ones(len(y), dtype=bool)
    for gap in (5, 12):
        l, r = left-gap, right+gap
        a, b = gray[y, l], gray[y, r]
        valid &= ((light-np.maximum(a, b) >= 39) & (np.abs(a-b) <= 47) &
                  (np.minimum(a, b) >= (7 if far else 15)) & (np.maximum(hsv[y, l, 1], hsv[y, r, 1]) < 100) &
                  (excluded[y, l] == 0) & (excluded[y, r] == 0))
    return x[valid], y[valid], width[valid]


def _glare_pair(roi, excluded):
    """Near pavement washed out. Require two independent distant stripes."""
    # Reject a closed sign, illuminated crossbar or solid panel across the
    # apparent lane. A pair of bright sloping edges alone could be a triangle.
    center = cv2.cvtColor(roi[30:79, 305:375], cv2.COLOR_BGR2GRAY)
    if np.any(np.count_nonzero(center >= 145, axis=1) >= 61):
        return False
    stripes = _stripes(roi, excluded, far=True)
    if stripes is None:
        return False
    x, y, width = stripes
    if not 68 <= len(y) <= 420:
        return False
    centers = np.zeros(excluded.shape, np.uint8)
    centers[y, x] = 255
    lines = cv2.HoughLinesP(centers, 1, np.pi/180, 14, minLineLength=34, maxLineGap=15)
    if lines is None:
        return False
    # Coordinates relative to (480,267) on a 960x540 image. A real pair
    # straddles the forward view and recedes to a single point near the horizon.
    sides = {1: [], -1: []}
    for x1, y1, x2, y2 in lines.reshape(-1, 4)[:32].tolist():
        if abs(y2-y1) < 22:
            continue
        slope = (x2-x1)/(y2-y1)
        root = x1 - slope*y1 - 340
        if not .60 <= abs(slope) <= 2.13 or abs(root) > 46:
            continue
        side = 1 if slope > 0 else -1
        if not 38 <= side*(root+63*slope) <= 149:
            continue
        use = (np.abs(x-340-root-y*slope) <= 3.2) & (width <= 14)
        rows = np.unique(y[use])
        if len(rows) < 34 or rows[0] > 31 or rows[-1] < 58:
            continue
        span = rows[-1]-rows[0]+1
        if span < 43 or len(rows) < .65*span or np.diff(rows).max() > 15:
            continue
        for other, k, support in sides[-side]:
            cross = (other-root)/(slope-k)
            if not (-23 <= cross <= 14 and abs(root+cross*slope) <= 29):
                continue
            if len(np.intersect1d(support, rows, assume_unique=True)) >= 30:
                return True
        sides[side].append((root, slope, rows))
    return False


def _perspective(shape, x, y, width):
    if y.size < 48 or y.size > 960:
        return False
    centers = np.zeros(shape, np.uint8)
    centers[y, x] = 255
    lines = cv2.HoughLinesP(centers, 1, np.pi/180, 17, minLineLength=40, maxLineGap=65)
    if lines is None:
        return False
    sides = {}
    for x1, y1, x2, y2 in lines.reshape(-1, 4)[:64].tolist():
        if abs(y2-y1) < 25:
            continue
        slope = (x2-x1)/(y2-y1)
        # x(y) must diverge from the centre near the horizon and reach
        # the near road. Exclude upright posts and nearly horizontal rails.
        if not .36 <= abs(slope) <= 2.18:
            continue
        root = x1 - slope*y1 - 340
        if abs(root-30*slope) > 105 or slope*(root+125*slope) <= 0:
            continue
        use = np.abs(x-340-root-y*slope) <= 4.5
        rows, idx = np.unique(y[use], return_index=True)
        if len(rows) < 40 or rows[-1] < 93 or rows[0] > 62:
            continue
        span = rows[-1]-rows[0]+1
        if span < 73 or len(rows) < .38*span:
            continue
        widths = width[use][idx]
        if np.median(widths) < 3:
            continue
        cuts = np.diff(rows)
        runs = np.diff(np.r_[0, np.flatnonzero(cuts > 3)+1, len(rows)])
        if runs.max() < 14 or cuts.max() > 51:
            continue
        broadens = np.median(widths[-16:]) >= np.median(widths[:16])*1.25
        dashed = np.count_nonzero(runs >= 12) >= 2 and np.any(cuts >= 8)
        if span >= 97 and len(rows) >= 49 and abs(slope)*span >= 55:
            if dashed or (runs.max() >= 67 and (broadens or span >= 119)):
                return True
        # Shorter markings require complementary, converging evidence.
        side = 1 if slope > 0 else -1
        if -side in sides:
            other, k = sides[-side]
            cross = (other-root)/(slope-k)
            if -98 < cross < 12 and 85 < abs(root-other+120*(slope-k)) < 545:
                return True
        sides[side] = (root, slope)
    return False


def detect(bgr, boxes=()):
    """Require visible white/yellow paint in a forward view. Boxes use input pixels."""
    if not isinstance(bgr, np.ndarray) or bgr.ndim != 3 or bgr.shape[2] != 3 or bgr.dtype != np.uint8:
        return False
    h, w = bgr.shape[:2]
    if w < 480 or h < 250 or not 1.29 <= w/h <= 2.46:
        return False
    excluded = np.zeros((178, 680), np.uint8)
    try:
        for _, score, x1, y1, x2, y2 in boxes:
            if not (0 <= score <= 1 and 0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
                return False
            if score < .3:
                continue
            if x1 < .54*w and x2 > .46*w and y2 >= .55*h and y1 < .81*h:
                return False
            a, b = math.floor(960*x1/w)-148, math.floor(540*y1/h)-275
            c, d = math.ceil(960*x2/w)-132, math.ceil(540*y2/h)-259
            cv2.rectangle(excluded, (a, b), (c, d), 255, -1)
    except (ValueError, TypeError, OverflowError):
        return False
    if (w, h) != (960, 540):
        bgr = cv2.resize(bgr, (960, 540), interpolation=cv2.INTER_LINEAR)
    # Glare changes the required evidence, never a positive result on its own.
    near = cv2.cvtColor(bgr[350:400, 400:560], cv2.COLOR_BGR2GRAY)
    if np.mean(near >= 210) >= .25:
        return _glare_pair(bgr[267:351, 140:820], excluded[:84])
    excluded = excluded[18:]
    stripes = _stripes(bgr[285:445, 140:820], excluded)
    return bool(stripes is not None and _perspective(excluded.shape, *stripes))
