"""Deterministic selection. No raw text, clocks, IO, or model calls."""

import hashlib

from .core import DAY, NEWS_TTL, WORK_TTL, affected, iso, version
from .sources import LEVELS

# Local playbook only. No command or action can come from an upstream message.
CHECKS = {
    "SSR": "用同一路由分别做服务端首屏和客户端接管，比较 HTML 与报错。",
    "HMR": "修改同一模块两次，检查页面是否整页重载、组件状态是否丢失。",
    "WebKit": "用相同的失败用例对照 WebKit 与 Chromium，比较第一个失败步骤和耗时。",
    "MCP": "检查连接与工具列表，检查重连后的权限是否符合预期。",
    "hooks": "用无敏感信息的样例事件复测钩子触发次数与退出状态。",
    "cache": "分别跑一次冷启动和缓存命中，对比输出是否一致。",
    "timeout": "对照上次失败的步骤与超时阈值，记录变化前后的耗时。",
    "retry": "固定输入并对照启用、关闭重试的结果，避免掩盖首次失败。",
    "sandbox": "在空白测试项目里核对文件与网络访问边界。",
    "router": "复测直接打开、前进后退和错误路由的响应。",
}


def security(e, local):
    matches = [(v, expr, fix) for v in local for expr, fix in e.ranges if affected(v, expr)]
    if not matches:
        return None
    v, expr, fix = matches[0]
    count = len({row[0] for row in matches})
    detail = f"锁定 {v} 落在 {expr} 内"
    if count > 1:
        detail += f"（共 {count} 个版本命中）"
    if fix and version(fix) > version(v):
        detail += f"，该区间首个修复版 {fix}"
    return {
        "title": f"{e.project} · {e.ref} · {e.severity}",
        "reason": detail,
        "action": "核对依赖路径和公告适用条件，在隔离环境验证修复并运行完整安全扫描。",
        "evidence": {
            "local": sorted({row[0] for row in matches}, key=version),
            "severity": e.severity,
            "matches": sorted(set(matches)),
        },
        "points": {"version": 110, "severity": LEVELS[e.severity] * 12},
    }


def relevance(e, signals, local, catalog, now):
    if e.kind == "release" and local and version(e.release) <= version(local[0]):
        return None
    best, best_score = None, -1
    for signal in signals:
        age = now - signal.at
        if not 0 <= age <= WORK_TTL:
            continue
        direct = signal.project == e.project
        if not direct and e.project not in catalog.projects[signal.project].related:
            continue
        same = sorted(set(signal.features).intersection(e.features))
        if not same:
            continue
        points = {
            "project": 40 if direct else 16,
            "features": min(2, len(same)) * 16,
            "activity": 14 - 2 * (age // DAY),
            "lock": 6 if local else 0,
            "kind": {"release": 4, "issue": 6, "guide": 2}[e.kind],
        }
        if sum(points.values()) <= best_score:
            continue
        best_score = sum(points.values())
        focus = " / ".join(same[:3])
        why = f"{signal.source} · {iso(signal.at)[:10]} · {signal.project} 与上游都涉及 {focus}"
        if not direct:
            why += f"（配置关联到 {e.project}）"
        if e.kind == "release":
            if local:
                why += f"，最低锁定版 {local[0]}，上游 {e.release}"
            else:
                why += "，本地版本未知"
            title = f"{e.project} {e.ref} · {focus}"
            action = (
                f"对照发布说明中的 {focus} 变更，先检查实际使用版本，再在隔离分支复跑相关用例。"
            )
        elif e.kind == "issue":
            title = f"{e.project} #{e.ref} 已关闭 · {focus}"
            action = f"核对 {focus} 问题的复现条件与关闭原因。确认关联修复已发版后再复测。"
        else:
            title = f"{e.project} 讨论 #{e.ref} · {focus}"
            action = f"核对讨论中的 {focus} 场景、前置版本和维护者回复，再决定是否做小范围验证。"
        probe = next((text for topic, text in CHECKS.items() if topic in same), "")
        if probe and e.kind == "release":
            action = "核对变更适用版本，在隔离分支复测。" + probe
        elif probe and e.kind == "issue":
            action = "先核对关闭原因及修复是否发版。" + probe
        best = {
            "title": title,
            "reason": why,
            "action": action,
            "points": points,
            "evidence": {
                "source": signal.source,
                "task_project": signal.project,
                "task_at": iso(signal.at),
                "features": same,
                "direct": direct,
                "local": local,
            },
        }
    return best


def rank(events, signals, versions, catalog, now, hidden=()):
    cards = {}
    for event in events:
        age = now - event.at
        if not 0 <= age <= NEWS_TTL:
            continue
        # Keep advisory identities per package, even for multi-package GHSAs.
        key = event.url + "|" + event.project
        code = hashlib.sha256(key.encode()).hexdigest()[:12]
        local = versions.get(event.project, [])
        if event.kind == "advisory":
            card = security(event, local)
        else:
            card = relevance(event, signals, local, catalog, now)
        if card is None:
            continue
        card["points"]["freshness"] = max(0, 10 - age // DAY)
        card.update(
            score=sum(card["points"].values()),
            id=code,
            project=event.project,
            kind=event.kind,
            updated=iso(event.at),
            url=event.url,
            synthetic=event.synthetic,
        )
        old = cards.get(code)
        if not old or (card["updated"], card["score"]) > (old["updated"], old["score"]):
            cards[code] = card
    # Newer evidence first among ties, then stable ascending ID.
    ordered = sorted(cards.values(), key=lambda c: c["id"])
    ordered.sort(key=lambda c: (c["score"], c["updated"]), reverse=True)
    # Suppress older releases even after acknowledging the winning one.
    selected, covered = [], set()
    for card in ordered:
        if card["kind"] == "release":
            if card["project"] in covered:
                continue
            covered.add(card["project"])
        if card["id"] not in hidden:
            selected.append(card)
    return selected[:3]
