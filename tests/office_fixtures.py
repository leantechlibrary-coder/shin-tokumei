"""テスト用の Word・Excel ファイルを作る。隠れた場所に実名を仕込む。

python-docx や openpyxl では作れない場所（変更履歴、スレッド形式のコメント、ピボットの元データなど）にも
入れたいので、XMLを直接書いてZIPにする。
"""

from __future__ import annotations

import io
import zipfile

W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
       'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" ' \
       'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
       'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" ' \
       'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14"'
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _zip(parts: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            zf.writestr(name, data.encode("utf-8") if isinstance(data, str) else data)
    return buf.getvalue()


def _rels(items: list[tuple[str, str, str]], external: set[str] = frozenset()) -> str:
    out = [HEAD, f'<Relationships xmlns="{PKG_REL}">']
    for rid, typ, target in items:
        mode = ' TargetMode="External"' if rid in external else ""
        out.append(f'<Relationship Id="{rid}" Type="{REL_NS}/{typ}" Target="{target}"{mode}/>')
    out.append("</Relationships>")
    return "".join(out)


def _core(name: str) -> str:
    return (HEAD + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{name}の陳述書</dc:title><dc:creator>{name}</dc:creator>'
            f'<cp:lastModifiedBy>{name}</cp:lastModifiedBy><cp:keywords>{name}</cp:keywords>'
            '<dcterms:created xsi:type="dcterms:W3CDTF">2026-01-01T00:00:00Z</dcterms:created>'
            '</cp:coreProperties>')


def _app(name: str) -> str:
    return (HEAD + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
            f'<Company>{name}法律事務所</Company><Manager>{name}</Manager></Properties>')


def _custom(name: str) -> str:
    return (HEAD + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
            'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            '<property fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2" name="依頼者">'
            f'<vt:lpwstr>{name}</vt:lpwstr></property></Properties>')


def _p(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def make_docx(name: str = "山田太郎", phone: str = "03-1234-5678", body: list[str] | None = None,
              planted: bool = True, extra_body: str = "") -> bytes:
    """name を本文と隠れた場所に入れた Word。planted=False なら本文だけ。"""
    sei, mei = name[:2], name[2:]
    body = body if body is not None else [f"原告 {name} は、", f"連絡先 {phone}"]
    paras = "".join(_p(t) for t in body)
    if planted:
        paras += (
            # 名前が2つの文字要素に分かれている（Wordでよくある形）
            f'<w:p><w:r><w:t>被告代理人は{sei}</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>{mei}に連絡した。</w:t></w:r></w:p>'
            # 変更履歴：消した文字と入れた文字
            f'<w:p><w:del w:id="1" w:author="{name}" w:date="2026-01-01T00:00:00Z"><w:r><w:delText>{name}の古い住所</w:delText></w:r></w:del>'
            f'<w:ins w:id="2" w:author="{name}" w:date="2026-01-01T00:00:00Z"><w:r><w:t>新しい文 {name}</w:t></w:r></w:ins></w:p>'
            # コメントの印
            f'<w:p><w:commentRangeStart w:id="0"/><w:r><w:t>本件</w:t></w:r><w:commentRangeEnd w:id="0"/>'
            '<w:r><w:commentReference w:id="0"/></w:r></w:p>'
            # 隠し文字
            f'<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>{name}</w:t></w:r></w:p>'
            # リンク（mailto と表示文字・ヒント）
            f'<w:p><w:hyperlink r:id="rIdLink" w:tooltip="{name}に送る"><w:r><w:t>{name}宛て</w:t></w:r></w:hyperlink></w:p>'
            # フィールド
            f'<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> AUTHOR "{name}" </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
            f'<w:p><w:fldSimple w:instr=" SUBJECT {name} "><w:r><w:t>件名</w:t></w:r></w:fldSimple></w:p>'
            # 図の代替テキストとテキストボックス
            f'<w:p><w:r><w:drawing><wp:inline><wp:docPr id="1" name="図 1" descr="{name}の写真" title="{name}"/>'
            f'<a:graphic><a:graphicData uri="x"><a:p><a:r><a:t>{name}のメモ</a:t></a:r></a:p></a:graphicData></a:graphic>'
            '</wp:inline></w:drawing></w:r></w:p>'
            # テキストボックス（中の段落は入れ子）
            f'<w:p><w:r><w:pict><w:txbxContent>{_p("箱の中 " + name)}</w:txbxContent></w:pict></w:r></w:p>'
            # しおりとコンテンツコントロール
            f'<w:p><w:bookmarkStart w:id="5" w:name="{name}"/><w:bookmarkEnd w:id="5"/></w:p>'
            f'<w:sdt><w:sdtPr><w:alias w:val="{name}"/><w:tag w:val="{name}"/></w:sdtPr><w:sdtContent>{_p("欄")}</w:sdtContent></w:sdt>'
            # 書式の変更履歴
            f'<w:p><w:r><w:rPr><w:b/><w:rPrChange w:id="9" w:author="{name}"><w:rPr/></w:rPrChange></w:rPr><w:t>太字</w:t></w:r></w:p>'
        )
    paras += extra_body
    doc = (HEAD + f"<w:document {W_NS}><w:body>{paras}"
           '<w:sectPr><w:headerReference w:type="default" r:id="rIdH"/><w:footerReference w:type="default" r:id="rIdF"/></w:sectPr>'
           "</w:body></w:document>")
    parts: dict[str, str | bytes] = {
        "word/document.xml": doc,
        "_rels/.rels": _rels([("rId1", "officeDocument", "word/document.xml"),
                              ("rId2", "metadata/core-properties", "docProps/core.xml"),
                              ("rId3", "extended-properties", "docProps/app.xml"),
                              ("rId4", "custom-properties", "docProps/custom.xml"),
                              ("rId5", "metadata/thumbnail", "docProps/thumbnail.jpeg")]).replace(
            f"{REL_NS}/metadata/core-properties",
            "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties").replace(
            f"{REL_NS}/metadata/thumbnail",
            "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"),
        "docProps/core.xml": _core(name),
        "docProps/app.xml": _app(name),
        "docProps/custom.xml": _custom(name),
        "docProps/thumbnail.jpeg": b"\xff\xd8\xff\xe0 fake",
    }
    rels = [("rIdH", "header", "header1.xml"), ("rIdF", "footer", "footer1.xml"),
            ("rIdS", "settings", "settings.xml")]
    external = set()
    if planted:
        rels += [("rIdC", "comments", "comments.xml"), ("rIdP", "people", "people.xml"),
                 ("rIdFn", "footnotes", "footnotes.xml"), ("rIdEn", "endnotes", "endnotes.xml"),
                 ("rIdLink", "hyperlink", f"mailto:{name}@example.jp")]
        external.add("rIdLink")
        parts["word/comments.xml"] = (HEAD + f"<w:comments {W_NS}><w:comment w:id=\"0\" w:author=\"{name}\" "
                                      f"w:initials=\"YT\">{_p(name + 'さんに確認')}</w:comment></w:comments>")
        parts["word/people.xml"] = (HEAD + '<w15:people xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml">'
                                    f'<w15:person w15:author="{name}"/></w15:people>')
        parts["word/footnotes.xml"] = (HEAD + f"<w:footnotes {W_NS}><w:footnote w:id=\"1\">{_p('脚注 ' + name)}</w:footnote></w:footnotes>")
        parts["word/endnotes.xml"] = (HEAD + f"<w:endnotes {W_NS}><w:endnote w:id=\"1\">{_p('文末 ' + name)}</w:endnote></w:endnotes>")
    parts["word/header1.xml"] = HEAD + f"<w:hdr {W_NS}>{_p(('ヘッダー ' + name) if planted else '見出し')}</w:hdr>"
    parts["word/footer1.xml"] = HEAD + f"<w:ftr {W_NS}>{_p(('フッター ' + phone) if planted else '1')}</w:ftr>"
    parts["word/settings.xml"] = (HEAD + f'<w:settings {W_NS}><w:trackRevisions/>'
                                  + (f'<w:attachedTemplate r:id="rIdT"/><w:docVars><w:docVar w:name="x" w:val="{name}"/></w:docVars>'
                                     if planted else "") + "</w:settings>")
    if planted:
        parts["word/_rels/settings.xml.rels"] = _rels([("rIdT", "attachedTemplate", f"file:///C:/Users/{name}/t.dotx")],
                                                      external={"rIdT"})
    parts["word/_rels/document.xml.rels"] = _rels(rels, external)
    ct = [HEAD, '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
          '<Default Extension="xml" ContentType="application/xml"/>',
          '<Default Extension="jpeg" ContentType="image/jpeg"/>',
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>',
          '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
          '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>',
          '<Override PartName="/docProps/custom.xml" ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml"/>',
          '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>',
          "</Types>"]
    parts["[Content_Types].xml"] = "".join(ct)
    return _zip(parts)


S_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' \
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def make_xlsx(name: str = "山田太郎", phone: str = "03-1234-5678", account: str = "1234567",
              sheet_name: str | None = None, extra_cells: str = "") -> bytes:
    """name を共有文字列・数式・シート名・隠しシート・メモ・名前定義・グラフ・ピボットなどに入れた Excel。"""
    sei = name[:2]
    sheet_name = sheet_name or f"{name}の表"
    shared = [f"原告 {name}", phone, "番号", f"{name}"]
    sst = (HEAD + f'<sst {S_NS} count="{len(shared)}" uniqueCount="{len(shared)}">'
           + "".join(f"<si><t>{s}</t></si>" for s in shared[:3])
           # ふりがな付き
           + f'<si><t>{name}</t><rPh sb="0" eb="2"><t>ヤマダタロウ</t></rPh><phoneticPr fontId="1"/></si>'
           + "</sst>")
    sheet1 = (HEAD + f"<worksheet {S_NS}><sheetData>"
              '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
              f'<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>{account}</v></c></row>'
              f'<row r="3"><c r="A3" t="inlineStr"><is><t>直接 {name}</t></is></c>'
              f'<c r="B3" t="str"><f>"{sei}"&amp;"様"</f><v>{sei}様</v></c>'
              f"<c r=\"C3\"><f>'{sheet_name}'!A1</f><v>1</v></c>{extra_cells}</row>"
              '<row r="4" hidden="1"><c r="A4" t="s"><v>3</v></c></row>'
              "</sheetData>"
              f'<hyperlinks><hyperlink ref="A1" r:id="rIdL" display="{name}" tooltip="{name}"/></hyperlinks>'
              f'<headerFooter><oddHeader>&amp;C{name}</oddHeader><oddFooter>{phone}</oddFooter></headerFooter>'
              '<legacyDrawing r:id="rIdV"/>'
              "</worksheet>")
    sheet2 = (HEAD + f"<worksheet {S_NS}><sheetData>"
              f'<row r="1"><c r="A1" t="inlineStr"><is><t>隠しシートの {name}</t></is></c></row>'
              "</sheetData></worksheet>")
    wb = (HEAD + f"<workbook {S_NS}><fileSharing userName=\"{name}\"/>"
          f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/>'
          '<sheet name="控え" sheetId="2" state="hidden" r:id="rId2"/></sheets>'
          f"<definedNames><definedName name=\"依頼者\">\"{name}\"</definedName></definedNames>"
          "</workbook>")
    comments = (HEAD + f'<comments {S_NS}><authors><author>{name}</author></authors>'
                f'<commentList><comment ref="A1" authorId="0"><text><t>{name}に確認</t></text></comment></commentList></comments>')
    vml = (HEAD + '<xml xmlns:v="urn:schemas-microsoft-com:vml"><v:shape><v:textbox>'
           f"<div>{name}</div></v:textbox></v:shape></xml>")
    chart = (HEAD + '<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
             'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><c:chart>'
             f"<c:title><c:tx><c:rich><a:p><a:r><a:t>{name}の売上</a:t></a:r></a:p></c:rich></c:tx></c:title>"
             f"<c:ser><c:tx><c:strRef><c:f>'{name}の表'!$A$1</c:f><c:strCache><c:pt idx=\"0\"><c:v>原告 {name}</c:v></c:pt>"
             "</c:strCache></c:strRef></c:tx></c:ser></c:chart></c:chartSpace>")
    pivot = (HEAD + f'<pivotCacheDefinition {S_NS}><cacheSource type="worksheet"><worksheetSource ref="A1:B2" sheet="{name}の表"/>'
             f'</cacheSource><cacheFields count="1"><cacheField name="氏名"><sharedItems><s v="{name}"/></sharedItems>'
             "</cacheField></cacheFields></pivotCacheDefinition>")
    parts = {
        "xl/workbook.xml": wb,
        "xl/sharedStrings.xml": sst,
        "xl/worksheets/sheet1.xml": sheet1,
        "xl/worksheets/sheet2.xml": sheet2,
        "xl/comments1.xml": comments,
        "xl/drawings/vmlDrawing1.vml": vml,
        "xl/charts/chart1.xml": chart,
        "xl/pivotCache/pivotCacheDefinition1.xml": pivot,
        "docProps/core.xml": _core(name),
        "docProps/app.xml": _app(name),
        "_rels/.rels": _rels([("rId1", "officeDocument", "xl/workbook.xml"),
                              ("rId2", "metadata/core-properties", "docProps/core.xml"),
                              ("rId3", "extended-properties", "docProps/app.xml")]).replace(
            f"{REL_NS}/metadata/core-properties",
            "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"),
        "xl/_rels/workbook.xml.rels": _rels([("rId1", "worksheet", "worksheets/sheet1.xml"),
                                             ("rId2", "worksheet", "worksheets/sheet2.xml"),
                                             ("rId3", "sharedStrings", "sharedStrings.xml"),
                                             ("rId4", "pivotCacheDefinition", "pivotCache/pivotCacheDefinition1.xml")]),
        "xl/worksheets/_rels/sheet1.xml.rels": _rels([("rIdC", "comments", "../comments1.xml"),
                                                      ("rIdV", "vmlDrawing", "../drawings/vmlDrawing1.vml"),
                                                      ("rIdL", "hyperlink", f"mailto:{name}@example.jp")],
                                                     external={"rIdL"}),
        "[Content_Types].xml": (HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                '<Default Extension="xml" ContentType="application/xml"/>'
                                '<Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
                                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                                '<Override PartName="/xl/comments1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.comments+xml"/>'
                                "</Types>"),
    }
    return _zip(parts)
