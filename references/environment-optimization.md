# Hermes 环境优化（抖音生产工作流专用）

本文件记录了为抖音内容生产流程调优的 Hermes 全局配置。当使用 douyin-production 技能时，应确保这些配置已生效。

## 核心优化项

### 1. 审批模式 — `approvals.mode: smart`

每次手动点击"同意"会打断多步骤生产流程。推荐 `smart` 模式：

```bash
hermes config set approvals.mode smart
```

行为：辅助 LLM 自动判断命令风险，低风险命令（python3 脚本、curl 本地 ComfyUI、hermes send）直接放行，仅 `rm -rf`、`git reset --hard` 等真·破坏性操作才问用户。

### 2. 上下文压缩 — 为多步骤生产流程放宽

抖音生产流程是迭代式的（分析→改提示词→生图→发Telegram→用户反馈→修改→再生产）。每一步的中间结果都需要保留在上下文中。

| 参数 | 推荐值 | 默认值 | 作用 |
|------|--------|--------|------|
| `compression.threshold` | **0.7** | 0.5 | 用到 90K 才压缩（原 64K），多给工作流空间 |
| `compression.target_ratio` | **0.3** | 0.2 | 压缩到 30%（原 20%），保留更多任务上下文 |
| `compression.protect_last_n` | **15** | 20 | 减少保护条数，让压缩机自己判断 |

```bash
hermes config set compression.threshold 0.7
hermes config set compression.target_ratio 0.3
hermes config set compression.protect_last_n 15
```

DeepSeek V4 Flash 支持 128K 上下文且成本极低，放宽压缩不会显著增加开销。

### 3. 上下文长度 — `model.context_length`

对于 DeepSeek V4 Flash：

```bash
hermes config set model.context_length 131072
```

131072 = 128K tokens，匹配模型最大上下文。如果切换到其他模型（如本地 llama），需相应调整。

### 4. Telegram 频道提示词（channel_prompts）— 自动加载技能

当用户在 Telegram 提到特定短语时，自动注入系统提示词，触发技能加载：

```yaml
# config.yaml — telegram 段
telegram:
  reactions: false
  channel_prompts:
    7105468686: "你是一个抖音内容生产导演（Hermes），负责内容生产。当用户提到'进入抖音生产模式'、'抖音模式'或类似话语时，立即加载 douyin-production 技能。"
```

**⚠️ 配置陷阱 — 方式一（JSON 序列化）**：`hermes config set telegram.channel_prompts '{"key":"val"}'` 会把值存为 JSON 字符串而非 YAML dict。必须直接写 YAML 文件成 dict 格式，或改后用 Python 修正。修复后重启网关。

**⚠️ 配置陷阱 — 方式二（双引号嵌套）**：当 channel_prompts 值中包含 `"` 字符（如中文「"」）且使用双引号包裹时，YAML 解析器报错 `expected <block end>, but found '<scalar>'`。整个 YAML 文件仍然可以通过 `yaml.safe_load()` 验证（部分解析成功），但块级配置（如 `feishu.` 段）会回退到默认值。**修复后 YAML 验证通过但值被截断**的假象极难排查。必须用块标量 `|` 语法：

```yaml
telegram:
  channel_prompts:
    7105468686: |
      你是一个抖音内容生产导演（Hermes），负责内容生产。当用户说"进入抖音生产模式"时，立即加载 douyin-production 技能。
```

诊断命令（查看 YAML 解析后的实际值）：
```bash
python3 -c "
import yaml
with open('/home/administrator/.hermes/config.yaml') as f:
    c = yaml.safe_load(f)
feishu = c.get('feishu', {})
print('default_group_policy:', feishu.get('default_group_policy', 'NOT SET'))
print('channel_prompts:', feishu.get('channel_prompts', {}))
"
# 如果 default_group_policy 不是 open，说明 YAML 段被解析错误了
```

## 适用场景

这些配置特别适合：
- **多步骤自动化流水线**（分析→修改→生图→交付→迭代）
- **用户不在现场**（Telegram 网关模式，无法频繁确认）
- **重复性生产任务**（模式固定，不需要每次审批）

## 注意事项

- 配置修改后需要 `/reset`（CLI）或重启网关（Telegram）才能生效
- `approvals.mode: smart` 依赖辅助 LLM（auxiliary.vision/compression 等配置），如果辅助模型未配置会退化到 `manual`
- 如果切换到本地小模型（如 llama 7B），建议把 `model.context_length` 调小到 8192 或 16384
