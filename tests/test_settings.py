import json

from shin_tokumei.core.fixed_phrases import FixedPhrase
from shin_tokumei.core.settings import DEFAULT_CLIPBOARD_SECONDS, Settings, SettingsStore


def test_settings_roundtrip(tmp_path, protector):
    store = SettingsStore(protector, tmp_path)
    s = store.load()
    assert s.table_folder is None
    assert s.clipboard_clear_seconds == DEFAULT_CLIPBOARD_SECONDS
    s.table_folder = str(tmp_path / "表")
    s.clipboard_clear_seconds = 30
    s.mark_used(tmp_path / "表" / "事件.tokumei")
    store.save(s)
    s2 = store.load()
    assert s2.table_folder == s.table_folder
    assert s2.clipboard_clear_seconds == 30
    assert "事件.tokumei" in s2.recent


def test_broken_settings_fall_back(tmp_path, protector):
    (tmp_path / "settings.json").write_text("{broken", encoding="utf-8")
    assert SettingsStore(protector, tmp_path).load() == Settings()


def test_out_of_range_seconds_ignored(tmp_path, protector):
    (tmp_path / "settings.json").write_text(json.dumps({"clipboard_clear_seconds": 1}), encoding="utf-8")
    assert SettingsStore(protector, tmp_path).load().clipboard_clear_seconds == DEFAULT_CLIPBOARD_SECONDS


def test_phrases_are_encrypted(tmp_path, protector):
    store = SettingsStore(protector, tmp_path)
    assert store.load_phrases() == []
    phrases = [FixedPhrase.make("山田一郎", "代理人ヤマダ")]
    store.save_phrases(phrases)
    assert "山田".encode() not in store.phrases_path.read_bytes()
    assert store.load_phrases() == phrases
    # settings.json には実名を入れない
    store.save(Settings())
    assert "山田" not in store.settings_path.read_text(encoding="utf-8")


def test_output_dirs_are_separate_and_old_setting_is_carried_over(tmp_path, protector):
    (tmp_path / "settings.json").write_text(json.dumps({"last_output_dir": "C:/出す"}), encoding="utf-8")
    store = SettingsStore(protector, tmp_path)
    s = store.load()
    assert s.pdf_output_dir == "C:/出す" and s.office_output_dir == "C:/出す"  # 前の版は1つだった
    s.office_output_dir = None
    store.save(s)
    s2 = store.load()
    assert s2.pdf_output_dir == "C:/出す" and s2.office_output_dir is None
    assert "last_output_dir" not in json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
