"""The reviewer fixture writer produces only the independently parsed profile."""

from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

import pytest

from private_office_file_semantics import MAX_ARCHIVE_BYTES, MIME_TYPES, PARTS, inspect


def run(text, *, bold=False, italic=False):
    return {"text": text, "bold": bold, "italic": italic}


@pytest.mark.parametrize("fmt", ["docx", "odt"])
def test_packs_deterministic_exact_direct_styles_unicode_and_empty_paragraphs(fmt):
    from private_office_fixture import pack, projection

    original = [
        [],
        [
            run(" Étude  & <试验>", bold=True),
            run(" avec 🧪 ", bold=True),
            run("", italic=True),
            run("  révision ", italic=True),
            run("  "),
            run("Y", bold=True, italic=True),
        ],
        [],
        [run(" " * 129 + "last ")],
    ]
    expected = [
        [],
        [
            run(" Étude  & <试验> avec 🧪 ", bold=True),
            run("  révision ", italic=True),
            run("  "),
            run("Y", bold=True, italic=True),
        ],
        [],
        [run(" " * 129 + "last ")],
    ]
    assert projection(original) == expected
    assert len(original[1]) == 6
    blob = pack(fmt, original)
    assert blob == pack(fmt, expected) and len(blob) <= MAX_ARCHIVE_BYTES
    assert inspect(blob, fmt) == expected
    with ZipFile(BytesIO(blob)) as archive:
        assert set(archive.namelist()) == PARTS[fmt]
        assert len(archive.infolist()) == 3 and not archive.comment
        for name in set(archive.namelist()) - {"mimetype"}:
            assert archive.read(name).startswith(
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            )
        if fmt == "odt":
            mime = archive.infolist()[0]
            assert mime.filename == "mimetype" and mime.compress_type == ZIP_STORED
            assert archive.read(mime) == MIME_TYPES[fmt].encode()


@pytest.mark.parametrize(
    "value",
    [
        "record",
        ([run("text")],),
        [{"text": "not a paragraph"}],
        [],
        [[], [run("")]],
        [[{"text": "missing flag", "bold": True}]],
        [[{**run("extra flag"), "underline": False}]],
        [[run("bool only", italic=1)]],
        [[run(17)]],
        [[run("contains\x00NUL")]],
        [[run("soft\tbreak")]],
        [[run("hard\nline")]],
        [[run("no\u00a0break space")]],
        [[run("bad\ud800UTF-8")]],
        [[run("invalid\ufffeXML")]],
        [[run("é" * 2049)]],
        [[run("x")]] * 65,
    ],
)
def test_refuses_malformed_unsupported_or_oversized_projection(value):
    from private_office_fixture import projection

    with pytest.raises(ValueError):
        projection(value)


@pytest.mark.parametrize("fmt", ["docx", "odt"])
def test_refuses_excessive_office_package_structure(fmt):
    from private_office_fixture import pack

    value = [[run("r", bold=bool(index % 2)) for index in range(4096)]]
    with pytest.raises(ValueError, match="office package"):
        pack(fmt, value)


def test_rejects_unsupported_container_type():
    from private_office_fixture import pack

    with pytest.raises(ValueError, match="format"):
        pack("rtf", [[run("same text")]])
