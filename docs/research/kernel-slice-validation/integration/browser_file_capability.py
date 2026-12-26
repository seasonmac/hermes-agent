"""Prove local Chrome file custody with a fixed inert fixture page."""

import base64
import errno
from functools import partial
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import time
from uuid import UUID

import private_html_smoke as smoke


MAX_FILE_BYTES = 4096
DOWNLOAD_TIMEOUT = 8
FIXTURES = {"short.txt": b"tiny\r\n", "long.txt": b"another line\nsmoke-v1\n"}
FILENAME = "combined.bin"
ARTIFACT = b"""<!doctype html><meta charset=utf-8>
<label>Fixtures <input id=fixture type=file accept="text/plain" multiple></label>
<button id=download>Download combined bytes</button><output id=status></output>
<script>
document.getElementById('download').onclick = async () => {
    const parts = await Promise.all(Array.from(document.getElementById('fixture').files, file => file.arrayBuffer()));
    if (parts.length !== 2) return;
    const blob = new Blob([parts[0], new Uint8Array([0]), parts[1]], {type: 'application/octet-stream'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'combined.bin';
    document.body.append(link);
    link.click();
};
</script>
"""


def read_bound(directory, name, approved):
    """Reopen only one approved, single-link regular leaf through a private directory descriptor."""
    if name not in approved or Path(name).name != name or name in {".", ".."}:
        raise ValueError("expected an approved file leaf")
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        folder = os.fstat(directory_fd)
        if folder.st_uid != os.getuid() or folder.st_mode & 0o077:
            raise ValueError("expected owner-only custody directory")
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise ValueError("expected a regular file without links") from error
            raise
        with os.fdopen(descriptor, "rb") as file:
            before = os.fstat(file.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.getuid():
                raise ValueError("expected an owner-controlled regular file without links")
            if before.st_size > MAX_FILE_BYTES:
                raise ValueError("file exceeds the byte limit")
            raw = file.read(MAX_FILE_BYTES + 1)
            after = os.fstat(file.fileno())
            if len(raw) != before.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("file changed while reading")
            return raw
    finally:
        os.close(directory_fd)


class FileProofPipe(smoke.Pipe):
    def __init__(self, process, document):
        super().__init__(process, document)
        self.download_events = []

    def event(self, message):
        method, params = message.get("method"), message.get("params", {})
        if method in {"Browser.downloadWillBegin", "Browser.downloadProgress"}:
            self.download_events.append((method, params))
            if len(self.download_events) > 32:
                raise ValueError("too many download events")
            return
        if method != "Fetch.requestPaused":
            return super().event(message)
        request = params["request"]
        url = request["url"]
        if (url not in {smoke.TOP, smoke.APP} or url in self.served
                or params["resourceType"] != "Document" or request["method"] != "GET"):
            return super().event(message)
        self.served.add(url)
        if url == smoke.APP:
            body = self.doc
            csp = smoke.POLICY + " allow-downloads"
        else:
            body = smoke.WRAPPER.replace('sandbox="allow-scripts allow-same-origin"',
                                         'sandbox="allow-scripts allow-same-origin allow-downloads"').encode()
            csp = "default-src 'none'; style-src 'unsafe-inline'; frame-src " + smoke.APP + "; base-uri 'none'"
        headers = {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": csp,
                   "Referrer-Policy": "no-referrer", "X-DNS-Prefetch-Control": "off",
                   "Permissions-Policy": "camera=(),microphone=(),geolocation=(),display-capture=(),usb=(),"
                                         "serial=(),hid=(),payment=(),clipboard-read=(),clipboard-write=()"}
        self.send("Fetch.fulfillRequest", {
            "requestId": params["requestId"], "responseCode": 200, "body": base64.b64encode(body).decode(),
            "responseHeaders": [{"name": key, "value": value} for key, value in headers.items()],
        }, message.get("sessionId"))


def _frame(pipe):
    target = next(info["targetId"] for info in pipe.call("Target.getTargets")["targetInfos"] if info["type"] == "page")
    session = pipe.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
    call = partial(pipe.call, session=session)
    call("Page.enable")
    call("Page.setInterceptFileChooserDialog", {"enabled": True})
    call("Page.addScriptToEvaluateOnNewDocument", {"source": smoke.BLOCK_RTC})
    call("Network.enable")
    call("Network.emulateNetworkConditions", {"offline": True, "latency": 0, "downloadThroughput": 0, "uploadThroughput": 0})
    call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    call("Page.navigate", {"url": smoke.TOP})
    for _ in range(60):
        children = call("Page.getFrameTree")["frameTree"].get("childFrames", [])
        frame = next((row["frame"]["id"] for row in children if row["frame"]["url"] == smoke.APP), None)
        if frame and pipe.served == {smoke.TOP, smoke.APP}:
            context = call("Page.createIsolatedWorld", {"frameId": frame, "worldName": "file-proof"})["executionContextId"]
            return call, frame, context
        time.sleep(.05)
    raise ValueError("offline fixture frame unavailable")


def _evaluate(call, context, expression, *, value=True, gesture=False):
    response = call("Runtime.evaluate", {"expression": expression, "contextId": context,
                                         "returnByValue": value, "awaitPromise": True, "userGesture": gesture})
    if "exceptionDetails" in response:
        raise ValueError("fixture interaction failed inside the isolated frame")
    return response["result"]["value" if value else "objectId"]


def _read_files(call, context, input_dir):
    paths = [str(input_dir / name) for name in FIXTURES]
    target = _evaluate(call, context, "document.getElementById('fixture')", value=False)
    call("DOM.setFileInputFiles", {"files": paths, "objectId": target})
    files = _evaluate(call, context, """Promise.all(Array.from(document.getElementById('fixture').files, async file => ({
        name: file.name, bytes: file.size, mime: file.type,
        sha256: Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer())),
                          byte => byte.toString(16).padStart(2, '0')).join('')
    })))""")
    if len(files) != len(paths):
        raise ValueError("fixture file count differs from the approved input")
    for index, ((name, raw), row, path) in enumerate(zip(FIXTURES.items(), files, paths)):
        if row != {"name": name, "bytes": len(raw), "mime": "text/plain", "sha256": smoke.digest(raw)}:
            raise ValueError("browser file bytes or MIME differ from the fixture")
        object_id = _evaluate(call, context, f"document.getElementById('fixture').files.item({index})", value=False)
        if call("DOM.getFileInfo", {"objectId": object_id})["path"] != path:
            raise ValueError("browser file provenance differs from the approved path")
        row["native_file_path_verified"] = True
    return files


def _download(pipe, frame):
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    while time.monotonic() < deadline:
        pipe.call("Browser.getVersion")
        begun = [event for kind, event in pipe.download_events if kind == "Browser.downloadWillBegin"]
        completed = [event for _, event in pipe.download_events if event.get("state") == "completed"]
        if len(begun) > 1 or len(completed) > 1:
            raise ValueError("expected a single browser download")
        if begun and completed:
            start, done = begun[0], completed[0]
            guid = start["guid"]
            if (start["frameId"] != frame or start["suggestedFilename"] != FILENAME
                    or not start["url"].startswith("blob:" + smoke.APP) or done["guid"] != guid
                    or str(UUID(guid)) != guid):
                raise ValueError("download origin or identity differs from the fixture")
            return guid, done
        time.sleep(.05)
    raise ValueError("download did not complete")


def prove(parent=None):
    """Use two fixed inputs and one exact on-disk output in fresh scratch and Chrome profile."""
    expected = b"\0".join(FIXTURES.values())
    with TemporaryDirectory(prefix="private-file-proof-", dir=parent) as temporary:
        root = Path(temporary).resolve(strict=True)
        input_dir, output_dir = root / "in", root / "out"
        input_dir.mkdir(mode=0o700)
        output_dir.mkdir(mode=0o700)
        for name, raw in FIXTURES.items():
            (input_dir / name).write_bytes(raw)
            if read_bound(input_dir, name, FIXTURES) != raw:
                raise ValueError("fixture bytes differ before browser input")
        with smoke.chrome(ARTIFACT) as browser:
            pipe = FileProofPipe(browser.p, browser.doc)
            version = pipe.call("Browser.getVersion")
            call, frame, context = _frame(pipe)
            files = _read_files(call, context, input_dir)
            pipe.call("Browser.setDownloadBehavior", {"behavior": "allowAndName", "downloadPath": str(output_dir),
                                                      "eventsEnabled": True})
            _evaluate(call, context, "document.getElementById('download').click(); true", gesture=True)
            guid, event = _download(pipe, frame)
            pipe.call("Browser.setDownloadBehavior", {"behavior": "deny"})
        if {item.name for item in output_dir.iterdir()} != {guid}:
            raise ValueError("download did not leave one GUID-named file")
        if event.get("filePath") and event["filePath"] != str(output_dir / guid):
            raise ValueError("browser completed a download in a different path")
        raw = read_bound(output_dir, guid, {guid})
        if raw != expected or event["receivedBytes"] != len(raw):
            raise ValueError("downloaded bytes differ from the independently derived output")
        if any(read_bound(input_dir, name, FIXTURES) != raw for name, raw in FIXTURES.items()):
            raise ValueError("fixture changed after browser access")
        return {
            "status": "passed", "browser": {key: version[key] for key in ("product", "protocolVersion")},
            "artifact_sha256": smoke.digest(ARTIFACT), "driver_sha256": smoke.digest(Path(smoke.__file__).read_bytes()),
            "probe_sha256": smoke.digest(Path(__file__).read_bytes()), "max_bytes_per_file": MAX_FILE_BYTES,
            "files": files, "refused_requests": pipe.refused,
            "download": {
                "completed_event": True, "artifact_frame_verified": True, "guid": guid,
                "browser_reported_path_verified": bool(event.get("filePath")), "disk_bytes": len(raw),
                "disk_sha256": smoke.digest(raw), "expected_sha256": smoke.digest(expected),
            },
        }


if __name__ == "__main__":
    proof = prove()
    print(smoke.dump({**proof, "proof_sha256": smoke.digest(smoke.dump(proof).encode())}))
