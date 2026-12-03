# Slurm 接入和验收

## Windows 本机通过 SSH 查询

用这个方式在本机演示真实 Slurm 数据。Web、CLI、巡检快照和 SQLite 在本机运行。SSH 负责在登录节点执行只读查询并读取授权日志。配置模型后，Windows 的工作台独立调用推理端点，以实时取证结果解释问题。状态目录按主机、端口和账号隔离，位于 `HPC_AGENT_HOME` 下的 `ssh/<连接标识>`。

在 PowerShell 里先按站点提供的指纹核对目标主机，使用 OpenSSH 登录一次并保存主机密钥。然后在项目目录运行下面的命令，按实际节点和账号替换示例值。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[ssh,agent]"
$env:HPC_CLUSTER_MODE = "ssh"
$env:HPC_SSH_HOST = "cluster-login.example.org"
$env:HPC_SSH_USER = "your-unix-user"
.\.venv\Scripts\hpc-agent.exe serve --ssh-password --simulate-operations
```

启动提示中的 SSH 密码只保存在服务进程内存。已有可用密钥时可省去 `--ssh-password`，由 SSH 客户端尝试已有密钥，也可以用 `HPC_SSH_KEY_FILE` 指定密钥文件。 [OpenSSH 手册](https://man.openbsd.org/ssh) · [Paramiko 主机密钥和连接](https://docs.paramiko.org/en/stable/api/client.html)

在项目根目录的 `.env` 填写 `HPC_MODEL`、`HPC_MODEL_BASE_URL` 和可选的 `HPC_MODEL_API_KEY`。推理地址应可从 Windows 访问，并支持 OpenAI 兼容的工具调用。模型收到当前问题、有限的会话上下文，以及它通过工具取得的证据，每个日志片段最多提供 3,000 字符的脱敏摘录。使用站点允许接收这些内容的端点。省略 `HPC_MODEL` 时可使用基于内置规则的诊断。 [DeepSeek 工具调用文档](https://api-docs.deepseek.com/guides/tool_calls/)

Web 默认使用 `http://127.0.0.1:8765/`。如果纯演示或其他实例已占用 `8765`，可以给 SSH 版加上 `--port 18765`，并在浏览器地址和 `hpc-agent open --url` 中使用相同端口。启动终端会显示本机生成的 Web 令牌文件路径。手动登录时可用 PowerShell 的 `Get-Content -LiteralPath` 读取该文件，也可以用 `hpc-agent open --url http://127.0.0.1:8765 --token-file <令牌文件路径>` 自动打开并登录。

启用 `--simulate-operations` 后，集群作业、节点和调查继续显示真实 SSH 数据。**操作审批**中的模拟调度器提供提交入口和可用于取消的样例 `#84204`。用普通 `token` 登录可生成申请并批准模拟提交，生成 `SIM-` 作业号。取消样例需用同目录的 `demo-admin-token` 审批，结果写在本机模拟调度器和审批历史中。SSH 工作台默认只读，可按需要启动模拟操作或真实测试取消。

### 自动巡检与低利用提醒

服务每轮用 `squeue` 自动发现可见队列中的运行中作业，并用 `sacct` 补充失败、超时和内存超限等终态。SSH 普通账号对自己名下的运行中作业组批调用 `sstat --allsteps -n -P --jobs <逗号分隔的作业号> --format JobID%80,AveCPU,NTasks,MaxRSS`，无需事先登记作业。用 `squeue` 的数值作业 ID 对齐数组元素和异构组件的步骤，忽略 `.extern`。 [Slurm 队列字段](https://slurm.schedmd.com/squeue.html#OPT_format) · [Slurm 作业统计](https://slurm.schedmd.com/sstat.html)

服务把各个有效步骤的 `AveCPU × NTasks` 加总，用两次采样的差值除以间隔和分配的 CPU 核数。采样至少间隔 65 秒，作业实例和步骤须一致，累计时间须有效。区间平均 CPU 利用率不超过 1% 时，在「巡检提醒 → 作业状态」展示证据和核实建议。也可从提醒进入作业调查，让模型结合采样和可读日志继续分析。CPU 采样只能判断这段时间的 CPU 用量，GPU、I/O 和应用阶段需要额外证据。采样缺失单独显示。

[空转测试脚本](../scripts/slurm-idle-test.sbatch) 在 `BICP_Test` 分区申请一个 CPU 和 128 MiB 内存，休眠最多 15 分钟。手动提交后，在 SSH 工作台的「巡检提醒」等待有效采样即可看到低利用提醒。启用真实测试取消后，符合条件的作业还会在「操作审批」产生待审单。获得其他用户实时指标需要站点授权的数据源。

### 真实测试取消

使用独立的 `HPC_AGENT_HOME` 和 Web 端口启动真实测试工作台，复用上面的 SSH 主机、账号和主机密钥配置。

```powershell
$env:HPC_AGENT_HOME = ".hpc-agent\idle-pilot"
.\.venv\Scripts\hpc-agent.exe serve --ssh-password --real-test-cancel --port 18766
```

`--real-test-cancel` 取代原先的 `HPC_SSH_IDLE_TEST` 单作业设置。确认 Slurm 记账中分配了单个 CPU、无 GPU，并且满足低利用阈值时，巡检为本账号在 `BICP_Test` 的普通运行中作业提出取消建议。作业由 Slurm 队列自动发现，JobID 和名称无需预登记。每个运行实例保留一次自动建议，审批单保存采样、调度记录和完整命令。

用实例目录里的 `idle-test-admin-token` 登录，在「操作审批」审阅并批准。服务会重新读取作业归属、分区、节点、提交和启动时间、状态、资源和 CPU 采样，再以同一 SSH 账号调用指定作业的 `scancel`。命令成功后审批记录返回 JobID，集群作业页随巡检更新 Slurm 的终态。 [Slurm 作业统计](https://slurm.schedmd.com/sstat.html) · [Slurm 取消命令](https://slurm.schedmd.com/scancel.html)

| 配置项 | SSH 模式用途 |
| --- | --- |
| `HPC_SSH_HOST`、`HPC_SSH_USER` | SSH 地址与普通 Unix 登录账号。 |
| `HPC_SSH_PORT`、`HPC_SSH_KNOWN_HOSTS` | 默认端口 22，默认读取本机 `~/.ssh/known_hosts` 中已核对的主机密钥。 |
| `HPC_SSH_SLURM_BIN` | Slurm 客户端的远端绝对目录。省略时使用远端 SSH 命令环境的 PATH。 |
| `HPC_SSH_LOG_ROOT` | 授权日志的远端 Linux 绝对目录，默认使用远端 SSH 主目录。日志读取需要节点上有 Python 3.6 或更新版本。 |
| `HPC_SSH_LEGACY_LOG_PREFIX` | 旧版记账缺少输出路径时的首选文件名前缀，默认 `slurm-`。该前缀只是优先尝试，取不到会再按 JobID 在工作目录中发现日志，因此站点命名不统一时也可以留空不配。 |

工作台复用认证连接执行 `sinfo`、`squeue`、`sacct` 和 `sstat`。中断会标记受影响的巡检数据，后续采集重新建立 SSH 连接。能否看到其他用户的作业，以及日志是否可读，由远端 Slurm 和文件权限决定。站点维护和 GPU 采样仍由 Linux 部署模式接入。

旧版 `sacct` 缺少 `StdOut` 或 `StdErr` 时，SSH 模式先按配置的命名规则核对 `WorkDir` 下的 `<前缀><JobID>.out/.err`，取不到再列出该目录中文件名含 JobID 的普通文件逐个核对，因此 `smoke_test_<JobID>.out`、`cpu_work_test_<JobID>.out` 等按脚本命名的日志都能识别，不要求站点统一前缀。远端读取时验证目录、文件 UID、链接数和文件修改时间。工作目录里确实没有对应文件，或未通过上述校验时，调查保留调度和作业步骤证据，并在进度中说明未取得日志的原因。 [Slurm 默认输出路径](https://slurm.schedmd.com/sbatch.html#OPT_output) · [数组作业默认输出](https://slurm.schedmd.com/job_array.html#file_names)

证据区分别标记输出日志和错误日志。`StdOut` 和 `StdErr` 指向同一文件时显示为「输出与错误日志」。规则模式可识别 Slurm 批处理脚本的 `command not found`，定位命令与行号，并用同作业 `.batch` 的退出码核对。日志不可读时保留调度和作业步骤证据，跨用户取证授权见 [后续任务](../todo.txt)。 [Bash 退出状态](https://www.gnu.org/software/bash/manual/html_node/Exit-Status.html)

SSH 作为独立传输层的做法参考了 AiiDA 的文档，实现上直接复用 Paramiko 的主机密钥验证和命令通道，以及本项目的 Slurm 解析、快照和日志权限检查。 [AiiDA 传输层文档](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/transport.html)

## 从登录节点启动

在 Linux 登录节点上用普通 Slurm 账号安装 Python 包。为 `HPC_AGENT_HOME` 选择当前账号专用且支持 SQLite 文件锁的本机目录。`HPC_WORKDIR` 是该账号执行测试脚本的目录，也是日志读取范围。默认受管程序是 `srun /bin/hostname`，提交分区固定为 `BICP_Test`。用已经存在的成功作业、排队作业及失败作业核对读取结果。

```sh
export HPC_CLUSTER_MODE=live
export HPC_WORKDIR=$HOME    # 替换为实际工作目录
# 不设置 HPC_MODEL 即可使用内置规则模式；需要模型时设置 HPC_MODEL、HPC_MODEL_BASE_URL
hpc-agent serve
```

这个启动命令使用规则模式。站点已部署管理员维护的配置时，可在启动前设置 `HPC_SITE_FILE`。服务在登录节点监听 `127.0.0.1`，默认端口 `8765`。在同一账号的另一个 SSH 会话中，设置 `HPC_CLUSTER_MODE=live` 和与服务一致的 `HPC_AGENT_HOME`（若服务使用了自定义目录），即可运行 `hpc-agent` 进入 CLI。多个实例同处登录节点时，可用 `hpc-agent serve --port` 指定各自端口，并给 CLI 设置对应的 `HPC_AGENT_URL`。服务启动后定期执行只读状态巡检，工作日另行生成日报。

如需使用站点模型，设置 `HPC_MODEL`、`HPC_MODEL_BASE_URL` 和 `HPC_MODEL_API_KEY`，再执行 `hpc-agent serve`。链接地址使用站点提供的 Chat Completions 基址，通常以 `/v1` 结尾。通过部署环境或密钥管理注入密钥。站点提供的模型应支持带参数的工具调用。运行环境使用代理时，按站点网络策略设置 `NO_PROXY` 和模型端点的访问路径。

## 通过 SSH 跳板机连接

需要 SSH 跳板机（堡垒机）的站点，先在本机建立 SSH 隧道连接到跳板机，再由跳板机转发到 Slurm 登录节点。

```powershell
# 本机:2222 → 跳板机 → 集群登录节点:22
ssh -L 2222:cluster-login.example.org:22 user@bastion.example.org
```

保持此隧道运行，在另一个终端启动工作台：

```powershell
$env:HPC_SSH_HOST = "127.0.0.1"
$env:HPC_SSH_PORT = "2222"
.\.venv\Scripts\hpc-agent.exe serve --ssh-password
```

交互式多因素认证（如 TOTP、短信验证码）的站点需要额外的认证处理，此方式暂不支持，请使用 [从登录节点启动](#从登录节点启动) 或站点提供的其他方式。

## 通过 SSH 访问 Web

服务启动后，在自己的电脑上运行下面的命令，把 `user@cluster-login` 换成集群 SSH 登录账号和地址。访问期间保持隧道运行。

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 user@cluster-login
```

然后在自己电脑的浏览器打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。输入登录节点上的个人访问令牌，真实模式下默认在 `~/.hpc-agent/live/token`，设置了 `HPC_AGENT_HOME` 时使用该目录下的 `live/token`。

本机端口被占用时，修改 `-L` 中左侧的端口号，并在浏览器使用该端口。登录节点上的服务用了其他端口时，修改 `-L` 中右侧的端口号。

## 集群查询和授权日志

工作台使用运行服务的普通账号查询当前集群。用同一个账号在登录节点核对站点返回的数据。如果站点通过 `slurm_bin` 指定了客户端目录，核对时使用该目录下的客户端。

```sh
id -un
sinfo --version
squeue --version
sacct --version
export LC_ALL=C SLURM_TIME_FORMAT=standard
sinfo --local -N -h -o '%N|%P|%T|%E'
squeue --local --array -h -o '%i|%u|%P|%T|%r|%V'
sacct --local --allusers -X -nP --starttime now-1day --format=JobID,User,Partition,State,Submit
```

`squeue` 提供该账号可见的当前队列，`sacct` 补充最近 24 小时的可见记账。分别用两个已知有作业的账号核对返回范围。控制器的 `PrivateData` 会影响队列、节点和分区的可见性，SlurmDBD 的 `PrivateData` 单独决定历史记账范围。按指定 JobID 可以尝试调查更早的可见作业。 [Slurm 控制器可见性](https://slurm.schedmd.com/slurm.conf.html#OPT_PrivateData) · [SlurmDBD 可见性](https://slurm.schedmd.com/slurmdbd.conf.html#OPT_PrivateData) · [sacct 查询范围](https://slurm.schedmd.com/sacct.html)

控制器通过 `MinJobAge` 决定结束作业至少在内存中保留多久，离开控制器后改用 `sacct -j <JobID>`。SlurmDBD 的 `PurgeJobAfter` 按结束时间决定历史作业清理期限。作业 stdout/stderr 文件另外受工作目录的存储清理和 Unix 权限约束。工作台的 24 小时是默认列表的查询范围。服务将读到的终态记账写进本地 SQLite，供之后调查引用。 `HPC_TIMEZONE` 应与 Slurm 命令输出的站点时区一致。 [控制器保留时间](https://slurm.schedmd.com/slurm.conf.html#OPT_MinJobAge) · [记账保留时间](https://slurm.schedmd.com/slurmdbd.conf.html#OPT_PurgeJobAfter) · [作业输出路径](https://slurm.schedmd.com/sbatch.html#OPT_output)

每个服务实例默认每 120 秒采集一次可见作业和节点，使用上述 Slurm 数据源。各 Web 页面读取同一份快照。现场试运行时核对采集耗时和调度器负载，按需调大 `HPC_INSPECTION_INTERVAL_SECONDS`。Linux 部署的 GPU 低利用巡检最多核查 8 个运行中的本账号测试分区作业，由站点提供可归属到 JobID 的 GPU 采样。 [Slurm 查询性能说明](https://slurm.schedmd.com/squeue.html#SECTION_PERFORMANCE)

授权日志放在 `HPC_WORKDIR` 覆盖的工作目录中。服务根据 `sacct` 记录核对 JobID、所有者、UID、提交时间及 stdout/stderr 路径。支持 `slurm-<JobID>.out` 和 `.err`，包括普通作业记录中的 `%j` 及数组元素记录中的 `%A_%a`。两个路径字段都为空时，调查保留调度证据。上游 Slurm 24.05 已提供 `StdOut` 和 `StdErr` 记账字段，现场需确认客户端支持且记录实际有值。 [SchedMD 24.05 源码](https://github.com/SchedMD/slurm/blob/slurm-24-05-0-1/src/sacct/sacct.c#L125-L129) · [Slurm 数组作业日志](https://slurm.schedmd.com/job_array.html#file_names)

文件须是与作业 UID 一致的常规文件，每级目录须允许服务账号通行，文件须允许该账号读取。目录和文件链接及有多个硬链接的文件会被拒绝。Linux 权限或元数据不足时，调查仍展示取得的调度证据，并注明未取得匹配的日志。

## 站点数据

`HPC_SITE_FILE` 必须指向管理员维护的绝对路径。文件和上级目录由 root 所有，且组和其他账号不可写。服务用启动时的 `slurm_bin` 和 `template_argv` 执行受管命令，维护数据、节点事件和 GPU 样本在调查或巡检时重新读取。

| 配置项 | 格式及用途 |
| --- | --- |
| `slurm_bin` | Slurm 客户端的绝对目录，默认 `/usr/bin`。按站点实际安装路径填写。 |
| `template_argv` | 字符串数组，第一项为受管程序的绝对路径。脚本把参数按 Shell 参数分别引用。默认程序只做连通性测试。 |
| `maintenance` | 数组。每项提供 `id`、`node`、`start`、`end`。起止时间使用带时区的 ISO 8601，并在同名节点的采集时间落入窗口时关联。 |
| `node_events` | 数组。每项提供 `node`、`kind`、`time`、`source`、`message`。`kind` 支持 `link_down`、`power_loss`、`slurmd_stop`。同一节点采集前 30 分钟内的事件可给出待验证的方向。 |
| `test_jobs` | 以明确 JobID 为键的对象。每条带 `owner`、`node`、`device`、`submitTime`、`startTime`、`samples`。提交和开始时间必须与 `squeue` 的标准格式实际输出一致。每个样本带 `time` 和 `percent`。 |
| `gpu_policy` | 可选对象。默认 `window_minutes=60`、`interval_seconds=300`、`max_percent=0`、`grace_minutes=60`。完整窗口、采样新鲜度、归属和启动宽限期均参与判定。 |

以下仅演示输入格式。测试作业示例只有一个历史样本，运行时需要由站点采集器持续提供当前作业的一整段有效数据。

```json
{
  "slurm_bin": "/usr/bin",
  "template_argv": ["/bin/hostname"],
  "maintenance": [
    {"id":"M-014","node":"test-02","start":"2026-12-01T08:00:00+08:00","end":"2026-12-01T12:00:00+08:00"}
  ],
  "node_events": [
    {"node":"gpu-03","kind":"link_down","time":"2026-12-01T08:53:00+08:00","source":"switch","message":"节点端口 link down"}
  ],
  "test_jobs": {
    "84204": {
      "owner":"lin","node":"gpu-test-01","device":"GPU-ID-HERE",
      "submitTime":"2026-12-01T06:59:00","startTime":"2026-12-01T07:00:00",
      "samples":[{"time":"2026-12-01T08:00:00+08:00","percent":0}]
    }
  }
}
```

GPU 数据需要以作业归属汇总。节点或设备的总体利用率无法确定同卡多个作业各自的进展。基础版只对 Slurm 记账明确为单节点单卡、登记信息吻合、窗口内采样连续的作业给出处置候选。应用可能在 CPU 阶段，管理员应先核对程序阶段和输出。站点可将采集器或现有监控服务的结果原子更新到上述配置。

## 人工审批与回执

个人提交通过受管模板生成，经原账号本人审批后由该 Unix 身份下发。取消审批只接受管理员令牌。真实模式由站点在受管实例上配置 `/etc/hpc-agent/admin-tokens/<unix-user>.sha256`，内容为该账号专用管理员令牌的 64 位小写 SHA-256 十六进制摘要。文件及上级目录由 root 管理，明文令牌由管理员保管。审计记录执行账号、审批角色和审批单摘要。这个每用户实例的令牌设计适合受管试点，能识别角色，个人级管理员身份可在接入站点统一认证后细化。

提交操作用唯一审批编号填充 Slurm 作业注释。回执不确定时，先按本人、作业注释和唯一结果对账。已结束作业通过 `sacct` 对账需要记账库保留 Comment 字段，现场确认 `AccountingStoreFlags` 中是否含 `job_comment`。取消结果不确定时保留待核实，由管理员使用记录核查。 [Slurm 记账配置](https://slurm.schedmd.com/slurm.conf.html#OPT_AccountingStoreFlags) · [Slurm 取消命令](https://slurm.schedmd.com/scancel.html)

## 现场验收

### 只读查询与权限

1. 以服务实际使用的普通账号执行上面的三条查询。用两个不同所有者的已知排队及失败作业，分别核对 `squeue`、`sacct`、工作台和日报中的可见范围及归属。记录各次查询时间及当时的状态或原因。
2. 选已确认存在的 stdout/stderr 样本，覆盖同一服务账号可读和因权限拒绝两种情况。用下面的命令查失败作业，将示例编号和所有者换成实际值。

   ```sh
   job_id='123'
   job_owner='sample-user'
   sacct --local -X -nP --user "$job_owner" --jobs "$job_id" \
     --format=JobID,User,UID,Submit,WorkDir,StdOut,StdErr
   hpc-agent "调查作业 $job_id"
   ```

3. 在登录节点按 `WorkDir` 和路径字段定位样本，以同一账号用 `stat` 核对文件 UID、类型和链接数，用 `test -r` 核对读取权限。由样本所有者确认被拒绝的文件实际存在。可读样本应出现在调查证据，常规窗口为末尾 16 KiB，OOM 可按条件扩至 64 KiB。权限被拒绝时，保留可取得的调度和步骤证据。如果路径字段为空、文件缺失或超出 `HPC_WORKDIR`，记录具体缺项。
4. 保持作业页面打开，确认下一轮采集后状态自动刷新。用已知异常核对“巡检提醒”的首次发现时间和证据。验收记录应含采集时间、服务账号、客户端版本、命令结果、样本 JobID、所有者、状态、证据来源与日志读取结果。可用脱敏字段及证据 ID 记录。

### 模型与受管操作

1. 用站点模型做一次查作业和一次草案生成。可以先用独立的 `demo` 状态目录和演示作业核对工具调用。真实只读调查核对 JobID、调度原因、证据及采集时间。草案停在待审批，记录审批单和脚本。
2. 完成前置验收后，在 `BICP_Test` 由本人审阅命令、目录和完整脚本，批准一个小型测试作业。核对 Slurm 返回的 JobID、审计记录和页面状态。取消验收使用预先登记、有有效采样并经管理员核实的单个测试作业。

适配器使用本机模拟记录及 Linux 文件系统测试验证过。真实调度器的版本、记账配置、监控数据覆盖和站点模型效果以现场结果为准。 [Slurm 队列查询](https://slurm.schedmd.com/squeue.html) · [作业记账](https://slurm.schedmd.com/sacct.html)
