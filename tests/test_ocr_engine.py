import shutil

import numpy as np
import pytest

from conftest import TINY_OCR, make_tiny_ocr, tiny_hashes
from shin_tokumei.core import ocr_engine
from shin_tokumei.core.ocr_engine import ModelsNotReady, OcrEngine, OcrLine, check_models


def test_tiny_models_run_and_give_char_boxes():
    img = np.full((200, 400, 3), 255, np.uint8)
    img[80:120, 40:360] = 0
    lines = make_tiny_ocr().recognize(img)
    assert isinstance(lines, list)
    for line in lines:
        assert isinstance(line, OcrLine)
        assert line.char_boxes is None or len(line.char_boxes) == len(line.text)


def test_hash_mismatch_stops(tmp_path):
    d = tmp_path / "onnx"
    shutil.copytree(TINY_OCR, d)
    with pytest.raises(ModelsNotReady):
        check_models(d, ocr_engine.MODEL_SHA256)  # 本物のハッシュとは合わない
    (d / "PP-OCRv6_medium_det" / "inference.onnx").write_bytes(b"broken")
    with pytest.raises(ModelsNotReady):
        OcrEngine(models_dir=d, expected_hashes=tiny_hashes()).recognize(np.zeros((64, 64, 3), np.uint8))


def test_missing_models_stop(tmp_path):
    with pytest.raises(ModelsNotReady):
        check_models(tmp_path / "none", ocr_engine.MODEL_SHA256)


def test_engine_has_no_download_code():
    src = (ocr_engine.__file__)
    text = open(src, encoding="utf-8").read()
    assert "urllib" not in text and "requests" not in text and "http" not in text.replace("https://huggingface", "")
