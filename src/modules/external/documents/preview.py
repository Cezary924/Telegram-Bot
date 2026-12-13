import os
import sys
import zipfile

import dxpdf
import pypdfium2
from PIL import Image, UnidentifiedImageError

picture_side = 2000
largest_picture = 60 * 1000 * 1000


def check_pictures(source: str) -> None:
    with zipfile.ZipFile(source) as package:
        for name in package.namelist():
            if not name.startswith("word/media/"):
                continue
            with package.open(name) as content:
                try:
                    width, height = Image.open(content).size
                except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
                    continue
            if width * height > largest_picture:
                raise ValueError("a picture is too large - " + str(width) + "x" + str(height))


def draw(source: str, folder: str, limit: int) -> int:
    check_pictures(source)
    dxpdf.convert_file(source, os.path.join(folder, "document.pdf"))
    document = pypdfium2.PdfDocument(os.path.join(folder, "document.pdf"))
    for number in range(min(len(document), limit)):
        page = document[number]
        picture = page.render(scale=picture_side / max(float(side) for side in page.get_size())).to_pil()
        picture.save(os.path.join(folder, "page" + format(number + 1, "02d") + ".png"))
    return len(document)


if __name__ == "__main__":
    print(draw(sys.argv[1], sys.argv[2], int(sys.argv[3])))
