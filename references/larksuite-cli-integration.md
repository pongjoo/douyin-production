# larksuite CLI 整合方案分析

来源: [larksuite/cli](https://github.com/larksuite/cli) — 飞书官方 CLI 工具
Star: 12.9k | 语言: Go | 许可证: MIT | 最近活跃: 今天（492 commits）

## 能干什么

覆盖 18 个飞书业务域，200+ 命令，26 个 AI Agent Skills：

| 业务域 | 具体能力 |
|--------|---------|
| Calendar 日历 | 创建/更新日程、查看 agenda、空闲查询、会议邀约、会议室查找、RSVP |
| Messenger 消息 | 发送/回复、群聊管理、消息搜索、下载媒体、表情回复 |
| Docs 文档 | 创建、读取、更新、搜索（Markdown 基础） |
| Drive 云盘 | 上传、下载、权限管理、评论 |
| Markdown 文档 | 创建、获取、patch、覆写 Drive 原生 .md 文件 |
| Base 多维表格 | 表/字段/记录/视图/仪表盘/工作流/表单/权限/数据聚合 |
| Sheets 电子表格 | 创建、读取、写入、追加、查找、导出 |
| Slides 幻灯片 | 创建/管理演示文稿、读内容、增删幻灯片 |
| Tasks 任务 | 创建/查询/更新/完成、清单/子任务/评论/提醒 |
| Wiki 知识库 | 空间/节点/文档管理 |
| Contact 通讯录 | 按姓名/邮箱/手机搜索用户、获取用户信息 |
| Mail 邮件 | 浏览/搜索/读/发/回复/转发、草稿管理、新邮件监听 |
| Meetings 会议 | 搜索会议记录、查询纪要 |
| Minutes 会议纪要 | 纪要元数据 & AI 产物（总结/待办/章节）、上传音视频创建纪要 |
| Attendance 考勤 | 查询打卡记录 |
| Approval 审批 | 查询/审批/驳回/转交/抄送 |
| OKR | 查询/创建/更新、关键结果管理 |
| Apps 应用 | 开发/部署 HTML 网页和应用 |
| Whiteboard 白板 | DSL 渲染 |

## 架构亮点

### 三层命令系统

```
Shortcuts (+, AI friendly) → API Commands (1:1 映射) → Raw API (任意端点)
```

Shortcuts 设计原则：
- 智能默认参数，减少 AI 幻觉
- 输出 JSON（结构化，方便 AI 解析）
- 支持 `--dry-run` 预览副作用操作
- 支持 `--format json|pretty|table|ndjson|csv`

### 身份模型

两种身份，所有命令通过 `--as user|bot` 切换：

| 身份 | 工作原理 | 能做什么 | 怎么做 |
|------|---------|---------|-------|
| user | `user_access_token`（OAuth） | 访问用户个人资源 | `auth login` 授权 scope |
| bot | `tenant_access_token`（appId+secret） | 应用级操作 | 自动，只需配置凭证 |

**关键约束**：bot 看不到用户个人资源（日历、云盘、文档）；user 需要 auth login 授权 scope。

### 安全设计

- 输入注入保护
- 终端输出净化
- OS keychain 凭据存储（非 .env）
- 默认开启安全保护：不修改默认设置
- AI Agent 操作风险警告（幻觉/注入/不可预测执行）

## 与 Hermes 现有飞书 Gateway 的关系

| 维度 | Hermes Feishu Gateway | lark-cli |
|------|----------------------|----------|
| 连接方式 | WebSocket 长连接 | CLI 每次调用独立 HTTP |
| 消息接收 | ✅ 实时推送 | ❌ 非实时（需轮询） |
| 消息发送 | ✅ 原生 | ✅ 也可 |
| 文档操作 | ❌ | ✅ |
| Base 操作 | ❌ | ✅ |
| 日历操作 | ❌ | ✅ |
| 身份 | Bot 身份（app） | Bot + User 双身份 |
| 依赖 | Python | Go 二进制（npm 分发） |

## 26 个 AI Agent Skills 列表

所有 skill 文件在 GitHub `skills/` 目录，每个是一个 SKILL.md：

### 业务域 Skills（可直接转换为 Hermes Skill）

| Skill 名称 | 用途 | 转 Hermes 难度 |
|-----------|------|---------------|
| `lark-shared` | 配置、认证、身份切换、权限处理（其他 skill 自动依赖） | 低 — 纯流程说明 |
| `lark-calendar` | 日程增删改查、agenda、free/busy、会议室 | 低 |
| `lark-im` | 消息收发、群聊管理、消息搜索、图片/文件下载 | 低 |
| `lark-doc` | 文档 CRUD（Markdown 格式） | 低 |
| `lark-drive` | 文件上传下载、权限管理、评论 | 低 |
| `lark-markdown` | Drive 原生 .md 文件操作 | 低 |
| `lark-sheets` | 电子表格读写追加导出 | 低 |
| `lark-slides` | 演示文稿管理 | 低 |
| `lark-base` | 多维表格（表/字段/记录/视图） | 低 |
| `lark-task` | 任务管理（含子任务/提醒/分配） | 低 |
| `lark-mail` | 邮件浏览搜索发送回复 | 低 |
| `lark-contact` | 用户搜索、联系人信息 | 低 |
| `lark-wiki` | 知识空间/节点/文档管理 | 低 |
| `lark-vc` | 会议记录搜索 | 低 |
| `lark-vc-agent` | 会议纪要（总结/待办/章节） | 低 |
| `lark-whiteboard` | 白板 DSL 渲染 | 中 |
| `lark-minutes` | 纪要元数据 & AI 产物 | 低 |
| `lark-openapi-explorer` | 探索底层 API | 低 |
| `lark-attendance` | 考勤打卡查询 | 低 |
| `lark-approval` | 审批操作 | 低 |
| `lark-okr` | OKR 管理 | 低 |
| `lark-apps` | 应用开发/部署 | 中 |

### 流程类 Skills

| Skill 名称 | 用途 | 说明 |
|-----------|------|------|
| `lark-event` | 实时事件订阅（WebSocket）、正则路由、Agent 友好格式 | 与 Hermes gateway 重叠 |
| `lark-skill-maker` | 自定义 Skill 创建框架 | 用于扩展更多 skill |
| `lark-workflow-meeting-summary` | 会议纪要聚合 & 结构化报告 | 工作流编排 |
| `lark-workflow-standup-report` | 站会总结 & 待办汇总 | 工作流编排 |

## 转换为 Hermes Skill 的要点

lark-cli 的 SKILL.md 是 OpenAI/Claude Agent Style，转换为 Hermes Skill 需要：

1. **改 frontmatter**：添加 `metadata.hermes` 块（tags, related_skills）
2. **适配 metadata 格式**：`requires.bins: ["lark-cli"]` 确保 tool 只在 lark-cli 安装后加载
3. **添加 cliHelp**：`metadata.hermes.cliHelp: "lark-cli <domain> --help"`
4. **保留引用**：lark-cli SKILL.md 中 `../../../lark-shared/SKILL.md` 的跨域引用需要重写为 Hermes 路径
5. **输出格式统一**：所有命令建议加 `--format json` 确保结构化输出

## 典型使用场景

### 场景 1：生产日志自动归档到飞书文档

```
每日生产完成后，将当日数据写入飞书文档：
lark-cli doc +create --title "抖音产出日报 $(date +%Y-%m-%d)" \
  --content "今日产出 N 张图，消耗成本 X 元"
```

### 场景 2：素材库存到多维表格

```
Base 中建一个「素材库」表，字段：素材ID、描述、ComfyUI参数、状态
每次生图后：
lark-cli base +record-create --table-id tbi_xxx \
  --fields '{"素材描述": "...", "提示词": "...", "状态": "待审核"}'
```

### 场景 3：排期管理

```
用飞书日历安排发布排期：
lark-cli calendar +event-create --summary "发布抖音图文 #1" \
  --start-time "2026-06-01T10:00:00" --duration 30
```

## 注意事项

- 首次使用需要 `config init` + `auth login`（OAuth 流程需要用户在浏览器完成）
- 认证信息存储在 OS keychain（macOS Keychain / Linux secret-tool），非明文
- `--as bot` 默认使用 appId+appSecret，无需用户交互
- `--as user` 需要 auth login 授权 scope，推荐 `--no-wait` 分步流程
- 输出统一加 `--format json` 方便 AI 解析
- 所有副作用操作都可以加 `--dry-run` 预览
