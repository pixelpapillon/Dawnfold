# Legacy developer briefings

Dawnfold is the new public name of PatchCue. The legacy developer-briefing
commands remain available from `dawnfold` and from the legacy module entry point
`python -m patchcue`. The guide below is carried over from the previous README
with only relative link paths adjusted for this folder and the outdated
licensing footer removed.

`python -m pip install .` now installs the `dawnfold` distribution and the
`dawnfold` command; the `python3 -m patchcue` commands below remain supported
as written (and `dawnfold` can replace `python3 -m patchcue` in them once
installed). The previous licensing footer is superseded: Dawnfold is released
under the MIT License. For the current product, see the
[main README](../README.md); for the Linux launcher, see
[platforms/linux/README.md](../platforms/linux/README.md).

## 开发任务简报

**把最近的开发任务与上游变化对到一起。每次最多三条，附证据和复测建议。**

昨天还在查 Vite 的服务端渲染，今天上游出了两个版本。最新的只涉及热更新。PatchCue 会选出提到 SSR 的那一个，展示锁定版本，建议用同一路由核对首屏 HTML 和客户端接管结果。换一个正在排查热更新的任务，结果也会换。

Local-first developer briefings · Python 3.11+ · 运行时零第三方依赖 · 0.1.0 实验版

## 一分钟试用

解压后进入包含 `pyproject.toml` 的目录。无需安装、账号、模型密钥或会话权限。以下用 `python3`，Windows 可用 `py -3.11` 或更高版本。

```bash
python3 -m patchcue demo
python3 -m patchcue demo --scenario ssr
python3 -m patchcue demo --scenario hmr
python3 -m patchcue demo --scenario fixed
python3 -m patchcue demo --scenario quiet
python3 -m patchcue demo --html demo.html
```

用浏览器打开新生成的 `demo.html`。页面不依赖网络和脚本。示例的事件、版本与公告都是虚构数据，外链已禁用。文件已存在时请换名，程序不会覆盖。

| 相同的 9 条候选 | 应看到的内容 |
| --- | --- |
| 默认 | 命中版本的 Vitest 合成公告、Playwright WebKit 超时问题、Vite SSR 版本变化 |
| `ssr` | 公告、Vite 4.1.0、关联的 Vitest 讨论 |
| `hmr` | 公告、Vite 4.1.1，重复条目已合并 |
| `fixed` | 升级后的公告和旧版提示消失，仍保留相关讨论 |
| `quiet` | 空白状态和补充工作线索的方法 |

## 用自己的任务

先用无敏感内容的一句话预览提取结果。`profile` 不联网。`sources` 列出所有可能的网络端点。默认清单覆盖 Vite、Vitest、Playwright、Next.js、Codex、Claude Code、OpenCode。

```bash
python3 -m patchcue profile --task "排查 Vite 热更新"
python3 -m patchcue sources --config examples/compact.toml
```

确认可以访问这组公开仓库后，显式指定 `--live`。即使工作信号只涉及 Vite，也会获取所选清单中的所有仓库，在本地匹配。GitHub 能看到请求的仓库名和连接元数据。请勿把私有仓库写入清单。命令行参数可能留在 shell 历史中。

```bash
python3 -m patchcue brief --config examples/compact.toml --task "排查 Vite 热更新" --live releases issues --html today.html
```

结果随时间变化，可能一条也没有。想看近期安全公告时，提供真实的 npm v2/v3 锁文件路径并选择 `advisories`。它只查最近一页已审阅 npm 公告，**不能证明项目安全**。锁文件里的包名和版本不参与网络请求。

```bash
python3 -m patchcue brief --lock /path/to/package-lock.json --live advisories --json
```

## 让它跟着工作走

优先推荐用单条事件，或者手动维护很短的本地任务文件。只在你决定启用后，Codex / Claude Code 的 `UserPromptSubmit` 才会把新输入送到本地 `capture`。它只保存命中的清单标识、特性、时间和工具类型。OpenCode 用选定导出。各工具也可以通过[通用 JSONL](guide.md)提供任务线索。

下面在项目目录中用合成输入模拟一次钩子。前两条离线，第三条仅在需要联网轮询时运行。每个工作区使用独立状态库。最后一条以前台方式每小时检查一次，结果变化才再次显示，按 Ctrl+C 停止。

```bash
python3 -m patchcue capture codex --state trial.db < examples/prompt.json
python3 -m patchcue profile --state trial.db
python3 -m patchcue brief --state trial.db --live releases issues --watch 3600
```

在 PowerShell 中第一条改用 `Get-Content -Raw -Encoding utf8 examples/prompt.json | py -3.11 -m patchcue capture codex --state trial.db`。不需要常驻服务。用 `python3 -m patchcue ack 012345abcdef --days 2 --state trial.db` 暂缓两天，ID 换为卡片中的 12 位标识。不加 `--days` 默认 30 天。仅同一状态库生效。

## 安装与开发

也可在独立虚拟环境运行 `python3 -m pip install .` 获得 `patchcue` 命令。构建隔离可能从包索引下载 setuptools，离线试用请直接按上面运行源码。这里没有要求从公共包名安装。

```bash
python3 -m unittest discover -s tests -v
python3 evaluate.py
```

- [如何接入、配置和排错](guide.md) · [安全边界](../SECURITY.md)

---

## Appendix: Claude Code launcher on Windows

The following notes are carried over unchanged from the previous README. Run
the commands from the repository root.

To install Claude Code for the included DeepSeek launcher on Windows, run:

```powershell
npm install --prefix "$env:LOCALAPPDATA/PatchCue/tools/claude-code" @anthropic-ai/claude-code@latest
.\desktop\claude-deepseek.ps1
```

Set `DEEPSEEK_API_KEY` in your local environment before launching. The script
uses an isolated Claude configuration and DeepSeek's Anthropic-compatible
gateway. The key is passed to the child process and is never stored by PatchCue.
[DeepSeek's Claude Code setup instructions](https://api-docs.deepseek.com/quick_start/agent_integrations/claude_code/)

For an OpenCode Go workspace, set `OPENCODE_API_KEY` in your Windows user
environment and run `.\desktop\claude-deepseek.ps1 --opencode-go`. This uses
DeepSeek V4.1 Flash through Go and the same local Claude session directory.
[OpenCode Go for Claude Code](https://opencode.ai/docs/console/harnesses/claude-code/)
