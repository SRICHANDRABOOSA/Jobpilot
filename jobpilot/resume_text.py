"""Read plain text only. Never unpack user files onto disk or run embedded code."""

import re
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring

MAX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 100_000
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_text(data: bytes) -> str:
    with ZipFile(BytesIO(data)) as package:
        parts = package.infolist()
        if (
            len(parts) > 512
            or sum(p.file_size for p in parts) > 32 * 1024**2
            or any(p.flag_bits & 1 or p.filename.endswith("vbaProject.bin") for p in parts)
        ):
            raise ValueError("Choose a smaller DOCX without macros or encryption.")
        names = package.namelist()
        if (
            not data.startswith(b"PK\x03\x04")
            or names.count("word/document.xml") != 1
            or "[Content_Types].xml" not in names
        ):
            raise ValueError("This is not a valid Word document.")
        # Include contact details in page headers, text boxes and table cells.
        headers = sorted(n for n in names if re.fullmatch(r"word/header\d+.xml", n))
        footers = sorted(n for n in names if re.fullmatch(r"word/footer\d+.xml", n))
        lines = []
        size = 0
        for name in [*headers, "word/document.xml", *footers]:
            part = package.getinfo(name)
            size += part.file_size
            if size > 4 * 1024**2:
                raise ValueError("Too much XML for a résumé.")
            xml = fromstring(package.read(part), forbid_dtd=True)
            if name == "word/document.xml" and xml.tag != WORD + "document":
                raise ValueError("Missing Word document root.")
            # Paragraph boundaries cover tables too. Never follow external relationships.
            for node in xml.iter():
                if node.tag == WORD + "t":
                    lines.append(node.text or "")
                elif node.tag in (WORD + "br", WORD + "p"):
                    lines.append("\n")
                elif node.tag == WORD + "tab":
                    lines.append("\t")
        return "".join(lines)


def _pdf_text(data: bytes) -> str:
    if not data.startswith(b"%PDF-"):
        raise ValueError("Choose a PDF with selectable text.")
    # Bound the lifetime of pypdf on damaged PDFs, even in a threaded server.
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve())],
            input=data,
            capture_output=True,
            timeout=12,
            check=True,
        )
        return result.stdout.decode("utf-8")
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        raise ValueError("Use a readable, unlocked PDF of up to 20 pages, or export as TXT.") from None


def read_text(filename: str, data: bytes) -> str:
    if not data or len(data) > MAX_BYTES:
        raise ValueError("The résumé must be a nonempty file up to 5 MiB.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        text = _pdf_text(data)
    elif suffix == ".docx":
        try:
            text = _docx_text(data)
        except Exception:  # noqa: BLE001 - present the same safe error for parser and archive failures.
            raise ValueError("Use a valid, unlocked DOCX without macros or export as TXT.") from None
    elif suffix == ".txt":
        try:
            text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("Save the résumé as UTF-8 text.") from None
        if "\0" in text or text.startswith(("%PDF-", "PK\x03\x04")):
            raise ValueError("This file does not look like plain text.")
    else:
        raise ValueError("Upload a PDF, DOCX or TXT résumé.")
    if len(text) > MAX_TEXT:
        raise ValueError("Limit the résumé to 100,000 characters.")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\ufffe\uffff]", " ", text.replace("\r", "\n"))
    text = re.sub(r"[ \t]{3,}", "  ", text)
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    if text.count("\n") > 3000:
        raise ValueError("Limit the résumé to 3,000 lines.")
    if not any(c.isalpha() for c in text):
        raise ValueError("No selectable text found. Use a text-based PDF, DOCX or TXT.")
    return text


if __name__ == "__main__":
    import resource

    from pypdf import PdfReader

    resource.setrlimit(resource.RLIMIT_CPU, (8, 9))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    pdf = PdfReader(BytesIO(sys.stdin.buffer.read(MAX_BYTES)))
    if pdf.is_encrypted or len(pdf.pages) > 20:
        sys.exit(1)
    count = 0
    for page in pdf.pages:
        content = (page.extract_text() or "") + "\n"
        count += len(content)
        if count > MAX_TEXT:
            sys.exit(1)
        sys.stdout.buffer.write(content.encode("utf-8"))
