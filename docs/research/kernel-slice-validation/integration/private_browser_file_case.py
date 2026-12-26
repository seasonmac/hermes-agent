"""Opt-in exact-byte file QA for a single sealed private package and custody case."""

import base64
from contextlib import contextmanager
from functools import partial
from io import BytesIO
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
from threading import Event, Timer
import time
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from collab_runtime.store import digest
from collab_runtime import store
import private_html_smoke as smoke
import private_office_file_semantics as office


SCHEMA = "private-browser-file-case-v1"
OFFICE_SCHEMA = "private-browser-file-case-office-v1"
MAX_FILE_BYTES = 4096
MAX_PACKAGE_BYTES = 512 * 1024
MAX_HTML_BYTES = 256 * 1024
CASE_TIMEOUT = 15
DOWNLOAD_TIMEOUT = 5
STORAGE_TIMEOUT = CASE_TIMEOUT + 5
STORAGE_CLEANUP_TIMEOUT = 2
MAX_STORAGE_INPUT = 2 * MAX_PACKAGE_BYTES + 8192
MAX_STORAGE_REPLY = 16 * 1024
FIXTURE_LEAF = "input.txt"
OFFICE_FORMATS_BY_MIME = {mime: fmt for fmt, mime in office.MIME_TYPES.items()}
_STORAGE_WORKER = """import sys
sys.path[:0] = sys.argv[1:3]
from private_browser_file_case import _storage_child
_storage_child()
"""
_UPLOAD_TARGET = """function(selector) {
    const found = document.querySelectorAll(selector);
    if (found.length !== 1) return null;
    const input = found[0];
    const box = input.getBoundingClientRect(), style = getComputedStyle(input);
    if (!(input instanceof HTMLInputElement) || input.type !== 'file' || input.disabled
        || box.width <= 0 || box.height <= 0 || style.display === 'none' || style.visibility !== 'visible') return null;
    return input;
}"""
_READ_FILE = """async function(selector) {
    const files = document.querySelector(selector).files;
    if (files.length !== 1 || files[0].size > 4096) return null;
    const file = files[0];
    const payload = new Uint8Array(await file.arrayBuffer());
    const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', payload));
    return {bytes: file.size, mime: file.type,
            sha256: Array.from(hash, byte => byte.toString(16).padStart(2,'0')).join('')};
}"""
_OBSERVE_CLICK = """function(selector) {
    const targets = document.querySelectorAll(selector);
    if (targets.length !== 1) return false;
    const target = targets[0];
    globalThis.privateFileClickObserved = false;
    addEventListener('click', event => {
        globalThis.privateFileClickObserved = event.isTrusted && event.button === 0
            && event.composedPath().includes(target);
    }, {capture: true, once: true});
    return true;
}"""


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _id(value, pattern=r"[A-Za-z0-9_-]{1,80}"):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _shape(value, keys):
    return isinstance(value, dict) and set(value) == keys


def _bounds(authority, plan):
    if not _shape(authority, {"case_id", "fixture", "expected"}) or not _id(authority["case_id"]):
        raise ValueError("invalid sealed file case")
    fixture, expected = authority["fixture"], authority["expected"]
    if not _shape(fixture, {"id", "mime", "bytes", "sha256"}) or not _id(fixture["id"]):
        raise ValueError("invalid sealed file fixture")
    mime = fixture["mime"]
    if mime == "text/plain" and _shape(expected, {"bytes", "sha256"}):
        byte_constraints = ((fixture, 1), (expected, 0))
    elif (isinstance(mime, str) and mime in OFFICE_FORMATS_BY_MIME
          and _shape(expected, {"format", "projection_sha256", "parser_sha256"})
          and isinstance(expected["format"], str) and expected["format"] in office.MIME_TYPES
          and _hex(expected["projection_sha256"]) and _hex(expected["parser_sha256"])):
        byte_constraints = ((fixture, 1),)
    else:
        raise ValueError("invalid sealed text file case or document structure oracle")
    for item, minimum in byte_constraints:
        if type(item["bytes"]) is not int or not minimum <= item["bytes"] <= MAX_FILE_BYTES:
            raise ValueError("sealed file case exceeds the byte limit")
        if not _hex(item["sha256"]):
            raise ValueError("sealed file case requires exact byte digests")
    if (not _shape(plan, {"fixture_id", "upload_selector", "download_selector"})
            or plan["fixture_id"] != fixture["id"]
            or not all(isinstance(plan[key], str) and 0 < len(plan[key]) <= 240 and plan[key].strip()
                       for key in ("upload_selector", "download_selector"))):
        raise ValueError("invalid sealed file action plan")
    return fixture, expected


def _basis(candidate_sha256, artifact_sha256, authority, qa_attempt, plan, source_sha256, base_driver_sha256,
           *, office_parser=office):
    if not all(_hex(item) for item in (candidate_sha256, artifact_sha256, source_sha256, base_driver_sha256)):
        raise ValueError("file evidence requires exact package and driver digests")
    if not _id(qa_attempt, r"[A-Za-z0-9_.:-]{1,180}"):
        raise ValueError("file evidence requires its independent QA attempt")
    basis = dict(schema=SCHEMA, status="passed", case_id=authority["case_id"], candidate_sha256=candidate_sha256,
                 artifact_sha256=artifact_sha256, authority_sha256=digest(authority), plan_sha256=digest(plan),
                 qa_attempt=qa_attempt, source_sha256=source_sha256, base_driver_sha256=base_driver_sha256)
    if "format" in authority["expected"]:
        pin = authority["expected"]["parser_sha256"]
        if pin != smoke.digest(Path(office_parser.__file__).read_bytes()):
            raise ValueError("office parser differs from its frozen digest")
        basis.update(schema=OFFICE_SCHEMA, office_parser_sha256=pin)
    return basis


def _text_bytes(raw, expected, label):
    if (not isinstance(raw, bytes) or len(raw) != expected["bytes"] or len(raw) > MAX_FILE_BYTES
            or smoke.digest(raw) != expected["sha256"] or b"\x00" in raw):
        raise ValueError(f"{label} bytes differ from the sealed UTF-8 text")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{label} bytes are not UTF-8 text") from error


def _fixture_leaf(raw, fixture):
    if fixture["mime"] == "text/plain":
        _text_bytes(raw, fixture, "fixture")
        return FIXTURE_LEAF
    if not isinstance(raw, bytes) or len(raw) != fixture["bytes"] or smoke.digest(raw) != fixture["sha256"]:
        raise ValueError("fixture bytes differ from the sealed office file")
    fmt = OFFICE_FORMATS_BY_MIME[fixture["mime"]]
    office.inspect(raw, fmt)
    return "input." + fmt


def _output_facts(raw, expected, *, office_parser=office):
    if "format" not in expected:
        _text_bytes(raw, expected, "output")
        return expected
    projected = digest(office_parser.inspect(raw, expected["format"]))
    if projected != expected["projection_sha256"]:
        raise ValueError("output document structure differs from the independently sealed oracle")
    return dict(format=expected["format"], projection_sha256=projected, bytes=len(raw), sha256=smoke.digest(raw))


def sealed_candidate_html(package, candidate_sha256, artifact_sha256):
    """Check the exact archived ZIP and entry metadata before bounded decompression."""
    if not isinstance(package, bytes) or len(package) > MAX_PACKAGE_BYTES or smoke.digest(package) != candidate_sha256:
        raise ValueError("candidate archive differs from its sealed bytes or exceeds its limit")
    try:
        with ZipFile(BytesIO(package)) as archive:
            entries = archive.infolist()
            chosen = [item for item in entries if item.filename == "index.html"]
            if len(entries) > 32 or len(chosen) != 1:
                raise ValueError("expected one bounded private index.html entry")
            entry = chosen[0]
            if (entry.file_size > MAX_HTML_BYTES or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG) or entry.flag_bits & 1):
                raise ValueError("expected one bounded private index.html entry")
            with archive.open(entry) as file:
                html = file.read(MAX_HTML_BYTES + 1)
    except (BadZipFile, RuntimeError) as error:
        raise ValueError("invalid private candidate archive") from error
    if len(html) > MAX_HTML_BYTES or smoke.digest(html) != artifact_sha256:
        raise ValueError("candidate entry differs from the sealed HTML")
    html.decode("utf-8")
    return html


def _read_leaf(directory, leaf):
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        folder = os.fstat(directory_fd)
        if folder.st_uid != os.getuid() or folder.st_mode & 0o077:
            raise ValueError("file-case custody directory must be owner-only")
        if Path(leaf).name != leaf or leaf in {".", ".."}:
            raise ValueError("file-case custody requires a single approved leaf")
        fd = os.open(leaf, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory_fd)
        with os.fdopen(fd, "rb") as file:
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1:
                raise ValueError("file-case custody requires an owner-controlled regular file")
            if before.st_size > MAX_FILE_BYTES:
                raise ValueError("file-case custody file exceeds byte limit")
            raw = file.read(MAX_FILE_BYTES + 1)
            after = os.fstat(file.fileno())
            if len(raw) != before.st_size or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                raise ValueError("file-case custody bytes changed while reading")
            return raw
    finally:
        os.close(directory_fd)


def _guid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


class _FilePipe(smoke.Pipe):
    def __init__(self, process, document):
        super().__init__(process, document)
        self.trigger_frame = None
        self.output_limit = 0
        self.guid = None
        self.download = None

    def event(self, message):
        method = message.get("method")
        if method in {"Browser.downloadWillBegin", "Browser.downloadProgress"}:
            self._download_event(method, message["params"])
            return
        if method != "Fetch.requestPaused":
            return super().event(message)
        params = message["params"]
        request = params["request"]
        url = request["url"]
        if (url not in {smoke.TOP, smoke.APP} or url in self.served
                or params["resourceType"] != "Document" or request["method"] != "GET"):
            return super().event(message)
        self.served.add(url)
        if url == smoke.APP:
            body = self.doc
            policy = smoke.POLICY + " allow-downloads"
        else:
            body = smoke.WRAPPER.replace('sandbox="allow-scripts allow-same-origin"',
                                         'sandbox="allow-scripts allow-same-origin allow-downloads"').encode()
            policy = "default-src 'none'; style-src 'unsafe-inline'; frame-src " + smoke.APP + "; base-uri 'none'"
        headers = {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": policy,
                   "Referrer-Policy": "no-referrer", "X-DNS-Prefetch-Control": "off",
                   "Permissions-Policy": "camera=(),microphone=(),geolocation=(),display-capture=(),usb=(),"
                                         "serial=(),hid=(),payment=(),clipboard-read=(),clipboard-write=()"}
        self.send("Fetch.fulfillRequest", {
            "requestId": params["requestId"], "responseCode": 200, "body": base64.b64encode(body).decode(),
            "responseHeaders": [{"name": key, "value": value} for key, value in headers.items()],
        }, message.get("sessionId"))

    def _deny(self, guid, reason):
        self.send("Browser.setDownloadBehavior", {"behavior": "deny"})
        if _guid(guid):
            self.send("Browser.cancelDownload", {"guid": guid})
        raise ValueError(reason)

    def _download_event(self, method, event):
        guid = event.get("guid")
        if method == "Browser.downloadWillBegin":
            if (not self.trigger_frame or self.guid is not None or event.get("frameId") != self.trigger_frame
                    or not _guid(guid) or not event["url"].startswith("blob:" + smoke.APP)):
                self._deny(guid, "unexpected native download")
            self.guid = guid
            return
        if self.guid is None or guid != self.guid or self.download is not None:
            self._deny(guid, "unexpected native download progress")
        sizes = (event.get("totalBytes"), event.get("receivedBytes"))
        if any(type(size) not in (int, float) or not 0 <= size <= self.output_limit for size in sizes):
            self._deny(guid, "native download exceeded the byte limit")
        if event["state"] == "canceled":
            self._deny(guid, "native download was canceled")
        if event["state"] == "completed":
            self.download = event


@contextmanager
def _limited_browser(html):
    with smoke.chrome(html) as browser:
        expired = Event()

        def terminate():
            expired.set()
            if browser.p.poll() is None:
                try:
                    os.killpg(browser.p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        timer = Timer(CASE_TIMEOUT, terminate)
        timer.start()
        try:
            yield _FilePipe(browser.p, browser.doc)
        except (OSError, RuntimeError) as error:
            if expired.is_set():
                raise ValueError("file browser case exceeded its time limit") from error
            raise
        finally:
            timer.cancel()
            timer.join()
        if expired.is_set():
            raise ValueError("file browser case exceeded its time limit")


def _frame(pipe):
    targets = pipe.call("Target.getTargets")["targetInfos"]
    target = next(item["targetId"] for item in targets if item["type"] == "page")
    call = partial(pipe.call, session=pipe.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"])
    pipe.call("Browser.setDownloadBehavior", {"behavior": "deny", "eventsEnabled": True})
    call("Page.enable")
    call("Page.setInterceptFileChooserDialog", {"enabled": True})
    call("Page.addScriptToEvaluateOnNewDocument", {"source": smoke.BLOCK_RTC})
    call("Network.enable")
    call("Network.emulateNetworkConditions", {"offline": True, "latency": 0, "downloadThroughput": 0, "uploadThroughput": 0})
    call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    call("Page.navigate", {"url": smoke.TOP})
    for _ in range(60):
        children = call("Page.getFrameTree")["frameTree"].get("childFrames", [])
        frame = next((item["frame"]["id"] for item in children if item["frame"]["url"] == smoke.APP), None)
        if frame and pipe.served == {smoke.TOP, smoke.APP}:
            context = call("Page.createIsolatedWorld", {"frameId": frame, "worldName": "private-browser-file"})["executionContextId"]
            return call, frame, context
        time.sleep(.05)
    raise ValueError("private file-case frame unavailable")


def _js(call, context, function, argument, *, value=True):
    result = call("Runtime.callFunctionOn", {"executionContextId": context, "functionDeclaration": function,
                  "arguments": [{"value": argument}], "returnByValue": value, "awaitPromise": True})
    if "exceptionDetails" in result:
        raise ValueError("invalid private file-case selector or control")
    return result["result"].get("value" if value else "objectId")


def _upload(call, context, selector, path, fixture):
    target = _js(call, context, _UPLOAD_TARGET, selector, value=False)
    if not target:
        raise ValueError("expected one visible native file input")
    call("DOM.setFileInputFiles", {"files": [str(path)], "objectId": target})
    observed = _js(call, context, _READ_FILE, selector)
    if observed != {key: fixture[key] for key in ("bytes", "mime", "sha256")}:
        raise ValueError("native browser input differs from sealed fixture bytes")
    item = _js(call, context, "function(selector) { return document.querySelector(selector).files.item(0); }",
               selector, value=False)
    if not item or call("DOM.getFileInfo", {"objectId": item}).get("path") != str(path):
        raise ValueError("native browser file path differs from sealed fixture custody")
    return dict(fixture, native_path_verified=True)


def _capture(pipe, call, frame, context, selector, output_dir, maximum, *, exact):
    control = _js(call, context, smoke.INSPECT, {"op": "click", "selector": selector})
    if not control or not control["ready"] or _js(call, context, _OBSERVE_CLICK, selector) is not True:
        raise ValueError("expected one visible, enabled native download control")
    pipe.output_limit = maximum
    pipe.call("Browser.setDownloadBehavior", {"behavior": "allowAndName", "downloadPath": str(output_dir), "eventsEnabled": True})
    coords = {"x": control["x"], "y": control["y"], "button": "left", "clickCount": 1}
    call("Input.dispatchMouseEvent", dict(coords, type="mousePressed"))
    pipe.trigger_frame = frame
    call("Input.dispatchMouseEvent", dict(coords, type="mouseReleased"))
    if _js(call, context, "function() { return globalThis.privateFileClickObserved; }", None) is not True:
        raise ValueError("native download control did not receive a trusted click")
    # Chrome reports the download frame, not a causal event identifier for asynchronous page code.
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    while pipe.download is None and time.monotonic() < deadline:
        pipe.call("Browser.getVersion")
        time.sleep(.05)
    if pipe.download is None:
        raise ValueError("native download did not complete")
    pipe.call("Browser.setDownloadBehavior", {"behavior": "deny", "eventsEnabled": True})
    guid, event = pipe.guid, pipe.download
    total, received = event["totalBytes"], event["receivedBytes"]
    minimum = maximum if exact else 1
    if (event.get("filePath") != str(output_dir / guid)
            or total != received or not minimum <= total <= maximum or total != int(total)):
        raise ValueError("native download completion differs from authorized path or expected bytes")
    return guid, int(total)


def verify_file_case(package, *, candidate_sha256, artifact_sha256, authority, fixture_bytes, qa_attempt, plan):
    """Execute a sealed file case under caller-owned native reviewer and custody authorization."""
    fixture, expected = _bounds(authority, plan)
    source = smoke.digest(Path(__file__).read_bytes())
    base = smoke.digest(Path(smoke.__file__).read_bytes())
    basis = _basis(candidate_sha256, artifact_sha256, authority, qa_attempt, plan, source, base)
    leaf = _fixture_leaf(fixture_bytes, fixture)
    html = sealed_candidate_html(package, candidate_sha256, artifact_sha256)
    with TemporaryDirectory(prefix="private-browser-file-") as temporary:
        root = Path(temporary).resolve(strict=True)
        input_dir, output_dir = root / "input", root / "output"
        input_dir.mkdir(mode=0o700)
        output_dir.mkdir(mode=0o700)
        file = input_dir / leaf
        with file.open("xb") as stored:
            stored.write(fixture_bytes)
        _fixture_leaf(_read_leaf(input_dir, leaf), fixture)
        with _limited_browser(html) as pipe:
            version = pipe.call("Browser.getVersion")
            call, frame, context = _frame(pipe)
            observed = _upload(call, context, plan["upload_selector"], file, fixture)
            guid, size = _capture(
                pipe, call, frame, context, plan["download_selector"], output_dir,
                expected.get("bytes", office.MAX_ARCHIVE_BYTES), exact="bytes" in expected,
            )
        if {entry.name for entry in output_dir.iterdir()} != {guid}:
            raise ValueError("expected exactly one completed native download")
        output = _read_leaf(output_dir, guid)
        if len(output) != size:
            raise ValueError("native download byte count differs from the completed file")
        facts = _output_facts(output, expected)
        _fixture_leaf(_read_leaf(input_dir, leaf), fixture)
    receipt = dict(basis, browser={key: version[key] for key in ("product", "protocolVersion")}, fixture=observed,
                   download=dict(facts, guid=guid, frame_sha256=smoke.digest(frame.encode()),
                                 completed=True, native_path_verified=True))
    return dict(receipt, receipt_sha256=digest(receipt)), output


def validate_receipt(receipt, *, candidate_sha256, artifact_sha256, authority, qa_attempt, plan,
                     output_bytes, source_sha256, base_driver_sha256, office_parser=office):
    """Cold validation of sealed evidence. Caller checks ledger receipt pin and original custody."""
    fixture, expected = _bounds(authority, plan)
    basis = _basis(candidate_sha256, artifact_sha256, authority, qa_attempt, plan, source_sha256, base_driver_sha256,
                   office_parser=office_parser)
    keys = set(basis) | {"browser", "fixture", "download", "receipt_sha256"}
    if (not _shape(receipt, keys) or not basis.items() <= receipt.items()
            or receipt["receipt_sha256"] != digest({k: v for k, v in receipt.items() if k != "receipt_sha256"})):
        raise ValueError("file receipt differs from its sealed case, package, plan or driver")
    facts = _output_facts(output_bytes, expected, office_parser=office_parser)
    browser, observed, output = receipt["browser"], receipt["fixture"], receipt["download"]
    if (not _shape(browser, {"product", "protocolVersion"})
            or not all(isinstance(value, str) and 0 < len(value) <= 80 for value in browser.values())
            or not browser["product"].startswith("Chrome/")
            or not _shape(observed, set(fixture) | {"native_path_verified"})
            or observed["native_path_verified"] is not True or type(observed["bytes"]) is not int
            or not fixture.items() <= observed.items()
            or not _shape(output, set(facts) | {"guid", "frame_sha256", "completed", "native_path_verified"})
            or not _guid(output["guid"]) or not _hex(output["frame_sha256"])
            or output["completed"] is not True or output["native_path_verified"] is not True
            or type(output["bytes"]) is not int or not facts.items() <= output.items()):
        raise ValueError("file receipt lacks verified native file and download evidence")
    return receipt


def _owner_directory(path):
    try:
        info = Path(path).lstat()
    except OSError as error:
        raise ValueError("expected owner-only file browser storage") from error
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("expected owner-only file browser storage")
    return [info.st_dev, info.st_ino]


def _storage_audit(root, identity):
    facts = {"temporary_directories": 0, "browser_launches": 0}

    def on_volume(directory):
        directory = Path(directory)
        return (directory.is_relative_to(root) and directory.resolve(strict=True) == directory
                and directory.stat().st_dev == identity[0])

    def check(event, args):
        if event in {"tempfile.mkdtemp", "tempfile.mkstemp"}:
            if not on_volume(Path(args[0]).parent):
                raise ValueError("browser temporary files escaped the authorized volume")
            if event == "tempfile.mkdtemp":
                facts["temporary_directories"] += 1
        if event == "subprocess.Popen":
            _, _, cwd, environment = args
            if (facts["browser_launches"] or cwd not in (None, str(root)) or not environment
                    or not all(on_volume(environment[name]) for name in ("HOME", "TMPDIR"))):
                raise ValueError("browser process escaped its authorized storage")
            facts["browser_launches"] += 1

    sys.addaudithook(check)
    return facts


def _abort_storage_worker(_signal, _frame):
    raise SystemExit(124)


def _storage_child():
    signal.signal(signal.SIGTERM, _abort_storage_worker)
    try:
        root = Path.cwd()
        identity = _owner_directory(root)
        raw = sys.stdin.buffer.read(MAX_STORAGE_INPUT + 1)
        if len(raw) > MAX_STORAGE_INPUT:
            raise ValueError("oversized file browser worker input")
        request = json.loads(raw)
        if (not _shape(request, {"identity", "package", "fixture_bytes", "case"})
                or request["identity"] != identity
                or not all(os.environ.get(name) == str(root) for name in ("HOME", "TMPDIR"))):
            raise ValueError("file browser worker storage differs from authorization")
        # This subprocess owns tempfile for its whole lifetime. An unavailable root fails closed.
        tempfile.tempdir = str(root)
        facts = _storage_audit(root, identity)
        receipt, output = verify_file_case(
            base64.b64decode(request["package"], validate=True),
            fixture_bytes=base64.b64decode(request["fixture_bytes"], validate=True),
            **request["case"],
        )
        if facts["browser_launches"] != 1 or facts["temporary_directories"] < 2 or _owner_directory(root) != identity:
            raise ValueError("file browser worker did not prove confined storage")
        response = smoke.dump(dict(identity=identity, receipt=receipt, output=base64.b64encode(output).decode("ascii")))
        if len(response.encode()) > MAX_STORAGE_REPLY:
            raise ValueError("oversized file browser worker response")
        print(response)
    except Exception:
        raise SystemExit(1) from None


def _stop_storage_worker(process):
    process.terminate()
    try:
        process.communicate(timeout=STORAGE_CLEANUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()


def _isolated_storage_run(root, packet):
    runner = Path(__file__).resolve().parent
    runtime = Path(store.__file__).resolve().parent.parent
    command = [sys.executable, "-I", "-B", "-c", _STORAGE_WORKER, str(runner), str(runtime)]
    environment = {"PATH": os.defpath, "HOME": str(root), "TMPDIR": str(root)}
    try:
        with subprocess.Popen(command, cwd=root, env=environment, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                reply, _ = process.communicate(packet, timeout=STORAGE_TIMEOUT)
            except subprocess.TimeoutExpired:
                _stop_storage_worker(process)
                raise ValueError("file browser worker exceeded its time limit") from None
            except BaseException:
                _stop_storage_worker(process)
                raise
            if process.returncode == 124:
                raise ValueError("file browser worker exceeded its time limit")
            if process.returncode != 0 or len(reply) > MAX_STORAGE_REPLY:
                raise ValueError("file browser worker failed to return verified evidence")
    except OSError:
        raise ValueError("could not execute the isolated file browser worker") from None
    return reply


def verify_on_storage(root, package, *, candidate_sha256, artifact_sha256, authority, fixture_bytes, qa_attempt, plan):
    """Run one case in trusted controller storage and independently verify the child result."""
    root = Path(root)
    identity = _owner_directory(root)
    root = root.resolve(strict=True)
    fixture, _ = _bounds(authority, plan)
    source = smoke.digest(Path(__file__).read_bytes())
    base = smoke.digest(Path(smoke.__file__).read_bytes())
    _basis(candidate_sha256, artifact_sha256, authority, qa_attempt, plan, source, base)
    _fixture_leaf(fixture_bytes, fixture)
    sealed_candidate_html(package, candidate_sha256, artifact_sha256)
    case = dict(candidate_sha256=candidate_sha256, artifact_sha256=artifact_sha256, authority=authority,
                qa_attempt=qa_attempt, plan=plan)
    packet = smoke.dump(dict(identity=identity, package=base64.b64encode(package).decode("ascii"),
                             fixture_bytes=base64.b64encode(fixture_bytes).decode("ascii"), case=case)).encode()
    if len(packet) > MAX_STORAGE_INPUT:
        raise ValueError("oversized file browser worker input")
    reply = _isolated_storage_run(root, packet)
    try:
        result = json.loads(reply)
        if (not _shape(result, {"identity", "receipt", "output"}) or result["identity"] != identity
                or _owner_directory(root) != identity):
            raise ValueError("file browser worker storage changed")
        output = base64.b64decode(result["output"], validate=True)
        receipt = validate_receipt(result["receipt"], output_bytes=output, source_sha256=source,
                                   base_driver_sha256=base, **case)
    except (KeyError, TypeError, ValueError):
        raise ValueError("file browser worker returned unverified evidence") from None
    return receipt, output
