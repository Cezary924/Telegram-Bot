import io
import re
import zipfile
import zlib
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from lxml import etree

schemas = "http:" + "//schemas.openxmlformats.org/"
namespace = schemas + "wordprocessingml/2006/main"
main_part = "word/document.xml"
styles_part = "word/styles.xml"
margin_pattern = re.compile(r"word/(header|footer)\d*\.xml")
word14 = "{http:" + "//schemas.microsoft.com/office/word/2010/wordml}"
unpacked_limit = 100 * 1024 * 1024
marks_limit = 1000000
blocks_limit = 10000
paragraph_limit = 50000
compared_limit = 1000000
gap = re.compile(r"[.…_]{4,}|_{3,}|…{2,}|\u2002{3,}")
token = re.compile(r"[.…_]{3,}|\u2002{3,}|\w+|\s|[^\w\s]")
bolded = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
label_size = 60
labelled = re.compile(r"[^\n:]{1,60}:\s")
empty_mark = "(empty)"
cell_mark = " | "
line_mark = " ⏎ "
prompt_mark = "........"
empty_box, ticked_boxes = "☐", ("☒", "☑")
choice = re.compile(r"[☐☒☑]\s*([^☐☒☑\n]*)")
switches = {'bold': ("b", "bCs"), 'italic': ("i", "iCs")}
alignments = {'left': "left", 'center': "center", 'right': "right", 'justify': "both"}
look_order = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow",
              "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern",
              "position", "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs",
              "em", "lang", "eastAsianLayout", "specVanish", "oMath"]
shape_order = ["pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr",
               "suppressLineNumbers", "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap",
               "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid",
               "spacing", "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc", "textDirection",
               "textAlignment", "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"]


class Broken(Exception):
    pass


class Wrong(Exception):
    def __init__(self, key: str, **values) -> None:
        super().__init__(key)
        self.key, self.values = key, values


def w(name: str) -> str:
    return "{" + namespace + "}" + name


def element(name: str, attributes: dict | None = None, nsmap: dict | None = None) -> Any:
    return etree.XMLParser().makeelement(w(name), attributes, nsmap)


def value_of(node, name: str, attribute: str = "val") -> str | None:
    if node is None:
        return None
    found = node.find(w(name))
    return None if found is None else found.get(w(attribute), "")


def put(parent, name: str, order: list[str], **attributes) -> None:
    found = parent.find(w(name))
    if found is None:
        found = element(name)
        later = set(order[order.index(name) + 1:])
        place = next((index for index, child in enumerate(parent) if etree.QName(child).localname in later),
                     len(parent))
        parent.insert(place, found)
    for attribute, value in attributes.items():
        found.set(w(attribute), str(value))


def drop(parent, *names: str) -> None:
    for name in names:
        for found in parent.findall(w(name)):
            parent.remove(found)


def child_of(node, name: str):
    found = node.find(w(name))
    if found is None:
        node.insert(0, found := element(name))
    return found


# ----- runs -----

def is_hidden(node, root) -> bool:
    while node is not None and node is not root:
        if etree.QName(node).localname in ("drawing", "pict", "object", "del", "moveFrom"):
            return True
        node = node.getparent()
    return False


def runs_of(paragraph) -> list:
    return [run for run in paragraph.iter(w("r")) if not is_hidden(run, paragraph)]


def letters(node) -> str | None:
    name = etree.QName(node).localname
    if name == "t":
        return node.text or ""
    if name == "tab":
        return "\t"
    if name == "cr" or (name == "br" and node.get(w("type"), "textWrapping") == "textWrapping"):
        return "\n"
    return "-" if name == "noBreakHyphen" else None


def text_of(paragraph) -> str:
    return "".join(letters(node) or "" for run in runs_of(paragraph) for node in run)


def make_run(look, text: str):
    run = element("r")
    if look is not None:
        run.append(deepcopy(look))
    for number, piece in enumerate(text.split("\t")):
        if number:
            etree.SubElement(run, w("tab"))
        if piece:
            written = etree.SubElement(run, w("t"))
            written.text = piece
            written.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return run


def split_runs(paragraph) -> list[tuple[str, Any]]:
    pieces = []
    for run in runs_of(paragraph):
        look, parts = run.find(w("rPr")), []
        for node in list(run):
            if node is look:
                continue
            written = letters(node)
            if written is not None and etree.QName(node).localname == "t":
                parts += [(letter, make_run(look, letter)) for letter in written]
                continue
            kept = make_run(look, "")
            kept.append(node)
            parts.append((written or "", kept))
        for _, each in parts:
            run.addprevious(each)
        run.getparent().remove(run)
        pieces += [(letter, each) for letter, each in parts if letter]
    return pieces


def is_plain(run) -> bool:
    return run.tag == w("r") and all(node.tag in (w("t"), w("rPr")) for node in run)


def look_key(run) -> bytes:
    look = run.find(w("rPr"))
    return b"" if look is None or not len(look) else etree.tostring(look, method="c14n")


def join_runs(paragraph) -> None:
    for run in runs_of(paragraph):
        before = run.getprevious()
        if before is None or not is_plain(run) or not is_plain(before) or look_key(run) != look_key(before):
            continue
        merged = make_run(before.find(w("rPr")), text_of_run(before) + text_of_run(run))
        before.getparent().replace(before, merged)
        run.getparent().remove(run)


def text_of_run(run) -> str:
    return "".join(letters(node) or "" for node in run)


def unlabelled(look):
    look = element("rPr") if look is None else deepcopy(look)
    drop(look, "b", "bCs", "i", "iCs", "u")
    return look


def mark_look(paragraph):
    look = paragraph.find(w("pPr") + "/" + w("rPr"))
    if look is None:
        return None
    look = deepcopy(look)
    drop(look, "ins", "del", "moveFrom", "moveTo", "rPrChange")
    return look


def differences(before: list[str], after: list[str]) -> list[tuple[str, int, int, int, int]]:
    if len(before) * len(after) > compared_limit:
        return [("replace", 0, len(before), 0, len(after))]
    return SequenceMatcher(None, before, after, autojunk=False).get_opcodes()


def write(paragraph, text: str) -> list:
    text, strong = without_marks(text)
    pieces = split_runs(paragraph)
    old = "".join(letter for letter, _ in pieces)
    before, after = token.findall(old), token.findall(text)
    starts = [0]
    for each in before:
        starts.append(starts[-1] + len(each))
    for kind, begin, finish, start, end in reversed(differences(before, after)):
        if kind == "equal":
            continue
        low, high = starts[begin], starts[finish]
        added = "".join(after[start:end])
        if added:
            insert(paragraph, pieces, low, high, added, kind == "insert" and old[:low].rstrip().endswith(":"))
        for _, run in pieces[low:high]:
            run.getparent().remove(run)
    made = broken(paragraph)
    for each in made:
        join_runs(each)
    for fragment in strong:
        for each in made:
            restyle(each, {'bold': True}, fragment)
    return made


def without_marks(text: str) -> tuple[str, list[str]]:
    text = re.sub(r" *⏎ *", "\n", text)
    return bolded.sub(r"\1", text), bolded.findall(text)


def insert(paragraph, pieces: list, low: int, high: int, added: str, is_answer: bool) -> None:
    donors = [run for _, run in pieces[low:high] or pieces[max(0, low - 1):low] or pieces[:1]]
    look = donors[0].find(w("rPr")) if donors else mark_look(paragraph)
    if is_answer:
        look = unlabelled(look)
    made = []
    for number, line in enumerate(added.split("\n")):
        if number:
            made.append(element("r", {'break': "1"}))
        if line:
            made.append(make_run(look, line))
    if not donors:
        paragraph.extend(made)
    elif high > low or not low:
        for each in made:
            donors[0].addprevious(each)
    else:
        for each in reversed(made):
            donors[0].addnext(each)


def broken(paragraph) -> list:
    made = [paragraph]
    for mark in paragraph.xpath(".//*[@break]"):
        if mark.getparent() is not made[-1]:
            del mark.attrib['break']
            etree.SubElement(mark, w("br"))
            continue
        follower = bare_copy(made[-1])
        section = section_of(made[-1])
        if section is not None:
            follower[0].append(section)
        following = list(mark.itersiblings())
        mark.getparent().remove(mark)
        follower.extend(following)
        made[-1].addnext(follower)
        made.append(follower)
    return made


def bare_copy(paragraph):
    copied = element("p", nsmap=paragraph.nsmap)
    shape = paragraph.find(w("pPr"))
    if shape is not None:
        copied.append(deepcopy(shape))
        drop(copied[0], "sectPr")
    return copied


def wiped(paragraph):
    copied = bare_copy(paragraph)
    looks = [run.find(w("rPr")) for run in runs_of(paragraph) if text_of_run(run).strip()]
    if looks and looks[0] is not None:
        shape = child_of(copied, "pPr")
        drop(shape, "rPr")
        put(shape, "rPr", shape_order)
        shape.find(w("rPr")).extend(deepcopy(list(looks[0])))
    return copied


# ----- look -----

def restyle(paragraph, wanted: dict, fragment: str = "") -> bool:
    shape = {name: wanted[name] for name in ("alignment", "space_before", "space_after", "line_spacing")
             if wanted.get(name) is not None}
    if shape and not fragment:
        reshape(child_of(paragraph, "pPr"), shape)
    look = {name: value for name, value in wanted.items() if name not in shape and value is not None}
    if not look:
        return True
    pieces = split_runs(paragraph)
    text = "".join(letter for letter, _ in pieces)
    start = text.find(fragment)
    if start >= 0:
        for _, run in pieces[start:start + (len(fragment) or len(text))]:
            relook(child_of(run, "rPr"), look)
    join_runs(paragraph)
    if not fragment:
        shape = child_of(paragraph, "pPr")
        if shape.find(w("rPr")) is None:
            put(shape, "rPr", shape_order)
        relook(shape.find(w("rPr")), look)
    return start >= 0


def relook(look, wanted: dict) -> None:
    for name, tags in switches.items():
        for tag in tags if name in wanted else ():
            put(look, tag, look_order, val="1" if wanted[name] else "0")
    if 'underline' in wanted:
        put(look, "u", look_order, val="single" if wanted['underline'] else "none")
    if 'size' in wanted:
        for tag in ("sz", "szCs"):
            put(look, tag, look_order, val=round(wanted['size'] * 2))
    if 'color' in wanted:
        drop(look, "color")
        put(look, "color", look_order, val=wanted['color'])
    if 'font' in wanted:
        drop(look, "rFonts")
        put(look, "rFonts", look_order, ascii=wanted['font'], hAnsi=wanted['font'], cs=wanted['font'],
            eastAsia=wanted['font'])


def reshape(shape, wanted: dict) -> None:
    if 'alignment' in wanted:
        put(shape, "jc", shape_order, val=alignments[wanted['alignment']])
    for name, attribute in (("space_before", "before"), ("space_after", "after")):
        if name in wanted:
            put(shape, "spacing", shape_order, **{attribute: round(wanted[name] * 20)})
            for automatic in (attribute + "Autospacing", attribute + "Lines"):
                shape.find(w("spacing")).attrib.pop(w(automatic), None)
    if 'line_spacing' in wanted:
        put(shape, "spacing", shape_order, line=round(wanted['line_spacing'] * 240), lineRule="auto")


def section_of(paragraph):
    return paragraph.find(w("pPr") + "/" + w("sectPr"))


def copy_look(source, target) -> None:
    shape, own, section = source.find(w("pPr")), target.find(w("pPr")), section_of(target)
    if own is not None:
        target.remove(own)
    if shape is not None:
        target.insert(0, deepcopy(shape))
        drop(target[0], "sectPr")
    if section is not None:
        child_of(target, "pPr").append(section)
    look = next((run.find(w("rPr")) for run in runs_of(source) if text_of_run(run).strip()), mark_look(source))
    for run in runs_of(target):
        drop(run, "rPr")
        if look is not None:
            run.insert(0, deepcopy(look))
    join_runs(target)


# ----- filling -----

def labels_of(text: str) -> list[str]:
    return [part.strip() for part in gap.split(text) if re.search(r"\w", part)]


def is_label(text: str) -> bool:
    return text.strip().endswith(":") and len(text.strip()) <= label_size and "\n" not in text.strip()


def placed(text: str, value: str) -> str:
    gaps = list(gap.finditer(text))
    if not gaps:
        label = text.strip()
        if not is_label(text) or value.strip().startswith(label) or labelled.match(value):
            return value
        return text.rstrip() + " " + value.strip()
    if all(label.casefold() in value.casefold() for label in labels_of(text)):
        return value
    if len(gaps) > 1:
        raise Wrong("several_gaps")
    return text[:gaps[0].start()] + value.strip() + text[gaps[0].end():]


def choices_of(text: str) -> list[str]:
    return [label.strip(" ,;.") for label in choice.findall(text)]


def ticked(before: str, text: str) -> str:
    labels = {label.casefold() for label in choices_of(before)}
    text = text.replace("\ufe0f", "")
    if labels <= {label.casefold() for label in choices_of(text)}:
        return text
    wanted = {part.strip(" .☒☑").casefold() for part in re.split(r"[,;\n]|(?=[☒☑])", text)} - {""}
    if not wanted or not wanted <= labels:
        return text
    return choice.sub(lambda found: (ticked_boxes[0] if found.group(1).strip(" ,;.").casefold() in wanted
                                     else empty_box) + found.group(0)[1:], before)


# ----- document -----

@dataclass
class Block:
    number: int
    paragraph: Any
    original: Any
    place: str
    cell: Any = None
    made: list = field(default_factory=list)
    styles: list[tuple] = field(default_factory=list)
    is_filled: bool = False

    @property
    def paragraphs(self) -> list:
        return self.made or [self.paragraph]

    @property
    def text(self) -> str:
        return "\n".join(text_of(each) for each in self.paragraphs)


class Document:
    def __init__(self, data: bytes) -> None:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as package:
                if sum(each.file_size for each in package.infolist()) > unpacked_limit:
                    raise Broken("unpacks to too much")
                self.files = [(each, package.read(each)) for each in package.infolist()]
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError, OSError) as error:
            raise Broken(str(error)) from error
        content = {each.filename: found for each, found in self.files}
        if main_part not in content:
            raise Broken("there is no " + main_part)
        names = [main_part] + sorted(name for name in content if margin_pattern.fullmatch(name))
        if sum(content.get(name, b"").count(mark) for name in {*names, styles_part} for mark in (b"<", b"=")) > \
                marks_limit:
            raise Broken("has too much in it")
        self.parts = {name: self.parsed(content[name]) for name in names}
        self.styles = self.parsed(content[styles_part]) if styles_part in content else element("styles")
        self.blocks: dict[int, Block] = {}
        self.last = 0
        for name, root in self.parts.items():
            found = margin_pattern.fullmatch(name)
            holder = root.find(w("body")) if found is None else root
            if holder is None:
                raise Broken("there is no body")
            for paragraph, cell in self.walked(holder):
                if self.last >= blocks_limit:
                    raise Broken("has too many paragraphs")
                self.add(paragraph, found.group(1) if found else "body", cell)

    @staticmethod
    def parsed(data: bytes):
        try:
            return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True,
                                                          remove_comments=True, remove_pis=True))
        except etree.XMLSyntaxError as error:
            raise Broken(str(error)) from error

    def walked(self, holder, cell=None) -> Iterator[tuple]:
        for node in holder:
            if node.tag == w("p"):
                yield node, cell
            elif node.tag == w("tc"):
                if not is_covered(node):
                    yield from self.walked(node, node)
            elif node.tag in (w("tbl"), w("tr"), w("sdt"), w("sdtContent"), w("ins"), w("customXml"), w("smartTag")):
                yield from self.walked(node, cell)

    def add(self, paragraph, place: str, cell=None) -> Block:
        if len(text_of(paragraph)) > paragraph_limit:
            raise Broken("has too long a paragraph")
        self.last += 1
        self.blocks[self.last] = Block(self.last, paragraph, deepcopy(paragraph), place, cell)
        return self.blocks[self.last]

    def block(self, number: int) -> Block:
        if number not in self.blocks:
            raise Wrong("no_block", block=number)
        return self.blocks[number]

    def row_of(self, number: int):
        cell = self.block(number).cell
        if cell is None:
            raise Wrong("no_row", block=number)
        return nearest_row(cell)

    def in_row(self, row) -> list[Block]:
        return [block for block in self.blocks.values() if any(each is row for each in block.paragraph.iterancestors())]

    # ----- changing -----

    def completed(self, block: Block, text: str) -> str:
        before = self.shown(block.original)
        if "|" not in before:
            text = re.sub(r" *\| *", " ", text)
        text = ticked(before, text)
        gaps = list(gap.finditer(block.text)) if block.is_filled else []
        if len(gaps) == 1 and not all(label.casefold() in text.casefold() for label in labels_of(before)):
            return block.text[:gaps[0].start()] + text.strip() + block.text[gaps[0].end():]
        return text

    def fill(self, number: int, text: str, is_exact: bool = False) -> None:
        block = self.block(number)
        text = text if is_exact else self.completed(block, text)
        restored = deepcopy(block.original)
        for extra in block.made[1:]:
            extra.getparent().remove(extra)
        block.paragraph.getparent().replace(block.paragraph, restored)
        block.paragraph = restored
        if unveil(restored):
            block.original = deepcopy(restored)
        block.made = write(restored, text if is_exact else placed(self.shown(restored), text))
        tick_fields(restored)
        block.is_filled = True
        for each in block.styles:
            dressed(block, *each)

    def replace(self, number: int, text: str) -> None:
        is_exact = bool(gap.search(text) or is_label(text) or labelled.match(text))
        self.fill(number, text, is_exact)
        block = self.block(number)
        if is_exact and len(block.made) == 1:
            block.original, block.is_filled = deepcopy(block.paragraph), False
        elif is_exact:
            block.original, section = wiped(block.paragraph), section_of(block.made[-1])
            if section is not None:
                child_of(block.original, "pPr").append(deepcopy(section))

    @staticmethod
    def shown(paragraph) -> str:
        prompts = list(prompts_of(paragraph).values())
        marks = {run: prompt_mark if number == 0 else "" for runs in prompts for number, run in enumerate(runs)}
        return "".join(marks.get(run, text_of_run(run)) for run in runs_of(paragraph))

    def check(self, number: int, text: str) -> None:
        block = self.block(number)
        before, text = self.shown(block.original), self.completed(block, text)
        placed(before, text)
        if any(label.casefold() not in text.casefold() for label in choices_of(before)) or \
                len(choices_of(before)) > len(choices_of(text)):
            raise Wrong("choices", text=before.strip())

    def add_after(self, number: int, texts: list[str], like: int | None = None) -> list[int]:
        block, pattern = self.block(number), self.block(like or number)
        last, made = block.paragraphs[-1], []
        for text in texts:
            paragraph = wiped(pattern.paragraph)
            last.addnext(paragraph)
            added = self.add(paragraph, block.place, block.cell)
            added.made = write(paragraph, text)
            added.is_filled = True
            last = added.made[-1]
            made.append(added.number)
        return made

    def cells_in_row(self, number: int) -> int:
        return len(list(self.row_of(number).iter(w("tc"))))

    def add_row(self, number: int, texts: list[str]) -> list[int]:
        row, place = self.row_of(number), self.block(number).place
        if row.find(".//" + w("vMerge")) is not None:
            raise Wrong("merged_row", block=number)
        copied = deepcopy(row)
        cells = [cell for cell in copied.iter(w("tc"))]
        if len(texts) > len(cells) or copied.find(".//" + w("tbl")) is not None:
            raise Wrong("cells", cells=len(cells))
        row.addnext(copied)
        made = []
        for cell, text in zip(cells, texts + [""] * (len(cells) - len(texts))):
            pattern = wiped(next(cell.iter(w("p"))))
            for node in list(cell):
                if node.tag != w("tcPr"):
                    cell.remove(node)
            cell.append(pattern)
            added = self.add(pattern, place, cell)
            if text:
                added.made = write(pattern, text)
            added.is_filled = bool(text)
            made.append(added.number)
        return made

    def remove(self, numbers: list[int]) -> None:
        for number in numbers:
            block = self.block(number)
            holder = block.paragraph.getparent()
            if any(section_of(each) is not None for each in block.paragraphs):
                raise Wrong("section", block=number)
            kept = [each for each in holder if not any(each is one for one in block.paragraphs)
                    and each.tag in (w("p"), w("tbl"), w("sdt"))]
            around = (block.paragraph.getprevious(), block.paragraphs[-1].getnext())
            if not any(each.tag == w("p") for each in kept) or holder.tag == w("tc") and kept[-1].tag == w("tbl") or \
                    all(each is not None and each.tag == w("tbl") for each in around):
                holder.replace(block.paragraph, emptied := wiped(block.paragraph))
                block.paragraph, block.original, block.is_filled = emptied, deepcopy(emptied), True
            else:
                holder.remove(block.paragraph)
                del self.blocks[number]
            for extra in block.made[1:]:
                holder.remove(extra)
            block.made = []

    def remove_rows(self, numbers: list[int]) -> None:
        rows = []
        for number in numbers:
            row = self.row_of(number)
            if row.find(".//" + w("vMerge")) is not None:
                raise Wrong("merged_row", block=number)
            if not any(row is each for each in rows):
                rows.append(row)
        for row in rows:
            table = row.getparent()
            if len(table.findall(w("tr"))) == 1:
                raise Wrong("last_row")
            for block in self.in_row(row):
                del self.blocks[block.number]
            table.remove(row)

    def style(self, numbers: list[int], wanted: dict, fragment: str = "", like: int | None = None) -> None:
        pattern = deepcopy(self.block(like).paragraph) if like else None
        for number in numbers:
            block = self.block(number)
            if not dressed(block, wanted, fragment, pattern):
                raise Wrong("no_fragment", block=number)
            block.styles.append((wanted, fragment, pattern))

    # ----- reading -----

    def is_blank(self, block: Block) -> bool:
        if block.is_filled:
            return bool(gap.search(block.text))
        text = self.shown(block.paragraph)
        if gap.search(text) or (empty_box in text and not any(box in text for box in ticked_boxes)):
            return True
        if is_label(text):
            follower = self.blocks.get(block.number + 1)
            return follower is None or not (self.is_listed(follower) or self.is_empty(follower))
        return self.is_empty(block)

    def is_empty(self, block: Block) -> bool:
        return not self.shown(block.paragraph).strip() and (block.cell is not None or self.is_listed(block))

    def lost(self, number: int, text: str) -> str:
        block = self.block(number)
        if block.is_filled or self.is_blank(block):
            return ""
        before = self.shown(block.paragraph).strip()
        known = {word.casefold() for word in re.findall(r"\w+", text)}
        return before if any(word.casefold() not in known for word in re.findall(r"\w+", before)) else ""

    def is_listed(self, block: Block) -> bool:
        shape = block.paragraph.find(w("pPr"))
        return any(each is not None and each.find(w("numPr")) is not None
                   for each in [shape] + self.inherited(value_of(shape, "pStyle"), "pPr"))

    def place_of(self, number: int) -> str:
        block = self.block(number)
        labels = labels_of(self.shown(block.original))
        if not labels and block.cell is not None:
            first_one = next((each for each in self.in_row(self.row_of(number)) if each is not block), None)
            labels = labels_of(self.shown(first_one.original)) if first_one is not None else []
        return ", ".join(label.strip(" :") for label in labels)

    def blanks(self) -> list[int]:
        return [number for number, block in self.blocks.items() if self.is_blank(block)]

    def line(self, block: Block, is_numbered: bool, has_look: bool) -> str:
        text = self.shown(block.paragraph) if not block.made else block.text
        shown = line_mark.join(line.strip() for line in text.strip().split("\n"))
        if not shown and is_numbered:
            shown = empty_mark
        look = " {" + self.described(block) + "}" if has_look else ""
        return str(block.number) + look + ": " + shown if is_numbered else shown

    def lines(self, is_numbered: bool = True, has_look: bool = False) -> list[str]:
        found = {id(block.paragraph): block for block in self.blocks.values()}
        lines = []
        for name, root in self.parts.items():
            margin = margin_pattern.fullmatch(name)
            written = list(self.written(root if margin else root.find(w("body")), found, is_numbered, has_look))
            if margin and any(line.strip() for line in written):
                lines.append("[" + margin.group(1) + "]")
            lines += written if is_numbered or margin is None else [line for line in written if line]
        return lines

    def written(self, holder, found: dict, is_numbered: bool, has_look: bool) -> Iterator[str]:
        for node in holder:
            if node.tag == w("p") and id(node) in found:
                yield self.line(found[id(node)], is_numbered, has_look)
            elif node.tag == w("tr"):
                cells = [list(self.written(cell, found, is_numbered, has_look))
                         for cell in node.iter(w("tc")) if not is_covered(cell) and nearest_row(cell) is node]
                yield "[row] " + cell_mark.join(" / ".join(line for line in cell if line) for cell in cells)
            elif node.tag == w("tbl"):
                yield "[table]"
                yield from self.written(node, found, is_numbered, has_look)
                yield "[end of table]"
            elif node.tag in (w("sdt"), w("sdtContent"), w("ins"), w("customXml"), w("smartTag")):
                yield from self.written(node, found, is_numbered, has_look)

    def described(self, block: Block) -> str:
        written = [run for run in runs_of(block.paragraphs[0]) if text_of_run(run).strip()]
        look = written[0].find(w("rPr")) if written else mark_look(block.paragraph)
        shape = block.paragraphs[0].find(w("pPr"))
        chain = [look] + self.inherited(value_of(shape, "pStyle"), "rPr")
        shapes = [shape] + self.inherited(value_of(shape, "pStyle"), "pPr")
        size = first(chain, "sz")
        font = first(chain, "rFonts", "ascii")
        parts = [font or "", str(int(size) / 2).removesuffix(".0") if size and size.isdigit() else ""]
        parts += [name for name, tag in (("bold", "b"), ("italic", "i")) if is_on(first(chain, tag))]
        parts.append("underline" if first(chain, "u") not in (None, "none") else "")
        aligned = first(shapes, "jc")
        parts.append(next((name for name, each in alignments.items() if each == aligned), ""))
        return " ".join(part for part in parts if part)

    def inherited(self, style: str | None, name: str) -> list:
        known = {each.get(w("styleId")): each for each in self.styles.findall(w("style"))}
        if style is None:
            style = next((key for key, each in known.items()
                          if each.get(w("type")) == "paragraph" and each.get(w("default")) in ("1", "true")), None)
        chain, seen = [], set()
        while style in known and style not in seen:
            seen.add(style)
            chain.append(known[style].find(w(name)))
            style = value_of(known[style], "basedOn")
        return chain + [self.styles.find(w("docDefaults") + "/" + w(name + "Default") + "/" + w(name))]

    def saved(self, is_preview: bool = False) -> bytes:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            for each, content in self.files:
                if each.filename in self.parts:
                    root = self.parts[each.filename]
                    content = etree.tostring(unwrapped(root) if is_preview else root, xml_declaration=True,
                                             encoding="UTF-8", standalone=True)
                package.writestr(each.filename, content)
        return output.getvalue()


def dressed(block: Block, wanted: dict, fragment: str, pattern) -> bool:
    if pattern is not None:
        for paragraph in block.paragraphs:
            copy_look(pattern, paragraph)
    return any([restyle(paragraph, wanted, fragment) for paragraph in block.paragraphs])


def first(chain: list, name: str, attribute: str = "val") -> str | None:
    return next((found for found in (value_of(each, name, attribute) for each in chain) if found is not None), None)


def is_on(value: str | None) -> bool:
    return value is not None and value not in ("0", "false")


def is_covered(cell) -> bool:
    merged = value_of(cell.find(w("tcPr")), "vMerge")
    return merged is not None and merged != "restart"


def nearest_row(cell):
    return next(each for each in cell.iterancestors() if each.tag == w("tr"))


def unwrapped(root):
    root = deepcopy(root)
    for holder in root.xpath(".//w:p//w:sdt", namespaces={'w': namespace}):
        for node in holder.findall(w("sdtContent") + "/*"):
            holder.addprevious(node)
        holder.getparent().remove(holder)
    return root


def tick_fields(paragraph) -> None:
    for holder in [*paragraph.iter(w("sdt")), *paragraph.iterancestors(w("sdt"))]:
        mark = holder.find(w("sdtPr") + "/" + word14 + "checkbox/" + word14 + "checked")
        if mark is not None:
            text = "".join(text_of_run(run) for run in holder.iter(w("r")))
            mark.set(word14 + "val", "1" if any(box in text for box in ticked_boxes) else "0")


def prompts_of(paragraph) -> dict:
    found: dict = {}
    for run in runs_of(paragraph):
        holder = next((each for each in run.iterancestors(w("sdt")) if is_prompt(each)), None)
        if holder is not None:
            found.setdefault(holder, []).append(run)
    return found


def is_prompt(holder) -> bool:
    return holder.find(w("sdtPr") + "/" + w("showingPlcHdr")) is not None


def unveil(paragraph) -> bool:
    found = prompts_of(paragraph)
    for holder, (kept, *others) in found.items():
        drop(holder.find(w("sdtPr")), "showingPlcHdr")
        look = kept.find(w("rPr"))
        if look is not None:
            drop(look, "rStyle")
        kept.getparent().replace(kept, make_run(look, prompt_mark))
        for run in others:
            run.getparent().remove(run)
    return bool(found)
