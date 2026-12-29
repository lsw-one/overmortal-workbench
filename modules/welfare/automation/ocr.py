"""共享 RapidOCR 引擎：优先 DirectML（GPU），不可用或运行异常时回退 CPU。

GPU 与 CPU 使用同一套 ONNX 模型和预处理参数，不做任何降采样或阈值调整。
CPU 路径限制线程数，避免 onnxruntime 默认占满全部核心造成瞬时高 CPU。
"""
from __future__ import annotations

import os
import threading

import numpy as np

_RUN_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_ENGINE = None
_USE_DML = False
_DML_FAILED = False  # 运行期 DirectML 出过错后，本进程不再尝试 GPU


def _cpu_threads() -> int:
    """CPU 推理线程数：多核机器限制到 2，4 核及以下 1，避免占满全部核心。"""
    return max(1, min(2, (os.cpu_count() or 4) // 4))


def _dml_available() -> bool:
    try:
        import onnxruntime as ort
        return "DmlExecutionProvider" in ort.get_available_providers()
    except Exception:  # noqa: BLE001 - 无法检测时按 CPU 处理
        return False


def _warmup_image() -> np.ndarray:
    import cv2
    img = np.full((160, 480, 3), 255, dtype=np.uint8)
    cv2.putText(img, "RapidOCR 1234567890", (16, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (0, 0, 0), 3, cv2.LINE_AA)
    return img


def _build_engine(use_dml: bool):
    from rapidocr_onnxruntime import RapidOCR
    threads = _cpu_threads()
    if use_dml:
        engine = RapidOCR(
            det_use_dml=True, cls_use_dml=True, rec_use_dml=True,
            intra_op_num_threads=threads, inter_op_num_threads=1,
        )
    else:
        engine = RapidOCR(intra_op_num_threads=threads, inter_op_num_threads=1)
    result, _ = engine(_warmup_image())
    if use_dml and not result:
        raise RuntimeError("DirectML 预热未识别到文字")
    return engine


def _get_engine():
    global _ENGINE, _USE_DML
    if _ENGINE is not None:
        return _ENGINE
    with _STATE_LOCK:
        if _ENGINE is None:
            engine = None
            use_dml = False
            if _dml_available() and not _DML_FAILED:
                try:
                    engine = _build_engine(True)
                    use_dml = True
                except Exception:  # noqa: BLE001 - DirectML 初始化失败回退 CPU
                    engine = None
            if engine is None:
                engine = _build_engine(False)
            _ENGINE, _USE_DML = engine, use_dml
    return _ENGINE


def _reset_engine() -> None:
    global _ENGINE, _USE_DML
    with _STATE_LOCK:
        _ENGINE = None
        _USE_DML = False


def run_ocr(image: np.ndarray):
    """用共享引擎识别图像，返回 RapidOCR 结果列表；失败返回 None（按未识别到文字处理）。

    DirectML 运行中途出错时自动销毁 GPU 会话并切回 CPU 重试本次识别。
    """
    global _DML_FAILED
    with _RUN_LOCK:
        try:
            engine = _get_engine()
            result, _ = engine(image)
            return result
        except Exception:  # noqa: BLE001 - OCR 不可用时视为没识别到文字
            if not _USE_DML:
                return None
            _DML_FAILED = True
        _reset_engine()
        try:
            engine = _get_engine()
            result, _ = engine(image)
            return result
        except Exception:  # noqa: BLE001
            return None
