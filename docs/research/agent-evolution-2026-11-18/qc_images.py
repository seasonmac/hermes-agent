#!/usr/bin/env python3
"""QC generated figures: ask glm-5.3 (volcengine gateway) to read each image via its public OSS URL.
Saves images/qc-results.json. Prints compact verdicts."""
import json, os, time, urllib.request

BASE = "/Users/season/workspace/github/hermes-agent/docs/research/agent-evolution-2026-11-18"
LOG = os.path.join(BASE, "images", "generation-log.json")
OUT = os.path.join(BASE, "images", "qc-results.json")
KEY = "b2c382a3-7e3c-482e-a5dc-01faea4c8c23"
GW = "https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1"

TITLES = {
    "01-harness2": "Harness²：任务内对比探测 + 跨任务改进经验库",
    "02-dgm": "DGM：archive 保留多样性分支",
    "03-hsi": "HSI：L0/L1/L2 分层自改进，外层锚点冻结",
    "04-hyperagents": "Hyperagents：元改进机制本身可编辑",
    "05-hermes": "Hermes：经验变技能，会话边界加载",
    "06-manus": "Manus：KV-cache 稳定前缀 + 文件系统即上下文",
    "07-metashare": "MetaShare：成功与失败都入共享经验池",
    "08-gptswarm": "GPTSwarm：节点与边分别优化的计算图",
    "09-voyager": "Voyager：课程-反馈-技能库闭环",
    "10-alphaevolve": "AlphaEvolve：评估器锁定驱动程序进化",
    "11-gea": "GEA：群体为演化单元，经验池共享",
}

def ask_vision(url, title):
    q = (f"这张图解的预期主题是「{title}」。请检查：1) 列出图中主要文字标签（中英文都要）；"
         f"2) 是否有乱码、错别字或无意义伪字（AI 生图常见问题）？3) 图的结构是否清晰专业（白底、矢量感、"
         f"蓝橙强调色、箭头流程明确）？4) 10分制评分（<6分=需重画）。回答控制在300字内，格式："
         f"标签：...｜乱码：无/有(列出)｜结构：...｜评分：N")
    body = json.dumps({"model": "glm-5.3", "max_tokens": 600,
                       "messages": [{"role": "user", "content": [
                           {"type": "image_url", "image_url": {"url": url}},
                           {"type": "text", "text": q}]}]}).encode()
    req = urllib.request.Request(f"{GW}/chat/completions", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read().decode())
    return d["choices"][0]["message"]["content"]

log = json.load(open(LOG))
results = []
for e in log:
    if not e.get("ok"):
        continue
    prefix = e["prefix"]
    try:
        verdict = ask_vision(e["url"], TITLES.get(prefix, prefix))
    except Exception as ex:
        verdict = f"QC_ERROR: {str(ex)[:150]}"
    ok = ("评分" in verdict and any(f"评分：{n}" in verdict for n in "78910" + "9.5")) and "乱码：无" in verdict.replace(" ", "")
    results.append({"prefix": prefix, "pass": ok, "verdict": verdict[:400]})
    print(f"== {prefix}: {'PASS' if ok else 'CHECK'}\n{verdict[:350]}\n", flush=True)
    time.sleep(2)

json.dump(results, open(OUT, "w"), ensure_ascii=False, indent=1)
n_pass = sum(1 for r in results if r["pass"])
print(f"QC DONE: {n_pass}/{len(results)} pass -> {OUT}")
