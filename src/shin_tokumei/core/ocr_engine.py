"""日本語のOCR（PP-OCRv6 の ONNX 版モデルを onnxruntime で動かす）。PCの中だけで動く。

tokumei-desktop の tokumeiocr/ocr_engine.py（Opuさんの以前の作業）から、OCRの手順の部分を持ってきた。
PaddleOCR の「文字検出 → 行の切り出し → 文字認識」と同じ手順を、このファイルだけで行う
（PaddlePaddle・PaddleOCR・PaddleX・shapely は使わない）。手順と設定値は PaddleOCR 3.7 / PaddleX 3.7 の
OCR パイプラインに合わせてある。

  - モデルは models\\onnx\\ に置く（アプリと一緒に配る）。アプリはモデルをダウンロードしない。
  - 使う前にモデルのファイルの SHA-256 を確かめ、合わなければ使わずに止める。
  - モデルの出力が想定した形でなければ止める（空の結果のまま進んでマスク漏れにならないように）。

手順:
  1. 文字検出（DB）: 長辺を DET_LIMIT px に縮め（32の倍数）、正規化して推論。確率の地図を 0.3 で二値化し、
     輪郭ごとに最小外接矩形 → 平均の確率が 0.6 未満は捨てる → 1.5倍に広げる（pyclipper）→ 元の大きさに戻す
  2. 行を上から・左から並べ、行ごとに傾きを直して切り出す（縦長の行は90°回す）
  3. 文字認識（CTC）: 高さ48pxにそろえ、横長の順に6行ずつ推論。各位置で最も確からしい文字を取り、
     同じ文字の続きと空白記号を除く。確からしさは選んだ文字の確率の平均
"""

from __future__ import annotations

import hashlib
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

DET_MODEL = "PP-OCRv6_medium_det"
REC_MODEL = "PP-OCRv6_medium_rec"
MODEL_FILES = ("inference.onnx", "inference.yml")
# Hugging Face の PaddlePaddle/PP-OCRv6_medium_{det,rec}_onnx（Apache-2.0）の版とハッシュ。
# scripts/fetch_models.py（開発・ビルド用）がこの版を取ってきてハッシュを確かめる。アプリ自身は取りに行かない。
HF_REVISIONS = {
    DET_MODEL: "61323801669c338b7891481ec7bac61ce31b576a",
    REC_MODEL: "50c7eacafc52fa7bcf4194e8cd08e46f8558504b",
}
MODEL_SHA256 = {
    f"{DET_MODEL}/inference.onnx": "eb13b44b25bb36f89528b68720af8a61d9cf381176107f465db1757b65d086e1",
    f"{DET_MODEL}/inference.yml": "7298d5ead546584af2504d03355f881ac7a7bc0eb1e282d3e159277c1d0af871",
    f"{REC_MODEL}/inference.onnx": "9c09abf0957f7968c7586464b7397b84ad2387a0497a351af40e9acc71b673ba",
    f"{REC_MODEL}/inference.yml": "991b700facf5b50a7de193468207d5f4255b538dde0d312ae3b7c7a9b6873129",
}

DET_LIMIT = 1600
DET_LIMIT_TYPE = "max"
DET_MAX_SIDE = 4000
DET_THRESH = 0.3
DET_BOX_THRESH = 0.6
DET_UNCLIP = 1.5
REC_BATCH = 6


class ModelsNotReady(RuntimeError):
    """モデルが無い、またはハッシュが合わない。画面にそのまま出せる文にする。"""


class OcrResultError(RuntimeError):
    """モデルの出力が想定した形でない。"""


def default_models_dir() -> Path:
    """配布したアプリでは実行ファイルの隣の models\\onnx、開発中はリポジトリの models/onnx。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "models" / "onnx"
    return Path(__file__).resolve().parents[3] / "models" / "onnx"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_models(models_dir: Path, expected: dict[str, str] | None = MODEL_SHA256) -> None:
    """モデルのファイルがそろっていて、ハッシュが合うことを確かめる。合わなければ ModelsNotReady。"""
    for name in (DET_MODEL, REC_MODEL):
        for fn in MODEL_FILES:
            p = Path(models_dir) / name / fn
            if not p.is_file():
                raise ModelsNotReady("OCRのモデルが見つかりません。アプリを入れ直してください。")
            if expected is not None and sha256_of(p) != expected.get(f"{name}/{fn}"):
                raise ModelsNotReady("OCRのモデルが、確かめたものと違います。アプリを入れ直してください。")


@dataclass
class OcrLine:
    text: str
    poly: list[tuple[float, float]]  # 4点（画像ピクセル座標。左上から時計回り）
    score: float
    # 1文字ずつの枠（x0,y0,x1,y1。画像ピクセル）。char_boxes=True のときだけ。text と同じ長さ。
    char_boxes: list[tuple[float, float, float, float]] | None = field(default=None)


# ---------------------------------------------------------------------------
# モデルの設定（inference.yml）
# ---------------------------------------------------------------------------

def _ops(cfg: dict) -> dict:
    """PreProcess.transform_ops を {名前: 引数} に。"""
    out = {}
    for op in (cfg.get("PreProcess") or {}).get("transform_ops") or []:
        for k, v in op.items():
            out[k] = v or {}
    return out


def _scale(v) -> float:
    if v is None:
        return 1.0 / 255.0
    if isinstance(v, str):   # "1./255." のように書かれている
        num, _, den = v.partition("/")
        return float(num) / float(den) if den else float(num)
    return float(v)


@dataclass
class DetConfig:
    bgr: bool
    mean: tuple[float, float, float]
    std: tuple[float, float, float]
    scale: float
    max_candidates: int
    use_dilation: bool
    score_mode: str

    @classmethod
    def from_yaml(cls, cfg: dict) -> "DetConfig":
        ops = _ops(cfg)
        norm = ops.get("NormalizeImage", {})
        post = cfg.get("PostProcess") or {}
        if post.get("name") != "DBPostProcess":
            raise OcrResultError(f"文字検出のモデルの設定が想定と違います（{post.get('name')}）")
        return cls(bgr=ops.get("DecodeImage", {}).get("img_mode", "BGR") != "RGB",
                   mean=tuple(norm.get("mean", (0.485, 0.456, 0.406))),
                   std=tuple(norm.get("std", (0.229, 0.224, 0.225))),
                   scale=_scale(norm.get("scale")),
                   max_candidates=int(post.get("max_candidates", 1000)),
                   use_dilation=bool(post.get("use_dilation", False)),
                   score_mode=post.get("score_mode", "fast"))


@dataclass
class RecConfig:
    bgr: bool
    shape: tuple[int, int, int]        # (C, H, W)
    chars: list[str]                    # 0 番目は CTC の空白記号

    @classmethod
    def from_yaml(cls, cfg: dict) -> "RecConfig":
        ops = _ops(cfg)
        post = cfg.get("PostProcess") or {}
        if post.get("name") != "CTCLabelDecode" or not post.get("character_dict"):
            raise OcrResultError(f"文字認識のモデルの設定が想定と違います（{post.get('name')}）")
        shape = tuple(int(v) for v in ops.get("RecResizeImg", {}).get("image_shape", (3, 48, 320))[:3])
        chars = ["blank"] + [str(c) for c in post["character_dict"]] + [" "]
        return cls(bgr=ops.get("DecodeImage", {}).get("img_mode", "BGR") != "RGB", shape=shape, chars=chars)


def load_yaml(path: Path) -> dict:
    import yaml

    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ---------------------------------------------------------------------------
# 文字検出（DB）
# ---------------------------------------------------------------------------

def det_resize(img, limit: int = DET_LIMIT, limit_type: str = DET_LIMIT_TYPE, max_side: int = DET_MAX_SIDE):
    """PaddleX の DetResizeForTest（resize_image_type0）と同じ。(画像, (ratio_h, ratio_w))。"""
    import cv2

    h, w = img.shape[:2]
    if limit_type == "max":
        ratio = float(limit) / max(h, w) if max(h, w) > limit else 1.0
    elif limit_type == "min":
        ratio = float(limit) / min(h, w) if min(h, w) < limit else 1.0
    else:
        ratio = float(limit) / max(h, w)
    rh, rw = int(h * ratio), int(w * ratio)
    if max(rh, rw) > max_side:
        r = float(max_side) / max(rh, rw)
        rh, rw = int(rh * r), int(rw * r)
    rh = max(int(round(rh / 32) * 32), 32)
    rw = max(int(round(rw / 32) * 32), 32)
    if rh == h and rw == w:
        return img, (1.0, 1.0)
    return cv2.resize(img, (rw, rh)), (rh / float(h), rw / float(w))


def _mini_box(contour):
    """最小外接矩形の4点（左上・右上・右下・左下）と短い辺の長さ。"""
    import cv2

    rect = cv2.minAreaRect(contour)
    pts = sorted(list(cv2.boxPoints(rect)), key=lambda x: x[0])
    a, d = (0, 1) if pts[1][1] > pts[0][1] else (1, 0)
    b, c = (2, 3) if pts[3][1] > pts[2][1] else (3, 2)
    return [pts[a], pts[b], pts[c], pts[d]], min(rect[1])


def _box_score_fast(bitmap, box) -> float:
    import cv2
    import numpy as np

    h, w = bitmap.shape[:2]
    box = box.copy()
    xmin = max(0, min(math.floor(box[:, 0].min()), w - 1))
    xmax = max(0, min(math.ceil(box[:, 0].max()), w - 1))
    ymin = max(0, min(math.floor(box[:, 1].min()), h - 1))
    ymax = max(0, min(math.ceil(box[:, 1].max()), h - 1))
    mask = np.zeros((ymax - ymin + 1, xmax - xmin + 1), dtype=np.uint8)
    box[:, 0] = box[:, 0] - xmin
    box[:, 1] = box[:, 1] - ymin
    cv2.fillPoly(mask, box.reshape(1, -1, 2).astype(np.int32), 1)
    return cv2.mean(bitmap[ymin:ymax + 1, xmin:xmax + 1], mask)[0]


def _box_score_slow(bitmap, contour) -> float:
    import cv2
    import numpy as np

    h, w = bitmap.shape[:2]
    contour = np.reshape(contour.copy(), (-1, 2))
    xmin = np.clip(np.min(contour[:, 0]), 0, w - 1)
    xmax = np.clip(np.max(contour[:, 0]), 0, w - 1)
    ymin = np.clip(np.min(contour[:, 1]), 0, h - 1)
    ymax = np.clip(np.max(contour[:, 1]), 0, h - 1)
    mask = np.zeros((ymax - ymin + 1, xmax - xmin + 1), dtype=np.uint8)
    contour[:, 0] = contour[:, 0] - xmin
    contour[:, 1] = contour[:, 1] - ymin
    cv2.fillPoly(mask, contour.reshape(1, -1, 2).astype(np.int32), 1)
    return cv2.mean(bitmap[ymin:ymax + 1, xmin:xmax + 1], mask)[0]


def _unclip(box, ratio: float):
    import cv2
    import numpy as np
    import pyclipper

    area = cv2.contourArea(box)
    length = cv2.arcLength(box, True)
    distance = area * ratio / length
    offset = pyclipper.PyclipperOffset()
    offset.AddPath(box, pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
    try:
        return np.array(offset.Execute(distance))
    except ValueError:   # 広げた形が複数に分かれた（PaddleX と同じく最初のものを使う）
        return np.array(offset.Execute(distance)[0])


def db_boxes(pred, dest_w: int, dest_h: int, cfg: DetConfig, thresh: float = DET_THRESH,
             box_thresh: float = DET_BOX_THRESH, unclip_ratio: float = DET_UNCLIP):
    """確率の地図（H×W）から文字の行の4点を出す（PaddleX の DBPostProcess・box_type="quad"）。"""
    import cv2
    import numpy as np

    seg = pred > thresh
    if cfg.use_dilation:
        seg = cv2.dilate(seg.astype(np.uint8), np.array([[1, 1], [1, 1]]))
    height, width = seg.shape
    outs = cv2.findContours((seg * 255).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    contours = outs[1] if len(outs) == 3 else outs[0]
    boxes, scores = [], []
    for contour in contours[:cfg.max_candidates]:
        points, sside = _mini_box(contour)
        if sside < 3:
            continue
        points = np.array(points)
        score = (_box_score_fast(pred, points.reshape(-1, 2)) if cfg.score_mode == "fast"
                 else _box_score_slow(pred, contour))
        if box_thresh > score:
            continue
        box, sside = _mini_box(_unclip(points, unclip_ratio).reshape(-1, 1, 2))
        if sside < 5:
            continue
        box = np.array(box)
        for i in range(box.shape[0]):
            box[i, 0] = max(0, min(round(box[i, 0] * dest_w / width), dest_w))
            box[i, 1] = max(0, min(round(box[i, 1] * dest_h / height), dest_h))
        boxes.append(box.astype(np.int16))
        scores.append(score)
    return boxes, scores


def sort_boxes(boxes: list) -> list:
    """上から下、同じ高さ（10px 未満の差）なら左から（PaddleX の SortQuadBoxes）。"""
    out = sorted(boxes, key=lambda x: (x[0][1], x[0][0]))
    for i in range(len(out) - 1):
        for j in range(i, -1, -1):
            if abs(out[j + 1][0][1] - out[j][0][1]) < 10 and out[j + 1][0][0] < out[j][0][0]:
                out[j], out[j + 1] = out[j + 1], out[j]
            else:
                break
    return out


def crop_line(img, box):
    """行の4点で傾きを直して切り出す。縦長（高さ/幅 ≥ 1.5）なら90°回して横にする（上が左になる）。"""
    import cv2
    import numpy as np

    pts, _ = _mini_box(np.array(box).astype(np.int32))
    pts = np.array(pts, dtype=np.float32)
    w = int(max(np.linalg.norm(pts[0] - pts[1]), np.linalg.norm(pts[2] - pts[3])))
    h = int(max(np.linalg.norm(pts[0] - pts[3]), np.linalg.norm(pts[1] - pts[2])))
    std = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    m = cv2.getPerspectiveTransform(pts, std)
    out = cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)
    if out.shape[0] and out.shape[1] and out.shape[0] * 1.0 / out.shape[1] >= 1.5:
        out = np.rot90(out)
    return out


# ---------------------------------------------------------------------------
# 文字認識（CTC）
# ---------------------------------------------------------------------------

def rec_resize(img, shape: tuple[int, int, int], max_w: int = 3200):
    """高さを shape の H にそろえ、[-1,1] に正規化（PaddleX の OCRReisizeNormImg.resize）。

    戻り値: (C×H×W の配列, 文字のある幅)。幅は max(既定の幅, 縦横比どおりの幅)。
    """
    import cv2
    import numpy as np

    c, ih, iw = shape
    h, w = img.shape[:2]
    ratio = w / float(h)
    iw = int(ih * max(iw / ih, ratio))
    if iw > max_w:
        resized = cv2.resize(img, (max_w, ih))
        rw = iw = max_w
    else:
        rw = iw if math.ceil(ih * ratio) > iw else int(math.ceil(ih * ratio))
        resized = cv2.resize(img, (rw, ih))
    resized = resized.astype("float32").transpose((2, 0, 1)) / 255
    resized -= 0.5
    resized /= 0.5
    out = np.zeros((c, ih, iw), dtype=np.float32)
    out[:, :, 0:rw] = resized
    return out, rw


def ctc_decode(probs, chars: list[str]):
    """(T×C の確率) → (文字列, 確からしさ, 各文字の位置（T の何番目か）)。"""
    import numpy as np

    idx = probs.argmax(axis=-1)
    prob = probs.max(axis=-1)
    sel = np.ones(len(idx), dtype=bool)
    sel[1:] = idx[1:] != idx[:-1]
    sel &= idx != 0
    cols = np.where(sel)[0]
    text = "".join(chars[i] for i in idx[sel])
    conf = prob[sel]
    score = float(np.mean(conf)) if len(conf) else 0.0
    return text, score, [int(c) for c in cols]


def char_boxes_from_cols(text: str, cols: list[int], n_cols: float, poly, vertical: bool):
    """各文字の位置（CTC の何番目か）から、1文字ずつの枠を出す（x0,y0,x1,y1）。

    隣の文字との中間を境にする。最初の文字は行の始めから、最後の文字は行の終わりまで
    （行の枠は文字より少し広いので、はみ出さない側に倒す）。n_cols は行の幅に当たる位置の数（余白を除いた分）。
    """
    if not text or len(cols) != len(text) or n_cols <= 0:
        return None
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    start, size = (y0, y1 - y0) if vertical else (x0, x1 - x0)
    cell = size / n_cols
    centers = [(c + 0.5) * cell for c in cols]
    edges = [0.0] + [(a + b) / 2 for a, b in zip(centers, centers[1:])] + [size]
    out = []
    for a, b in zip(edges, edges[1:]):
        if vertical:
            out.append((x0, start + a, x1, start + b))
        else:
            out.append((start + a, y0, start + b, y1))
    return out


# ---------------------------------------------------------------------------
# エンジン
# ---------------------------------------------------------------------------

def _session(path: Path, threads: int | None):
    import onnxruntime as ort

    # Windowsでは環境変数では利用状況の記録（ETW）が止まらないので、onnxruntime の関数でも止める
    off = getattr(ort, "disable_telemetry_events", None)
    if off is not None:
        off()
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    if threads:
        opts.intra_op_num_threads = int(threads)
        opts.inter_op_num_threads = 1
    return ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])


class OcrEngine:
    """recognize(画像) で行ごとの文字と位置を返す。

    models_dir・expected_hashes はテスト用（ふつうは省略。省略時は配布したモデルとそのハッシュ）。
    """

    def __init__(
        self,
        char_boxes: bool = True,
        cpu_threads: int | None = None,
        models_dir: Path | None = None,
        expected_hashes: dict[str, str] | None = MODEL_SHA256,
    ):
        self.char_boxes = char_boxes
        self.cpu_threads = cpu_threads
        self.models_dir = Path(models_dir) if models_dir else default_models_dir()
        self.expected_hashes = expected_hashes
        self._det = self._rec = None

    def _load(self):
        if self._det is not None:
            return
        check_models(self.models_dir, self.expected_hashes)
        det_dir, rec_dir = self.models_dir / DET_MODEL, self.models_dir / REC_MODEL
        self.det_cfg = DetConfig.from_yaml(load_yaml(det_dir / "inference.yml"))
        self.rec_cfg = RecConfig.from_yaml(load_yaml(rec_dir / "inference.yml"))
        det = _session(det_dir / "inference.onnx", self.cpu_threads)
        rec = _session(rec_dir / "inference.onnx", self.cpu_threads)
        if len(det.get_inputs()) != 1 or len(rec.get_inputs()) != 1:
            raise OcrResultError("OCRのモデルの入力が想定と違います（入力が1つでない）")
        self._det, self._rec = det, rec

    # --- 1. 文字検出 ---

    def detect(self, bgr):
        import numpy as np

        img = bgr if self.det_cfg.bgr else np.ascontiguousarray(bgr[:, :, ::-1])
        src_h, src_w = img.shape[:2]
        if src_h + src_w < 64:   # 小さすぎる画像は 32px 以上に広げる（PaddleX と同じ）
            pad = np.zeros((max(32, src_h), max(32, src_w), 3), np.uint8)
            pad[:src_h, :src_w] = img
            img = pad
        img, _ = det_resize(img)
        c = self.det_cfg
        alpha = np.array([c.scale / s for s in c.std], dtype=np.float32)
        beta = np.array([-m / s for m, s in zip(c.mean, c.std)], dtype=np.float32)
        x = (img.astype(np.float32) * alpha + beta).transpose((2, 0, 1))[None]
        out = self._det.run(None, {self._det.get_inputs()[0].name: np.ascontiguousarray(x, dtype=np.float32)})
        pred = np.asarray(out[0])
        if pred.ndim != 4 or pred.shape[0] != 1 or pred.shape[1] != 1 or pred.shape[2:] != x.shape[2:]:
            raise OcrResultError(f"文字検出の結果の形が想定と違います（{pred.shape}、入力 {x.shape}）")
        boxes, _ = db_boxes(pred[0, 0], src_w, src_h, self.det_cfg)
        return sort_boxes(boxes)

    # --- 3. 文字認識 ---

    def read_lines(self, crops):
        """切り出した行の画像（BGR）→ [(文字列, 確からしさ, 位置, 位置の数)]（入力と同じ順）。"""
        import numpy as np

        c = self.rec_cfg
        imgs = [im if c.bgr else np.ascontiguousarray(im[:, :, ::-1]) for im in crops]
        order = np.argsort(np.array([im.shape[1] / float(im.shape[0]) for im in imgs]), kind="stable")
        results: list = [None] * len(imgs)
        name = self._rec.get_inputs()[0].name
        for b in range(0, len(imgs), REC_BATCH):
            ids = order[b:b + REC_BATCH]
            normed = [rec_resize(imgs[i], c.shape) for i in ids]
            width = max(a.shape[2] for a, _ in normed)
            x = np.stack([np.pad(a, ((0, 0), (0, 0), (0, width - a.shape[2]))) for a, _ in normed]).astype(np.float32)
            probs = np.asarray(self._rec.run(None, {name: x})[0])
            if probs.ndim != 3 or probs.shape[0] != len(ids) or probs.shape[2] != len(c.chars):
                raise OcrResultError(f"文字認識の結果の形が想定と違います（{probs.shape}、"
                                     f"{len(ids)} 行・{len(c.chars)} 文字）")
            for k, i in enumerate(ids):
                text, score, cols = ctc_decode(probs[k], c.chars)
                n_cols = probs.shape[1] * normed[k][1] / float(width)
                results[i] = (text, score, cols, n_cols)
        return results

    def recognize(self, image, page_no: int | None = None) -> list[OcrLine]:
        """image: numpy配列（H×W×3, RGB）。行単位の結果を返す。page_no は使わない。"""
        import numpy as np

        self._load()
        bgr = np.ascontiguousarray(image[:, :, ::-1])
        boxes, crops = [], []
        for box in self.detect(bgr):
            crop = crop_line(bgr, box)
            if crop.size > 0 and crop.shape[0] > 0 and crop.shape[1] > 0:
                boxes.append(box)
                crops.append(crop)
        lines: list[OcrLine] = []
        if not crops:
            return lines
        for box, crop, (text, score, cols, n_cols) in zip(boxes, crops, self.read_lines(crops)):
            poly = [(float(x), float(y)) for x, y in box]
            cb = None
            if self.char_boxes:
                xs, ys = [p[0] for p in poly], [p[1] for p in poly]
                vertical = (max(ys) - min(ys)) > (max(xs) - min(xs)) * 1.5
                cb = char_boxes_from_cols(text, cols, n_cols, poly, vertical)
            lines.append(OcrLine(text, poly, float(score), cb))
        return lines
