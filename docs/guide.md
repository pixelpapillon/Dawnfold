# 使用、接入和排错

## 1. 从可审计的输入开始

在源码目录回放固定日期，不读取任何真实历史。`profile` 和 `brief` 的输入参数一致，可以多次传同一种文件。路径必须指向具体的、非符号链接的常规文件，单个最多 8 MiB，UTF-8。一个工作区使用一套输入，不要混用无关项目。

```bash
python3 -m patchcue profile --codex patchcue/sample/codex.jsonl --claude patchcue/sample/claude.jsonl --opencode patchcue/sample/opencode.json --at 2026-06-12T08:00:00Z
python3 -m patchcue brief --work patchcue/sample/work.jsonl --lock patchcue/sample/package-lock.json --feed patchcue/sample/events.json --at 2026-06-12T08:00:00Z --json
```

`--at` 是带时区的离线回放时钟，不能和 `--live`、`--watch`、`--state` 一起用。平时省略。`profile` 给出 Unix 秒、来源、技术名和特性，并列出命中的版本。发现误判时优先精简输入或调整别名。

| 选项 | 支持的最小格式 |
| --- | --- |
| `--task` | 当前的一句任务，可重复。不要把敏感信息放进命令行。轮询中按启动时刻计算它的年龄。 |
| `--work` | 每行一个 JSON 对象，形如 `{"at":"2026-06-11T14:00:00Z","text":"排查 Vite SSR"}`，使用时换成真实时间。DSH 与其他尚未识别的工具可以由用户自愿整理为此格式，未声明原生兼容。 |
| `--codex` | 选定的 JSONL 中，只认有 timestamp 的 event_msg / user_message / message。跳过 response_item 以减少指令混入及重复。未覆盖全部客户端和历史格式。 |
| `--claude` | 选定 JSONL 的 type=user、message.role=user、content 字符串或纯文本段。跳过标记为元事件、压缩摘要、子链、工具结果的记录。这是保守筛选，不能保证辨认每种系统包装。 |
| `--opencode` | 用户选择的 JSON 导出。支持 messages 中的 user/text/time.created 毫秒，也兼容部分 info.role 和 parts 形态。当前[官方导出](https://opencode.ai/docs/cli/commands/)的 --sanitize 可能把文本全部移除。请优先手写简短任务，避免保留完整敏感导出。 |
| `--lock` | npm package-lock v2/v3。只认清单中明确的包名与 node_modules 路径，含嵌套依赖。跳过链接、别名和预发布。不会安装依赖。 |

## 2. 可选的单事件接入

`capture` 从标准输入收取一个最多 128 KiB 的 JSON 事件，宿主会把完整 prompt 暂时传给本地进程。执行时只处理 UserPromptSubmit，与网络刷新分离。请先用示例经过单次演练，确认输出的标识和范围，再决定是否持续启用。无需提交任何配置或日志。

Codex 参照[项目级钩子文档](https://developers.openai.com/codex/hooks)的可信项目 `.codex/hooks.json`。Claude Code 参照[项目级本地设置](https://code.claude.com/docs/en/hooks)的 `.claude/settings.local.json`。下面是手动合并的片段。请把所有路径改为本机已安装的可信绝对路径。Claude Code 将命令里的 `capture codex` 换成 `capture claude`。有空格时按宿主 shell 为路径加引号。不要把用户输入插入命令，不要覆盖已有 hooks，不要在不信任的仓库安装。

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/absolute/venv/bin/patchcue capture codex --root /absolute/project --state /absolute/private/project.db"
          }
        ]
      }
    ]
  }
}
```

- 使用项目级设置。`--root` 对事件中的 cwd 做路径范围检查，缺失或不在范围内的事件不会记录。它不能认证发送者。未指定此参数时对标准输入的来源没有额外限制。
- 有效事件成功无输出。采集命令遇到已处理的参数和输入错误会写诊断到 stderr，并返回 0，避免两个宿主把退出码 2 当成拒绝用户请求。请使用 `profile --state ...` 验证实际有无记录。宿主启动脚本失败、超时和企业策略仍由宿主控制。
- 用 `patchcue brief --state /absolute/private/project.db --live releases issues --watch 3600` 启动另一个前台进程。自定义清单要对 capture、profile、brief 使用同一 `--config`。每轮都会读取更新的信号，清单改动需重启。
- 撤销时移除自己增加的钩子条目，按宿主要求重载，停止前台命令，确认无进程使用后再自行清理专用状态库和本地输出。此版本不会安装后台任务、注入宿主上下文或主动发送消息。

## 3. 来源与覆盖

`--feed` 与 `--live` 二选一。默认清单见 [catalog.toml](../patchcue/catalog.toml)，小清单见 [compact.toml](../examples/compact.toml)。每个 project 对应一个公开仓库，npm 字段可省略，tag 是稳定版本前缀，related 是有方向的相邻项目列表。特性别名按字面匹配，技术和特性标识也会参与匹配。建议避免把通用词作为别名。清单最多 20 个项目、100 个特性、64 KiB。

| 源 | 网络与规则 | 有意保留的限制 |
| --- | --- | --- |
| releases | 每仓库一次 GitHub releases.atom，认指定前缀加稳定 x.y.z，最多检查返回的前 50 条 | Atom 通常仅包含近期少量条目。以 updated 为时间依据，热门项目可能只剩预发布，普通数字 tag 不能证明发布渠道。 |
| issues | 每仓库一次公开 REST，按更新时间降序 30 条已关闭事项，剔除 PR，按 closed_at 计时，只匹配标题 | 关闭包括重复和不处理，不证明发布了修复。 |
| advisories | 一次全局已审阅 npm 公告请求，最近更新 100 条。本地过滤包名，跳过已撤回条目 | 无分页、无历史补全，不覆盖恶意软件分类。仅支持数字三段版本，比较符为 &lt;、&lt;=、=、&gt;、&gt;=，逗号取交集，多区间取并集。未知表达式跳过并计数。 |
| 本地快照 | 参考 [events.json](../patchcue/sample/events.json)。根对象包含 events 和可选 synthetic，最多 2000 项。日期带时区。issue 表示已关闭问题，guide 表示已核对的 GitHub Discussion 编号 | 生产快照必须来自用户信任的整理者，程序不会远程证明其声明。传入的 URL 不生效，按仓库名与规范 ID 重建。合成数据必须设置 synthetic=true。 |

不发送模型请求或身份令牌。公开请求超时参数 8 秒，单响应最多 4 MiB，最多 4 个并发。匿名限流、源过期、缺发布、撤回与格式变化都可能漏报。通过 `--json` 的 sources 查看逐源状态、可解析数和异常记录数，accepted 在时间和任务过滤之前统计，跳过预发布及 PR 不计异常。无缓存、无自动翻页、无自动重试风暴。轮询间隔 900–86400 秒，建议 3600 秒以上，限流后停止或缩小清单。`--watch` 不写 HTML，输出变化时发一批终端文本或单行 JSON。一次简报若全部联网源失败返回 3，部分失败返回 0 并警告，参数或本地文件错误返回 2。

## 4. 选择规则

用户文本只取开头 12000 字符，尝试剔除代码围栏、路径和明显凭据，再按中英文句界分段。只接受同段出现的技术名和特性。明确的“忽略、跳过、不看、skip”等紧邻前缀可排除一个词。没有完整语言理解，同句多项目、否定、跨句指代及泛用特性词仍会误判。

- 工作最多保留 7 天，候选更新最多 14 天。未来事件拒绝。一般条目要求同项目或预设关联，以及至少一个共同特性。版本小于等于所有已知本地版本时抑制。无锁时只能提示核对，不能声称已受影响。
- 直接技术 40 分，关联项目 16 分。每个匹配特性 16 分，最多 32。工作新鲜度从 14 每整天下降 2。锁文件存在该包加 6。issue 加 6、release 加 4、guide 加 2。取单个任务最佳匹配，重复输入不累加。
- 版本已命中公告独立计分，基础 110，按低、中、高、严重依次加 0、12、24、36。所有卡片再加 0–10 分的新鲜度，每天减 1。分数用于排序，没有概率含义。最多返回三条，更多公告也可能未展示。
- 同一项目和 URL 合并，以时间和分数取优。按分数、时间、稳定 ID 排序，同项目只保留得分最高的一条发布，再过滤暂缓与已处理 ID。JSON 输出有 points 和 evidence。HTML 的来源摘录是外部文本，不是操作建议。只有预置模板能产生动作。

## 5. 常见问题

**没有结果时**先用 profile 确认工作信号与时间，再查 sources 和简报 warnings。全是 alpha 的源、未映射的包名、锁定版本已升级以及上游标题过于抽象都可能产生空结果。请勿为追求有结果而盲目放开所有源。

**更换项目时**使用另一份状态库。持久记录只由 capture 写入，文件与手写任务仅用于本次运行。状态库保留记录的逻辑过期依赖下一次访问；长期不用时不会有后台清理。
