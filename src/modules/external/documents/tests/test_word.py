import io
import time
import zipfile

import pytest
from lxml import etree

from modules.external.documents.tests.paper import (cell, old_plan, packed, paper, paragraph, pattern, prompt, run,
                                                    space, strong, table)
from modules.external.documents.word import Broken, Document, Wrong, gap, paragraph_limit, text_of_run, w, word14


def reopened(word: Document) -> Document:
    return Document(word.saved())


def looks(word: Document, number: int) -> list[tuple[str, bool]]:
    return [(text_of_run(each), each.find(w("rPr") + "/" + w("b")) is not None)
            for each in word.blocks[number].paragraph.iter(w("r"))]


def spacing(word: Document, number: int) -> dict[str, str]:
    found = word.blocks[number].paragraph.find(w("pPr") + "/" + w("spacing"))
    return {key.split("}")[1]: value for key, value in found.attrib.items()}


# ----- reading -----

def test_a_document_is_read_as_numbered_blocks():
    assert Document(pattern()).lines() == [
        "1: MEETING PLAN", "2: Topic: ....................", "3: Room: ........ Date: ........", "4: Leader:",
        "[table]", "[row] 5: Part | 6: Time", "[row] 7: Opening | 8: (empty)", "[end of table]",
        "[header]", "9: Office no. ......"]


def test_a_source_is_read_without_numbers():
    assert Document(old_plan()).lines(is_numbered=False) == [
        "[table]", "[row] Subject of the meeting | Costs & dates", "[row] Led by | Anna Example", "[end of table]",
        "5 min - greeting"]


def test_the_blank_places_are_gaps_and_empty_cells_and_points():
    word = Document(paper(paragraph(), paragraph(shape='<w:pStyle w:val="Points"/>'), paragraph(run("And so on...")),
                          paragraph(run("Name: ___")), table([cell(), cell(paragraph(run("x")))])))
    assert word.blanks() == [2, 4, 5]
    assert Document(pattern()).blanks() == [2, 3, 4, 8, 9]


def test_the_look_comes_from_the_text_the_style_and_the_defaults():
    word = Document(paper(paragraph(run("a", strong + '<w:sz w:val="32"/>')),
                          paragraph(run("b", '<w:i/><w:u w:val="single"/>'), shape='<w:pStyle w:val="Points"/>'),
                          paragraph(run("c", '<w:b w:val="0"/><w:rFonts w:ascii="Georgia"/>'))))
    assert word.lines(has_look=True) == ["1 {Arial 16 bold}: a", "2 {Arial 12 italic underline justify}: b",
                                         "3 {Georgia 12}: c"]


def test_tabs_breaks_and_fields_are_read():
    word = Document(paper('<w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t></w:r><w:del><w:r><w:t>gone'
                          '</w:t></w:r></w:del><w:hyperlink><w:r><w:t>d</w:t></w:r></w:hyperlink></w:p>'))
    assert word.blocks[1].text == "a\tb\ncd"
    assert word.lines() == ["1: a\tb ⏎ cd"]


def test_vertically_merged_cells_are_read_once():
    word = Document(paper(table([cell(paragraph(run("a")), shape='<w:vMerge w:val="restart"/>'), cell()],
                                [cell(shape='<w:vMerge/>'), cell()])))
    assert word.lines() == ["[table]", "[row] 1: a | 2: (empty)", "[row] 3: (empty)", "[end of table]"]


@pytest.mark.parametrize("data", [b"", b"nothing like it", packed({'a.txt': "a"}),
                                  packed({'word/document.xml': "<broken"}),
                                  packed({'word/document.xml': "<a/>"})])
def test_a_file_that_is_no_document_is_refused(data):
    with pytest.raises(Broken):
        Document(data)


def test_a_document_that_unpacks_to_too_much_is_refused(monkeypatch):
    monkeypatch.setattr("modules.external.documents.word.unpacked_limit", 100)
    with pytest.raises(Broken):
        Document(pattern())


@pytest.mark.parametrize("body", ["<w:p/>" * 10001, "<w:p><w:r><w:t>a</w:t></w:r></w:p>" * 9999 + "<w:b/>" * 950000,
                                  '<w:p a="" b="" c="" d=""/>' * 200001])
def test_a_small_file_with_too_much_in_it_is_refused(body):
    with pytest.raises(Broken, match="too m"):
        Document(paper(body))


def test_a_long_document_is_still_read():
    assert len(Document(paper(*(paragraph(run("word " * 20, strong)) for _ in range(9000)))).blocks) == 9000


def test_a_file_with_damaged_packing_is_refused():
    data = bytearray(Document(pattern()).saved())
    start = data.index(b"word/document.xml") + len("word/document.xml")
    data[start:start + 20] = b"\xff" * 20
    with pytest.raises(Broken):
        Document(bytes(data))


def test_comments_in_the_file_do_no_harm():
    word = Document(paper('<!-- a --><w:p><!-- b --><w:r><!-- c --><w:t>Topic: ....</w:t><?d e?></w:r></w:p>'))
    word.fill(1, "costs")
    assert word.lines() == ["1: Topic: costs"]


def test_a_cell_never_ends_with_a_table():
    inner = table([cell(paragraph(run("x")))])
    word = Document(paper(table([cell(paragraph(run("a")), inner, paragraph(run("b")))])))
    word.remove([3])
    assert [each.tag for each in word.blocks[3].paragraph.getparent()][-1] == w("p") and word.blocks[3].text == ""
    word.remove([1])
    assert 1 not in word.blocks


@pytest.mark.parametrize("text, value", [("☒ yes ☐ no", "1"), ("☐ yes ☐ no", "0")])
def test_the_field_of_a_box_follows_the_box(text, value):
    field = ('<w:sdt><w:sdtPr><w14:checkbox xmlns:w14="' + word14[1:-1] + '"><w14:checked w14:val="0"/></w14:checkbox>'
             '</w:sdtPr><w:sdtContent>' + run("☐") + '</w:sdtContent></w:sdt>')
    word = Document(paper('<w:p>' + field + run(" yes ☐ no") + '</w:p>'))
    word.fill(1, text)
    assert word.lines() == ["1: " + text]
    assert next(word.blocks[1].paragraph.iter(word14 + "checked")).get(word14 + "val") == value


@pytest.mark.parametrize("text, expected", [("Subject:", "2: Subject:"), ("Subject: ......", "2: Subject: ......"),
                                            ("Subject: costs", "2: Subject: costs"), ("costs", "2: Topic: costs")])
def test_a_replaced_label_is_not_added_to_the_old_one(text, expected):
    word = Document(pattern())
    word.replace(2, text)
    assert word.lines()[1] == expected and (2 in word.blanks()) is ("costs" not in text)


@pytest.mark.parametrize("text, then", [("Subject: costs", "Subject: budget"), ("Subject:\ncosts", "budget")])
def test_a_replaced_label_does_not_come_back(text, then):
    word = Document(pattern())
    word.replace(2, text)
    word.fill(2, then)
    assert word.block(2).text == then
    word = Document(pattern())
    word.replace(2, "Subject: costs")
    assert word.lost(2, "Subject: budget") == "Subject: costs"


wide = '<w:sectPr><w:pgSz w:orient="landscape"/></w:sectPr>'


def test_a_page_section_outlives_changes():
    def sections(changed: Document) -> list:
        return list(reopened(changed).parts['word/document.xml'].iter(w("pgSz")))

    content = paper(paragraph(run("First"), shape='<w:jc w:val="center"/>'), paragraph(run("Last"), shape=wide),
                    paragraph(run("Next")))
    word = Document(content)
    word.style([2], {}, like=1)
    assert len(sections(word)) == 1 and 'w:val="center"' in etree.tostring(word.blocks[2].paragraph).decode()
    for change, text in ((word.fill, "a\nb"), (word.replace, "Subject:\ncosts"), (word.fill, "c\nd")):
        change(2, text)
        assert len(sections(word)) == 1
        with pytest.raises(Wrong, match="section"):
            word.remove([2])


def test_two_tables_do_not_become_one():
    word = Document(paper(table([cell(paragraph(run("a")))]), paragraph(run("b")), table([cell(paragraph(run("c")))]),
                          paragraph(run("d"))))
    word.remove([2])
    assert word.lines().count("[table]") == 2 and word.blocks[2].text == ""


def test_long_repeated_text_is_written_at_once():
    word = Document(paper(paragraph(run("Topic: " + "yes no " * 5000))))
    started = time.monotonic()
    word.fill(1, "no yes " * 5000)
    assert word.blocks[1].text == "no yes " * 5000 and time.monotonic() - started < 5


def test_a_paragraph_without_an_end_is_refused():
    with pytest.raises(Broken, match="too long"):
        Document(paper(paragraph(run("a" * (paragraph_limit + 1)))))


def test_entities_are_not_resolved(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf8")
    data = packed({'word/document.xml': '<!DOCTYPE a [<!ENTITY s SYSTEM "' + secret.as_uri() + '">]><w:document '
                   + space + '><w:body><w:p><w:r><w:t>&s;'
                   '</w:t></w:r></w:p></w:body></w:document>'})
    assert "secret" not in "\n".join(Document(data).lines())


# ----- filling -----

@pytest.mark.parametrize("text", ["Costs & dates", "Topic: Costs & dates"])
def test_a_gap_is_filled_and_the_label_stays(text):
    word = Document(pattern())
    word.fill(2, text)
    assert looks(reopened(word), 2) == [("Topic: ", True), ("Costs & dates", False)]


def test_an_answer_after_a_bold_label_is_not_bold():
    word = Document(pattern())
    word.fill(4, "Anna Example")
    assert looks(word, 4) == [("Leader:", True), (" Anna Example", False)]


def test_a_block_with_several_gaps_needs_its_whole_text():
    word = Document(pattern())
    with pytest.raises(Wrong) as error:
        word.fill(3, "5a")
    assert error.value.key == "several_gaps"
    word.fill(3, "Room: 5a Date: 14.12.2026")
    assert looks(word, 3) == [("Room: ", True), ("5a ", False), ("Date: ", True), ("14.12.2026", False)]


def test_a_new_line_makes_a_new_paragraph_with_the_same_look():
    word = Document(paper(table([cell(paragraph(shape='<w:jc w:val="right"/><w:rPr><w:i/></w:rPr>'))])))
    word.fill(1, "one\ntwo ⏎ three")
    again = reopened(word)
    assert again.lines(has_look=True)[1] == ("[row] 1 {Arial 12 italic right}: one / 2 {Arial 12 italic right}: two / "
                                             "3 {Arial 12 italic right}: three")


def test_filling_again_starts_from_the_pattern():
    word = Document(pattern())
    word.fill(8, "one\ntwo\nthree")
    word.fill(8, "four")
    assert word.lines()[6] == "[row] 7: Opening | 8: four"
    assert reopened(word).lines() == word.lines()


def test_a_style_outlives_another_filling():
    word = Document(pattern())
    word.fill(2, "Costs")
    word.style([2], {'underline': True}, "Costs")
    word.fill(2, "Goals and Costs")
    last = [each for each in word.blocks[2].paragraph.iter(w("r"))][-1]
    assert text_of_run(last) == "Costs" and last.find(w("rPr") + "/" + w("u")) is not None


def test_stars_mean_bold_text():
    word = Document(pattern())
    word.fill(8, "a **very** b")
    assert looks(word, 8) == [("a ", False), ("very", True), (" b", False)]


def test_a_prompt_of_a_form_field_is_a_gap_and_gives_way():
    word = Document(paper(paragraph(run("Year: "), prompt("Click to write"))))
    assert word.lines() == ["1: Year: ........"] and word.blanks() == [1]
    word.fill(1, "2026/2027")
    word.fill(1, "2027/2028")
    saved = reopened(word)
    assert saved.lines() == ["1: Year: 2027/2028"] and saved.blanks() == []
    assert b"PlaceholderText" not in zipfile.ZipFile(io.BytesIO(word.saved())).read("word/document.xml")


def test_a_field_over_whole_paragraphs_is_filled():
    word = Document(paper('<w:sdt><w:sdtPr><w:showingPlcHdr/></w:sdtPr><w:sdtContent>' +
                          paragraph(run("Click to write", '<w:rStyle w:val="PlaceholderText"/>')) +
                          '</w:sdtContent></w:sdt>'))
    word.fill(1, "one")
    word.fill(1, "two")
    assert word.lines() == ["1: two"]


def test_pictures_and_bookmarks_stay_where_they_were():
    word = Document(paper('<w:p><w:r><w:drawing/></w:r><w:r><w:t>Topic: </w:t></w:r><w:bookmarkStart/></w:p>'))
    word.fill(1, "Topic: costs")
    assert [each.tag.split("}")[1] for each in word.blocks[1].paragraph] == ["r", "r", "bookmarkStart"]
    assert word.blocks[1].paragraph[0].find(w("drawing")) is not None


def test_the_rest_of_the_file_is_left_alone():
    data = pattern()
    saved = zipfile.ZipFile(io.BytesIO(Document(data).saved()))
    before = zipfile.ZipFile(io.BytesIO(data))
    assert saved.namelist() == before.namelist()
    assert saved.read("word/styles.xml") == before.read("word/styles.xml")


def test_the_preview_unpacks_fields_inside_a_line_only_for_itself():
    word = Document(paper(paragraph(run("Year: "), prompt("Click"))))
    word.fill(1, "2026")
    assert b"sdt" not in zipfile.ZipFile(io.BytesIO(word.saved(is_preview=True))).read("word/document.xml")
    assert b"sdt" in zipfile.ZipFile(io.BytesIO(word.saved())).read("word/document.xml")


@pytest.mark.parametrize("text, is_gap", [("....", True), ("……", True), ("___", True), ("   ", True),
                                          ("and so on...", False), ("…", False)])
def test_dots_are_a_gap_only_when_there_are_many(text, is_gap):
    assert bool(gap.search(text)) is is_gap


def test_the_page_settings_stay_with_the_last_of_the_new_paragraphs():
    word = Document(paper(paragraph(run("a"), shape='<w:sectPr/>'), paragraph(run("b"))))
    word.fill(1, "one\ntwo")
    assert [each.find(w("pPr") + "/" + w("sectPr")) is not None for each in word.blocks[1].paragraphs] == [False, True]


def test_the_gap_left_in_a_filled_block_takes_the_rest():
    word = Document(pattern())
    word.fill(3, "Room: 5a | Date: ........")
    assert 3 in word.blanks()
    word.fill(3, "1.09")
    assert word.lines()[2] == "3: Room: 5a Date: 1.09" and 3 not in word.blanks()


@pytest.mark.parametrize("text, is_blank", [("☐ yes ☐ no", True), ("☒ yes ☐ no", False), ("Methods:", True),
                                            ("Methods", False)])
def test_unticked_boxes_and_lonely_labels_are_blank(text, is_blank):
    assert (1 in Document(paper(paragraph(run(text)), paragraph(run("end")))).blanks()) == is_blank


@pytest.mark.parametrize("text, expected", [("in pairs", "☐ alone   ☒ in pairs   ☐ together"),
                                            ("☑\ufe0f in pairs", "☐ alone   ☒ in pairs   ☐ together"),
                                            ("☒ alone ☒ together", "☒ alone   ☐ in pairs   ☒ together"),
                                            ("Alone, together", "☒ alone   ☐ in pairs   ☒ together"),
                                            ("☐ alone ☒ in pairs ☐ together", "☐ alone ☒ in pairs ☐ together")])
def test_chosen_options_are_ticked_and_the_others_stay(text, expected):
    word = Document(paper(paragraph(run("☐ alone   ☐ in pairs   ☐ together")), paragraph(run("end"))))
    word.check(1, text)
    word.fill(1, text)
    assert word.lines()[0] == "1: " + expected and word.blanks() == []


@pytest.mark.parametrize("text", ["in fours", "☐ in pairs", "alone, in pairs and together"])
def test_options_are_never_dropped(text):
    word = Document(paper(paragraph(run("☐ alone   ☐ in pairs   ☐ together")), paragraph(run("end"))))
    with pytest.raises(Wrong) as error:
        word.check(1, text)
    assert error.value.key == "choices"


def test_a_label_of_a_list_is_not_blank():
    word = Document(paper(paragraph(run("Aims:")), paragraph(run("first"), shape="<w:numPr/>")))
    assert word.blanks() == []


@pytest.mark.parametrize("number, text, lost", [(1, "Plan", "MEETING PLAN"), (1, "The meeting plan", ""),
                                                (2, "Costs", ""), (8, "5 min", "")])
def test_a_ready_text_is_known_to_be_lost(number, text, lost):
    assert Document(pattern()).lost(number, text) == lost


# ----- adding and removing -----

def test_new_paragraphs_take_the_look_and_new_numbers():
    word = Document(paper(paragraph(run("one", strong), shape='<w:pStyle w:val="Points"/>'), paragraph(run("end"))))
    assert word.add_after(1, ["two", "three\nfour"]) == [3, 4]
    assert word.lines(has_look=True) == ["1 {Arial 12 bold justify}: one", "3 {Arial 12 bold justify}: two",
                                         "4 {Arial 12 bold justify}: three ⏎ four", "2 {Arial 12}: end"]
    word.add_after(1, ["plain"], like=2)
    assert word.lines(has_look=True)[1] == "5 {Arial 12}: plain"


def test_a_new_row_is_like_the_one_above():
    word = Document(pattern())
    assert word.add_row(7, ["Main part"]) == [10, 11]
    assert word.lines()[6:8] == ["[row] 7: Opening | 8: (empty)", "[row] 10: Main part | 11: (empty)"]
    assert word.blanks() == [2, 3, 4, 8, 9, 11]
    with pytest.raises(Wrong) as error:
        word.add_row(7, ["a", "b", "c"])
    assert error.value.key == "cells"


def test_rows_merged_down_are_not_added_nor_removed():
    word = Document(paper(table([cell(shape='<w:vMerge w:val="restart"/>')], [cell(shape='<w:vMerge/>')])))
    for change in (lambda: word.add_row(1, []), lambda: word.remove_rows([1])):
        with pytest.raises(Wrong) as error:
            change()
        assert error.value.key == "merged_row"


def test_a_removed_block_is_gone_and_a_cell_is_only_emptied():
    word = Document(pattern())
    word.fill(8, "one\ntwo")
    word.remove([4, 8])
    assert 4 not in word.blocks and word.lines()[5] == "[row] 7: Opening | 8: (empty)"
    assert 8 not in word.blanks()
    with pytest.raises(Wrong):
        word.fill(4, "x")


def test_a_row_is_removed_whole_but_never_the_last_one():
    word = Document(pattern())
    word.remove_rows([7, 8])
    assert word.lines()[4:7] == ["[table]", "[row] 5: Part | 6: Time", "[end of table]"]
    for number, key in ((5, "last_row"), (1, "no_row")):
        with pytest.raises(Wrong) as error:
            word.remove_rows([number])
        assert error.value.key == key


def test_a_paragraph_with_page_settings_stays():
    word = Document(paper(paragraph(run("a"), shape='<w:sectPr/>'), paragraph(run("b"))))
    with pytest.raises(Wrong) as error:
        word.remove([1])
    assert error.value.key == "section"


# ----- look -----

def test_the_look_changes_for_whole_blocks():
    word = Document(pattern())
    word.style([1, 4], {'bold': False, 'italic': True, 'size': 10.5, 'font': "Georgia", 'color': "FF0000",
                        'alignment': "right", 'space_before': 6, 'space_after': 0, 'line_spacing': 1.5})
    assert word.lines(has_look=True)[0] == "1 {Georgia 10.5 italic right}: MEETING PLAN"
    assert spacing(word, 1) == {'before': "120", 'after': "0", 'line': "360", 'lineRule': "auto"}


def test_the_look_changes_for_a_fragment():
    word = Document(paper(paragraph(run("one two three"))))
    word.style([1], {'bold': True, 'alignment': "center"}, "two")
    assert looks(word, 1) == [("one ", False), ("two", True), (" three", False)]
    with pytest.raises(Wrong) as error:
        word.style([1], {'bold': True}, "four")
    assert error.value.key == "no_fragment"


def test_the_look_is_copied_from_another_block():
    word = Document(pattern())
    word.style([7], {}, like=1)
    assert word.lines(has_look=True)[6].startswith("[row] 7 {Arial 12 bold center}: Opening")


def test_the_parts_of_a_look_keep_the_order_word_expects():
    word = Document(paper(paragraph(run("a", '<w:sz w:val="20"/><w:lang w:val="pl-PL"/>'),
                                    shape='<w:jc w:val="left"/>')))
    word.style([1], {'underline': True, 'color': "00FF00", 'bold': True, 'font': "Arial", 'space_after': 4})
    found = word.blocks[1].paragraph
    assert [each.tag.split("}")[1] for each in found.find(w("r") + "/" + w("rPr"))] == [
        "rFonts", "b", "bCs", "color", "sz", "u", "lang"]
    assert [each.tag.split("}")[1] for each in found.find(w("pPr"))] == ["spacing", "jc", "rPr"]
