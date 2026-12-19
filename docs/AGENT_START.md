# TriBody 首次安装

安装 Python 3.10+ 后，在 ZIP 解压或 Git 克隆所得的源码根目录（包含 `scripts`）运行以下命令。macOS 或 Linux 可用 `python3` 代替 `python`。只想体验界面可直接按[本机演示步骤](../README.zh-CN.md#快速安装与本机演示)操作。以下步骤用于配置自己的工作环境。

1. 先运行 `python -m tribody probe --json` 只读检查环境。不要凭文件是否存在推断订阅档位，也不要索要凭据。
2. 按[订阅提问](WORKFLOW_INTERVIEW.md)确认一次 Gemini 和 Codex 档位。已知信息不重复问。Codex Pro 自动使用 Astra 6.3，只有 Codex Plus 需要选择 Sol 或 Astra 6.3。
3. 先运行 `python -m tribody configure --help` 核对参数，以实际 CLI 为准。根据回答只运行一条匹配的配置命令。Codex 档位未知时暂缓配置，Gemini 档位未知时省略 `--gemini-tier`。仅在用户明确同意时添加 `--enable-antigravity`。

   ```sh
   python -m tribody configure --codex-tier pro --gemini-tier plus
   python -m tribody configure --codex-tier plus --gemini-tier pro --executor-profile sol
   python -m tribody configure --codex-tier plus --gemini-tier plus --executor-profile astra63
   ```

4. 运行 `python -m tribody status --json` 核对执行档位 `executor_profile` 和主控 `hub_provider`。订阅档位在本地数据目录的 `config.json` 中核对，字段为 `workflow_profile.subscriptions`。按[工作区规则模板](../templates/AGENTS_SNIPPET.template.md)生成规则，以当前 `AGENTS.md` 和实际配置为准。保留已有规则，不覆盖全局指令。
5. 仅在 Git 克隆的仓库中运行 `python -m tribody lane install-hook` 安装预推送钩子。ZIP 解压目录没有 `.git`，也要跳过安装技能中列出的 Git 钩子安装步骤。两种方式都运行 `python scripts/verify_setup.py` 验证安装，再按系统启动监工台。
   - Windows PowerShell 使用 `.\scripts\start.cmd`。
   - macOS 或 Linux 使用 `bash scripts/start.sh`。
6. 启动后实测 Cockpit 首页、`/orbit`、`/widget` 和 `/api/state`。默认地址为 `http://127.0.0.1:8765/`。演示数据与真实数据分开核对和报告。

运行期从 [AGENTS.md](../AGENTS.md) 按[统一启动](operations/startup.md)读取[核心规则](core/CORE_RULES.md)。交接、记忆与验收见[文档索引](INDEX.md)和 [Hub 交接与运营手册](hub-runbook.md)。
