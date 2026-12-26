"""Bounded independent parser for actual DOCX and ODT fixture bytes."""

from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
O = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
S = "urn:oasis:names:tc:opendocument:xmlns:style:1.0"
T = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
M = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"
FO = "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
DOCX_XML = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
ODT_MIME = "application/vnd.oasis.opendocument.text"


def container(parts, *, extra=()):
    raw = BytesIO()
    with ZipFile(raw, "w") as zipped:
        for name, contents in [*parts.items(), *extra]:
            zipped.writestr(
                name,
                contents,
                compress_type=ZIP_STORED if name == "mimetype" else ZIP_DEFLATED,
            )
    return raw.getvalue()


def docx_parts(text, *, decorated=True):
    format_tags = "<w:rPr><w:b/><w:i/></w:rPr>" if decorated else ""
    return {
        "[Content_Types].xml": (
            f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{DOCX_XML}"/></Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{REL}"><Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": (
            f'<w:document xmlns:w="{W}"><w:body>'
            f"<w:p><w:r>{format_tags}<w:t>{escape(text)}</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Second</w:t></w:r></w:p></w:body></w:document>"
        ),
    }


def odt_parts(text, *, decorated=True):
    style = (
        '<style:style style:name="Decorated" style:family="text">'
        '<style:text-properties fo:font-weight="bold" fo:font-style="italic"/></style:style>'
    )
    first = (
        f'<text:span text:style-name="Decorated">{escape(text)}</text:span>'
        if decorated
        else escape(text)
    )
    return {
        "mimetype": ODT_MIME,
        "content.xml": (
            f'<office:document-content xmlns:office="{O}" xmlns:style="{S}" xmlns:text="{T}" xmlns:fo="{FO}" office:version="1.3">'
            f"<office:automatic-styles>{style}</office:automatic-styles><office:body><office:text>"
            f"<text:p>{first}</text:p><text:p>Second</text:p></office:text></office:body></office:document-content>"
        ),
        "META-INF/manifest.xml": (
            f'<manifest:manifest xmlns:manifest="{M}" manifest:version="1.3">'
            f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{ODT_MIME}"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/></manifest:manifest>'
        ),
    }


@pytest.mark.parametrize(("fmt", "create"), [("docx", docx_parts), ("odt", odt_parts)])
def test_real_container_exposes_ordered_text_and_direct_style(fmt, create):
    from private_office_file_semantics import inspect

    value = "Étude & 试验"
    actual = inspect(container(create(value)), fmt)
    assert actual == [
        [{"text": value, "bold": True, "italic": True}],
        [{"text": "Second", "bold": False, "italic": False}],
    ]
    assert inspect(container(create(value, decorated=False)), fmt) != actual


@pytest.mark.parametrize(
    "change",
    [
        "wrong_media",
        "external_relationship",
        "declaration",
        "unknown_structure",
        "extra_part",
        "trailing_bytes",
    ],
)
def test_office_container_does_not_silently_accept_unverified_structure(change):
    from private_office_file_semantics import inspect

    parts = docx_parts("bound")
    if change == "wrong_media":
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            DOCX_XML, "application/zip"
        )
    elif change == "external_relationship":
        parts["_rels/.rels"] = parts["_rels/.rels"].replace(
            'Target="word/document.xml"',
            'Target="https://example.invalid" TargetMode="External"',
        )
    elif change == "declaration":
        parts["word/document.xml"] = "<!DOCTYPE document>" + parts["word/document.xml"]
    elif change == "unknown_structure":
        parts["word/document.xml"] = parts["word/document.xml"].replace(
            "<w:t>bound</w:t>", "<w:fldSimple/>"
        )
    elif change == "extra_part":
        parts["word/extra.xml"] = "<extra/>"
    raw = container(parts) + (b"trailing" if change == "trailing_bytes" else b"")
    with pytest.raises(ValueError):
        inspect(raw, "docx")


def test_odt_manifest_styles_and_size_are_checked():
    from private_office_file_semantics import inspect

    parts = odt_parts("bound")
    wrong = dict(
        parts,
        **{
            "content.xml": parts["content.xml"].replace(
                'text:style-name="Decorated"', 'text:style-name="Unknown"'
            )
        },
    )
    for invalid in (
        container(wrong),
        container({"content.xml": parts["content.xml"], **parts}),
        container(
            dict(
                parts,
                **{
                    "META-INF/manifest.xml": parts["META-INF/manifest.xml"].replace(
                        "text/xml", "text/plain"
                    )
                },
            )
        ),
        container(odt_parts("a" * 70_000)),
    ):
        with pytest.raises(ValueError):
            inspect(invalid, "odt")


@pytest.mark.parametrize(
    "prefix",
    [
        "<?unapproved mode='format'?>",
        '<?xml version="1.0" encoding="ISO-8859-1"?>',
    ],
)
def test_leading_xml_processing_instruction_is_outside_document_profile(prefix):
    from private_office_file_semantics import inspect

    parts = docx_parts("bound")
    parts["word/document.xml"] = prefix + parts["word/document.xml"]
    with pytest.raises(ValueError, match="processing instruction"):
        inspect(container(parts), "docx")


def test_utf8_declaration_preserves_original_unicode_and_duplicate_members_fail():
    from private_office_file_semantics import inspect

    parts = docx_parts("café")
    parts["word/document.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>' + parts["word/document.xml"]
    )
    assert inspect(container(parts), "docx")[0][0]["text"] == "café"
    with pytest.warns(UserWarning, match="Duplicate name"):
        raw = container(
            parts, extra=(("word/document.xml", parts["word/document.xml"]),)
        )
    with pytest.raises(ValueError, match="duplicate"):
        inspect(raw, "docx")


@pytest.mark.platforms("macos")
def test_native_browser_office_case_proves_actual_container_and_sealed_structure(
    tmp_path,
):
    from pathlib import Path
    from private_html_smoke import CHROME

    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")
    assert len(exercise_office_cases(tmp_path)) == 2


def exercise_office_cases(root):
    """Use two sealed, synthetic fixtures through one browser artifact."""
    from base64 import b64encode
    from hashlib import sha256
    from pathlib import Path
    import json

    from collab_runtime.store import digest
    import private_browser_file_case as browser
    import private_office_file_semantics as office

    def pin(raw):
        return sha256(raw).hexdigest()

    parser = pin(Path(office.__file__).read_bytes())
    fixtures = {
        name: (container(docx_parts(name)), container(odt_parts(name)))
        for name in ("Étude & 试验", "Another record")
    }
    downloads = {
        pin(raw): b64encode(output).decode() for raw, output in fixtures.values()
    }
    artifact = f"""<!doctype html><meta charset=utf-8><input id="file" type="file">
    <button id="export">Download</button><script>
    const fixtureDownloads = {json.dumps(downloads)};
    document.getElementById('export').onclick = async () => {{
        const file = document.getElementById('file').files[0];
        const bytes = await file.arrayBuffer();
        const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
        const value = [...hash].map(n => n.toString(16).padStart(2, '0')).join('');
        if (!(value in fixtureDownloads)) return;
        const decoded = Uint8Array.from(atob(fixtureDownloads[value]), c => c.charCodeAt(0));
        const link = document.createElement('a');
        link.href = URL.createObjectURL(new Blob([decoded], {{type:'{ODT_MIME}'}}));
        link.download = 'fixture-output.odt';
        document.body.append(link);
        link.click();
    }};
    </script>""".encode()
    package = container({"index.html": artifact})
    observed = []
    for n, (name, (raw, result)) in enumerate(fixtures.items()):
        projection = [
            [{"text": name, "bold": True, "italic": True}],
            [{"text": "Second", "bold": False, "italic": False}],
        ]
        fixture = {
            "id": f"fixture-{n}",
            "mime": office.MIME_TYPES["docx"],
            "bytes": len(raw),
            "sha256": pin(raw),
        }
        expected = {
            "format": "odt",
            "projection_sha256": digest(projection),
            "parser_sha256": parser,
        }
        case = dict(
            candidate_sha256=pin(package),
            artifact_sha256=pin(artifact),
            authority={
                "case_id": f"case-{n}",
                "fixture": fixture,
                "expected": expected,
            },
            qa_attempt="turn:independent-office-fixture",
            plan={
                "fixture_id": fixture["id"],
                "upload_selector": "#file",
                "download_selector": "#export",
            },
        )
        storage = root / f"case-{n}"
        storage.mkdir(mode=0o700)
        receipt, output = browser.verify_on_storage(
            storage, package, fixture_bytes=raw, **case
        )
        assert output == result
        assert receipt["download"]["sha256"] == pin(result)
        assert receipt["download"]["projection_sha256"] == digest(projection)
        assert (
            receipt["fixture"]["native_path_verified"]
            and receipt["download"]["native_path_verified"]
        )
        assert (
            receipt["schema"] == browser.OFFICE_SCHEMA
            and receipt["office_parser_sha256"] == parser
        )
        valid = {
            **case,
            "source_sha256": receipt["source_sha256"],
            "base_driver_sha256": receipt["base_driver_sha256"],
        }
        assert (
            browser.validate_receipt(receipt, output_bytes=output, **valid) == receipt
        )
        with pytest.raises(ValueError, match="structure"):
            browser.validate_receipt(
                receipt,
                output_bytes=container(odt_parts(name, decorated=False)),
                **valid,
            )
        bad_case = {
            **case,
            "authority": {
                **case["authority"],
                "expected": {**expected, "parser_sha256": "0" * 64},
            },
        }
        with pytest.raises(ValueError, match="parser differs"):
            browser.verify_on_storage(storage, package, fixture_bytes=raw, **bad_case)
        observed.append(
            {
                "case_id": receipt["case_id"],
                "fixture": receipt["fixture"],
                "download": receipt["download"],
                "browser": receipt["browser"],
                "receipt_sha256": receipt["receipt_sha256"],
                "candidate_sha256": receipt["candidate_sha256"],
                "office_parser_sha256": parser,
                "source_sha256": receipt["source_sha256"],
            }
        )
    return observed
