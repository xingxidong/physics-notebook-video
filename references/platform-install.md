# 跨平台安装与模型接入

本项目以 `SKILL.md + scripts/ + references/ + assets/` 为唯一源码，遵循 Agent Skills 开放格式。平台名称和模型供应商是两个维度：Codex、Claude Code 是能读文件并运行脚本的 Agent 宿主；OpenAI、Anthropic、豆包、DeepSeek 是模型供应商。使用豆包或 DeepSeek 模型时，宿主仍需提供文件系统、Shell 和程序执行能力。

## 统一工具

```sh
python3 scripts/platform_install.py info
python3 scripts/platform_install.py check
python3 scripts/platform_install.py install --target codex
python3 scripts/platform_install.py install --target claude
python3 scripts/platform_install.py package --target universal --output physics-notebook-video.zip
python3 scripts/platform_install.py package --target codex --output physics-notebook-video-codex.zip
python3 scripts/platform_install.py package --target claude --output physics-notebook-video-claude.zip
python3 scripts/platform_install.py package --target workbuddy --output physics-notebook-video-workbuddy.zip
python3 scripts/platform_install.py package --target doubao --output physics-notebook-video-doubao.zip
python3 scripts/platform_install.py verify physics-notebook-video.zip --target universal
```

五种目标均支持 `check --target 目标`、`package --target 目标` 和 `verify ZIP --target 目标`。Codex、Claude、WorkBuddy 和通用包默认携带完整演示、原声与参考笔记。豆包包及显式传入 `--slim` 的包使用临时构建目录中的精简资产。对显式精简的其他目标验包时，`verify` 也传入 `--slim`。

`install` 在目标目录已存在时停止；显式传入 `--update` 才合并更新。更新保留本机的 `.env` 和 `runtime-local.json`。需要自定义位置时使用 `--dest /absolute/path/physics-notebook-video`。

## 安装动画引擎

运行 `install` 时，安装器复制技能后自动配置 **Manim** 和 **Motion Canvas**，优先复用已通过检查的本机环境。首次配置通常需要联网下载依赖。Manim 使用独立的 Python 环境，Motion Canvas 按锁定版本安装 Node 依赖。安装器优先使用本机 Chrome 或 Chromium，也可下载 Playwright 的 Chromium。

通过宿主界面导入 ZIP 或手动复制目录后，进入已安装的技能目录运行一次：

```sh
python3 scripts/platform_install.py animation-engines
```

安装会检查 Manim 能否绘图、Motion Canvas 的浏览器能否启动，以及 FFmpeg 和 ffprobe 是否可用。新建引擎环境需要 Python 3.11+、Node.js 20+ 和 npm。Manim 依赖的系统库随操作系统而异。[Manim 官方安装说明](https://docs.manim.community/en/stable/installation.html)

检查未通过时，安装器列出缺项或失败原因。补齐后用同一条 `animation-engines` 命令继续。离线时可先用 `install --skip-animation-engines` 跳过引擎配置，之后再补装。仅复制技能文件时，同时传入 `--skip-local-voice`。

## 随技能安装本地配音

在 Apple Silicon Mac 上，用 macOS 26 或更新版本和原生 arm64 Python 3.11+ 运行 `install`。安装器复制技能后会建立独立的 MLX 环境，下载并验证 **Qwen3-TTS 0.6B Base 8-bit**，模型约 2 GB。已经下载同一版本会复用缓存。Codex 和 Claude Code 共用本机的模型与配音环境。首次下载需要联网，实际合成在本机运行。

- 从宿主界面导入 ZIP，或直接把技能目录放进宿主时，进入技能目录运行一次 `python3 scripts/platform_install.py local-voice`。下载中断也用这条命令继续。
- `install --skip-local-voice` 跳过本地 Qwen 安装。其他系统仍可安装和使用技能，按宿主可用能力选择已有录音或自行配置其他配音后端。
- 已装好本地模型后，新建课程默认选 `qwen`。随包提供一条合成试音参考，老师可换成自己的录音及逐字文字。已有课程可用 `--backend qwen` 选择本地配音，保留原来设置的个人音色。[本地音色配置](voice.md#本地-qwen-配音)

## Codex

用户级默认安装到 `$CODEX_HOME/skills/physics-notebook-video`；未设置 `CODEX_HOME` 时使用 `~/.codex/skills/physics-notebook-video`。项目级安装使用：

```sh
python3 scripts/platform_install.py install --target codex --scope project --project /path/to/project
```

也可以让 Codex 直接从公开 GitHub 仓库安装。

## Claude Code 与 claude.ai

Claude Code 的用户级目录是 `~/.claude/skills/physics-notebook-video`，项目级目录是 `.claude/skills/physics-notebook-video`。

```sh
python3 scripts/platform_install.py install --target claude
python3 scripts/platform_install.py install --target claude --scope project --project /path/to/project
```

claude.ai 的自定义 Skill 界面直接上传 `package --target claude` 产生的 ZIP。该能力需账户方案支持且开启代码执行。

## WorkBuddy

在 WorkBuddy 中打开「专家·技能·连接器」，选择「技能 → 添加技能 → 上传技能」，导入 `package --target workbuddy` 生成的完整 ZIP。打包时会在该 ZIP 的 `SKILL.md` 中填好开放平台需要的中英文展示名、介绍、版本和作者。[WorkBuddy 技能导入](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Skills-Market) · [WorkBuddy 开放平台技能结构](https://open.workbuddy.cn/docs/skill)

在 WorkBuddy 的项目会话中，可安装到项目的 `.codebuddy/skills/`。项目级和用户级目录分别对应项目配置和 `~/.codebuddy/` 配置。[WorkBuddy 项目级代码开发配置](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Project)

```sh
python3 scripts/platform_install.py install --target workbuddy --scope project --project /path/to/project
python3 scripts/platform_install.py check --target workbuddy
python3 scripts/platform_install.py verify physics-notebook-video-workbuddy.zip --target workbuddy
```

## 豆包工作

豆包工作支持开发者上传 Skill ZIP。使用 `package --target doubao` 构建精简索引版。安装器分别检查 ZIP 体积、解压总量（各 16 MiB）、最多 1,024 个条目和最大单文件（2 MiB）。上架需完成豆包开发者平台企业认证、静态检查、评测报告和平台审核。

完整的读音卡以经指纹校验的 JSON 分片随包，目标音色包保持全部读法。斜面样例可由原题、源码和随包逐句录音重放。课堂笔记默认保留标题和原路径的索引，查词所需的术语行与例句仍随包。需要把课堂笔记全文带进豆包包时，可加 `--doubao-notes full`，照常检查限额。

```sh
python3 scripts/platform_install.py check --target doubao --doubao-notes full
python3 scripts/platform_install.py package --target doubao --doubao-notes full --output physics-notebook-video-doubao-full-notes.zip
python3 scripts/platform_install.py verify physics-notebook-video-doubao-full-notes.zip --target doubao
```

自我成长包保留反馈、试听决定、跨课复试和历史原声的指纹。需要回听原声或查看笔记全文时，在解压的豆包技能目录执行以下命令，使用同版本通用 ZIP 校验并恢复原件。可以加 `--only samples` 或 `--only notes`。

```sh
python3 scripts/platform_install.py restore-doubao /path/to/physics-notebook-video.zip
```

本技能的本地 Python、Motion Canvas、Manim 与 FFmpeg 需要可执行脚本的环境。若豆包的运行环境只加载 `SKILL.md` 而不提供本地执行，将渲染命令暴露为经过鉴权的远程 MCP/连接器；密钥保存在服务端，不写入 Skill ZIP。

## DeepSeek

DeepSeek 模型 API 支持工具调用，并提供 OpenAI Responses / Anthropic 兼容接口。DeepSeek 官方聊天端当前没有公开的本地 Skill 安装目录或 Skill 商店。实际接入时，在 Codex、Claude Code、OpenCode 或其他 Agent Skills 宿主中配置 DeepSeek 作为模型，再按宿主方式安装本技能。

只有 DeepSeek API 时，应用程序还需负责：把 Skill 的 `name` 和 `description` 加入可发现上下文；命中后读取 `SKILL.md`；提供文件、Shell 和权限受控的工具循环。模型 API 只返回工具调用意图，实际程序仍由宿主执行。

## 通用 Agent Skills 宿主

对兼容 `agentskills.io` 的其他宿主，把整个 `physics-notebook-video` 目录放到宿主的 capability/skills 目录。如果宿主的目录不在预设列表，显式使用：

```sh
python3 scripts/platform_install.py install --target agents --dest /absolute/capability/path/physics-notebook-video
```

## ZIP 文件数限制

OpenAI Responses API 的上传入口对每个技能版本限制 500 个文件。项目将同一发布预算用于 `universal`、`codex`、`claude` 和 `workbuddy`。WorkBuddy 开放平台文档列出了包结构，项目的 500 文件预算用于复用完整技能包。[OpenAI 技能上传限制](https://developers.openai.com/api/docs/guides/tools-skills#limits-and-validation) · [WorkBuddy 技能结构](https://open.workbuddy.cn/docs/skill)

豆包开放平台的发布入口允许最多 1,024 个条目，ZIP 和解压总量分别限 16 MB，单文件解压后限 2 MB。[豆包开放平台技能接入指南](https://open.doubao.com/document/doubao-developer-guide/skill-integration-guide)

## 凭据和包内容

公开包只包含指令、程序、模板与开源资源。以下内容在安装和打包时排除：

- `.env` 和 API Key；
- `runtime-local.json` 和机器绝对路径；
- 本地配音权重及其 Python 环境由安装器下载和创建；
- `cache/`、`node_modules/`、`__pycache__/` 和课程生成目录。完整发布包还携带随包演示视频。

各使用者在自己的课程目录或宿主凭据管理中配置 TTS 与模型密钥。

## 官方规范

- [Agent Skills 开放规范](https://agentskills.io/specification)
- [OpenAI Skills](https://developers.openai.com/api/docs/guides/tools-skills)
- [Claude Agent Skills](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview)
- [Claude Code Skills](https://code.claude.com/docs/en/skills)
- [豆包工作 Skill 接入指南](https://open.doubao.com/document/doubao-developer-guide/skill-integration-guide)
- [DeepSeek Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/)
- [DeepSeek Responses API](https://api-docs.deepseek.com/guides/responses_api/)

## 一键环境体检

运行 python3 scripts/platform_install.py doctor，或用 course.py doctor 走同一入口。传入 --project PROJECT 检查该课的字体和配音配置；--json 适合宿主读取；--strict 可用退出状态识别本地制作阻断。体检测试实际可执行的程序、动画运行时和本地权重，远程 TTS 凭据只显示是否配置。

宿主依据当前会话标志、安装位置或打包目标识别。可用 --host codex、claude、workbuddy、doubao 或 universal 覆盖。渲染能力由实际探测决定。无渲染能力的环境先准备完整讲稿、教案、LaTeX/TikZ 讲义与分段配音交接清单。已有经批准且可执行的远程 TTS 时可补齐实录音频，保持 cue ID、原句、目标音色和文件指纹。随项目交给渲染环境，沿原有的教案和音色门禁继续。

## 豆包全文发布包

构建命令加 --doubao-notes full。在临时分发目录中压缩课堂词卡编辑 JSON 的排版空白，保留完整的 JSON 值和课堂笔记正文。通用版、Codex、Claude、WorkBuddy 沿用完整资产。用 verify 检查输出 ZIP 的条目数、体积、解压总量和最大单文件。
