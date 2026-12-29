"""Small counterfactual regression exercise. Not an estimate of user benefit."""

from patchcue.core import NEWS_TTL, SAMPLE, Catalog, timestamp
from patchcue.rank import rank
from patchcue.sources import snapshot

# Work text, watched project, expected top ref or silence.
CASES = [
    ("排查Vite服务端渲染", "vite", "v4.1.0"),
    ("Vite 热更新失效", "vite", "v4.1.1"),
    ("Playwright WebKit 超时", "playwright", "120"),
    ("Codex MCP connections", "codex", "rust-v0.50.1"),
    ("Vite ESM", "vite", None),
    ("Playwright Firefox", "playwright", None),
    ("Vite 不看 HMR，只排查 SSR", "vite", "v4.1.0"),
    ("Vite 的 HMR 先放一边，重点复查 SSR", "vite", "v4.1.0"),
]


def evaluate():
    catalog = Catalog()
    now = timestamp("2026-06-12T08:00:00Z")
    events, _, _ = snapshot(SAMPLE / "events.json", catalog)
    candidates = [e for e in events if e.kind != "advisory" and 0 <= now - e.at <= NEWS_TTL]
    refs = {e.url: e.ref for e in candidates}
    baseline = correct = 0
    print("任务 | 期望 | 项目+时间 | 任务规则")
    for text, project, expected in CASES:
        newest = max(
            (e for e in candidates if e.project == project), key=lambda e: e.at, default=None
        )
        naive = newest.ref if newest else None
        cards = rank(candidates, list(catalog.extract(text, now, "manual")), {}, catalog, now)
        pred = refs[cards[0]["url"]] if cards else None
        print(text, expected, naive, pred, sep=" | ")
        baseline += naive == expected
        correct += pred == expected
    print(
        f"首条或静默符合预期 · 项目+时间 {baseline}/{len(CASES)} · 任务规则 {correct}/{len(CASES)}"
    )


if __name__ == "__main__":
    evaluate()
