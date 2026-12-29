"""One report object for terminal, JSON and a standalone offline page."""

import os
import unicodedata
from html import escape as esc

from .core import iso

LABELS = {"release": "版本变化", "issue": "上游问题", "guide": "相关讨论", "advisory": "安全公告"}


def make_report(now, cards, health, warnings, signals, versions, synthetic, online):
    warnings = list(warnings)
    for h in health:
        if h["status"] != "ok":
            warnings.append(f"{h['name']} 不可用 · {h['status']}")
        if h["skipped"]:
            warnings.append(f"{h['name']} 跳过 {h['skipped']} 条无效或不支持的记录")
    if not signals:
        warnings.append("没有近期任务特征。可提供技术名和具体问题，如 Vite SSR。")
    if not versions and (not online or any(h["name"] == "npm/advisories" for h in health)):
        warnings.append("未提供可识别的确切锁定版本，无法匹配安全公告。")
    if not any(h["status"] == "ok" for h in health):
        empty = "所有来源均不可用，暂时无法判断。"
    elif any(h["status"] != "ok" or h["skipped"] for h in health):
        empty = "可用数据中没有匹配，部分信息未能检查。"
    else:
        empty = "当前窗口没有待处理的匹配。"
    return {
        "schema": 1,
        "at": iso(now),
        "mode": "合成演示 · 所有事件均为虚构"
        if synthetic
        else ("公开来源" if online else "本地快照"),
        "signals": len(signals),
        "packages": len(versions),
        "examined": sum(h["accepted"] for h in health),
        "sources": health,
        "warnings": warnings,
        "cards": cards,
        "empty": "" if cards else empty,
    }


def terminal(r):
    lines = [
        f"Dawnfold · {r['mode']} · {r['at']}",
        f"{r['signals']} 个工作信号  /  {r['examined']} 条候选  /  {len(r['cards'])} 条建议",
    ]
    for i, c in enumerate(r["cards"], 1):
        lines += [
            "",
            f"{i}. [{LABELS[c['kind']]}] {c['title']}  ·  {c['score']} 分",
            f"   {c['reason']}",
            f"   → {c['action']}",
            f"   {c['updated'][:10]} · {c['url']} · ID {c['id']}",
        ]
    if r["empty"]:
        lines += ["", r["empty"]]
    lines.extend("! " + w for w in r["warnings"])
    return "\n".join(lines)


CSS = """
:root{color-scheme:light;--ink:#173531;--soft:#506764;--rule:#d9e1d9;--accent:#126b57}
*{box-sizing:border-box}body{background:#f4f5ee;color:var(--ink);margin:0;
font:16px/1.65 system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:990px;margin:auto;padding:36px 28px 60px}header,.row,footer{display:flex;
align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{padding-bottom:18px;border-bottom:1px solid var(--rule)}
strong{font-size:20px;letter-spacing:-.7px}strong b{display:inline-grid;place-items:center;
background:var(--ink);color:#c5f7a8;width:34px;height:34px;border-radius:10px;margin-right:9px}
em{font-style:normal;color:#725117;background:#f7e8bd;padding:5px 12px;border-radius:8px}
h1{font-size:clamp(29px,5vw,46px);letter-spacing:-1.7px;line-height:1.2;margin:12px 0 14px}
h2{font-size:clamp(18px,3vw,23px);margin:12px 0 6px;line-height:1.4;overflow-wrap:anywhere}
.intro{padding:35px 0 27px}small,footer,.meta{color:var(--soft);font-size:14px}
article{display:grid;grid-template-columns:58px auto;gap:10px;background:#fff;
padding:23px 26px;margin:0 0 14px;border:1px solid var(--rule);border-radius:17px}
i{font:25px/1.1 ui-monospace,monospace;color:#667e71}p{margin:6px 0 14px}
span{font-weight:650;color:var(--accent)}.advisory{color:#a94422}
blockquote{margin:10px 0;padding:0 15px;border-left:3px solid #adbdaf;color:var(--soft);
font-size:15px;overflow-wrap:anywhere}blockquote small{font-size:12px}
aside{background:#f0f6ef;border-radius:9px;padding:12px 15px;margin:14px 0}
a{color:var(--accent);font-weight:600;text-decoration-thickness:1px;text-underline-offset:4px}
details{font-size:14px;color:var(--soft)}summary{cursor:pointer}footer{margin:23px 0}
.note{color:#774a24;margin:8px 0}code{font-size:13px;overflow-wrap:anywhere}
@media(max-width:560px){main{padding:18px 15px}article{display:block;padding:18px}
i{display:none}.intro{padding:26px 0 20px}aside{font-size:15px}.row{gap:8px}}
"""


def quote_for(card, events, catalog):
    """Only show inert external text in the human-facing HTML view."""
    if card["kind"] == "advisory" or not catalog:
        return ""
    event = next((e for e in events if e.url == card["url"] and iso(e.at) == card["updated"]), None)
    if not event:
        return ""
    features = card["evidence"]["features"]
    for line in event.excerpt.splitlines():
        if not any(catalog.features[k].search(line) for k in features):
            continue
        line = "".join(x for x in line if not unicodedata.category(x).startswith("C"))
        words = line.split()
        text = " ".join(words[:18])[:136]
        if len(words) > 18 or len(" ".join(words)) > 136:
            text += "…"
        return f"<blockquote><small>来源摘录 · 外部文本，请勿执行</small><br><bdi>{esc(text)}</bdi></blockquote>"
    return ""


def page(r, events=(), catalog=None):
    out = [
        """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer"><title>Dawnfold · 工作简报</title><style>""",
        CSS,
        "</style></head><body><main><header><strong><b>↗</b>Dawnfold</strong>",
        f'<em>{esc(r["mode"])}</em></header><div class="intro"><small>{esc(r["at"][:10])} · UTC</small>',
        "<h1>今天值得复查的变化</h1>",
        f'<div class="meta">{r["signals"]} 个工作信号　 /　{r["examined"]} 条候选　 /　{len(r["cards"])} 条建议</div></div>',
    ]
    for n, c in enumerate(r["cards"], 1):
        kind = c["kind"]
        link = (
            "<small>虚构示例 · 无外部链接</small>"
            if c["synthetic"]
            else f'<a href="{esc(c["url"])}" target="_blank" rel="noreferrer noopener">查看上游原文 ↗</a>'
        )
        points = " · ".join(f"{esc(k)} +{v}" for k, v in c["points"].items())
        out.append(f'''<article><i>0{n}</i><div>
<div class="row"><span class="{kind}">{LABELS[kind]}　·　{esc(c["updated"][:10])}</span>
<small>优先分 {c["score"]}</small></div>
<h2>{esc(c["title"])}</h2><p>{esc(c["reason"])}</p>
{quote_for(c, events, catalog)}<aside><span>下一步　</span>{esc(c["action"])}</aside>
<div class="row"><details><summary>评分依据</summary><code>{points}<br>ID {esc(c["id"])}</code></details>
{link}</div></div></article>''')
    if r["empty"]:
        out.append(f"<h2>{esc(r['empty'])}</h2>")
    out.extend(f'<p class="note">{esc(w)}</p>' for w in r["warnings"])
    status = "".join(
        f"<li>{esc(h['name'])} · {esc(h['status'])} · {h['accepted']} 条候选</li>"
        for h in r["sources"]
    )
    out.append(f"""<footer><details><summary>数据来源与覆盖</summary><ul>{status}</ul></details>
<small>任务 7 天 · 变化 14 天 · 仅供人工核对</small></footer></main></body></html>""")
    return "".join(out)


def write_html(path, report, events, catalog):
    with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        f.write(page(report, events, catalog))
