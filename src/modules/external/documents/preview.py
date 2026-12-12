import os
import sys

import dxpdf
import pypdfium2

picture_side = 2000


def draw(source: str, folder: str, limit: int) -> int:
    dxpdf.convert_file(source, os.path.join(folder, "document.pdf"))
    document = pypdfium2.PdfDocument(os.path.join(folder, "document.pdf"))
    for number in range(min(len(document), limit)):
        page = document[number]
        picture = page.render(scale=picture_side / max(float(side) for side in page.get_size())).to_pil()
        picture.save(os.path.join(folder, "page" + format(number + 1, "02d") + ".png"))
    return len(document)


if __name__ == "__main__":
    print(draw(sys.argv[1], sys.argv[2], int(sys.argv[3])))
