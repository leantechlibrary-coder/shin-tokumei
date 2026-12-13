"""テスト用の小さな ONNX モデル（tests/fixtures/tiny_ocr/）を作る。作り直すときだけ使う（onnx が要る）。

    python tests/fixtures/make_tiny_models.py

本物の PP-OCRv6 と同じ入出力の形で、中身はごく単純:
  - 文字検出: 暗いところほど「文字らしい」（1 - 明るさ を強めたもの）
  - 文字認識: 横8pxごとに、暗ければ「あ」、明るければ空白記号。文字の種類は あ・い と空白
shin_tokumei.core.ocr_engine.OcrEngine の前処理・後処理・つなぎ方を、本物のモデルなしで確かめるため。
"""

from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

OUT = Path(__file__).resolve().parent / "tiny_ocr"


def det_model():
    x = helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, None, None])
    y = helper.make_tensor_value_info("sigmoid_0.tmp_0", TensorProto.FLOAT, [1, 1, None, None])
    k = numpy_helper.from_array(np.array(-6.0, dtype=np.float32), "k")
    b = numpy_helper.from_array(np.array(-3.0, dtype=np.float32), "b")
    nodes = [
        helper.make_node("ReduceMean", ["x"], ["m"], axes=[1], keepdims=1),   # 正規化した明るさ（暗いと負）
        helper.make_node("Mul", ["m", "k"], ["s"]),
        helper.make_node("Add", ["s", "b"], ["t"]),
        helper.make_node("Sigmoid", ["t"], ["sigmoid_0.tmp_0"]),
    ]
    g = helper.make_graph(nodes, "tiny_det", [x], [y], [k, b])
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)], ir_version=8)


def rec_model():
    x = helper.make_tensor_value_info("x", TensorProto.FLOAT, [None, 3, 48, None])
    y = helper.make_tensor_value_info("softmax_0.tmp_0", TensorProto.FLOAT, [None, None, 4])
    # 4種類: 空白記号・あ・い・スペース。暗さ d（-1〜1）に対して あ = 40d、空白記号 = 4
    w = numpy_helper.from_array(np.array([[0.0, 40.0, 0.0, 0.0]], dtype=np.float32), "w")
    b = numpy_helper.from_array(np.array([4.0, 0.0, -10.0, -10.0], dtype=np.float32), "b")
    neg = numpy_helper.from_array(np.array(-1.0, dtype=np.float32), "neg")
    shape = numpy_helper.from_array(np.array([0, -1, 1], dtype=np.int64), "shape")
    nodes = [
        helper.make_node("ReduceMean", ["x"], ["c"], axes=[1, 2], keepdims=1),          # N×1×1×W（明るさ -1〜1）
        helper.make_node("AveragePool", ["c"], ["p"], kernel_shape=[1, 8], strides=[1, 8]),  # N×1×1×T
        helper.make_node("Mul", ["p", "neg"], ["d0"]),
        helper.make_node("Reshape", ["d0", "shape"], ["d"]),                             # N×T×1（暗さ）
        helper.make_node("MatMul", ["d", "w"], ["l0"]),
        helper.make_node("Add", ["l0", "b"], ["l"]),
        helper.make_node("Softmax", ["l"], ["softmax_0.tmp_0"], axis=-1),
    ]
    g = helper.make_graph(nodes, "tiny_rec", [x], [y], [w, b, neg, shape])
    return helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)], ir_version=8)


DET_YML = """Global:
  model_name: PP-OCRv6_medium_det
PreProcess:
  transform_ops:
  - DecodeImage:
      channel_first: false
      img_mode: BGR
  - DetResizeForTest:
      resize_long: 960
  - NormalizeImage:
      mean: [0.485, 0.456, 0.406]
      order: hwc
      scale: 1./255.
      std: [0.229, 0.224, 0.225]
  - ToCHWImage: null
  - KeepKeys:
      keep_keys: [image, shape]
PostProcess:
  name: DBPostProcess
  thresh: 0.3
  box_thresh: 0.6
  max_candidates: 1000
  unclip_ratio: 1.5
"""

REC_YML = """Global:
  model_name: PP-OCRv6_medium_rec
PreProcess:
  transform_ops:
  - DecodeImage:
      channel_first: false
      img_mode: BGR
  - MultiLabelEncode:
      gtc_encode: NRTRLabelEncode
  - RecResizeImg:
      image_shape: [3, 48, 320]
  - KeepKeys:
      keep_keys: [image, label_ctc, label_gtc, length, valid_ratio]
PostProcess:
  name: CTCLabelDecode
  character_dict:
  - あ
  - い
"""


def main():
    for name, model, yml in (("PP-OCRv6_medium_det", det_model(), DET_YML),
                             ("PP-OCRv6_medium_rec", rec_model(), REC_YML)):
        d = OUT / name
        d.mkdir(parents=True, exist_ok=True)
        onnx.checker.check_model(model)
        onnx.save(model, d / "inference.onnx")
        (d / "inference.yml").write_text(yml, encoding="utf-8")
        print(d)


if __name__ == "__main__":
    main()
