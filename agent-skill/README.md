# Lulu Agent Skill

让你常用的 Agent 调用本机 Lulu，处理文稿、转录、配音与素材任务。技能按需安装，也可单独卸载；无需重新下载 Lulu。

[下载完整 Skill 包（ZIP）](https://github.com/AidenXu-1/lulu-agent/archive/refs/heads/main.zip) · [安装方法](#安装) · [Lulu 产品主页与 App 下载](https://github.com/AidenXu-1/Lulu)

当前说明已按 **Lulu 4.4.2 / 20261205.1** 核对：支持逐作品提取任务、本地与云端批量转录，以及评论采集、回复读取及当前开放的导出、素材与直播管理入口。对应正式版本及下载见 [Lulu 4.4.2](https://github.com/AidenXu-1/Lulu/releases/tag/v4.4.2)。CLI 已包含在 Lulu App 内；此仓库提供 AI 助手调用它所需的说明与校验脚本，无需另外下载 CLI。

**Skill 与 App 独立更新。** 本次只同步调用说明，继续使用原有安装检查工具和 CLI 1.0.0 协议，使用评论命令需安装支持它的 Lulu 版本。不会替换 App 内的受管 Skill，也不改动文稿、模型、音色或任务。已单独安装的 Skill 需要按下方方法更新；更新 App 不会自动覆盖这个独立副本。

## 可以做什么

| 功能 | 用途 |
| --- | --- |
| 文稿 | 查找、读取、创建、改稿，查询和恢复历史版本 |
| AI 对话 | 使用 Lulu 中配置的模型处理内容，查看或取消任务 |
| 本地转录 | 音频和视频转文字，查询模型与完整结果 |
| 本地配音 | 使用已安装模型和保存的音色生成音频 |
| 链接素材 | 下载视频、音频、封面与公开作品资料 |
| 批量任务 | 每条作品独立选择提取内容，查询、暂停、继续与补充缺失结果 |
| 抖音评论 | 采集单条作品的一级评论和楼中楼，读取排名并导出 |
| 主页采集与直播 | 查询当前开放的主页采集、监控、录像与整场导出能力 |
| 任务与技能 | 查询任务进度和回执，管理 Lulu 内部技能 |

**可用范围以本机 Lulu 返回的功能清单为准。** Skill 可以比 App 更新；旧版 Lulu 未接通的功能不能通过下载 Skill 获得。模型需要在 Lulu 中准备，Skill 不附带模型。

主页采集使用 Lulu 专用浏览器登录，与日常浏览器资料分开。CLI 通过采集模式明确选择匿名读取、使用专用登录读取最新一页或全量读取；需要扫码或验证时由使用者本人操作。具体模式、受限后的处理和结果保留见 [采集调用说明](lulu-agent/references/expansion.md#douyin-collection-and-rss)。

当前支持 macOS、`/Applications/Lulu.app` 中的 Lulu generation 9 安装，以及 CLI 1.x 中已验证的 1.0.0 协议。同时识别旧版 DMG 安装和新版 App 自包含安装，按当前 App 精确核对对应安装记录。需要 Python 3 标准库运行只读安装检查。首次使用须正常打开 Lulu 完成安装准备；新版无需激活码。系统授权窗口若实际出现，由用户本人处理。此仓库不包含 Lulu 主程序或模型。

## 安装

先安装并打开 Lulu，完成正常安装准备，再把下面这段话发给你使用的 Agent：

> 请访问 https://github.com/AidenXu-1/lulu-agent ，阅读 README，下载完整的 lulu-agent 文件夹，安装到你当前使用的技能目录。先检查脚本和兼容性，不覆盖已有同名内容。保留所有 scripts 和 references 文件。不要改动 Lulu 管理的 ~/.agents/skills/lulu-agent，也不要安装或删除 Lulu 后台组件。安装后按 SKILL.md 验证本机 Lulu，再查询实际可用功能。本次仅安装与检查连接，不下载模型，不修改文稿，不开始转录、配音或云端调用。

手动下载 ZIP 后先解压，并保留整个 `lulu-agent` 文件夹及其中的 `scripts`、`references`；只下载 `SKILL.md` 无法完成校验。

也可以克隆本仓库后，使用系统已有的 Python 3 安装。例如，为使用 `~/.codex/skills` 的 Agent 安装：

```sh
git clone https://github.com/AidenXu-1/lulu-agent.git
cd lulu-agent
python3 -B manage.py install --skills-dir "$HOME/.codex/skills"
```

其他 Agent 请把 `--skills-dir` 换成它实际使用的技能目录。脚本不会猜测目录，不改动已有同名文件，不写入 App 或后台组件。

安装后还要检查 Agent 是否同时发现了两个同名 `lulu-agent`。如果新独立版验证通过，通过 Agent 官方支持的技能开关按完整路径停用旧受管项、启用独立项，再刷新技能列表，确认只有一个同名项处于启用状态。停用仅改变 Agent 的选择，不删除 Lulu 管理的文件。Codex 支持按 `SKILL.md` 绝对路径设置启用状态；不要按名称停用，以免两个副本一起被停用。若 Agent 没有按路径选择或停用能力，应先解决入口歧义，不能假定安装到新目录就会自动优先使用。

如果 Agent 只识别 `~/.agents/skills`，请先检查是否已有 Lulu 管理的旧版副本：已有时按其随包说明使用，不能用本仓库覆盖。没有旧副本时，可使用该 Agent 支持的项目级技能目录，或采用它官方支持的其他安装位置。本安装器始终保护 Lulu 旧版受管路径。

## 使用

安装后可直接告诉 Agent：

- “在 Lulu 里找一下上周的访谈文稿。”
- “用 Lulu 把这段录音转成文字。”
- “用我保存的音色朗读这篇文稿。”

Agent 先验证 Lulu，再查询功能和模型。文稿修改、联网下载、云端调用等实际操作仍以你的请求和 Lulu 返回的要求为准。只安装技能不会自动执行这些任务。

## 更新与卸载

更新前在克隆目录执行 `git pull --ff-only`，再卸载旧副本、安装新副本。卸载不会删除 App、文稿、模型、音色或任务记录：

```sh
python3 -B manage.py uninstall --skills-dir "$HOME/.codex/skills"
python3 -B manage.py install --skills-dir "$HOME/.codex/skills"
```

仅卸载时只运行第一行。脚本只删除本安装器记录的 `lulu-agent` 副本；如果内容被你修改过，保留文件并停止。手动安装的副本请使用 Agent 自己的技能管理功能卸载。不要手动删除 Lulu 管理的 `~/.agents/skills/lulu-agent` 或 `~/.local/bin/lulu`。

如果检查提示旧副本有修改，先完整备份并核对差异，再使用原安装方式更新；保留需要的本地补充，不直接删除目录或篡改安装记录来绕过检查。更新完成后，按 `SKILL.md` 重新验证 App 并查询功能清单，这两项检查不会下载模型或执行业务任务。

更新后重新检查技能启用状态。卸载独立版不会自动重新启用旧受管项；只有旧项本身已适配并验证通过，才通过 Agent 的技能开关重新启用它。

删除本仓库的下载副本可以进一步释放下载占用，不影响安装在 Agent 目录中的技能。

## 安装检查的范围

独立 Skill 验证 App 和产品安装记录，直接调用固定的 App 内命令。Skill 自身可以独立更新和卸载，不依赖可选的命令行快捷方式。完整性验证可发现损坏和混用版本，不代表 Apple 公证，也不能防御已经控制同一 macOS 账户的软件。
