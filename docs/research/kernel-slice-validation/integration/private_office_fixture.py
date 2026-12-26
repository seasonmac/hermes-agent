"""Write a deterministic reviewer fixture in the bounded DOCX and ODT profile."""

from io import BytesIO
import re
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from private_office_file_semantics import (
    CT,
    DOCUMENT_ROLE,
    FO,
    M,
    MAX_ARCHIVE_BYTES,
    MAX_UNPACKED_BYTES,
    MAX_XML_BYTES,
    MIME_TYPES,
    O,
    REL,
    REL_TYPE,
    S,
    T,
    W,
)


MAX_PARAGRAPHS = 64
MAX_TEXT_BYTES = 4096
RUN_FIELDS = {"text", "bold", "italic"}
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
ODT_STYLES = {(True, False): "B", (False, True): "I", (True, True): "BI"}


def _characters(text):
    for char in text:
        code = ord(char)
        if char == " ":
            continue
        if (
            code < 32
            or 127 <= code <= 159
            or 0xD800 <= code <= 0xDFFF
            or code in (0xFFFE, 0xFFFF)
            or char.isspace()
        ):
            raise ValueError("unsupported office fixture character")


def _canonical_run(run):
    if (
        type(run) is not dict
        or run.keys() != RUN_FIELDS
        or type(run["text"]) is not str
        or type(run["bold"]) is not bool
        or type(run["italic"]) is not bool
    ):
        raise ValueError(
            "office fixture runs require text and boolean bold and italic flags"
        )
    text = run["text"]
    if len(text) > MAX_TEXT_BYTES:
        raise ValueError("office fixture text exceeds 4096 UTF-8 bytes")
    _characters(text)
    return text, (run["bold"], run["italic"])


def projection(value):
    """Validate common text and direct styles, then merge adjacent equal styles."""
    if type(value) is not list or not 1 <= len(value) <= MAX_PARAGRAPHS:
        raise ValueError("office fixture requires one to 64 paragraphs")
    result = []
    remaining_text = remaining_runs = MAX_TEXT_BYTES
    for paragraph in value:
        if type(paragraph) is not list or len(paragraph) > remaining_runs:
            raise ValueError("office fixture paragraphs require a bounded run list")
        remaining_runs -= len(paragraph)
        runs = []
        for row in paragraph:
            text, (bold, italic) = _canonical_run(row)
            remaining_text -= len(text.encode("utf-8"))
            if remaining_text < 0:
                raise ValueError("office fixture text exceeds 4096 UTF-8 bytes")
            if not text:
                continue
            if runs and (runs[-1]["bold"], runs[-1]["italic"]) == (bold, italic):
                runs[-1]["text"] += text
            else:
                runs.append({"text": text, "bold": bold, "italic": italic})
        result.append(runs)
    if not any(result):
        raise ValueError("office fixture must contain text")
    return result


def _word_paragraph(runs):
    pieces = []
    for run in runs:
        properties = ("<w:b/>" if run["bold"] else "") + (
            "<w:i/>" if run["italic"] else ""
        )
        style = f"<w:rPr>{properties}</w:rPr>" if properties else ""
        pieces.append(
            f'<w:r>{style}<w:t xml:space="preserve">{escape(run["text"])}</w:t></w:r>'
        )
    return "<w:p>" + "".join(pieces) + "</w:p>"


def _docx(paragraphs):
    body = "".join(_word_paragraph(runs) for runs in paragraphs)
    return {
        "[Content_Types].xml": (
            f'<Types xmlns="{CT[1:-1]}">'
            f'<Default Extension="rels" ContentType="{REL_TYPE}"/>'
            f'<Override PartName="/word/document.xml" ContentType="{MIME_TYPES["docx"]}.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{REL[1:-1]}">'
            f'<Relationship Id="rId1" Type="{DOCUMENT_ROLE}" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": f'<w:document xmlns:w="{W[1:-1]}"><w:body>{body}</w:body></w:document>',
    }


def _odt_spaces(match):
    length = len(match.group())
    full, rest = divmod(length, 128)
    return '<text:s text:c="128"/>' * full + (
        f'<text:s text:c="{rest}"/>' if rest else ""
    )


def _odt_paragraph(runs):
    pieces = []
    for run in runs:
        literal = re.sub(r" +", _odt_spaces, escape(run["text"]))
        style = ODT_STYLES.get((run["bold"], run["italic"]))
        pieces.append(
            f'<text:span text:style-name="{style}">{literal}</text:span>'
            if style
            else literal
        )
    return "<text:p>" + "".join(pieces) + "</text:p>"


def _odt(paragraphs):
    styles = []
    for (bold, italic), name in ODT_STYLES.items():
        weight, style = "bold" if bold else "normal", "italic" if italic else "normal"
        styles.append(
            f'<style:style style:name="{name}" style:family="text">'
            f'<style:text-properties fo:font-weight="{weight}" fo:font-style="{style}"/>'
            "</style:style>"
        )
    namespaces = " ".join(
        f'xmlns:{prefix}="{uri[1:-1]}"'
        for prefix, uri in (
            ("office", O),
            ("style", S),
            ("text", T),
            ("fo", FO),
        )
    )
    body = "".join(_odt_paragraph(runs) for runs in paragraphs)
    return {
        "mimetype": MIME_TYPES["odt"],
        "content.xml": (
            f'<office:document-content {namespaces} office:version="1.3">'
            f"<office:automatic-styles>{''.join(styles)}</office:automatic-styles>"
            f"<office:body><office:text>{body}</office:text></office:body></office:document-content>"
        ),
        "META-INF/manifest.xml": (
            f'<manifest:manifest xmlns:manifest="{M[1:-1]}" manifest:version="1.3">'
            f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{MIME_TYPES["odt"]}"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
            "</manifest:manifest>"
        ),
    }


def pack(fmt, value):
    """Pack a canonical projection into a minimal, bounded Office ZIP container."""
    if type(fmt) is not str or fmt not in ("docx", "odt"):
        raise ValueError("unsupported office fixture format")
    parts = (_docx if fmt == "docx" else _odt)(projection(value))
    encoded = {
        name: (text if name == "mimetype" else XML + text).encode("utf-8")
        for name, text in parts.items()
    }
    sizes = [len(raw) for raw in encoded.values()]
    if max(sizes) > MAX_XML_BYTES or sum(sizes) > MAX_UNPACKED_BYTES:
        raise ValueError("office package exceeds the uncompressed size bound")
    output = BytesIO()
    with ZipFile(output, "w", allowZip64=False) as archive:
        for name, raw in encoded.items():
            part = ZipInfo(name)
            part.create_system = 3
            part.external_attr = 0o100600 << 16
            method = ZIP_STORED if name == "mimetype" else ZIP_DEFLATED
            archive.writestr(part, raw, compress_type=method, compresslevel=9)
    if output.tell() > MAX_ARCHIVE_BYTES:
        raise ValueError("office package exceeds the compressed size bound")
    return output.getvalue()
