#!/usr/bin/env python3
"""Generate paper-comic figures via qwen-image-3.0-pro MaaS endpoint.
Reads key from env QWEN_IMAGE_API_KEY (never printed, never persisted).

Usage:
  QWEN_IMAGE_API_KEY=... python3 gen_images.py probe   # single test image
  QWEN_IMAGE_API_KEY=... python3 gen_images.py batch   # all 11 prompts
  QWEN_IMAGE_API_KEY=... python3 gen_images.py one 02  # single prompt by prefix
"""
import json, os, sys, time, urllib.request

ENDPOINT = os.environ.get(
    "QWEN_IMAGE_BASE_URL",
    "https://llm-akszlfnbvbh7rvr2.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation")
KEY = os.environ.get("QWEN_IMAGE_API_KEY", "")
MODEL = "qwen-image-3.0-pro"
BASE = "/Users/season/workspace/github/hermes-agent/docs/research/agent-evolution-2026-11-18"
IMG_DIR = os.path.join(BASE, "images")
os.makedirs(IMG_DIR, exist_ok=True)

PROMPTS = [
    ("01-harness2", "Harness² 两层递归改进"),
    ("02-dgm", "DGM 演化分支踏脚石"),
    ("03-hsi", "HSI 分层自改进"),
    ("04-hyperagents", "Hyperagents 元改进"),
    ("05-hermes", "Hermes 技能积累"),
    ("06-manus", "Manus 上下文工程"),
    ("07-metashare", "MetaShare 失败感知共享"),
    ("08-gptswarm", "GPTSwarm 图优化"),
    ("09-voyager", "Voyager 技能库闭环"),
    ("10-alphaevolve", "AlphaEvolve 程序进化"),
    ("11-gea", "GEA 群体演化"),
]


def call_api(prompt, size=None, prompt_extend=True):
    params = {"prompt_extend": prompt_extend}
    if size:
        params["size"] = size
    body = json.dumps({
        "model": MODEL,
        "input": {"messages": [{"role": "user", "content": [{"text": prompt}]}]},
        "parameters": params,
    }).encode()
    req = urllib.request.Request(ENDPOINT, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {KEY}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode())


def find_image_urls(obj, acc):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and v.startswith("http") and ("image" in k or "oss" in v or "png" in v or "jpg" in v or "jpeg" in v or "webp" in v):
                acc.append(v)
            else:
                find_image_urls(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            find_image_urls(v, acc)
    return acc


def download(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "hermes-paper-comic/1.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    with open(path, "wb") as f:
        f.write(data)
    return len(data)


def load_prompt(prefix):
    with open(os.path.join(BASE, "prompts", f"{prefix}.txt"), encoding="utf-8") as f:
        return f.read().strip()


def generate(prefix, title, size=None, prompt_extend=True):
    prompt = load_prompt(prefix)
    out_path = os.path.join(IMG_DIR, f"{prefix}.png")
    t0 = time.time()
    resp = call_api(prompt, size=size, prompt_extend=prompt_extend)
    dt = time.time() - t0
    urls = find_image_urls(resp, [])
    if not urls:
        return {"ok": False, "prefix": prefix, "error": json.dumps(resp, ensure_ascii=False)[:400], "dt": dt}
    n = download(urls[0], out_path)
    return {"ok": True, "prefix": prefix, "path": out_path, "bytes": n, "url": urls[0], "dt": round(dt, 1),
            "raw_keys": list(resp.get("output", {}).keys()) if isinstance(resp.get("output"), dict) else str(list(resp.keys()))[:100]}


if __name__ == "__main__":
    if not KEY:
        sys.exit("QWEN_IMAGE_API_KEY not set")
    mode = sys.argv[1] if len(sys.argv) > 1 else "probe"
    if mode == "probe":
        r = generate("01-harness2", PROMPTS[0][1])
        print(json.dumps(r, ensure_ascii=False, indent=1))
    elif mode == "one":
        prefix = sys.argv[2]
        title = next(t for p, t in PROMPTS if p.startswith(prefix))
        r = generate(prefix, title)
        print(json.dumps(r, ensure_ascii=False, indent=1))
    elif mode == "batch":
        only = sys.argv[2:] or None
        log = []
        for prefix, title in PROMPTS:
            if only and not any(prefix.startswith(o) for o in only):
                continue
            for attempt in (1, 2):
                try:
                    r = generate(prefix, title)
                    print(json.dumps(r, ensure_ascii=False), flush=True)
                    log.append(r)
                    break
                except Exception as e:
                    print(f"[{prefix}] attempt {attempt} error: {str(e)[:200]}", flush=True)
                    if attempt == 2:
                        log.append({"ok": False, "prefix": prefix, "error": str(e)[:200]})
                    time.sleep(5)
            time.sleep(3)
        with open(os.path.join(IMG_DIR, "generation-log.json"), "w") as f:
            json.dump(log, f, ensure_ascii=False, indent=1)
        ok = sum(1 for r in log if r.get("ok"))
        print(f"\nBATCH DONE: {ok}/{len(log)} ok -> {IMG_DIR}")
    else:
        sys.exit(f"unknown mode {mode}")
