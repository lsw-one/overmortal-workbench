"""域外古路模板匹配：预加载 assets/images 下的 PNG，按文件名做 OpenCV 模板匹配。"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

IMAGE_DIR = Path(__file__).resolve().parents[1] / "assets" / "images"
IMAGE_CONFIDENCE = 0.65


def to_bgr(img: Image.Image) -> np.ndarray:
    """PIL RGB 截图转 OpenCV BGR 数组。"""
    return np.asarray(img)[:, :, ::-1].copy()


class TemplateMatcher:
    """按文件名查找模板（不同子目录下文件名互不重复），同时缓存灰度版本。"""

    def __init__(self, image_dir: Path = IMAGE_DIR) -> None:
        self.images: dict[str, np.ndarray] = {}
        for path in sorted(image_dir.rglob("*.png")):
            template = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if template is None:
                continue
            self.images[path.name] = template
            self.images[path.name + "_gray"] = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
        self._cache_screen = None
        self._cache: dict[tuple[str, bool], tuple[tuple[int, int], float, int, int]] = {}

    @property
    def count(self) -> int:
        return sum(1 for key in self.images if not key.endswith("_gray"))

    def match(self, screen: np.ndarray, img_name: str, use_gray: bool = False,
              custom_confidence: float | None = None):
        """返回 (中心点, 最高置信度, 命中矩形)；未达阈值时中心点与矩形为 None。

        同一帧画面上的同一模板只做一次 matchTemplate，原始结果按画面对象缓存（换帧即清空）。
        """
        template = self.images.get(Path(img_name).name + ("_gray" if use_gray else ""))
        if template is None:
            return None, 0.0, None
        if screen is not self._cache_screen:
            self._cache_screen = screen
            self._cache.clear()
        cache_key = (img_name, use_gray)
        cached = self._cache.get(cache_key)
        if cached is None:
            target = cv2.cvtColor(screen, cv2.COLOR_BGR2GRAY) if use_gray else screen
            result = cv2.matchTemplate(target, template, cv2.TM_CCOEFF_NORMED)
            _min_val, max_val, _min_loc, max_loc = cv2.minMaxLoc(result)
            h, w = template.shape[:2]
            cached = (max_loc, float(max_val), w, h)
            self._cache[cache_key] = cached
        max_loc, max_val, w, h = cached
        threshold = IMAGE_CONFIDENCE if custom_confidence is None else custom_confidence
        if max_val >= threshold:
            return (max_loc[0] + w // 2, max_loc[1] + h // 2), max_val, (max_loc[0], max_loc[1], w, h)
        return None, max_val, None

    def safe(self, screen: np.ndarray, img_name: str, min_conf: float = 0.7, min_bright: float = 0):
        """双门控匹配：置信度达标且命中区域平均灰度亮度不低于 min_bright。"""
        loc, max_val, rect = self.match(screen, img_name, custom_confidence=min_conf)
        if not loc or rect is None:
            return None, max_val
        x, y, w, h = rect
        crop = screen[y:y + h, x:x + w]
        if crop.size == 0:
            return None, max_val
        if float(np.mean(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))) < min_bright:
            return None, max_val
        return loc, max_val
