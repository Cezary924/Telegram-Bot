import html
import io
import zipfile

from modules.external.documents.word import namespace, schemas

space = 'xmlns:w="' + namespace + '"'
types = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="' + schemas +
         'package/2006/content-types"><Default Extension="rels" ContentType='
         '"application/vnd.openxmlformats-package.relationships+xml"/>'
         '<Default Extension="xml" ContentType="application/xml"/>'
         '<Override PartName="/word/document.xml" ContentType='
         '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
relations = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="' + schemas +
             'package/2006/relationships"><Relationship Id="rId1" Type="' + schemas +
             'officeDocument/2006/relationships/officeDocument" '
             'Target="word/document.xml"/></Relationships>')
plain_styles = ('<w:styles ' + space + '><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Arial"/>'
                '<w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" '
                'w:styleId="Normal"><w:rPr><w:sz w:val="24"/></w:rPr></w:style><w:style w:type="paragraph" '
                'w:styleId="Points"><w:basedOn w:val="Normal"/><w:pPr><w:numPr/><w:jc w:val="both"/></w:pPr></w:style>'
                '</w:styles>')


def run(text: str, look: str = "") -> str:
    return ('<w:r>' + ('<w:rPr>' + look + '</w:rPr>' if look else "") + '<w:t xml:space="preserve">' +
            html.escape(text, quote=False) + '</w:t></w:r>')


def paragraph(*runs: str, shape: str = "") -> str:
    return '<w:p>' + ('<w:pPr>' + shape + '</w:pPr>' if shape else "") + "".join(runs) + '</w:p>'


def cell(*content: str, shape: str = "") -> str:
    return '<w:tc><w:tcPr>' + shape + '</w:tcPr>' + ("".join(content) or paragraph()) + '</w:tc>'


def table(*rows: list[str]) -> str:
    return '<w:tbl>' + "".join('<w:tr>' + "".join(row) + '</w:tr>' for row in rows) + '</w:tbl>'


def prompt(text: str) -> str:
    return ('<w:sdt><w:sdtPr><w:showingPlcHdr/></w:sdtPr><w:sdtContent>' +
            run(text, '<w:rStyle w:val="PlaceholderText"/>') + '</w:sdtContent></w:sdt>')


def packed(files: dict[str, str]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        for name, content in files.items():
            package.writestr(name, content)
    return output.getvalue()


def paper(*content: str, header: str = "", styles: str = plain_styles) -> bytes:
    files = {'[Content_Types].xml': types, '_rels/.rels': relations, 'word/styles.xml': styles,
             'word/document.xml': '<w:document ' + space + '><w:body>' + "".join(content) +
                                  '<w:sectPr/></w:body></w:document>'}
    if header:
        files['word/header1.xml'] = '<w:hdr ' + space + '>' + header + '</w:hdr>'
    return packed(files)


strong = '<w:b/>'


def pattern() -> bytes:
    return paper(paragraph(run("MEETING PLAN", strong), shape='<w:jc w:val="center"/>'),
                 paragraph(run("Topic: ", strong), run("....................")),
                 paragraph(run("Room: ", strong), run("........ "), run("Date: ", strong), run("........")),
                 paragraph(run("Leader:", strong)),
                 table([cell(paragraph(run("Part", strong))), cell(paragraph(run("Time", strong)))],
                       [cell(paragraph(run("Opening"))), cell()]),
                 header=paragraph(run("Office no. ......")))


def old_plan() -> bytes:
    return paper(table([cell(paragraph(run("Subject of the meeting"))), cell(paragraph(run("Costs & dates")))],
                       [cell(paragraph(run("Led by"))), cell(paragraph(run("Anna Example")))]),
                 paragraph(run("5 min - greeting")))
