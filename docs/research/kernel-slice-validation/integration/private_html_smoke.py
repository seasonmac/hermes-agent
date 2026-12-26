"""Render one hash-admitted private HTML file in a fresh, offline Chrome. JSON steps on stdin."""

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import selectors
import signal
import subprocess
import sys
import tempfile
import time

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
TOP = "https://runner.mission.invalid/"
APP = "https://artifact.mission.invalid/"
POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
          "connect-src 'none'; worker-src 'none'; child-src 'none'; form-action 'none'; base-uri 'none'; "
          "object-src 'none'; frame-ancestors https://runner.mission.invalid; sandbox allow-scripts allow-same-origin")
WRAPPER = ('<!doctype html><meta charset=utf-8><style>*{margin:0}iframe{border:0;width:100vw;height:100vh;display:block}</style>'
           '<iframe sandbox="allow-scripts allow-same-origin" src="' + APP + '"></iframe>')
# Isolated world. Never concatenate a model-supplied expression into executable code.
INSPECT = """function(step) {
 const found = document.querySelectorAll(step.selector);
 if (found.length !== 1) return {ready:false, reason:'selector count '+found.length};
 const e = found[0]; e.scrollIntoView({block:'nearest'});
 const r = e.getBoundingClientRect(), style = getComputedStyle(e);
 const visible = r.width > 0 && r.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
 if (!visible) return {ready:false, reason:'element hidden'};
 const x = Math.max(0, Math.min(innerWidth-1,r.left+r.width/2)), y = Math.max(0, Math.min(innerHeight-1,r.top+r.height/2));
 const hit = document.elementFromPoint(x,y);
 if(step.op==='fill'){
   if (!(e instanceof HTMLTextAreaElement || (e instanceof HTMLInputElement && ['text','search','email','url','tel','password'].includes(e.type))) || e.readOnly || e.disabled)
      return {ready:false,reason:'not an editable text field'};
   e.focus();e.select();
 }
 if(step.op==='select'){
    if(!(e instanceof HTMLSelectElement) || e.disabled || !Array.from(e.options).some(o=>o.value===step.value)) return {ready:false,reason:'option unavailable'};
    e.value=step.value;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));
 }
 if(['click','check'].includes(step.op) && (!hit || !e.contains(hit) || e.disabled || e.matches('input[type=file]')))
    return {ready:false,reason:'not an actionable target'};
 if(step.op==='check' && !e.matches('input[type=checkbox],input[type=radio]')) return {ready:false,reason:'not checkable'};
 const text = e.innerText || e.textContent || '', value = typeof e.value === 'string' ? e.value : null;
 return {ready:true,x,y,visible,tag:e.tagName,text:text.slice(0,350),value:value===null?null:value.slice(0,350),
         checked:e.checked===true, matched:step.op==='assert_text'?text.includes(step.contains):
          step.op==='assert_text_exact'?(e.innerText ?? e.textContent ?? '')===step.value:step.op==='assert_value'?value===step.value:true};
}"""
BLOCK_RTC = """
for (const name of ['RTCPeerConnection','webkitRTCPeerConnection','WebTransport','WebSocket','Worker','SharedWorker']) {
  Object.defineProperty(globalThis,name,{value:undefined,configurable:false,writable:false});
}
"""


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def validate_step(s, *, exact_text=False):
    schema = {"click": (), "fill": ("value",), "select": ("value",), "check": (), "assert_visible": (),
              "assert_text": ("contains",), "assert_value": ("value",)}
    if exact_text:
        schema["assert_text_exact"] = ("value",)
    if (not isinstance(s, dict) or not isinstance(s.get("op"), str) or s["op"] not in schema
            or set(s) != {"op", "selector", *schema[s["op"]]}):
        raise ValueError("unsupported browser step")
    if not all(isinstance(v, str) and len(v) <= 1024 for v in s.values()) or not 0 < len(s["selector"]) <= 240:
        raise ValueError("invalid selector or value")
    if s["op"] == "assert_text" and not s["contains"]:
        raise ValueError("empty text assertion")


def plan(value, *, exact_text=False):
    if not isinstance(value, dict) or set(value) != {"steps"} or not isinstance(value["steps"], list) or not 2 <= len(value["steps"]) <= 30:
        raise ValueError("expected 2 to 30 steps")
    did_act = did_check = False
    for s in value["steps"]:
        validate_step(s, exact_text=exact_text)
        if s["op"].startswith("assert_"):
            did_check |= did_act
        else:
            did_act = True
    if not did_check:
        raise ValueError("need an interaction followed by an assertion")
    return value["steps"]


class Pipe:
    """CDP is exposed only on inherited anonymous pipes."""
    def __init__(self, process, document):
        self.p = process
        self.doc = document
        self.buffer = b""
        self.seq = 0
        self.served = set()
        self.refused = 0

    def send(self, method, params, session=None):
        self.seq += 1
        item = {"id": self.seq, "method": method, "params": params}
        if session:
            item["sessionId"] = session
        self.p.stdin.write(dump(item).encode() + b"\0")
        self.p.stdin.flush()
        return self.seq

    def event(self, message):
        if message.get("method") != "Fetch.requestPaused":
            return
        p, s = message["params"], message.get("sessionId")
        u = p["request"]["url"]
        if u not in {TOP, APP} or u in self.served or p["resourceType"] != "Document" or p["request"]["method"] != "GET":
            self.refused += 1
            self.send("Fetch.failRequest", {"requestId": p["requestId"], "errorReason": "BlockedByClient"}, s)
            return
        self.served.add(u)
        body = self.doc if u == APP else WRAPPER.encode()
        csp = POLICY if u == APP else "default-src 'none'; style-src 'unsafe-inline'; frame-src " + APP + "; base-uri 'none'"
        headers = {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": csp,
                   "Referrer-Policy": "no-referrer", "X-DNS-Prefetch-Control": "off",
                   "Permissions-Policy": "camera=(),microphone=(),geolocation=(),display-capture=(),usb=(),serial=(),hid=(),payment=(),clipboard-read=(),clipboard-write=()"}
        self.send("Fetch.fulfillRequest", {"requestId": p["requestId"], "responseCode": 200, "body": base64.b64encode(body).decode(),
                  "responseHeaders": [{"name": k, "value": v} for k,v in headers.items()]}, s)

    def call(self, method, params=None, session=None):
        req = self.send(method, params or {}, session)
        deadline = time.monotonic() + 10
        with selectors.DefaultSelector() as sel:
            sel.register(self.p.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                while b"\0" in self.buffer:
                    line, _, self.buffer = self.buffer.partition(b"\0")
                    response = json.loads(line)
                    if response.get("id") == req:
                        if "error" in response:
                            raise RuntimeError(method + " failed")
                        return response["result"]
                    self.event(response)
                if not sel.select(max(0, deadline - time.monotonic())):
                    break
                chunk = os.read(self.p.stdout.fileno(), 262144)
                if not chunk:
                    raise RuntimeError("Chrome closed its private debugging pipe")
                self.buffer += chunk
                if len(self.buffer) > 12 * 1024 * 1024:
                    raise ValueError("browser response exceeded limit")
        raise TimeoutError(method)


@contextmanager
def chrome(document):
    with tempfile.TemporaryDirectory(prefix="private-html-") as temp:
        # The OS browser sandbox is enabled; a fixed nonexistent proxy and disabled resolver also
        # cover speculative network paths that never reach the page's request interceptor.
        cmd = ["/bin/sh", "-c", 'exec 3<&0 4>&1 </dev/null >/dev/null; exec "$@"', "sh", CHROME,
               "--headless", "--disable-gpu", "--disable-extensions", "--disable-sync", "--disable-background-networking",
               "--disable-component-update", "--no-first-run", "--no-default-browser-check", "--disable-breakpad",
               "--disable-crashpad-for-testing", "--disable-domain-reliability", "--disable-quic",
               "--proxy-server=http://127.0.0.1:1", "--proxy-bypass-list=<-loopback>", "--host-resolver-rules=MAP * ~NOTFOUND",
               "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--password-store=basic", "--use-mock-keychain",
               "--disable-default-apps", "--disable-notifications", "--user-data-dir=" + temp, "--remote-debugging-pipe", "about:blank"]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env={"PATH": os.defpath, "HOME": temp, "TMPDIR":temp}, start_new_session=True)
        try:
            yield Pipe(p, document)
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait()


def render(c, steps, directory, receipt):
    receipt["browser"] = c.call("Browser.getVersion")["product"]
    target = next(x["targetId"] for x in c.call("Target.getTargets")["targetInfos"] if x["type"] == "page")
    session = c.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]

    def method(name, params=None):
        return c.call(name, params, session)

    c.call("Browser.setDownloadBehavior", {"behavior": "deny"})
    method("Page.enable")
    method("Page.setInterceptFileChooserDialog", {"enabled": True})
    method("Page.addScriptToEvaluateOnNewDocument", {"source": BLOCK_RTC})
    method("Emulation.setDeviceMetricsOverride", {"width": 1100, "height": 800, "deviceScaleFactor": 1, "mobile": False})
    method("Network.enable")
    method("Network.emulateNetworkConditions", {"offline": True, "latency": 0, "downloadThroughput": 0, "uploadThroughput": 0})
    method("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    method("Page.navigate", {"url": TOP})
    frame = None
    for _ in range(60):
        children = method("Page.getFrameTree")["frameTree"].get("childFrames", [])
        frame = next((f["frame"]["id"] for f in children if f["frame"]["url"] == APP), None)
        if frame:
            break
        time.sleep(.05)
    if not frame or c.served != {TOP, APP}:
        raise RuntimeError("offline artifact frame unavailable")
    context = method("Page.createIsolatedWorld", {"frameId": frame, "worldName":"private-smoke-driver"})["executionContextId"]
    response = method("Runtime.evaluate", {"expression":"document.readyState", "contextId":context})
    if response["result"].get("value") not in ("interactive", "complete"):
        raise RuntimeError("artifact document not ready")

    def screenshot(label):
        png = base64.b64decode(method("Page.captureScreenshot", {"format":"png"})["data"], validate=True)
        ref = digest(png)
        path = directory / (ref + ".png")
        path.write_bytes(png)
        return {"label":label, "path":str(path), "sha256":ref, "bytes":len(png)}

    receipt["screenshots"].append(screenshot("before"))
    for step in steps:
        observed = {}
        for _ in range(30):
            out = method("Runtime.callFunctionOn", {"functionDeclaration": INSPECT, "executionContextId":context,
                         "arguments":[{"value": step}], "returnByValue":True, "userGesture":False})
            if "exceptionDetails" in out:
                raise ValueError("invalid selector or element")
            observed = out["result"]["value"]
            if observed["ready"] and observed["matched"]:
                break
            time.sleep(.075)
        passed = bool(observed.get("ready") and observed.get("matched"))
        receipt["steps"].append({"step": step, "passed":passed, "observed":observed})
        if not passed:
            receipt["screenshots"].append(screenshot("failure"))
            raise ValueError("browser assertion or target failed")
        if step["op"] in {"click", "check"} and not (step["op"] == "check" and observed["checked"]):
            xy = {"x": observed["x"], "y": observed["y"], "button":"left", "clickCount":1}
            method("Input.dispatchMouseEvent", {**xy, "type":"mousePressed"})
            method("Input.dispatchMouseEvent", {**xy, "type":"mouseReleased"})
        elif step["op"] == "fill":
            xy = {"x": observed["x"], "y": observed["y"], "button":"left", "clickCount":1}
            method("Input.dispatchMouseEvent", {**xy, "type":"mousePressed"})
            method("Input.dispatchMouseEvent", {**xy, "type":"mouseReleased"})
            method("Runtime.callFunctionOn", {"functionDeclaration": INSPECT, "executionContextId":context,
                         "arguments":[{"value": step}], "returnByValue":True})
            if step["value"]:
                method("Input.insertText", {"text":step["value"]})
            else:
                for kind in ("keyDown","keyUp"):
                    method("Input.dispatchKeyEvent", {"type":kind, "key":"Backspace", "code":"Backspace", "windowsVirtualKeyCode":8})
            expected = step["value"]
            if observed["tag"] == "TEXTAREA":
                # The textarea API exposes LF for CRLF and CR. Preserve the supplied fixture in the step.
                expected = expected.replace("\r\n", "\n").replace("\r", "\n")
            check = method("Runtime.callFunctionOn", {"functionDeclaration": INSPECT, "executionContextId":context,
                         "arguments":[{"value": {"op":"assert_value","selector":step["selector"],"value":expected}}], "returnByValue":True})
            settled = check["result"].get("value", {})
            receipt["steps"][-1]["input_observed"] = settled
            if not settled.get("matched"):
                receipt["steps"][-1]["passed"] = False
                raise ValueError("browser input value did not settle")
    receipt["screenshots"].append(screenshot("after"))
    receipt["refused_requests"] = c.refused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.evidence.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    meta = directory.stat()
    if meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError("expected a private evidence directory")
    with args.artifact.open("rb") as src:
        raw = src.read(262145)
    if len(raw) > 262144 or digest(raw) != args.sha256:
        raise ValueError("HTML exceeds bound or differs from admitted digest")
    raw.decode("utf-8")
    contract = sys.stdin.buffer.read(32769)
    if len(contract) > 32768:
        raise ValueError("browser contract exceeds limit")
    steps = plan(json.loads(contract), exact_text=True)
    receipt = {"artifact_sha256":digest(raw),"source_sha256":digest(Path(__file__).read_bytes()),
               "plan_sha256":digest(contract),"hostname":platform.node(),"steps":[],"screenshots":[],
               "started_at":datetime.now(timezone.utc).isoformat()}
    try:
        with chrome(raw) as browser:
            render(browser, steps, directory, receipt)
        receipt["status"] = "passed"
    except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
        receipt.update(status="failed", error=str(exc)[:300])
    receipt["finished_at"] = datetime.now(timezone.utc).isoformat()
    body = dump(receipt).encode()
    path = directory / (digest(body)+".json")
    path.write_bytes(body)
    print(dump({**receipt,"receipt_path":str(path),"receipt_sha256":digest(body)}))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
