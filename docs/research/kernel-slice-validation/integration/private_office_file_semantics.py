"""Project a bounded DOCX/ODT package to ordered text and direct character styles."""

from io import BytesIO
import re
import stat
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile


MAX_ARCHIVE_BYTES = 4096
MAX_XML_BYTES = 32 * 1024
MAX_UNPACKED_BYTES = 64 * 1024
MIME_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "odt": "application/vnd.oasis.opendocument.text",
}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
S = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
T = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
M = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"
FO = "{urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0}"
SPACE = "{http://www.w3.org/XML/1998/namespace}space"
XML_DECLARATION = re.compile(
    rb"""<\?xml[ \t\r\n]+version\s*=\s*(?:"1\.0"|'1\.0')
    (?:\s+encoding\s*=\s*(?:"(?i:utf-8)"|'(?i:utf-8)'))?
    (?:\s+standalone\s*=\s*(?:"(?:yes|no)"|'(?:yes|no)'))?\s*\?>""",
    re.VERBOSE,
)
REL_TYPE = "application/vnd.openxmlformats-package.relationships+xml"
DOCUMENT_ROLE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
)
PARTS = {
    "docx": {"[Content_Types].xml", "_rels/.rels", "word/document.xml"},
    "odt": {"mimetype", "content.xml", "META-INF/manifest.xml"},
}


def _need(condition, detail="document structure exceeds the supported office profile"):
    if not condition:
        raise ValueError(detail)


def _members(raw, fmt):
    _need(
        isinstance(raw, bytes)
        and 22 < len(raw) <= MAX_ARCHIVE_BYTES
        and raw.startswith(b"PK\x03\x04")
        and raw[-22:-18] == b"PK\x05\x06"
        and raw[-2:] == b"\x00\x00",
        "document requires one bounded ZIP container",
    )
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            _need(
                len(entries) == len(PARTS[fmt])
                and {part.filename for part in entries} == PARTS[fmt]
                and sum(part.file_size for part in entries) <= MAX_UNPACKED_BYTES,
                "unexpected, duplicate or oversized office part",
            )
            if fmt == "odt":
                _need(
                    entries[0].filename == "mimetype"
                    and entries[0].compress_type == ZIP_STORED
                    and entries[0].header_offset == 0
                    and raw[28:30] == b"\0\0",
                    "invalid ODT mimetype entry",
                )
            result = {}
            for part in entries:
                _need(
                    part.compress_type in (ZIP_STORED, ZIP_DEFLATED)
                    and part.file_size <= MAX_XML_BYTES
                    and not part.extra
                    and part.orig_filename == part.filename
                    and not part.flag_bits & 1
                    and stat.S_IFMT(part.external_attr >> 16) in (0, stat.S_IFREG),
                    "unapproved office ZIP member",
                )
                with archive.open(part) as fragment:
                    contents = fragment.read(MAX_XML_BYTES + 1)
                _need(len(contents) == part.file_size, "office member length differs")
                result[part.filename] = contents
            return result
    except (BadZipFile, NotImplementedError, RuntimeError, EOFError) as error:
        raise ValueError("invalid office ZIP container") from error


def _parse(raw, tag):
    try:
        xml = raw.removeprefix(b"\xef\xbb\xbf")
        declaration = XML_DECLARATION.match(xml)
        content = xml[declaration.end() :] if declaration else xml
        _need(
            b"<!" not in content and b"\x00" not in xml and b"<?" not in content,
            "unsupported XML declaration or processing instruction",
        )
        xml.decode("utf-8")
        root = ET.fromstring(xml)
    except (ET.ParseError, UnicodeError) as error:
        raise ValueError("invalid UTF-8 office XML") from error
    _need(root.tag == tag)
    return root


def _structure(node, tags=None, *, attrs=()):
    _need(
        set(node.attrib) <= set(attrs)
        and not (node.text or "").strip()
        and all(not (child.tail or "").strip() for child in node)
    )
    if tags is not None:
        _need([child.tag for child in node] == tags)
    return list(node)


def _leaf(node, attrs=()):
    _need(len(node) == 0 and set(node.attrib) <= set(attrs))


def _append(paragraph, text, bold=False, italic=False):
    if not text:
        return
    _need(
        len(text.encode()) <= 4096
        and all(char in " " or ord(char) >= 32 for char in text)
    )
    if paragraph and (paragraph[-1]["bold"], paragraph[-1]["italic"]) == (bold, italic):
        paragraph[-1]["text"] += text
    else:
        paragraph.append(dict(text=text, bold=bold, italic=italic))


def _docx_package(members):
    types = _parse(members["[Content_Types].xml"], CT + "Types")
    expected = {
        CT + "Default": {"Extension": "rels", "ContentType": REL_TYPE},
        CT + "Override": {
            "PartName": "/word/document.xml",
            "ContentType": MIME_TYPES["docx"] + ".main+xml",
        },
    }
    declarations = _structure(types)
    _need(
        len(declarations) == len(expected)
        and {entry.tag for entry in declarations} == set(expected)
    )
    for entry in declarations:
        _need(entry.attrib == expected[entry.tag])
        _structure(entry, [], attrs=entry.attrib)
    relations = _parse(members["_rels/.rels"], REL + "Relationships")
    (relation,) = _structure(relations, [REL + "Relationship"])
    _structure(relation, [], attrs={"Type", "Target", "TargetMode", "Id"})
    _need(
        relation.get("Type") == DOCUMENT_ROLE
        and relation.get("Target") == "word/document.xml"
        and relation.get("TargetMode", "Internal") == "Internal"
        and bool(relation.get("Id"))
    )


def _word_run(run, text):
    parts = _structure(run)
    flags = {"bold": False, "italic": False}
    if parts and parts[0].tag == W + "rPr":
        properties = _structure(parts.pop(0))
        allowed = {W + "b": "bold", W + "i": "italic"}
        _need(
            all(prop.tag in allowed for prop in properties)
            and len({prop.tag for prop in properties}) == len(properties)
        )
        for prop in properties:
            _structure(prop, [], attrs={W + "val"})
            value = prop.get(W + "val", "true")
            _need(value in {"0", "1", "off", "on", "true", "false"})
            flags[allowed[prop.tag]] = value in {"1", "on", "true"}
    _need(parts and all(part.tag == W + "t" for part in parts))
    for part in parts:
        _leaf(part, {SPACE})
        literal = part.text or ""
        _need(
            part.get(SPACE) in (None, "preserve")
            and (literal == literal.strip() or part.get(SPACE) == "preserve")
        )
        _append(text, literal, **flags)


def _docx(members):
    _docx_package(members)
    root = _parse(members["word/document.xml"], W + "document")
    (body,) = _structure(root, [W + "body"])
    paragraphs = []
    for node in _structure(body):
        _need(node.tag == W + "p")
        paragraph = []
        for run in _structure(node):
            _need(run.tag == W + "r")
            _word_run(run, paragraph)
        paragraphs.append(paragraph)
    return paragraphs


def _odt_package(members):
    _need(members["mimetype"] == MIME_TYPES["odt"].encode(), "invalid ODT media type")
    manifest = _parse(members["META-INF/manifest.xml"], M + "manifest")
    version = manifest.get(M + "version")
    _need(version in {"1.2", "1.3"})
    items = _structure(
        manifest, [M + "file-entry", M + "file-entry"], attrs={M + "version"}
    )
    actual = {}
    for item in items:
        _structure(item, [], attrs={M + "full-path", M + "media-type", M + "version"})
        path = item.get(M + "full-path")
        _need(path not in actual and item.get(M + "version", version) == version)
        actual[path] = item.get(M + "media-type")
    _need(actual == {"/": MIME_TYPES["odt"], "content.xml": "text/xml"})
    return version


def _odt_styles(section):
    styles = {}
    for node in _structure(section):
        _need(node.tag == S + "style" and node.get(S + "family") == "text")
        name = node.get(S + "name", "")
        _need(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) and name not in styles)
        (properties,) = _structure(
            node, [S + "text-properties"], attrs={S + "name", S + "family"}
        )
        _structure(properties, [], attrs={FO + "font-weight", FO + "font-style"})
        weight, style = (
            properties.get(FO + "font-weight", "normal"),
            properties.get(FO + "font-style", "normal"),
        )
        _need(weight in {"normal", "bold"} and style in {"normal", "italic"})
        styles[name] = (weight == "bold", style == "italic")
    return styles


def _odt_literal(paragraph, text, style):
    literal = text or ""
    _need(literal == literal.strip() and "  " not in literal)
    _append(paragraph, literal, *style)


def _odt_inline(node, paragraph, style, styles, *, spans):
    _odt_literal(paragraph, node.text, style)
    for child in node:
        if child.tag == T + "s":
            _structure(child, [], attrs={T + "c"})
            quantity = child.get(T + "c", "1")
            _need(re.fullmatch(r"[1-9][0-9]{0,2}", quantity) and int(quantity) <= 128)
            _append(paragraph, " " * int(quantity), *style)
        elif spans and child.tag == T + "span":
            name = child.get(T + "style-name")
            _need(set(child.attrib) == {T + "style-name"} and name in styles)
            _odt_inline(child, paragraph, styles[name], styles, spans=False)
        else:
            raise ValueError("unsupported ODT inline structure")
        _odt_literal(paragraph, child.tail, style)


def _odt(members):
    version = _odt_package(members)
    root = _parse(members["content.xml"], O + "document-content")
    _need(root.get(O + "version") == version)
    parts = _structure(root, attrs={O + "version"})
    styles = (
        _odt_styles(parts.pop(0))
        if parts and parts[0].tag == O + "automatic-styles"
        else {}
    )
    _need(len(parts) == 1 and parts[0].tag == O + "body")
    (body,) = _structure(parts[0], [O + "text"])
    paragraphs = []
    for node in _structure(body):
        _need(node.tag == T + "p" and not node.attrib)
        paragraph = []
        _odt_inline(node, paragraph, (False, False), styles, spans=True)
        paragraphs.append(paragraph)
    return paragraphs


def inspect(raw, fmt):
    """Read exact bytes to the approved structural projection, without extraction."""
    _need(isinstance(fmt, str) and fmt in PARTS, "unsupported office file format")
    members = _members(raw, fmt)
    paragraphs = (_docx if fmt == "docx" else _odt)(members)
    _need(
        1 <= len(paragraphs) <= 64
        and any(paragraphs)
        and sum(
            len(run["text"].encode()) for paragraph in paragraphs for run in paragraph
        )
        <= 4096,
        "document text exceeds the structural profile",
    )
    return paragraphs
