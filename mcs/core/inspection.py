"""Local, self-contained HTML export. No live database access in the browser."""

import json
from html import escape

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f5f6f8;color:#18293c;font:15px/1.65 system-ui}
main{max-width:1040px;margin:auto;padding:40px 5vw}h1{font-size:27px;margin:5px 0}header{margin-bottom:30px}
small,time{color:#5d7184}pre{font:13px/1.7 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;padding:16px;background:#f6f8fa;border-radius:7px;max-height:60vh;overflow:auto}
details{background:white;border:1px solid #dce2e8;border-radius:10px;margin:8px 0;padding:14px 18px}
summary{cursor:pointer;overflow-wrap:anywhere}time{float:right;font-size:12px}
b{color:#086659;margin-right:12px}mark{background:#ffecb0;color:#27344a}
details[open]{border-left:4px solid #168475}input{width:100%;border:1px solid #ced6dd;padding:12px;border-radius:8px;font:inherit}
"""


def document(title, key, sections):
    cards = []
    for i, (label, time, content, opened) in enumerate(sections, 1):
        cards.append(
            f"<details {'open' if opened else ''}><summary><time>{escape(time)}</time><b>{i:02}</b>{escape(label)}</summary>{content}</details>"
        )
    return f"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>MCS · {escape(title)}</title><style>{STYLE}</style><main><header><small>MCS / 本地快照</small><h1>{escape(title)}</h1>
<small>{escape(key)}</small></header><input type="search" placeholder="按节点、工具、引用或内容筛选" aria-label="筛选">
{"".join(cards)}</main><script>
document.querySelector('input').oninput=e=>document.querySelectorAll('details').forEach(item=>item.hidden=!item.textContent.toLowerCase().includes(e.target.value.toLowerCase()))
</script></html>"""


def block(data):
    return "<pre>" + escape(json.dumps(data, ensure_ascii=False, indent=2)) + "</pre>"


def timeline(key, entries):
    sections = []
    for event in entries:
        stage, d = event["stage"], event["data"]
        label = stage
        if stage == "round":
            label = f"模型调用 · 第 {d['turn']} 轮 · 累计预算消耗 {d['spent']}"
        elif stage == "tool":
            label = f"{d['ref']} · {d['name']} · {d['focus']}"
        elif stage == "answer":
            label = "最终回答 · " + d["termination"]
        elif stage == "writer":
            label = "写入或复核 · " + d["usage"]["stage"]
        sections.append(
            (label, event["created"], block(d), stage in ("answer", "revision", "failure"))
        )
    if not sections:
        raise ValueError("Unknown run")
    return document("执行回放", key, sections)


def lineage(graph, key):
    sections = []
    for r in graph.revisions.history(key, 100):
        sections.append((f"{r['operation']} · {r['status']}", r["created"], block(r), True))
    for e in graph.evidence(key, limit=100):
        body = graph.store.rows("SELECT body FROM documents WHERE id=?", e["source"])[0][0]
        if e["original"]:
            body = graph.store.rows("SELECT body FROM originals WHERE id=?", e["original"])[0][0]
        a, b = e["start"], e["end"]
        text = (
            escape(body[max(0, a - 180) : a])
            + "<mark>"
            + escape(body[a:b])
            + "</mark>"
            + escape(body[b : b + 180])
        )
        sections.append(
            (
                e["document"],
                f"{a}–{b}",
                f"<pre>{text}</pre>" + block({k: v for k, v in e.items() if k != "quote"}),
                True,
            )
        )
    return document("原文与修正记录", key, sections)
