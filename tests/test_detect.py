from shin_tokumei.core.detect import CANDIDATE, FUZZY, PATTERN, TABLE, Detector, key_of, lev1, names_in_filename
from shin_tokumei.core.table import ReplacementTable


def table_with(splitter, *names):
    t = ReplacementTable("事件", [])
    for n in names:
        t.add_person(n, splitter)
    return t


def statuses(hits):
    return [(h.status, h.text) for h in hits]


def test_key_normalizes_width_and_spaces():
    assert key_of("山田　太郎") == "山田太郎"
    assert key_of("０３－１２３４") == "03-1234"


def test_lev1():
    assert lev1("山田太郎", "山田次郎") == 1
    assert lev1("山田太郎", "山田太郎") == 0
    assert lev1("山田太郎", "田中一郎") == 2
    assert lev1("abcdef", "abcxdef") == 1


def test_table_words_found_across_spaces_and_lines(splitter):
    t = table_with(splitter, "山田 太郎")
    hits = Detector(t).detect("原告　山田\n太郎は")
    assert [(h.status, h.symbol) for h in hits] == [(TABLE, "氏A名A")]
    assert hits[0].text == "山田\n太郎"


def test_longest_first_and_parts(splitter):
    t = table_with(splitter, "山田 太郎")
    hits = Detector(t).detect("山田太郎と山田と太郎")
    assert [h.symbol for h in hits] == ["氏A名A", "氏A", "名A"]


def test_fuzzy_is_not_automatic(splitter):
    t = table_with(splitter, "山田 太郎")
    hits = Detector(t).detect("被告は山田次郎である")
    assert statuses(hits) == [(FUZZY, "山田次郎")]
    assert key_of(hits[0].base) == "山田太郎" and hits[0].symbol == "氏A名A"


def test_fuzzy_ignores_particles_and_short_words(splitter):
    t = table_with(splitter, "山田 太郎")
    assert all(h.status != FUZZY for h in Detector(t).detect("山田と太郎。山田太。"))
    t2 = table_with(splitter, "高橋 茂")  # 3文字は1文字違いを拾わない
    assert all(h.status != FUZZY for h in Detector(t2).detect("高橋繁"))


def test_one_char_word_needs_context(splitter):
    t = ReplacementTable("事件", [])
    t.add_entry("林", "氏")
    hits = Detector(t).detect("森林の林。林さんに会った。")
    assert statuses(hits) == [(TABLE, "林")]
    assert hits[0].start == 5


def test_numbers_do_not_match_inside_longer_numbers():
    t = ReplacementTable("事件", [])
    t.add_entry("1234567", "口座番号")
    assert Detector(t).detect("残高91234567") == []
    # 「番号」の後ろなら別の番号として隠す（置換表の口座番号の記号にはしない）
    assert [(h.text, h.kind, h.status) for h in Detector(t).detect("番号91234567")] == [("91234567", "番号", PATTERN)]
    hits = Detector(t).detect("番号 1234567 です")
    assert [(h.text, h.status) for h in hits] == [("1234567", TABLE)]


def test_patterns():
    hits = Detector(ReplacementTable("事件", [])).detect(
        "電話０３－１２３４－５６７８、〒100-0001 東京、a.b@example.co.jp、令和5年（ワ）第1234号、品川 300 あ 12-34")
    kinds = {(h.kind, h.status) for h in hits if h.status == PATTERN}
    assert kinds == {("電話番号", PATTERN), ("郵便番号", PATTERN), ("メール", PATTERN), ("事件番号", PATTERN),
                     ("車の登録番号", PATTERN)}


def test_dates_are_not_phone_numbers():
    assert Detector(ReplacementTable("事件", [])).detect("2023-12-13に提出") == []


def test_candidates():
    hits = Detector(ReplacementTable("事件", [])).detect(
        "原告山田太郎は、東京都千代田区丸の内一丁目1番1号に住む。高橋さんの口座番号 1234567。"
        "昭和55年1月2日生。株式会社ヤマダ商事。原告主張の通り。皆さん。")
    found = {(h.kind, h.text) for h in hits if h.status == CANDIDATE}
    assert ("氏名", "山田太郎") in found
    assert ("氏名", "高橋") in found
    assert ("住所", "東京都千代田区丸の内一丁目1番1号") in found
    assert ("口座番号", "1234567") in found
    assert ("生年月日", "昭和55年1月2日") in found
    assert ("会社", "株式会社ヤマダ商事") in found
    assert not any(t in ("主張", "皆") for _, t in found)


def test_rejected_candidates_and_symbols_are_skipped(splitter):
    det = Detector(ReplacementTable("事件", []), rejected={key_of("高橋")})
    assert all(h.text != "高橋" for h in det.detect("高橋さんが来た"))
    t = table_with(splitter, "山田 太郎")
    assert Detector(t).detect("【氏A名A】は") == []


def test_candidate_full_name_wins_over_surname_entry(splitter):
    t = ReplacementTable("事件", [])
    t.add_entry("山田", "氏")
    hits = Detector(t).detect("原告山田花子は")
    assert statuses(hits) == [(CANDIDATE, "山田花子")]


def test_names_in_filename():
    assert names_in_filename("山田太郎_訴状") == ["山田太郎"]
    assert names_in_filename("20231201_準備書面(1)") == []


def test_real_name_in_non_symbol_brackets_is_found(splitter):
    t = table_with(splitter, "山田 太郎")
    hits = Detector(t).detect("【申立人　山田太郎】の主張")
    assert [(h.status, h.text) for h in hits] == [(TABLE, "山田太郎")]
    # 手でマスクの記号や、置換表の記号の中は見ない
    assert Detector(t).detect("【マスク】と【氏A名A】") == []


def test_export_detector_keeps_table_surname_under_candidate():
    t = ReplacementTable("事件", [])
    t.add_entry("林", "氏")
    assert [(h.status, h.text) for h in Detector(t).detect("原告林花子は")] == [(CANDIDATE, "林花子")]
    assert [(h.status, h.text) for h in Detector(t, use_candidates=False).detect("原告林花子は")] == [(TABLE, "林")]


def test_dictionary_names_split_two_people_but_keep_given_names_whole():
    """名の次に姓が来たら別の人。千里・千秋・和泉など、姓にもありそうな名は切らない（本物の辞書で）。"""
    det = Detector(ReplacementTable("事件", []))
    for given in ("千里", "千秋", "和泉", "真弓", "大和", "小百合", "千代子"):
        name = "高橋" + given
        cands = [h.text for h in det.detect(f"本日、{name}が来所した。") if h.status == CANDIDATE]
        assert cands == [name], (name, cands)
    two = [h.text for h in det.detect("出席者は高橋千里\n山田太郎の二名である。") if h.status == CANDIDATE]
    assert two == ["高橋千里", "山田太郎"]


def test_spaced_names_at_line_end_and_kana_given_names():
    """「原告　四十物　ゆき」のように、行の終わりの名前・かなの名・辞書にない氏を拾う（架空の名前）。"""
    det = Detector(ReplacementTable("事件", []))

    def cands(text):
        return [h.text for h in det.detect(text) if h.status == CANDIDATE]

    # 行の終わりも名前の区切りにする（前は次の行とつながって拾えなかった）
    assert cands("原告　四十物　侑希\n住所　東京都") == ["四十物　侑希"]
    # 漢字の氏＋かなの名
    assert cands("原告　四十物　ゆき\n住所") == ["四十物　ゆき"]
    assert cands("申立人 鈴 ゆき\n") == ["鈴 ゆき"]
    assert cands("原告　四十物　ユキ\n") == ["四十物　ユキ"]
    # 敬称の前も、氏から拾う（前は名だけを拾って氏が残った）
    assert cands("四十物　ゆきさん\n") == ["四十物　ゆき"]
    # 前後の語が行の終わりにあって、名前が次の行
    assert cands("原告\n四十物侑希\n") == ["四十物侑希"]


def test_spaced_kana_rule_does_not_pick_verbs_or_common_words():
    det = Detector(ReplacementTable("事件", []))
    for text in ("被告　答弁　します\n", "原告　本人　として\n", "原告　答弁　なし\n", "原告　代理人　弁護士\n",
                 "原告らは、", "子どもさん", "お母さん", "申立人　について\n"):
        assert [h.text for h in det.detect(text) if h.status == CANDIDATE] == [], text


def test_kana_after_name_that_is_not_a_given_name_is_left_out():
    """「漢字の氏（名）＋かな」の形は、かなの部分を確かめる。「あて」「より」「まで」などは名前に入れない。"""
    t = ReplacementTable("事件", [])

    def found(text):
        return [key_of(h.text) for h in Detector(t).detect(text) if h.status == CANDIDATE]

    assert found("原告　山田太郎　あて") == ["山田太郎"]
    assert found("原告　山田　より") == ["山田"]
    assert found("被告　田中　まで") == ["田中"]
    assert found("原告　山田　として") == ["山田"]
    assert found("原告　山田太郎宛") == ["山田太郎"]
    assert found("被告あての書面です。本日より始めます。") == []
    # かなの名は今まで通り拾う。後ろの助詞は外す
    assert found("原告　田中　ゆき") == ["田中ゆき"]
    assert found("被告　田中　さくらは、") == ["田中さくら"]
    assert found("被告　田中　ユキは") == ["田中ユキ"]


def test_kana_given_names_ending_in_no_or_to_are_kept_whole():
    """「の」「と」で終わるかなの名や、辞書で名詞にならないかなの名も、まるごと拾う（ひなの・このは・かのん）。"""
    t = ReplacementTable("事件", [])

    def found(text):
        return [key_of(h.text) for h in Detector(t).detect(text) if h.status == CANDIDATE]

    assert found("被告　田中　ひなのは、") == ["田中ひなの"]
    assert found("原告　田中　このは") == ["田中このは"]
    assert found("原告　田中　このはは、") == ["田中このは"]
    assert found("原告　田中　かのん") == ["田中かのん"]
    assert found("原告　田中　かのんは、") == ["田中かのん"]
    assert found("被告　田中　ゆきのが") == ["田中ゆきの"]
    assert found("原告　田中　ひなのさんは") == ["田中ひなの"]
    assert found("原告　田中　ゆきとは、") == ["田中ゆきと"]
    assert found("原告　田中　はるのは、") == ["田中はるの"]
    assert found("原告田中ののかに") == ["田中ののか"]
    assert found("田中かのんさん") == ["田中かのん"]
    # 後ろに「代理人」などが続く「の」は助詞として外す。行が変わるときは外さない
    assert found("原告田中さくらの代理人") == ["田中さくら"]
    assert found("原告　田中　ひなの\n代理人弁護士　甲") == ["田中ひなの"]


def test_kana_that_is_grammar_after_a_surname_is_still_left_out():
    """かなの名を広く拾っても、氏の後ろの助詞・助動詞・動詞・副詞の形は名前に入れない（「あて」「より」の直しも保つ）。"""
    t = ReplacementTable("事件", [])

    def found(text):
        return [key_of(h.text) for h in Detector(t).detect(text) if h.status == CANDIDATE]

    for text, want in (("原告　山田太郎　あて", ["山田太郎"]), ("原告　山田　より", ["山田"]),
                       ("被告山田である。", ["山田"]), ("被告山田でした。", ["山田"]),
                       ("被告山田がいうように", ["山田"]), ("原告山田とは、", ["山田"]),
                       ("原告山田からは", ["山田"]), ("原告山田のみ", ["山田"]), ("被告山田ではない", ["山田"]),
                       ("原告山田はその主張を", ["山田"]), ("原告山田はなお", ["山田"]), ("原告山田はまだ", ["山田"]),
                       ("被告山田やその家族", ["山田"]), ("原告山田とともに", ["山田"]), ("原告山田らは", ["山田"]),
                       ("原告山田太郎はその後", ["山田太郎"]), ("原告山田の代理人", ["山田"]),
                       ("被告　答弁　します", []),
                       # 名の頭が助詞と同じ字でも、後ろまで読んで助詞なら氏だけ（「山田はす」にしない）
                       ("原告山田はすでに支払った", ["山田"]), ("原告山田はみとめる", ["山田"]),
                       ("原告山田はしらない", ["山田"]), ("原告山田はとても困った", ["山田"]),
                       ("原告山田はいま、", ["山田"]), ("原告山田はいた。", ["山田"]),
                       ("原告山田くんは", ["山田"])):
        assert found(text) == want, text
    # 頭が助詞と同じ字のかなの名は拾う
    for text, want in (("原告田中はるかは、", ["田中はるか"]), ("原告田中のぞみは、", ["田中のぞみ"]),
                       ("原告田中はなが来た", ["田中はな"]), ("原告田中ともみは", ["田中ともみ"]),
                       ("原告田中はやとは", ["田中はやと"])):
        assert found(text) == want, text


def test_name_without_end_particle():
    from shin_tokumei.core.detect import name_without_end_particle

    assert name_without_end_particle("田中かのんと") == ("田中かのん", "かのんと")
    assert name_without_end_particle("田中　ひなの") == ("田中　ひな", "ひなの")
    assert name_without_end_particle("田中さくら") is None
    assert name_without_end_particle("山田太郎") is None


def test_table_name_plus_particle_is_not_a_one_char_variant_of_a_longer_row():
    """置換表に「田中ゆきと」と「田中ゆき」があれば、「田中ゆきも」は「田中ゆき」＋助詞で、1文字違いの別人ではない。"""
    t = ReplacementTable("事件", [])
    t.add_person("田中ゆきと", parts=("田中", "ゆきと"))
    t.add_variant("田中ゆき", "田中ゆきと")
    hits = Detector(t).detect("田中ゆきも来た。")
    assert [(key_of(h.text), h.status) for h in hits] == [("田中ゆき", TABLE)]
    # 付いた字が助詞でなければ、別の名前かもしれないので今まで通り1文字違い（「ね」を見えたままにしない）
    hits = Detector(t).detect("田中ゆきね様")
    assert [(key_of(h.text), h.status) for h in hits] == [("田中ゆきね", FUZZY)]
    # 置換表に短い形がなければ、今まで通り1文字違いとして拾う
    t2 = ReplacementTable("事件", [])
    t2.add_person("田中ゆきと", parts=("田中", "ゆきと"))
    hits = Detector(t2).detect("田中ゆきも来た。")
    assert [(key_of(h.text), h.status) for h in hits] == [("田中ゆきも", FUZZY)]


# --- FAX番号・決まった形でない番号 ---

def _numbers(text, table=None):
    hits = Detector(table or ReplacementTable("事件", [])).detect(text)
    return [(h.text, h.kind, h.status) for h in hits if h.kind in ("番号", "FAX番号", "電話番号", "事件番号")]


def test_fax_number_gets_its_own_kind():
    assert _numbers("電話 03-1234-5678　FAX：03-1234-5679") == [
        ("03-1234-5678", "電話番号", PATTERN), ("03-1234-5679", "FAX番号", PATTERN)]
    assert _numbers("ファクス番号 045-123-4567") == [("045-123-4567", "FAX番号", PATTERN)]
    assert _numbers("ＦＡＸ０３－１１１１－２２２２") == [("０３－１１１１－２２２２", "FAX番号", PATTERN)]


def test_fax_number_already_in_table_keeps_its_row():
    t = ReplacementTable("事件", [])
    t.add_entry("03-1234-5679", "電話番号")
    hits = Detector(t).detect("FAX 03-1234-5679")
    assert [(h.kind, h.status, h.symbol) for h in hits] == [("電話番号", TABLE, "電話番号A")]


def test_numbers_after_labels_are_hidden():
    for text, num in [
        ("証明書番号 AB-1234-5678", "AB-1234-5678"),
        ("照会番号：1234567890", "1234567890"),
        ("お客様番号は12345678です", "12345678"),
        ("受付番号 第2024-001234号", "2024-001234"),
        ("No. 123456789", "123456789"),
        ("受付No.A-12345", "A-12345"),
        ("マイナンバー 1234 5678 9012", "1234 5678 9012"),
    ]:
        assert _numbers(text) == [(num, "番号", PATTERN)], text


def test_case_number_is_still_its_own_kind():
    assert _numbers("令和6年（ワ）第1234号　損害賠償請求事件") == [("令和6年（ワ）第1234号", "事件番号", PATTERN)]


def test_unlabeled_numbers_with_letters_or_hyphens_are_hidden():
    assert _numbers("ABC-123456の部品") == [("ABC-123456", "番号", PATTERN)]
    assert _numbers("T1234567890123") == [("T1234567890123", "番号", PATTERN)]
    assert _numbers("1234-5678-9012で") == [("1234-5678-9012", "番号", PATTERN)]


def test_long_digit_runs_are_only_candidates():
    assert _numbers("証明書 0012345") == [("0012345", "番号", CANDIDATE)]
    assert _numbers("請求 123456789") == [("123456789", "番号", CANDIDATE)]


def test_amounts_dates_units_and_articles_are_kept():
    for text in [
        "金額は1,234,567円です", "請求額 1234567", "長さは123456cmです", "123456789円", "123456789 円",
        "2024-01-15に", "令和6年1月15日に", "甲第12号証", "第3条", "第123456789号", "平成15年法律第57号",
        "No.1 の書類", "電話番号 12345", "1990-2000の間", "ISO9001", "COVID-19", "3.14159265",
        "約123456789人", "¥123456789", "https://example.jp/case/20240115123", "No. 1234 5678円",
    ]:
        assert _numbers(text) == [], text


def test_four_digit_value_after_label_is_not_taken_as_a_number():
    """「請求書No. 2023」の2023は年と同じ形。入れると「2023年(ワ)第8901号」「2023年1月1日」の年まで隠れる。"""
    assert _numbers("請求書No. 2023") == []
    assert _numbers("整理番号 A-1234") == [("A-1234", "番号", PATTERN)]


def test_case_number_is_hidden_whole_even_with_a_short_table_number():
    t = ReplacementTable("事件", [])
    t.add_entry("2023", "番号")
    assert _numbers("2023年(ワ)第8901号　損害賠償請求事件", t) == [("2023年(ワ)第8901号", "事件番号", PATTERN)]


def test_number_followed_by_another_number_is_cut_before_it():
    assert _numbers("受付番号 1234567 2024年1月1日受付") == [("1234567", "番号", PATTERN)]
    assert _numbers("No. 123456 500円") == [("123456", "番号", PATTERN)]


def test_numbers_in_csv_rows_and_guids():
    assert _numbers("山田,AB-1234-5678,東京") == [("AB-1234-5678", "番号", PATTERN)]
    assert _numbers("{00000000-000E-0000-0000-000001000000}") == []
