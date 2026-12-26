"""Lookup-free diagnostic page for synthetic controller QA only."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from secrets import token_hex
from zipfile import ZipFile

import pytest

from collab_runtime.store import digest
import private_browser_file_case as browser
from private_html_smoke import CHROME
import private_office_file_semantics as office
from private_office_fixture import pack, projection


OFFICE_CONTROLLER_FIXTURE_HTML = r"""<!doctype html><meta charset="utf-8">
<label>DOCX <input id="upload" type="file" accept=".docx"></label>
<button id="download">Write</button><output id="status"></output>
<script>
const word = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main';
const odt = 'application/vnd.oasis.opendocument.text';
const header = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
const utf8 = new TextEncoder(), decoder = new TextDecoder('utf-8', {fatal: true});

function require(condition) {
  if (!condition) throw new Error('Document is outside this diagnostic profile');
}

async function inflate(bytes, size) {
  const reader = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader();
  const result = new Uint8Array(size);
  let used = 0;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) break;
    if (used + value.length > size) { await reader.cancel(); require(false); }
    result.set(value, used);
    used += value.length;
  }
  require(used === size);
  return result;
}

async function readWord(bytes) {
  const zip = new DataView(bytes.buffer);
  for (let at = 0; at + 30 <= bytes.length && zip.getUint32(at, true) === 0x04034b50;) {
    const flags = zip.getUint16(at + 6, true), method = zip.getUint16(at + 8, true);
    const compressed = zip.getUint32(at + 18, true), size = zip.getUint32(at + 22, true);
    const nameEnd = at + 30 + zip.getUint16(at + 26, true);
    const body = nameEnd + zip.getUint16(at + 28, true), end = body + compressed;
    require(!(flags & 9) && end <= bytes.length && size <= 32768);
    if (decoder.decode(bytes.subarray(at + 30, nameEnd)) === 'word/document.xml') {
      require(method === 8 || (method === 0 && size === compressed));
      const entry = bytes.subarray(body, end);
      const xml = decoder.decode(method === 8 ? await inflate(entry, size) : entry);
      require(!xml.includes('<!'));
      const root = new DOMParser().parseFromString(xml, 'application/xml').documentElement;
      require(root.namespaceURI === word && root.localName === 'document');
      return root.getElementsByTagNameNS(word, 'body')[0];
    }
    at = end;
  }
  require(false);
}

const entities = {'&': '&amp;', '<': '&lt;', '>': '&gt;'};
function textXML(text) {
  return text.replace(/[&<>]/g, c => entities[c]).replace(/ +/g, (run, offset, xml) => {
    let count = run.length;
    if (count === 1 && offset > 0 && offset + 1 < xml.length) return ' ';
    let tags = '';
    while (count > 128) { tags += '<t:s t:c="128"/>'; count -= 128; }
    return tags + (count === 1 ? '<t:s/>' : `<t:s t:c="${count}"/>`);
  });
}

function convert(body) {
  const flags = [['b', 'bold', 'normal'], ['i', 'normal', 'italic'], ['bi', 'bold', 'italic']];
  const styles = flags.map(([name, bold, italic]) =>
    `<s:style s:name="${name}" s:family="text"><s:text-properties f:font-weight="${bold}" f:font-style="${italic}"/></s:style>`
  ).join('');
  const paragraphs = Array.from(body.children, paragraph => {
    const runs = Array.from(paragraph.children, run => {
      let style = '';
      if (run.getElementsByTagNameNS(word, 'b').length) style += 'b';
      if (run.getElementsByTagNameNS(word, 'i').length) style += 'i';
      const text = textXML(Array.from(run.getElementsByTagNameNS(word, 't'), node => node.textContent).join(''));
      return style ? `<t:span t:style-name="${style}">${text}</t:span>` : text;
    }).join('');
    return `<t:p>${runs}</t:p>`;
  }).join('');
  return header + '<o:document-content o:version="1.3" '
    + 'xmlns:o="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    + 'xmlns:s="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
    + 'xmlns:t="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    + 'xmlns:f="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0">'
    + `<o:automatic-styles>${styles}</o:automatic-styles><o:body><o:text>${paragraphs}</o:text></o:body></o:document-content>`;
}

function crc32(data) {
  let crc = -1;
  for (const byte of data) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xEDB88320 : 0);
  }
  return (crc ^ -1) >>> 0;
}

function zipHeader(kind, length, shorts, longs) {
  const raw = new Uint8Array(length), view = new DataView(raw.buffer);
  view.setUint32(0, kind, true);
  for (const [at, value] of shorts) view.setUint16(at, value, true);
  for (const [at, value] of longs) view.setUint32(at, value, true);
  return raw;
}

async function writeODT(body) {
  const manifest = header + '<m:manifest m:version="1.3" xmlns:m="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
    + `<m:file-entry m:full-path="/" m:media-type="${odt}"/>`
    + '<m:file-entry m:full-path="content.xml" m:media-type="text/xml"/></m:manifest>';
  const local = [], directory = [];
  let offset = 0, directorySize = 0;
  for (const [filename, text, method] of [
    ['mimetype', odt, 0], ['content.xml', convert(body), 8], ['META-INF/manifest.xml', manifest, 8],
  ]) {
    const name = utf8.encode(filename), raw = utf8.encode(text), crc = crc32(raw);
    require(raw.length <= 32768);
    const encoded = method === 0 ? raw : new Uint8Array(await new Response(new Blob([raw]).stream()
      .pipeThrough(new CompressionStream('deflate-raw'))).arrayBuffer());
    local.push(zipHeader(0x04034b50, 30,
      [[4, 20], [8, method], [12, 33], [26, name.length]],
      [[14, crc], [18, encoded.length], [22, raw.length]]), name, encoded);
    directory.push(zipHeader(0x02014b50, 46,
      [[4, 20], [6, 20], [10, method], [14, 33], [28, name.length]],
      [[16, crc], [20, encoded.length], [24, raw.length], [42, offset]]), name);
    offset += 30 + name.length + encoded.length;
    directorySize += 46 + name.length;
  }
  const end = zipHeader(0x06054b50, 22, [[8, 3], [10, 3]], [[12, directorySize], [16, offset]]);
  const result = new Blob([...local, ...directory, end], {type: odt});
  require(result.size <= 4096);
  return result;
}

document.querySelector('#download').onclick = async () => {
  const status = document.querySelector('#status');
  const file = document.querySelector('#upload').files[0];
  if (!file) { status.textContent = 'Select a DOCX'; return; }
  status.textContent = '';
  try {
    require(file.size <= 4096);
    const body = await readWord(new Uint8Array(await file.arrayBuffer()));
    const url = URL.createObjectURL(await writeODT(body));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'result.odt';
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = 'Written';
  } catch {
    status.textContent = 'Unsupported DOCX';
  }
};
</script>"""


@pytest.mark.platforms("macos")
def test_diagnostic_converts_two_unseen_uploads_with_one_candidate(tmp_path):
    if not Path(CHROME).is_file():
        pytest.skip("requires local Chrome")
    html = OFFICE_CONTROLLER_FIXTURE_HTML.encode()
    bundle = BytesIO()
    with ZipFile(bundle, "w") as archive:
        archive.writestr("index.html", html)
    package = bundle.getvalue()
    parser_pin = sha256(Path(office.__file__).read_bytes()).hexdigest()
    observed = set()
    for n, style in enumerate((False, True)):
        unique = token_hex(8)
        assert unique.encode() not in html
        value = [
            [],
            [
                {"text": f" {unique} & <试验> 🧪  ", "bold": style, "italic": True},
                {"text": " Next conclusion ", "bold": not style, "italic": False},
            ],
            [{"text": " " * 129 + "fin ", "bold": False, "italic": False}],
        ]
        raw = pack("docx", value)
        expected = projection(value)
        fixture = {
            "id": f"unseen-{n}",
            "mime": office.MIME_TYPES["docx"],
            "bytes": len(raw),
            "sha256": sha256(raw).hexdigest(),
        }
        storage = tmp_path / f"browser-{n}"
        storage.mkdir(mode=0o700)
        receipt, output = browser.verify_on_storage(
            storage,
            package,
            candidate_sha256=sha256(package).hexdigest(),
            artifact_sha256=sha256(html).hexdigest(),
            fixture_bytes=raw,
            authority={
                "case_id": f"case-{n}",
                "fixture": fixture,
                "expected": {
                    "format": "odt",
                    "projection_sha256": digest(expected),
                    "parser_sha256": parser_pin,
                },
            },
            qa_attempt="test:independent-office-input",
            plan={
                "fixture_id": fixture["id"],
                "upload_selector": "#upload",
                "download_selector": "#download",
            },
        )
        assert office.inspect(output, "odt") == expected
        assert receipt["fixture"]["native_path_verified"]
        assert receipt["download"]["native_path_verified"]
        observed.add(receipt["download"]["sha256"])
    assert len(observed) == 2
