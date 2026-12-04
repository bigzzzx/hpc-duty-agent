# HPC 集群值班员（基础版）

值班员从 Web 工作台或登录节点上的 `hpc-agent` 查看集群节点、分区和服务账号可见的各用户作业，调查失败原因并核对授权日志。服务定时更新状态和巡检提醒，工作日早上归档日报。受管测试作业通过人工审批下发。本项目使用 Python、Deep Agents、LangGraph、FastAPI 和 SQLite。

继续开发可先读 [开发交接](docs/handoff.md)。待办维护在 [后续任务](todo.txt)。

## 本机运行

要从 Windows 查看真实集群，见 [Windows 本机通过 SSH 接入 Slurm](#windows-本机通过-ssh-接入-slurm)。需要 SSH 跳板机接入的站点，见 [跳板机配置](docs/slurm.md#通过-ssh-跳板机连接)。

需要 Python 3.11 或更新版本。进入项目目录后，在虚拟环境安装并启动服务。

```text
python --version                              # 确认 ≥ 3.11；版本过低时换 python3.11 或升级
python -m venv .venv --upgrade-deps
# 激活虚拟环境后运行
python -m pip install -e ".[agent,test]"      # 本机演示
python -m pip install -e ".[agent,ssh,test]"  # 需要直连 Slurm 时再加上 ssh
.venv\Scripts\hpc-agent.exe serve             # Windows
.venv/bin/hpc-agent serve                     # Linux、macOS
```

安装时常见的三种情况：

- **Windows 的 `python` 指向应用商店占位程序。** 如果 `where python` 输出 `...\WindowsApps\python.exe`，它不是真正的解释器，`python -m venv` 会静默失败、`.venv` 目录建不出来。先装 Python 3.11+（python.org 安装包或 `winget install Python.Python.3.12`），重开终端后再试。
- **只装 `.[agent,test]` 不能用 SSH 模式。** 直连真实集群需要 `.[ssh]`，否则启动时报「SSH 模式需要安装项目的 .[ssh] 依赖」。只做本机演示时不需要。
- **访问 PyPI 超时或连接被重置。** 国内网络可加镜像，例如 `python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -e ".[agent,ssh,test]"`。

激活虚拟环境后（Windows: `.venv\Scripts\Activate.ps1`，Linux: `source .venv/bin/activate`），后续命令可以直接用 `hpc-agent` 代替完整的 `.venv` 路径。

本机测试模型时，复制 [`sample.env`](sample.env) 为 `.env` 后填写 `HPC_MODEL`、`HPC_MODEL_BASE_URL` 和 `HPC_MODEL_API_KEY`。从项目根目录执行 `hpc-agent serve` 会读取该文件，已设置的进程环境变量优先。模型名应与推理服务公布的模型 ID 一致，地址填写推理服务的 OpenAI 兼容基址，例如 `http://127.0.0.1:8000/v1`。本地模型服务无鉴权时可以留空密钥。`.env` 已列入 [Git 忽略规则](.gitignore)。**不设置 `HPC_MODEL` 时自动使用内置规则模式**，不需要模型端点即可正常演示。

**Web**。在启动服务的电脑上，用浏览器打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/) 并输入个人访问令牌。`hpc-agent open` 是本机快捷方式，可打开浏览器并自动传入令牌。服务在集群登录节点运行时，可通过 [SSH 端口转发](docs/slurm.md#通过-ssh-访问-web) 在自己的电脑上打开工作台。多人 HTTPS 门户见 [后续任务与取舍](#后续任务与取舍)。

**CLI**。服务启动后，另开终端运行 `hpc-agent` 进入交互模式，或执行 `hpc-agent "排查作业 84217"` 查询一轮。Web 和 CLI 使用同一身份、会话及审批库。CLI 输入 `/sessions` 和 `/use 会话号` 找回 Web 会话，输入 `/approvals` 和 `/review 审批单号` 审阅。交互终端须展示完整内容并等待 `y` 或 `n`，管道输入只生成待审批单。`hpc-agent report` 手动触发当天只读巡检，`hpc-agent audit` 打印审计记录，`hpc-agent reconcile 审批单号` 只读核对回执。

默认是 `demo` 模式。服务以样例账号 `lin` 运行，工作台展示三个分区、多个所有者的九个样例作业和一份日报。普通令牌在 `~/.hpc-agent/demo/token`（Windows 上 `~` 展开为 `C:\Users\你的用户名`），管理员演示令牌在同目录下的 `demo-admin-token`，可以在 Web 退出后更换。读取令牌的命令：

- **PowerShell：** `Get-Content -LiteralPath "$env:USERPROFILE\.hpc-agent\demo\token"`
- **Linux/macOS：** `cat ~/.hpc-agent/demo/token`

`HPC_AGENT_HOME` 用于指定状态目录，`demo`、`live` 和 `ssh` 模式分别保存数据。请只在本机登录框使用。直接打开 [离线页面](web/index.html) 也能查看原型，离线交互的记录保存在当前浏览器。

| 从哪里进入 | 可以验证什么 |
| --- | --- |
| 集群作业 → 作业名 `mesh-solve` | 展开 `#84217` 的执行节点、申请资源和最近调查。可继续已有调查，或对同一作业重新取证。 |
| `#84217` 调查 → 准备测试作业 | 刷新调查页后仍可对照原申请和本次申请。原始资源缺失的字段留空手填。切换右侧证据视图时保留追问和左侧阅读位置。 |
| 操作审批 → 待处理 → 审阅 | 核对完整脚本后批准会产生带 `SIM-` 编号的模拟作业。已执行、拒绝或过期的记录显示在审批历史。 |
| 智能运维助手 → “列出全局排队作业” → “那第二个作业呢？” | 根据本次对话实际展示的顺序定位作业。两条原始样例分别返回 `Priority` 和 `Resources`。 |
| 同一会话内调查作业 → “重新调查一下” | 继续取证当前作业。等待新结果时，右侧可以查看上一轮的证据。没有明确调查对象时，助手会提示填写 JobID。 |
| 巡检日报 → 集群状态 / 作业状态 | 分别查看归档时的集群与作业统计。集群侧可核对 `test-02` 的维护单，作业侧可调查 `#84210`。 |
| 巡检提醒 → 作业状态 → `#84204` → 发现时证据 | 查看绑定 JobID 的 13 个 GPU 样本。提出取消申请后，用演示管理员身份审阅同一单，确认后能看到模拟取消结果。 |

工作台借鉴参考图里的两个入口。**集群观测**呈现作业、节点、巡检提醒、日报和审批。**智能运维助手**左侧保存调查，中间显示对话、采集结果与建议，右侧按“调查对象 → 证据 → 结论”展示关系。点击证据可查字段或脱敏日志片段。服务端只发送已发生的派工与取证进度，以及经过复核的结果。页面设计使用提供的两张截图和火山引擎官方产品说明。 [火山引擎智能运维助手](https://docs.volcengine.com/docs/observability/Using_Intelligent_Operations_Assistant?lang=zh)

## Windows 本机通过 SSH 接入 Slurm

从 GitHub 克隆或下载项目后，用 PowerShell 进入包含 `pyproject.toml` 的目录。需要 Python 3.11 或更新版本、OpenSSH 客户端、集群登录账号，以及能直接访问登录节点的网络。站点要求内网或 VPN 时，先接入该网络。

### 第一步：复制示例配置

把项目自带的 `sample.env` 复制为 `.env`（已列入 `.gitignore`，不会被提交），然后填写 SSH 连接信息：

```dotenv
HPC_CLUSTER_MODE=ssh
HPC_SSH_HOST=cluster-login.example.org   # ← 集群登录节点地址（IP 或域名）
HPC_SSH_USER=your-linux-user             # ← 你登录集群用的 Linux 用户名
HPC_SSH_PORT=22                          # ← SSH 端口，默认 22
```

> 密码不在这个文件里。SSH 密码是在下一步启动时交互式输入的，不会存到磁盘上。已有 SSH 密钥时可以省略密码输入。

需要 SSH 跳板机的站点，先建立本地 SSH 隧道（`ssh -L 2222:target-cluster:22 user@bastion`），再在 `.env` 中把 `HPC_SSH_HOST` 设为 `127.0.0.1`、`HPC_SSH_PORT` 设为 `2222`。交互式多因素认证的站点需要另行核对接入方式。

### 第二步：核对主机密钥

运行下面命令（换成你的实际地址和用户名），按站点提供的指纹核对并保存主机密钥，确认能登录后输入 `exit` 回到 PowerShell：

```powershell
ssh -p 22 your-linux-user@cluster-login.example.org
```

工作台启动时也会检查该主机密钥。

### 第三步：安装依赖并启动

已有 `.venv` 时可以跳过 `python -m venv`。`--ssh-password` 会提示输入 SSH 密码（和上一步 `ssh` 命令使用同一个密码），已有可用 SSH 密钥时可省略该参数。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[ssh]"
.\.venv\Scripts\hpc-agent.exe serve --ssh-password --port 18765
```

启动后会提示输入 SSH 密码，在这里填写（不会显示在屏幕上）即可连接到集群。

上面的命令用于查询真实 Slurm。需要为符合条件的本账号测试作业启用真实取消审批时，用 `hpc-agent serve --ssh-password --real-test-cancel --port 18765`。巡检只生成待审单，审批人用启动时打印的 `idle-test-admin-token` 路径读取令牌并登录，批准后服务才会复核并执行。使用独立的 `HPC_AGENT_HOME` 保存真实审批记录。 [真实测试取消范围与启动设置](docs/slurm.md#真实测试取消)

这个安装命令即可运行规则模式的 SSH 查询。需要模型助手时，安装 `.[ssh,agent]` 并参考 [`sample.env`](sample.env) 中的模型配置。**密码和主机密钥核对只需要做一次**，后续启动会复用已确认的主机指纹；`--ssh-password` 每次都需要（或配置 SSH 密钥后省略）。

**Web 访问令牌由服务自动生成。** 启动终端会打印「Web 访问令牌文件」的完整路径。默认在 Windows 用户目录下的 `.hpc-agent\ssh\<连接标识>\token`，设置了 `HPC_AGENT_HOME` 时以该目录为准。连接标识按 SSH 主机、端口和账号区分。

复制启动终端打印的**文件路径**，在另一窗口用 `Get-Content -LiteralPath "令牌文件的完整路径"` 读取内容，再把内容填入 [本机工作台](http://127.0.0.1:18765/) 的登录框。SSH 密码用于登录集群，`token` 用于登录 Web。

登录后打开「集群作业」，看到最后采集时间即可核对首轮采集结果。如果服务启动失败，先用上面的 `ssh` 命令核对网络、账号和主机指纹。如果页面能打开但采集失败，请用同一 Linux 账号在登录节点检查 `sinfo`、`squeue` 和 `sacct` 是否可用。 [Slurm 查询与权限验收](docs/slurm.md#只读查询与权限)

**上传 GitHub 前**，只提交源码、文档和示例配置。项目已忽略 `.env` 和项目内的 `.hpc-agent/`。提交前可用 `git diff --cached --name-only` 检查暂存文件，确认实际连接配置、访问令牌和 SSH 私钥没有被加入。

## 产品范围

| 能力 | 依据与输出 |
| --- | --- |
| 查集群、查排队 | 从 `sinfo` 读取可见分区和节点状态，从 `squeue` 读取可见的当前队列，从 `sacct --allusers` 补最近 24 小时的可见作业记账。显示作业所有者、状态与调度器报告的等待原因。精确排位和开跑时间需要额外的调度信息。 [Slurm 等待原因](https://slurm.schedmd.com/job_reason_codes.html) · [作业记账范围](https://slurm.schedmd.com/sacct.html) |
| 查失败、查节点异常 | 按 JobID 调查可见作业及步骤，读取服务账号有权限访问的 stdout/stderr 和站点维护记录。记录可确认的现象、证据和缺少的检查。 [日志和可见性条件](docs/slurm.md#集群查询和授权日志) |
| 辅助提交 | 按受管模板生成脚本，展示分区、工作目录、资源申请和完整脚本。本人确认后，由当前 Unix 身份向允许的测试分区提交，返回实际 JobID。 |
| 值班巡检 | 服务定时检查可见作业和节点的异常状态。SSH 模式自动发现运行中的作业，由 Slurm 为当前账号的作业提供实时 CPU 采样。有效区间内 CPU 低利用时生成提醒，显示采样覆盖范围与首次发现的证据。工作日早上归档日报。 |
| 追溯和多轮对话 | 查看发起账号、调查内容、证据时间、审批角色、执行动作和回执。会话保存刚展示的有序 JobID 列表，以支持“第二个作业”等指代。 |

## 从数据到输出

```mermaid
flowchart TB
    web["Web 工作台"] --> api["Python 任务服务 · 身份、会话和事件流"]
    cli["SSH 会话里的 hpc-agent"] --> api
    timer["状态巡检与工作日日报"] --> read
    api --> main["Deep Agents 主 Agent · 理解问题、派工、汇总"]
    main --> query["只读查询员"]
    main --> analyst["日志分析员"]
    main --> read["按用户权限执行的只读工具"]
    query --> read
    analyst --> read
    read --> sources["Slurm、授权的作业日志、维护单、可选作业级指标"]
    sources --> ev["保存证据 · 对象、字段或行号、采集时间"]
    ev --> validate["证据复核员与代码校验"]
    validate --> response["已核实的事实、模型研判、待查项、报告或日报"]
    response --> api
    main --> writer["提交操作员 · 生成固定模板草案"]
    writer --> approval["持久化审批单 · 冻结参数和脚本"]
    api --> human["用户或管理员审阅"]
    human --> approval
    approval --> executor["独立执行器 · 核验审批和身份、单次领取"]
    executor --> slurm["以当前账号调用 Slurm"]
    slurm --> audit["回执或待核实记录"]
    audit --> api
```

**一次调查怎么走。** 用户可以说“找最近失败的作业，看看是哪一步出了问题”。主 Agent 先从问题和会话判断目标，也可查询可见队列后挑选作业。它按需读状态、日志或作业步骤，依据新发现调整下一步，并通过 `report_finding` 提交带证据引用的研判。后端校验作业实例、证据 ID 和权限，再将原始证据、模型研判和待查项呈现在页面上。

**岗位协作与审批。** 主 Agent 可以直接调用受控只读工具，也可通过 Deep Agents 的 `task` 将专项调查交给 `agent_roles.json` 中的岗位。按现场证据调整调查的方式参考 HolmesGPT，Slurm 取证、会话对象约束和证据引用由本项目实现。生成提交草案后，独立 LangGraph 审阅节点通过 `interrupt` 持久化暂停。服务端收到人工决定并记账后，恢复该检查点并记录结果。实际 Slurm 执行由业务审批单和执行器控制。 [Deep Agents 子 Agent](https://docs.langchain.com/oss/python/deepagents/subagents) · [HolmesGPT 官方仓库](https://github.com/HolmesGPT/holmesgpt) · [LangGraph 中断](https://docs.langchain.com/oss/python/langgraph/interrupts)

## 后端分工与接口

| 组件 | 实现 |
| --- | --- |
| 入口与流式响应 | Web 和 Python CLI 调同一任务服务。SSE 持续发送调查进度与已取得的观察，例如作业状态、日志读取结果和可以定位的脚本错误，最后归档完整答复。Web 在对话内显示这些观察，客户端可按事件序号断线续读。 |
| 模型与岗位 | 配置 `HPC_MODEL` 和 `HPC_MODEL_BASE_URL` 启用 Deep Agents，包括 SSH 模式。问候、功能咨询和通用概念由模型直接回答。涉及集群状态或具体作业时，主 Agent 按需调用只读工具，并引用证据形成研判。不配置模型名时使用内置规则。 |
| Slurm 适配 | Python 用固定命令和参数数组取数，校验 JobID、分区和资源字段。批量读、短期缓存、限制并发与调用次数。日志按已授权的作业元数据定位，先读末尾、按需扩窗，并限制字节和时长。模型推理放在外部端点，登录节点负责轻量采集和调度。 |
| 持久化 | 单个用户服务使用本地 SQLite 保存调查、证据、审批、审计、作业归档、日报、巡检提醒、账号偏好与故障案例索引。审批检查点写入单独的 SQLite 文件。运行中的调查如果遇进程中断，会在重启时标为中断并保留已采集的进度。已冻结的审批单可以重新审阅。 |
| 身份 | 值班员使用一个普通 Unix 账号启动工作台，Web 和 CLI 使用同一实例的令牌。读取范围由该账号的 Slurm 可见性和文件权限决定。管理员令牌用于批准服务账号名下符合取消条件的测试作业。跨用户取消列入 [后续任务](todo.txt)。 |

HTTP 接口使用 `/api` 前缀，包含 `/jobs`、`/nodes`、`/inspection/{page}`、`/skills`、`/sessions`、`/sessions/{id}/runs`、`/runs/{id}/events`、`/evidence/{id}`、`/reports` 和 `/approvals` 等。SSE 用事件序号续读，审批请求携带已审阅版本摘要。Web 和 CLI 统一通过这些接口取数据。飞书可按后续接入需要复用日报和审批接口。

Web 的集群作业、分区与节点、巡检提醒页面在可见时每 30 秒读取服务端巡检快照，并显示最后采集时间。各浏览器共用服务实例的采集结果。采集失败时页面保留上次成功的快照并标注过期。集群作业页的「本班待关注」显示仍有效的提醒，集群和作业各取最近一条。巡检提醒保留当前问题及最近 30 条已结束提醒，因此可以包含发现时间超过 24 小时的问题。作业提醒默认显示「待关注」，也可切换到「已结束」，两组可搜索、每页 10 条。作业状态统计中的异常结束数来自本次巡检快照。SSH 低利用提醒无需录入 JobID，实时采样受 Slurm 账号权限约束。启用真实测试取消后，巡检为符合条件的单核测试作业自动生成待审单，管理员批准后执行前复核。 [SSH 真实测试取消](docs/slurm.md#真实测试取消)

集群作业默认展示当前队列与最近 24 小时的可见记账，每页 10 条。已采集的终态作业记账保存在 SQLite，结束超过 24 小时后可从「历史作业」按作业号、名称或所有者查询。按作业号调查优先读 Slurm，在源记录不可用时使用本地归档。归档从新版本运行后开始累积，也保存按 JobID 调回的终态记录。原始 stdout/stderr 的可读性取决于站点文件保留与权限。

巡检日报默认显示最新一份，从「历史日报」选择日期时单独读取对应的 SQLite 归档。当前仓库在北京时间工作日 09:00 后首次运行定时任务时生成当天日报。它保存采集时的节点、当前队列，以及向 Slurm 查询最近一天得到的可见记账。09:00 是计划出报时间，统计窗口随实际采集时刻滚动。刷新页面读取已归档日报，作业巡检事项可以搜索和分页。旧日报能从归档摘要恢复已记录的数字，缺少的统计显示为「—」。作业名行内展开参考 Open OnDemand 的 Active Jobs，双栏状态检查借鉴 Grafana 用独立面板呈现数据的做法，使用值班台现有的视图和数据源。 [Open OnDemand Active Jobs](https://osc.github.io/ood-documentation/release-2.0/applications/active-jobs.html) · [Grafana 面板说明](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/create-dashboard/)

## 使用技能与申请取消

- 在 **智能运维助手 → 技能** 查看内置和自定义技能。点 `oom-diagnosis` 的「使用」，在输入框补上 JobID 后发送。Web 和 CLI 对话也可输入 `/skill oom-diagnosis 排查 84217`。服务按配置先查授权日志，再复核调度记录和证据。过程和结果会保存实际执行的步骤。日志读不到时会标注缺失。
- 自定义技能导入 `SKILL.md` 和 `workflow.json` 两个文本文件，导入后查看并启用。`SKILL.md` 使用 `name` 和 `description`，步骤配置用有序 `steps` 列出 `role` 和 `tool`。首版最多六步，仅使用已授权的只读工具，并以 `verify_job` 结束。可以从内置示例开始编写。 [示例说明](hpc_agent/skill_library/oom-diagnosis/SKILL.md) · [示例步骤](hpc_agent/skill_library/oom-diagnosis/workflow.json)
- 在聊天里说「给 #84204 申请取消」。模型模式由 `draft` 处置申请员调用 `prepare_cancel` 提交已解析的 JobID，规则模式直接准备同一类申请。后端核对有效的低利用证据并生成待审批单，巡检提醒里的按钮也复用同一个入口。管理员在「操作审批」审阅后批准，由执行器再次核对作业实例和采样并下发。

## 跨会话偏好与历史故障

Web 和 CLI 都可以在聊天里设置、查看和恢复账号偏好。

| 可以这样问 | 工作台会做什么 |
| --- | --- |
| “以后排障回答简洁，默认查询分区 BICP_Test” | 记住诊断详略和默认查询分区。新会话会沿用，列表会显示实际查询范围。 |
| “这次详细排查作业 84217” | 当次展开诊断证据。 |
| “列出所有分区的作业” | 当次查询所有可见分区。 |
| “查看我的偏好”或“清除默认查询分区” | 查看当前账号设置，或单独恢复查询分区默认值。 |
| “查一下历史上的 OOM 案例”或“以前有哪些节点故障” | 查已归档案例，并可核对对应证据。 |

偏好写入 `operations.sqlite3` 的 `account_preferences` 表，采用账号级部分更新。配置模型时，明确的长期设置可以通过模型工具调用识别，后端校验字段和可见分区。规则模式支持表中的用法。偏好只作用于助手的查询范围和诊断呈现，固定提交模板与审批继续使用原有流程。

`incidents` 索引从已完成的作业故障调查和日报中的异常节点记录生成。首次打开旧版数据库时，会按已有调查和日报补建索引。检索按账号、故障类型、JobID、节点和分区筛选，最多返回五条。新诊断找到同类记录时，会在“相似历史案例”里显示来源和可打开的证据。本次诊断始终以本次取得的证据为准，历史案例保留原调查的不确定性。整个过程使用现有 SQLite，独立保留演示与真实模式的数据目录。

## 可信结论与审批红线

### 取证和模型结论

后端校验证据与本轮作业实例的关联，工作台逐条展示已核实的事实、对应证据和采集时间。规则模式下，`squeue` 报 `Priority` 时按调度器记录说明等待原因，`Reason` 缺失时把原因留作待核查。`NODE_FAIL` 可作为作业因节点故障中止的证据，节点故障的根因还要查节点事件或日志。计划维护还要匹配节点和维护窗口。模型研判即使引用了真实证据，仍可能误判原因。 [Slurm 等待原因](https://slurm.schedmd.com/job_reason_codes.html)

### 执行、查询与凭据

工作台对 Slurm 的写操作通过服务端审批和执行器下发。Web 和 CLI 共用这条链路。Agent 和技能使用各岗位获准的工具，受管处置申请只生成待审单。审批与审计依赖服务账号、令牌、审批数据库和站点配置的访问权限。直接在登录节点执行的操作由站点和 Slurm 权限约束。 [OWASP 工具权限建议](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)

| 红线 | 现有方案与能防住的场景 | 已知边界 |
| --- | --- | --- |
| 写入经人工批准 | 后端要求单独提交有效的审批决定。服务账号本人可批准受管测试提交，取消需要管理员角色。聊天指令、作业名、备注和日志里的文字都只能作为输入数据。 | 当前通过令牌识别账号和角色。持有有效令牌的程序也能发出审批请求，审计记录暂时无法识别使用共享令牌的具体人员。 |
| 批准的内容最多执行一次 | 冻结操作 ID、目标、参数、脚本、工作目录及有效期。后端核对版本摘要并通过数据库事务领取待审单，防止重复点击或并发审批再次下发。取消前重新核对作业实例和有效采样。 | 真实 SSH 取消尚未将实际 `scancel` 路径和影响其行为的远端环境纳入审批校验，相关设置变化后旧审批可能仍然有效。 |
| 结果不确定时保留待核实 | 超时、回执丢失或执行中断标为「待核实」，原单不会自动重发。提交按唯一操作 ID 对应的 Slurm 作业注释只读对账，匹配唯一记录后才补回执。 | 对账依赖站点可见的记账字段。真实取消回执不确定时保留人工核查，命令成功返回后的最终状态也要按 Slurm 记录确认。 [Slurm 记账配置](https://slurm.schedmd.com/slurm.conf.html#OPT_AccountingStoreFlags) |
| 只执行受管操作 | 执行器使用固定提交模板和资源配额，取消仅接收一个明确的 JobID。工具与技能按白名单提供，作业数据无法传入任意脚本或命令。 | 真实取消限服务账号名下符合条件的测试作业。受管模板、Slurm 客户端和站点配置由部署方维护。 [真实 SSH 测试取消](docs/slurm.md#真实测试取消) |
| 控制集群查询量 | Web 读取共享快照，服务默认每 120 秒采集，复用同参数查询并按批次读指标。每实例 60 秒内最多发出 48 次 Slurm 查询，同参数结果缓存 8 秒。 | 多实例各自计数，现场调度器负载仍需按实际作业规模核对。 [Slurm 查询性能说明](https://slurm.schedmd.com/squeue.html#SECTION_PERFORMANCE) |
| 密钥隔离与日志脱敏 | 模型密钥由部署环境或本机 `.env` 提供，交互输入的 SSH 密码留在进程内存。访问令牌文件保存在运行目录。`.env` 和项目内的 `.hpc-agent/` 已有 Git 忽略规则。证据摘录会遮蔽常见敏感字段和私钥标记。 | 现有脱敏依赖字段格式，部分会话令牌、单独出现的 `Bearer` 值和贴进对话的凭据可能进入留存记录。Git 忽略规则也无法清理已提交的历史。 |

## 调查上限、补查与人工核查

模型调查每轮分派和业务工具合计最多 12 次。被拒绝的分派也计入预算。完全相同的分派与同参数查询复用本轮结果，复用也消耗一次调用预算。日志定位和故障复核共享同一轮的日志读取结果。LangGraph 同时保留流程步数保护。Slurm 只读命令继续受每个进程每 60 秒 48 次的限制。最终结果会记录调用数、复用数、耗时和停止原因，用于现场调参。 [LangGraph 流程步数上限](https://docs.langchain.com/oss/python/langgraph/errors/GRAPH_RECURSION_LIMIT)

触顶或证据不足时，调查页显示已查项目、可核验的证据、停止原因和待核查项。如果本轮已取得对应作业的日志末尾，且该文件有更早的内容，可以为这次调查补查一次。后端重新核实作业实例和日志元数据，从原窗口前读取每个匹配文件最多 48 KiB。补充的日志证据会留在同一会话。

缺少数据或权限时，可以登记“待人工核查”。会话和审计会保存核查记录，包含当前结论、证据引用和要补的数据。值班员可从该会话继续核对。CLI 根据可用选项提示 `hpc-agent follow-up 调查编号 log` 或 `hpc-agent follow-up 调查编号 human`。

**判断仍有局限。** 调度快照会过时，记账可能延迟，日志可能缺失。记录了 OOM 也无法单独证明程序存在内存泄漏。证据能说明采样时观测到什么，更深一层的原因需要相应的应用或节点记录。普通账号只能报告其获准观察的范围。

## 后续任务与取舍

| 待完善 | 当前取舍 | 后续接入与验收 |
| --- | --- | --- |
| 空转作业诊断 | SSH 用同一作业的连续 CPU 采样发现低利用，先给出核查建议。显式启用真实测试取消时，仅为本账号在 `BICP_Test` 中符合条件的单核、无 GPU 运行作业生成待审单。Linux 模式使用站点登记的作业级 GPU 样本。作业在等待 I/O 或主要由 GPU 计算时，CPU 用量也可能很低。 | 结合作业级 GPU、I/O 和应用进度判断是否真正空转。用确认空转和低 CPU 但仍在推进的样本检验判断，再扩大处置范围。 [作业级低利用参考](https://github.com/PrincetonUniversity/job_defense_shield) |
| 跨用户日志取证 | 用现有服务账号读取获准的作业 stdout/stderr，核对作业实例、文件归属和读取权限。无权读日志时保留调度和作业步骤证据，并说明取证缺口。 | 等待站点为获批作业提供只读授权或共享日志目录。用可读和权限拒绝的 stdout/stderr 样本分别验收日志边界，并核对调度证据是否保留。 |
| 跨用户取消作业 | 对其他用户的作业保留在权限范围内的查询和调查，真实取消限服务账号自己的受管测试作业。 | 等待站点批准专用执行身份和可处置范围。审批单锁定 JobID、所有者、提交时间和取消原因，执行前复核并留存回执。先用另一账号预先登记的测试作业验收。 |
| 多人 HTTPS 门户 | 本机监听加 SSH 端口转发满足当前试点。令牌权限和同实例的记录沿用现有服务设计。 | 复用站点认证，提供统一 HTTPS 地址，区分值班和审批角色，并记录实际发起人、审阅人和执行结果。 |

待办原文见 [todo.txt 第 8 节](todo.txt)。

## 现场配置和验证

| 配置 | 用途 |
| --- | --- |
| `HPC_CLUSTER_MODE=live` | 在 Linux 登录节点上以普通 Slurm 用户启动。Web 只监听本机地址，可通过 SSH 端口转发访问。 |
| `HPC_CLUSTER_MODE=ssh` | 在本机启动服务，通过已核对主机密钥的 SSH 连接读取真实集群和授权日志。此模式使用独立的每连接状态目录。 |
| `HPC_WORKDIR`、`HPC_SITE_FILE` | 工作目录及站点配置。站点配置提供受管模板、维护窗口、节点事件和测试作业 GPU 采样。 |
| `HPC_MODEL`、`HPC_MODEL_BASE_URL`、`HPC_MODEL_API_KEY` | OpenAI 兼容的 Chat Completions 模型名称、明确的 `/v1` 基址和密钥。模型需支持工具调用。模型与 Slurm 可以分别启用。 |
| `HPC_ROLES_FILE` | 可选的站点岗位配置，结构见 [默认岗位配置](hpc_agent/agent_roles.json)。使用旧配置文件的站点，可给 `draft` 加上 `prepare_cancel` 以启用模型模式的聊天取消申请。 |
| `HPC_INSPECTION_INTERVAL_SECONDS` | 服务端两次状态采集之间的间隔，默认 120 秒，设为正整数。可根据现场集群查询耗时和调度器负载调整。 |
| `HPC_REPORT_AT`、`HPC_TIMEZONE` | 默认在北京时间周一至周五 09:00 后生成当天日报，同日一次。服务需要在线，可在当天启动后补生成。当天旧口径的日报会在下一次生成时升级为全局可见范围。 |

本机验收覆盖 Web、CLI、持久化、审批权限与并发、回执丢失后的只读对账、日报和节点取证。模型路径使用真实 Deep Agents SDK 和本机模拟 OpenAI 兼容响应验证，Linux 日志路径使用 WSL 验证。运行 `python -m unittest discover -s tests -v` 可复验。真实 Slurm 版本、用户可见的记账字段、站点模型和按作业归属的 GPU 采样仍需现场接入，现场步骤见 [Slurm 接入与配置](docs/slurm.md)。

调查和处置回归覆盖只读请求中出现“不要提交”、排队原因缺失、有效的零利用采样与采样缺失、取消审批前低利用条件失效，以及重复批准和回执丢失。规则模式与模拟模型使用同一只读问题，核对证据引用、待核查项和审批单数量。模拟提交在人工批准后生成一个 `SIM-` 回执。

同类项目调研还参考了 IrisAI 的按任务限定工具和调用预算，以及 Open OnDemand 的 Slurm 适配器源码。后者把脚本通过标准输入交给 `sbatch` 并解析返回的作业号，适合作为本项目执行器的实现参考。这里复用设计与公开接口，未部署这些产品或实测其性能。 [IrisAI 官方仓库](https://github.com/mskcc/IrisAI) · [Open OnDemand Slurm 适配器](https://github.com/OSC/ood_core/blob/master/lib/ood_core/job/adapters/slurm.rb)
