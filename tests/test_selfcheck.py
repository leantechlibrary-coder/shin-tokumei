"""ビルドの確かめ（--self-check）。本物のOCRモデルがないところでは OCR の段階だけ失敗する。"""

from shin_tokumei import selfcheck
from shin_tokumei.core import ocr_engine


def test_selfcheck_writes_report(tmp_path, monkeypatch):
    from conftest import FakeProtector

    monkeypatch.setattr("shin_tokumei.core.protect.default_protector", lambda: FakeProtector())
    out = tmp_path / "r.txt"
    code = selfcheck.run(str(out))
    lines = out.read_text(encoding="utf-8").splitlines()
    names = [ln.split(":")[0] for ln in lines]
    assert names == ["qt", "imports", "dictionary", "protect", "ocr_pdf", "result"]
    for ln in lines[:4]:
        assert ln.endswith(": ok"), ln
    try:
        ocr_engine.check_models(ocr_engine.default_models_dir())
        have = True
    except ocr_engine.ModelsNotReady:
        have = False
    assert (code == 0) == have
    assert "山田" not in out.read_text(encoding="utf-8")


def test_app_main_runs_selfcheck(tmp_path, monkeypatch):
    from shin_tokumei import app

    seen = []
    monkeypatch.setattr(selfcheck, "run", lambda report: seen.append(report) or 0)
    assert app.main(["x", "--self-check", str(tmp_path / "r.txt")]) == 0
    assert seen == [str(tmp_path / "r.txt")]
