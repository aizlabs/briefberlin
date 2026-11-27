"""Print the text of a PDF's first pages. Runs as its own process: stdin is the PDF.

The collector starts this file directly, so a malformed document can exhaust
only this process and its time limit.
"""

import io
import sys

from pypdf import PdfReader

PAGES = 5


def text(data: bytes, pages: int = PAGES) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() for page in reader.pages[:pages])


if __name__ == "__main__":
    sys.stdout.buffer.write(text(sys.stdin.buffer.read()).encode("utf8", "replace"))
