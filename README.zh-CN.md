<div align="center">
<pre>
     ██╗ █████╗ ███╗   ██╗██╗   ██╗███████╗
     ██║██╔══██╗████╗  ██║██║   ██║██╔════╝
     ██║███████║██╔██╗ ██║██║   ██║███████╗
██   ██║██╔══██║██║╚██╗██║██║   ██║╚════██║
╚█████╔╝██║  ██║██║ ╚████║╚██████╔╝███████║
 ╚════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝ ╚═════╝ ╚══════╝
</pre>
<strong>越用越好的 AI 智能体 · 由 Cloud Industry 打造</strong>
</div>

# Janus Agent

<p align="center">
  <a href="https://github.com/magnetoid/Janus-Agent"><img src="https://img.shields.io/badge/Docs-GitHub-FFD700?style=for-the-badge" alt="Documentation"></a>
  <a href="https://github.com/magnetoid/Janus-Agent/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="License: MIT"></a>
  <a href="https://github.com/magnetoid/Janus-Agent"><img src="https://img.shields.io/badge/Built%20by-Cloud%20Industry-blueviolet?style=for-the-badge" alt="Built by Cloud Industry"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/Lang-English-red?style=for-the-badge" alt="English"></a>
</p>

> ### 其他 AI 智能体都患有健忘症。
> 会话一结束，它们就忘了你的项目，重复昨天的错误，用得再多也不会变聪明。
>
> **Janus 不一样，它会不断积累。**
>
> 它在每次对话中都记得你是谁；把失败变成经验，在下次类似任务之前先回忆起来；把做得好的工作写成可复用的技能；并用真实的测试衡量自己是否真的在进步。它还能**提出对自身技能和提示词的改进，在测试集上证明有效，并在你批准后应用。**

---

## 🧠 它会学习

Janus 自带**闭环自我改进机制**。每周一次的睡眠学习开箱即用。下面这条命令还会让它在每次对话后学习，并度量是否有效：

```bash
janus learning enable
```

开启后，每次对话结束时 Janus 会判断结果，把持久的事实写入记忆，并在失败后写下一条经验。这会产生少量额外的模型调用。用 `janus learning disable` 可以关闭。随着时间推移，你的智能体会积累：

- **📓 来自错误的经验。** 失败的任务被提炼成一条可迁移的建议，并在下次遇到类似任务时自动出现。
- **🛠️ 来自成功的技能。** 成功的多步骤工作会变成技能草稿，供你审查。
- **😴 睡眠整理。** 空闲时，它会重读最近的会话，合并所学内容，并清理矛盾之处。
- **🎯 关于*你*的记忆。** 事实、偏好和用户画像在 Telegram、终端和其他界面之间共享。
- **📈 进步的证据。** 学习曲线、能可靠完成的最长任务，以及在质量下降时立即停止自我修改的回归检查。

### 受控的自我改进

Janus 可以为自己的技能、提示词和策略提出修改，在隔离环境中测试，只采用确实有帮助的版本。每项修改都必须通过测试、健康检查和费用限制，并**由你批准**。它不能修改核心代码，每项更改都可以撤销。

```bash
janus self-improve list         # 查看它想改变什么
janus self-improve show <id>    # 查看差异和测试证据
janus self-improve promote <id> # 应用——仅当所有检查都通过
```

> 默认关闭，由 `learning.self_improve.enabled` 控制。

---

## ⚡ 它能为你做什么

| | |
| --- | --- |
| **💬 在你常用的地方** | Telegram、Discord、Slack、WhatsApp、Signal、电子邮件和终端界面，全部由一个网关进程提供。 |
| **🌍 随处运行** | $5 的 VPS、GPU 集群，或空闲时休眠的 serverless 环境。六种终端后端：本地、Docker、SSH、Singularity、Modal、Daytona。 |
| **🔀 任意模型** | OpenRouter、Anthropic、xAI、NVIDIA NIM、z.ai/GLM、Kimi、MiniMax、Hugging Face、OpenAI 或你自己的端点。用 `janus model` 切换。 |
| **🧭 委派与并行** | 为并行工作启动隔离的子智能体，并合并它们的结果。 |
| **⏰ 在你睡觉时工作** | 内置定时任务，把日报、备份或研究摘要投递到任意平台。 |
| **🛡️ 足够安全** | 费用上限和总开关约束所有无人值守的操作。命令审批、容器隔离和私信配对限制影响范围。 |

---

## 🚀 快速安装

### Linux、macOS、WSL2、Termux

```bash
curl -fsSL https://raw.githubusercontent.com/magnetoid/Janus-Agent/main/scripts/install.sh | bash
```

### Windows（PowerShell）

```powershell
iex (irm https://raw.githubusercontent.com/magnetoid/Janus-Agent/main/scripts/install.ps1)
```

Janus 原生支持 Windows，不需要 WSL2。安装后运行 `janus`，首次启动会提供设置向导。

<details>
<summary><b>开发者 — 从克隆安装</b></summary>

```bash
git clone https://github.com/magnetoid/Janus-Agent.git janus
cd janus
./setup-janus.sh
```

`setup-janus.sh` 会安装 uv、创建 venv、安装 `.[all]` 扩展，并把 `janus` 链接到 `~/.local/bin`。

在 Termux 上请安装 `.[termux]` 而不是 `.[all]`，因为完整扩展包含与 Android 不兼容的语音依赖。参见 [Termux 指南](website/docs/getting-started/termux.md)。
</details>

---

## 🎬 快速入门

```bash
janus                 # 开始对话
janus model           # 选择提供商和模型
janus learning enable # 每次对话后学习并度量效果
janus setup           # 完整设置向导
janus gateway         # 启动消息网关（Telegram、Discord 等）
janus dashboard       # 在浏览器中打开控制台
janus desktop         # 打开桌面应用（首次启动会先构建）
janus tools           # 选择启用的工具
janus doctor          # 诊断问题
janus update          # 更新到最新版本
```

📖 **[完整文档 →](website/docs/getting-started/quickstart.md)**

---

## 🔬 自我改进机制一览

除每周的睡眠学习外，自动学习或会改变 Janus 自身的部分默认关闭，由你决定是否开启。

| 功能 | 作用 | 试一试 |
| --- | --- | --- |
| **技能提炼** | 把成功的多步骤工作写成技能草稿。 | `janus skills mine` |
| **睡眠整理** | 空闲时整理事实、技能和矛盾之处。 | `janus sleep --now` |
| **学习曲线** | 显示通过率随时间的变化。 | `janus evals trend` · `janus learning stats` |
| **任务时长** | 能可靠完成的最长任务。 | `janus evals horizon` |
| **回归检查** | 行为变差时立即失败，供 CI 或定时任务使用。 | `janus evals gate` |
| **检查后才算完成** | 接受"完成"之前先看证据，例如最近一次测试结果。 | `janus config set completion.mode enforce` |
| **由你定义"完成"** | 用每个项目自己的测试命令判断工作是否完成。默认关闭。[指南（英文）](website/docs/user-guide/features/checked-work.md) | `janus done-when confirm make test` |
| **脚本库** | 保存并检查自己写的 Python 脚本，以后的会话直接使用，不再重写。默认关闭。[指南（英文）](website/docs/user-guide/features/script-library.md) | `janus config set scripts.library true` |
| **精力浪费在哪里** | 显示失败和重复的工具调用，以及重复旧错误的定时任务。 | `janus insights --thinking` |
| **A/B 测试** | 用两种设置运行相同的任务并比较结果。会产生模型费用。 | `janus evals ab` |
| **修复自己的错误** | 在本地分支上为自身的错误编写测试和修复，从不推送。 | `janus contribute` |
| **模型路由** | 简单任务用便宜模型，困难任务用强模型。 | `janus consensus route "…"` |
| **安全底线** | 每日和每月费用上限，以及总开关。 | `janus autonomy status` · `janus autonomy freeze` |
| **目标与兴趣** | 记住长期目标并每周跟进，按计划研究你关心的领域。 | `janus aspire set "<目标>"` · `janus interest add "<领域>"` |

---

## 📟 CLI 与消息平台对照

| 操作 | CLI | 消息平台 |
| --- | --- | --- |
| 开始对话 | `janus` | `janus gateway setup` + `janus gateway start`，然后给机器人发消息 |
| 开始新对话 | `/new` 或 `/reset` | `/new` 或 `/reset` |
| 更换模型 | `/model [provider:model]` | `/model [provider:model]` |
| 设置人格 | `/personality [name]` | `/personality [name]` |
| 重试或撤销上一轮 | `/retry`、`/undo` | `/retry`、`/undo` |
| 压缩上下文 / 查看用量 | `/compress`、`/usage`、`/insights` | `/compress`、`/usage`、`/insights` |
| 浏览技能 | `/skills` 或 `/<skill-name>` | `/<skill-name>` |
| 中断当前工作 | `Ctrl+C` 或发送新消息 | `/stop` 或发送新消息 |

完整命令列表请参阅 [CLI 参考](website/docs/reference/cli-commands.md) 和 [消息网关指南](website/docs/user-guide/messaging/index.md)。

[Blob](https://github.com/magnetoid/blob) 团队聊天的接入方式见 [英文 README](README.md)。

---

## 📚 文档

部分页面有[中文翻译](website/i18n/zh-Hans/docusaurus-plugin-content-docs/current)；英文版内容最新。

| 章节 | 内容 |
| --- | --- |
| [快速开始](website/docs/getting-started/quickstart.md) | 安装、设置、首次对话 |
| [CLI 使用](website/docs/user-guide/cli.md) | 命令、快捷键、人格、会话 |
| [配置](website/docs/user-guide/configuration.md) | 配置文件、提供商、模型 |
| [更多设置](website/docs/reference/settings.md) | 不常用的设置及其默认值 |
| [Web 控制台](website/docs/user-guide/dashboard/index.md) | 在浏览器中管理对话、任务、技能和设置 |
| [桌面应用](website/docs/user-guide/desktop.md) | 原生窗口中的同一个智能体 |
| [消息网关](website/docs/user-guide/messaging/index.md) | Telegram、Discord、Slack、WhatsApp、Signal、Home Assistant |
| [安全](website/docs/user-guide/security.md) | 命令审批、私信配对、容器隔离 |
| [工具与工具集](website/docs/user-guide/features/tools.md) | 约 85 个工具、工具集、终端后端 |
| [技能](website/docs/user-guide/features/skills.md) | 过程记忆、技能中心、创建技能 |
| [记忆](website/docs/user-guide/features/memory.md) | 持久记忆、用户画像 |
| [MCP 集成](website/docs/user-guide/features/mcp.md) | 连接任意 MCP 服务器 |
| [定时任务](website/docs/user-guide/features/cron.md) | 定时任务与平台投递 |
| [环境变量](website/docs/reference/environment-variables.md) | `.env` 中的密钥和开关 |
| [架构](website/docs/developer-guide/architecture.md) | 项目结构、智能体循环 |

---

## 📦 迁移

```bash
janus migrate hermes   # 导入旧的 ~/.hermes（加 --dry-run 预览）
janus claw migrate     # 导入 OpenClaw 的设置、记忆、技能和密钥
```

`janus setup` 在首次设置时也会自动检测两者并提供迁移。

---

## 🤝 贡献

请参阅[贡献指南](website/docs/developer-guide/contributing.md)。

```bash
git clone https://github.com/magnetoid/Janus-Agent.git janus
cd janus
./setup-janus.sh
./janus
scripts/run_tests.sh   # 以与 CI 相同的方式运行测试
```

---

## 🌐 社区

- 📚 [技能中心](https://agentskills.io)
- 🐛 [问题反馈](https://github.com/magnetoid/Janus-Agent/issues)
- 💡 [讨论区](https://github.com/magnetoid/Janus-Agent/discussions)

---

## 📄 许可证

MIT — 详见 [LICENSE](LICENSE)。由 **Cloud Industry** 构建。
