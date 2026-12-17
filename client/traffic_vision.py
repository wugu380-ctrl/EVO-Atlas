"""CPU-only YOLOX vehicle observations for images provided by the caller.

The detector has no screen, network, input-device or driving access. An empty
result means "no detection on this image". It cannot establish a clear road.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from threading import Lock

import numpy as np


_MODELS = {
    "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7": "YOLOX-Tiny",
    "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d": "YOLOX-Nano",
}
_CLASSES = {1: "bicycle", 2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
_SIDE = 416
_NIGHT_LUT = np.rint(255 * (np.arange(256) / 255) ** .68).astype(np.uint8)
Detection = tuple[str, float, int, int, int, int]


def _anchors():
    grids = []
    for stride in (8, 16, 32):
        size = _SIDE // stride
        y, x = np.indices((size, size), np.float32)
        grids.append(np.stack((x, y, np.full_like(x, stride)), axis=2).reshape(-1, 3))
    return np.concatenate(grids)


_ANCHORS = _anchors()


def _prepare(image, cv):
    if (not isinstance(image, np.ndarray) or image.dtype != np.uint8
            or image.ndim != 3 or image.shape[2] != 3 or not image.size):
        raise ValueError("需要非空 uint8 BGR 三通道图像")
    h, w = image.shape[:2]
    scale = _SIDE / max(h, w)
    width, height = max(1, int(w * scale)), max(1, int(h * scale))
    frame = np.full((_SIDE, _SIDE, 3), 114, dtype=np.uint8)
    frame[:height, :width] = cv.resize(image, (width, height), interpolation=cv.INTER_LINEAR)
    # Official 0.1.1rc0 ONNX weights consume unnormalized BGR with top-left alignment.
    blob = np.ascontiguousarray(frame.transpose(2, 0, 1)[None], np.float32)
    return blob, (w / width, h / height)


def _decode(output, width, height, scales, threshold, iou):
    if output.shape != (1, len(_ANCHORS), 85) or not np.isfinite(output).all():
        raise ValueError("YOLOX 输出格式或数值异常")
    rows = output[0]
    indices = np.flatnonzero(rows[:, 4] >= threshold)
    if not indices.size:
        return []
    # A non-vehicle class winning the full COCO classification rejects the box.
    scores = rows[indices, 5:]
    classes = scores.argmax(axis=1)
    confidence = rows[indices, 4] * scores.max(axis=1)
    keep = (confidence >= threshold) & np.isin(classes, tuple(_CLASSES))
    if not keep.any():
        return []
    indices, classes, confidence = indices[keep], classes[keep], confidence[keep]
    grid, stride = _ANCHORS[indices, :2], _ANCHORS[indices, 2:]
    centers = (rows[indices, :2] + grid) * stride
    radii = 0.5 * stride * np.exp(rows[indices, 2:4].clip(-12, 12))
    lo = np.clip((centers - radii) * scales, 0, (width, height))
    hi = np.clip((centers + radii) * scales, 0, (width, height))
    dims = hi - lo
    order = np.argsort(-confidence, kind="stable")
    order = order[(dims[order] >= 1).all(axis=1)]
    areas = dims[:, 0] * dims[:, 1]
    results = []
    # Class-agnostic NMS also merges conflicting car/truck labels for one vehicle.
    while order.size:
        j, order = order[0], order[1:]
        x1, y1 = np.floor(lo[j])
        x2, y2 = np.ceil(hi[j])
        results.append((_CLASSES[int(classes[j])], float(confidence[j]),
                        int(x1), int(y1), int(x2), int(y2)))
        if not order.size:
            break
        overlap = np.maximum(0, np.minimum(hi[j], hi[order]) - np.maximum(lo[j], lo[order]))
        intersection = overlap[:, 0] * overlap[:, 1]
        order = order[intersection <= iou * (areas[j] + areas[order] - intersection)]
    return results


class Detector:
    """Load a pinned 416x416 Megvii model. Use a worker separate from the driving loop.

    OpenCV thread settings apply process-wide. Pass threads=None to preserve them.
    """

    def __init__(self, path, *, threshold=0.30, iou=0.50, threads=4):
        if not (0 < threshold < 1 and 0 < iou < 1):
            raise ValueError("置信度和重叠阈值必须在 0 与 1 之间")
        path = Path(path)
        if path.stat().st_size not in (3659407, 20219662):
            raise ValueError("不是受支持的 YOLOX 模型，文件大小异常")
        data = path.read_bytes()
        self.sha256 = hashlib.sha256(data).hexdigest()
        if self.sha256 not in _MODELS:
            raise ValueError("YOLOX 模型 SHA-256 校验失败")
        self.name = _MODELS[self.sha256]
        import cv2
        self._cv = cv2
        if threads is not None:
            cv2.setNumThreads(max(1, int(threads)))
        # Parse only the bytes we just verified, including when the path is non-ASCII.
        self._net = cv2.dnn.readNetFromONNX(np.frombuffer(data, dtype=np.uint8))
        self._net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        # OpenCV's native backend defaults to CPU. The 5.x graph engine
        # warns on all target-setting calls, including an explicit CPU target.
        if cv2.getVersionMajor() < 5:
            self._net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        self._lock = Lock()
        self.threshold, self.iou = threshold, iou

    def detect(self, bgr: np.ndarray) -> list[Detection]:
        """Return (label, confidence, x1, y1, x2, y2) in the input image, x2/y2 exclusive."""
        blob, scales = _prepare(bgr, self._cv)
        height, width = bgr.shape[:2]
        with self._lock:
            self._net.setInput(blob)
            output = self._net.forward()
            return _decode(output, width, height, scales, self.threshold, self.iou)

    def detect_road(self, bgr: np.ndarray, night=False) -> list[Detection]:
        """Keep the full frame for close/crossing cars. At night also inspect a brighter road crop."""
        boxes = self.detect(bgr)
        height, width = bgr.shape[:2]
        if not night or width < 640 or height < 360:
            return boxes
        left, right = round(.2 * width), round(.8 * width)
        top, bottom = round(.25 * height), round(.75 * height)
        crop = self._cv.LUT(bgr[top:bottom, left:right], _NIGHT_LUT)
        for label, score, x1, y1, x2, y2 in self.detect(crop):
            # Truncated crop edges and broad nearby objects belong to the unmodified full view.
            if (score < .38 or min(x1, y1, right-left-x2, bottom-top-y2) < 3
                    or max(x2-x1, y2-y1) > .16 * width):
                continue
            x1, x2, y1, y2 = x1+left, x2+left, y1+top, y2+top
            area = (x2-x1) * (y2-y1)
            for _, _, a, b, c, d in boxes:
                overlap = max(0, min(x2, c)-max(x1, a)) * max(0, min(y2, d)-max(y1, b))
                if overlap > .56 * min(area, (c-a)*(d-b)):
                    break
            else:
                boxes.append((label, score, x1, y1, x2, y2))
        return sorted(boxes, key=lambda box: -box[1])


def _main():
    import argparse
    import json
    import cv2
    parser = argparse.ArgumentParser(description="离线测试单张道路图片")
    parser.add_argument("model", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    detector = Detector(args.model)
    image = cv2.imdecode(np.frombuffer(args.image.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    print(json.dumps(detector.detect(image)))


if __name__ == "__main__":
    _main()
