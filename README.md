# Agentic Delivery Loops

把 Coding Agent 的一次性代码修改，扩展为可恢复、可审计、带人工安全门禁的持续交付闭环。

本项目解决的不是某一个业务系统的开发问题，而是所有需要桥接 **Codex、飞书、Multica Review Agent 和 GitLab** 的软件交付场景。

## 它解决什么问题

常见的人工流程是：开发者把需求交给 Codex，等待实现和测试，创建 GitLab MR，再把分支链接复制到飞书；Review Agent 返回意见后，开发者又把意见复制回 Codex。一次需求可能经历多轮评审，每轮都要求人守在电脑旁完成转发、等待和续跑。

这会产生五类浪费和风险：

- 人工复制粘贴成为系统之间的“消息总线”；
- Coding Agent 完成一个阶段后停止，长时间等待无法自动续跑；
- 飞书回复可能位于嵌套话题、群外框或其他话题，简单轮询容易漏读；
- 重试可能重复发送评审请求，旧 commit 的批准也可能被误用；
- 多个需求连续交付时，分支、MR、评审证据和人工权限边界难以稳定管理。

Agentic Delivery Loops 用两个相互独立、可以组合的 Codex Skills 解决这些问题。

## 架构

```mermaid
flowchart LR
    Q[Ordered requirement queue] --> D[Requirements Delivery Loop]
    D --> C[Codex implementation and tests]
    C --> G[GitLab branch and MR]
    G --> B[Agent Review Bridge]
    B --> L[Feishu topic group]
    L --> F[Feishu bot and gateway]
    F --> M[Multica Review Agent]
    M --> L
    L --> B
    B -->|changes required| C
    B -->|approval event| D
    D -->|next independent item| Q
    G --> H[Human merge decision]
```

飞书机器人/网关与 Multica Review Agent 必须已经连接。本项目负责可靠触发、监听、状态绑定和 Coding Agent 续跑，不负责创建这套外部基础设施。

## 两个 Loop

### Agent Review Bridge

面向单个 GitLab MR：

- 使用 `lark-cli` 在指定飞书群精确定位并 `@` Review Agent；
- 将评审轮次绑定到分支和完整 commit SHA；
- 同时读取根消息嵌套回复和群位置游标之后的新消息；
- 对消息 ID 去重，并用机器人稳定身份识别发送者；
- 反馈一经识别就立即输出事件，默认不再静默等待固定稳定窗口；
- 根话题快速轮询、全群低频兜底扫描，避免每轮重复承担昂贵全群查询；
- 处理整改、批准、确认卡、撤回、未知回复、超时和 API 错误；
- 在同一分支、同一 MR 上持续复审；
- 不自动合并，也不代替用户点击确认卡。

调用：`$agent-review-bridge`

### Requirements Delivery Loop

面向一个有稳定 ID 的有序需求队列：

- 每次只领取或恢复一个活动需求；
- 从最新目标分支创建独立 feature/fix 分支；
- 完成实现、测试、commit、push 和 MR；
- 调用 Agent Review Bridge，并根据评审反馈继续修改；
- 把分支、MR、SHA、评审消息和状态持久化到本地；
- 在当前 SHA 获得批准且满足可配置撤回宽限期后释放活动槽并领取下一条；
- 用互斥锁和状态机支持 Goal、自动化任务或调度器反复唤醒；
- 遇到产品语义、权限、数据或生产风险时转人工。

调用：`$requirements-delivery-loop`

它与需求所属的产品领域无关，可以用于业务功能、缺陷修复、技术债、内部工具或其他代码交付队列。

## 前置条件

- Codex 能访问目标代码仓库和本插件；
- Python 3.11+、Git 和 `lark-cli`；
- `lark-cli` 已完成用户授权，并能访问指定飞书话题群；
- Git credential helper 已保存用户有权访问的 GitLab 凭据；
- GitLab 项目、MR 流程以及飞书到 Multica Review Agent 的链路已经可用。

凭据由外部 CLI 和系统 credential helper 管理，本项目不要求把 Token 写入配置文件。

## 安装到 Codex

仓库根目录包含一个 Codex Plugin 清单，`skills/` 下的两个目录也可以作为个人 Skills 单独安装。克隆仓库后，将需要的 Skill 目录复制到本机 Skill 根目录，然后在新 Codex 任务中调用：

```powershell
git clone https://github.com/Serenaishere/agentic-delivery-loops.git
$repoRoot = (Resolve-Path ".\agentic-delivery-loops").Path
Copy-Item -Recurse "$repoRoot\skills\agent-review-bridge" `
  "$env:USERPROFILE\.codex\skills\agent-review-bridge"
Copy-Item -Recurse "$repoRoot\skills\requirements-delivery-loop" `
  "$env:USERPROFILE\.codex\skills\requirements-delivery-loop"
```

如需完整需求交付闭环，应同时安装两个 Skill；单独进行 MR 评审时只需要 `agent-review-bridge`。

## 配置

复制 [`.env.example`](.env.example) 中的变量到本地环境或不受 Git 管理的启动脚本。至少配置精确的飞书群名和 Review Agent 机器人名。

```powershell
$env:AGENT_REVIEW_CHAT_NAME = "review-group"
$env:AGENT_REVIEW_BOT_NAME = "review-bot"
$env:AGENT_REVIEW_TARGET_BRANCH = "main"
$env:AGENT_REVIEW_RETRACTION_GRACE_SECONDS = "0"
```

真实群名、机器人名、内部 GitLab 地址、消息 ID 和运行状态都不应提交到本项目。

## 需求队列

从 [`examples/requirements-queue.example.md`](examples/requirements-queue.example.md) 复制格式，在目标工作目录创建 `requirements-queue.md`。队列只表达稳定需求、验收标准和依赖；运行状态保存在 `.agentic-delivery-state/`，不回写业务 MR。

验证队列：

```powershell
python skills/requirements-delivery-loop/scripts/requirements_queue.py validate
```

## 验证

```powershell
python -m pip install pytest
python -m pytest
python scripts/security_scan.py
```

测试只验证本地状态机、消息展开、保守分类、幂等和安全不变量，不会向飞书或 GitLab 发送消息。

## 安全边界

本项目默认禁止：自动合并、点击确认卡、force push、直接推送目标分支、删除用户工作、生产 DML、生产迁移和生产配置修改。详见 [`SECURITY.md`](SECURITY.md) 和两个 Skill 的安全门禁。

## 当前范围

当前版本提供 Codex Skill 编排和确定性 Python 助手。它不是常驻服务，也不直接托管飞书或 Multica 凭据。反馈在监听进程识别后立即输出；监听进程退出后到达的新消息，仍依赖 Codex Goal、自动化任务或其他调度器再次唤醒并从持久化游标恢复。即使发生中断，持久化状态和互斥锁也用于恢复原任务，而不是重新开始。

## License

Licensed under the [Apache License 2.0](LICENSE).
