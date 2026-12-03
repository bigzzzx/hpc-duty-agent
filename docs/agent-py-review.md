# `hpc_agent/agent.py` 代码结构评审

本文是对 [`hpc_agent/agent.py`](../hpc_agent/agent.py) 的一次只读评审结论，重点在 `_model_turn()` 的组织方式和可选依赖的导入位置。结论可直接作为重构输入；文中行号对应当前 593 行的版本。

## 一、先说结论

**函数内写 `import` 这件事本身不是问题，不建议改回文件顶部。**

`deepagents`、`langchain`、`langgraph`、`langsmith` 在 [`pyproject.toml`](../pyproject.toml) 里是可选依赖：

```toml
[project.optional-dependencies]
agent = ["deepagents==0.7.43", "langchain-openai>=1.8,<2", "langgraph-checkpoint-sqlite>=3,<4", "socksio>=1,<2"]
```

基础安装（不带 `[agent]`）没有这些包，而 [`hpc_agent/api.py`](../hpc_agent/api.py) 第 23 行是无条件 `from .agent import role_specs, run_turn` 的。如果把这些 import 提到模块顶部，基础安装会连服务都起不来，`run_turn()` 里未配置 `HPC_MODEL` 时的规则模式（`_rules`）也会一起失效。

所以现在的写法是**延迟导入可选/重型依赖**，属于正确做法。同类写法在 `_chat_model()`（第 268–269 行）、`_review_graph()`（第 511–514 行）、`resume_review()`（第 530 行）保持一致。

代价是依赖缺失要到第一次模型回合才暴露；这一层已被 [`api.py`](../hpc_agent/api.py) 第 102–106 行的兜底降级为"调查未完成，请检查模型、工具或服务配置"，不会 500 崩溃。可接受。

**真正需要改的是 `_model_turn()` 的体量和职责，以及可选依赖导入的分散。**

## 二、问题清单

### P1（主要问题）`_model_turn()` 太长、职责过多

第 341–502 行，约 160 行，一个函数里同时做了六件事：

1. 导入 agent 栈（第 343–350 行）
2. 定义工具预算计数器 `spend()` 与 `with_usage()`（第 355–370 行）
3. 定义结果编号注册表 `register()` 和降级出口 `stopped()`（第 372–384 行）
4. 定义 5 个 `@tool` 业务工具（第 389–429 行）
5. 按 `agent_roles.json` 为每个岗位构建 subagent，再组装主 Agent graph（第 431–476 行）
6. 组织上下文、调用 graph、解析最终答复里的 `R-` 编号（第 477–502 行）

这直接违反 [AGENTS.md](../AGENTS.md) 第 2 节"让函数聚焦一个职责"。读这段代码需要在脑中同时维持工具闭包、预算、注册表、graph 装配四组状态。

### P2 可选依赖的 import 分散在四处

`_chat_model()`、`_model_turn()`、`_review_graph()`、`resume_review()` 各自 import 一遍相关包，其中 `langgraph.types.Command` 被 `_model_turn()` 和 `resume_review()` 各导一次。想确认"本模块依赖哪些可选包"必须通读全文。

### P3 预算计数用 `nonlocal` + 闭包，与模块其他写法不一致

第 355–370 行：`nonlocal budget` 配合 `threading.Lock()` 修改外层变量。能用，但模块里其余状态（如 `_Investigation`）都是类封装的，只有这里靠闭包，属于同一文件内风格分裂。

### P4 工具定义与流程控制混在一起

5 个 `@tool` 直接定义在函数体内，闭包捕获 `investigation`、`target`、`question`、`spend`、`register`。好处是省参数，代价是无法单独测试，也无法在不运行整轮调查的情况下复用或带参构造。

## 三、建议改法

目标是**结构清晰、行为完全不变**。下面按改造粒度从小到大排列，可以只做第 1 步。

### 第 1 步：集中可选依赖导入

在模块内加一处延迟导入入口，其余函数复用：

```python
def _agent_stack():
    """导入可选 agent 依赖；未安装 [agent] 时只在此处失败。"""
    from deepagents import create_deep_agent
    from langchain.agents import create_agent
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import tool
    from langgraph.errors import GraphRecursionError
    from langgraph.types import Command
    from langsmith import tracing_context
    return SimpleNamespace(
        create_deep_agent=create_deep_agent, create_agent=create_agent,
        AgentMiddleware=AgentMiddleware, ToolMessage=ToolMessage, tool=tool,
        GraphRecursionError=GraphRecursionError, Command=Command, tracing_context=tracing_context,
    )
```

`_chat_model()` 里的 `langchain_openai`、`_review_graph()` 里的 `langgraph.graph` / `langgraph.checkpoint.sqlite` 也可按同一方式收口（这三个函数各自只用一个包，保留函数内单独 import 也可接受，但应在模块顶部注释说明这是刻意的延迟导入策略）。

注意：**不要**用模块级 `try: import ... except ImportError` 加 `None` 占位的写法，那会把"装了但版本不对"和"没装"混在一起。

### 第 2 步：把 subagent 与 graph 装配抽成独立函数

```python
def _subagent_specs(model, registry, config, make_agent):
    """为 agent_roles.json 的每个岗位构建 runnable。"""
    ...

def _main_graph(model, subagents, stack, config):
    """组装主 Agent，只允许 task，只输出 R- 编号。"""
    ...
```

`_model_turn()` 收缩为"准备上下文 → 调 graph → 解析 R- 编号 → 处理三类异常"。

### 第 3 步：预算计数换成小型对象

```python
class _ToolBudget:
    def __init__(self, limit: int = INVESTIGATION_TOOL_LIMIT) -> None:
        self.limit = limit
        self.used = 0
        self._guard = threading.Lock()

    def spend(self) -> None:
        with self._guard:
            if self.used >= self.limit:
                raise InvestigationLimit("本次调查已达到工具调用上限。")
            self.used += 1

    @property
    def remaining(self) -> int:
        return self.limit - self.used
```

`with_usage()` 相应改用 `budget.used`，语义必须与现状一致：分派（`task`）和业务工具**共同**占用 12 次预算，复用也要消耗一次。

### 第 4 步（可选）：工具放到工厂函数里

把 5 个 `@tool` 移进 `_build_tools(investigation, target, question, budget, results)`，返回 `{name: tool}` 注册表。这样 `_model_turn()` 只剩流程，工具也可单独构造测试。

## 四、硬性约束（重构不得破坏）

改之前请逐条对照，这些是当前代码隐含的契约：

1. **基础安装可用。** 不带 `[agent]` 依赖时，`import hpc_agent.api` 必须成功，`HPC_MODEL` 未设置时规则模式（`_rules`）必须正常工作。
2. **工具预算语义不变。** 每轮 `INVESTIGATION_TOOL_LIMIT = 12`，`task` 分派与业务工具共用；完全相同的 `task` 参数和同参数查询会复用本轮结果，但**复用同样消耗一次预算**（见 `_Investigation.once()` 与 `spend()` 的调用位置）。
3. **权限隔离不变。** 主 Agent 只能调用 `task`（`OnlyDelegate` 中间件，第 435–459 行）；子 Agent 只能绑定 `agent_roles.json` 中该岗位声明的工具；`role_specs()` 的校验规则不得放宽。
4. **结果编号契约不变。** 主 Agent 最终答复里必须恰好包含一个有效的 `R-` 编号才会被采纳（第 496–502 行），否则走 `stopped(..., "insufficient", ...)`。
5. **三条降级路径不变。** `InvestigationLimit` → `tool_limit`、`GraphRecursionError` → `step_limit`、`ClusterError` → `source_error`，都经由 `investigation.needs_follow_up()` 返回，页面依赖这些 reason 值。
6. **中文提示文案不变。** 例如 `"主 Agent 分派岗位"`、`"本次调查已达到工具调用上限。"`，前端进度与测试可能断言这些字符串。
7. **单轮内一致性。** `valid_target()` 的限制、`investigation.once()` 的并发去重、`mark_checked()` 的证据登记，行为都要保留。

## 五、验收

```text
python -m unittest discover -s tests -v
```

另外手工核对：

- 不设置 `HPC_MODEL`，`hpc-agent "列出排队作业"` 走规则模式并能返回结果；
- 设置 `HPC_MODEL` 指向本机模拟 OpenAI 兼容端点，跑一轮指定 JobID 的调查，确认进度事件里仍出现"主 Agent 分派岗位"，最终答复能落到单个 `R-` 编号；
- 故意把 `INVESTIGATION_TOOL_LIMIT` 调成 1，确认触发"已达到工具调用上限"而不是抛异常给上层；
- 触发一次 `ClusterError`（例如让集群命令返回非零），确认页面显示"待核查"而非 500。

## 六、不要做的事

- **不要把可选依赖 import 提到模块顶部**，理由见第一节。
- **不要改 `build/lib/hpc_agent/agent.py`**：那是 setuptools 的构建产物副本（行号与源码不同），改它不会生效，重新打包会被覆盖。
- **不要顺手调整 `_rules()` 的正则和默认参数**：规则模式是对无模型环境的降级路径，行为变化会影响 demo 验收。
- **不要为了"整洁"把 `_model_turn()` 拆到新模块**：`agent.py` 内部各函数共享 `_Investigation`、`ROLE_TOOLS`、`register`/`stopped` 这套私有协议，跨模块拆分会把耦合从隐式变成显式，收益不足以抵消成本。
