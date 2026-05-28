# 飞书群聊调试配方

真实调试中验证有效的 API 直测脚本和排查清单。

## 快速检查清单

```bash
# 1. 验证 Bot token 可用
python3 -c "
import requests
data = {'app_id': 'cli_xxx', 'app_secret': 'xxx'}
r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal', json=data)
print('OK' if r.json().get('code') == 0 else 'FAIL')
"

# 2. 查 Bot open_id
r2 = requests.get('https://open.feishu.cn/open-apis/bot/v3/info',
    headers={'Authorization': f'Bearer {r.json()[\"tenant_access_token\"]}'})
print(r2.json())

# 3. 查聊天列表（看 Bot 在哪些群）
r3 = requests.get('https://open.feishu.cn/open-apis/im/v1/chats?page_size=50',
    headers={'Authorization': f'Bearer {r.json()[\"tenant_access_token\"]}'})
chats = r3.json()['data']['items']
for c in chats:
    print(f"  {c['name']}: chat_id={c['chat_id']}, bot_count={c.get('bot_count','?')}")

# 4. 查指定群详情（确认 bot_count > 0）
r4 = requests.get(f'https://open.feishu.cn/open-apis/im/v1/chats/{chat_id}',
    headers={'Authorization': f'Bearer {r.json()[\"tenant_access_token\"]}'})
info = r4.json()['data']
print(f"bot_count={info.get('bot_count')} user_count={info.get('user_count')} member_approval={info.get('membership_approval')}")
```

## 已知规律

| 现象 | 诊断 | 修复 |
|------|------|------|
| bot API 返回 bot_name: N/A | 飞书应用未添加「机器人」能力，或应用未发布 | 开放平台 → 应用功能 → 机器人 → 开启 → 发布 |
| bot_count=1 但群成员 API 查不到 Bot | ✅ **正常**。Bot 用 app_id 而非 open_id，`members?member_id_type=open_id` 查不到 | 无动作，不影响消息接收 |
| gateway 日志有 Lark connected 但无消息事件 | 权限或事件订阅变更后未重启 WebSocket | 重启网关 |
| 单聊正常、群@无响应 | 缺 `im:message:group_at_msg` 权限 或 未订阅 `im.message.receive_v1` 事件 | 开放平台添加权限+订阅事件 → 审批 → 重启网关 |
| chat_type: private 但 bot_count=1 | private 不代表单人，是飞书群聊的一种 chat_type | 正常，不影响 |
| gateway 无任何 [Feishu] INFO 日志（连连接日志都没有） | FEISHU_APP_ID/FEISHU_APP_SECRET 配置不对 | 检查 .env |
| `msg-frontier.feishu.cn` 日志显示以 `ws/v2?` 连接 | 使用 WebSocket 模式，不需要配置 webhook | 正常 |
| 群政策配置后仍被拒 | `_admit` DEBUG 日志输出 `group_policy_rejected` | config.yaml 中 `feishu.default_group_policy: open` |
| `hermes pairing approve` 报 "Code not found or expired" | CLI 和运行中网关的配对存储不同步 | 改用 `GATEWAY_ALLOW_ALL_USERS=true` 或重启网关后重新配对 |
| `channel_prompts` 在 Telegram 有效但在飞书无效 | **飞书适配器缺少 `resolve_channel_prompt()` 调用**。Telegram 适配器有这步，飞书没有，导致 channel_prompts 配置完全不生效 | 修改 `feishu.py` 的 `_process_inbound_message()` 中插入 `resolve_channel_prompt` 调用（见下方修复配方） |

## 不明显的排查线索

- `chat_type: '?'` 出现在 Python 打印中是因为飞书 API 返回了 `group` 但这不在简单映射表里。查看原始响应确认
- 成员 API `/im/v1/chats/{id}/members` 不返回 Bot（Bot 使用 app_id 类型），所以成员列表只有用户是**正常的**
- 单聊正常 = 权限基本没问题（token、app_id/secret、机器人能力），群聊问题定位在 `group_at_msg` 权限 + 事件订阅 + WS 重启这条链路

## `resolve_channel_prompt` 缺失修复配方

当 `channel_prompts` 配置在 Telegram 端正常工作但在飞书端完全不生效时，适配器代码缺少关键调用。

### 根因

Telegram 适配器 `telegram.py` 在 `_process_inbound_message()` 末尾（约行 5762）调用了：

```python
channel_prompt = resolve_channel_prompt(str(chat_id), str(from_user.id), "telegram", root_message_id)
```

将返回的 `channel_prompt` 赋给 `message_event.channel_prompt`。

飞书适配器 `feishu.py` 的对应方法 `_process_inbound_message()` 缺少这一调用，导致 `channel_prompts` 配置被完全忽略。

### 修复步骤

1. **打开 `feishu.py`**（位置：`~/.hermes/hermes-agent/gateway/platforms/feishu.py`）

2. **定位** `_process_inbound_message()` 方法，找到消息时间戳赋值之后、`asyncio.ensure_future` 之前的区域（约行 3080-3090）

3. **插入**以下代码块：

```python
                        message_event.timestamp = timestamp

                        # --- resolve_channel_prompt for Feishu ---
                        try:
                            from .base import resolve_channel_prompt as _resolve_cp
                            chat_id_str = str(chat_id) if chat_id else ""
                            sender_id_str = str(sender_id) if sender_id else ""
                            cp = _resolve_cp(
                                chat_id_str,
                                sender_id_str,
                                "feishu",
                                kwargs.get("root_message_id", ""),
                            )
                            if cp and not hasattr(message_event, "channel_prompt"):
                                message_event.channel_prompt = cp
                        except Exception as exc:
                            logger.debug(f"[Feishu] resolve_channel_prompt error: {exc}")
                        # --- end resolve_channel_prompt ---

                        asyncio.ensure_future(
```

4. **保存文件**，重启网关。

### config.yaml 配置示例

修复后，在 `config.yaml` 中添加飞书 channel_prompts（注意用群聊的 `oc_xxx` chat_id 而不是数字 user_id）：

```yaml
feishu:
  allow_bots: mentions
  default_group_policy: open
  channel_prompts:
    oc_959652a7b45ef956907107c83fd5930b: "当用户说'进入抖音生产模式'时，加载 douyin-production 技能。"
    oc_1d3aa7c3a7c079599f1123d59f8ef99e: "当用户说'进入抖音生产模式'时，加载 douyin-production 技能。"
```

chat_id 通过飞书 API `/im/v1/chats` 获取。

### 验证

修复后，在群中 @机器人 说"进入抖音生产模式"：
- ✅ 如果正常工作：机器人回复中的技能加载提示会出现
- ❌ 如果仍不工作：检查事件订阅（第 0 步）、群策略、是否真的 @了机器人
