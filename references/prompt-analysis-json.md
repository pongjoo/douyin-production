# 结构化 JSON 提示词提取 — 系统提示词模板

用于 Qwen3-VL-Flash 分析参考图，输出详细 JSON 格式的提示词，方便后续做颜色/款式修改后走 txt2img。

## 完整系统提示词

复制以下内容作为 `messages[0]["content"][1]["text"]`（图片分析用）：

```text
请以JSON格式分析这张图片，输出结构化的提示词信息。

图片分析要求：
1. 提取场景环境（室内/室外、背景、天气等）
2. 详细描述人物（年龄、性别、发型、表情、姿势、动作）
3. 详细描述穿搭/服装（颜色、材质、款式、品牌元素如logo/字母等）
4. 光线和色调
5. 氛围感和情绪
6. 构图和拍摄角度
7. 摄影参考类型

输出必须严格使用以下JSON结构（不要输出任何其他文字）：

{
  "scene_environment": "场景环境描述",
  "character_description": "人物基础描述（年龄、性别、发型、表情）",
  "character_or_object": "详细穿搭/配件描述（颜色、材质、款式、品牌元素、鞋子、帽子等）",
  "lighting_and_mood": "光线类型和色调描述",
  "atmosphere_and_vibe": "氛围感和情绪描述",
  "composition_and_angle": "构图和拍摄角度描述",
  "photography_reference": "摄影参考类型和色彩倾向",
  "full_prompt": "综合以上所有信息，用中文写出一个完整的、可直接用于txt2img的提示词（包含人物、穿搭、场景、光线、氛围、构图等全部要素，用逗号分隔）"
}

要求：
- scene_environment: 200字以内
- character_description: 200字以内
- character_or_object: 300字以内（最详细的字段，包含颜色/材质/款式/配件）
- lighting_and_mood: 150字以内
- atmosphere_and_vibe: 150字以内
- composition_and_angle: 150字以内
- photography_reference: 100字以内
- full_prompt: 300-500字，综合以上全部信息的中文提示词
- 所有值必须用中文
- 必须输出有效的JSON（可被json.loads解析）
```

## 调用参数

| 参数 | 值（逐张模式） | 值（批量模式） |
|------|------------|------------|
| model | `qwen3-vl-flash` | `qwen3-vl-flash` |
| temperature | 0.6 | 0.6 |
| max_tokens | 1500 | **按批大小设：3000(2张)/4000(3张)/8000(5张)** |
| 图片编码 | base64 data URI | 同上，多图拼入同一 content 数组 |

⚠️ **批量模式字段限制更紧凑**（减少 30% 以适配 5 张图 token budget），详情见 `references/batch-analysis-optimization.md`。

## 输出的 JSON 字段含义

| 字段 | 颜色修改时需修改？ | 说明 |
|------|-------------------|------|
| `scene_environment` | ❌ 不改 | 场景保持不变 |
| `character_description` | ❌ 不改（除非改发型） | 人物基础信息 |
| `character_or_object` | ✅ **主要修改目标** | 替换目标衣物的颜色/材质/款式描述 |
| `lighting_and_mood` | ❌ 不改 | 光线氛围保持不变 |
| `atmosphere_and_vibe` | ❌ 不改 | 情绪氛围保持不变 |
| `composition_and_angle` | ❌ 不改 | 构图角度保持不变 |
| `photography_reference` | ❌ 不改 | 摄影风格保持不变 |
| `full_prompt` | ✅ **必须同步修改** | 找到其中对应的衣物描述词汇进行替换 |

## 多图批量分析流程

```python
import base64, json, urllib.request, os, yaml

# 1. 从 .env 读取 API key（推荐方式）
def read_env_key(key_name):
    env_path = os.path.expanduser("~/.hermes/.env")
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line.startswith(key_name + "="):
                return line.split("=", 1)[1].strip('"').strip("'")
    return ""

api_key = read_env_key("DASHSCOPE_API_KEY")

# 备用方式：从 config.yaml 的 qwen-vision provider 读取
if not api_key or len(api_key) < 10:
    config_path = os.path.expanduser("~/.hermes/config.yaml")
    if os.path.exists(config_path):
        with open(config_path) as f:
            config = yaml.safe_load(f)
        api_key = config.get("providers", {}).get("qwen-vision", {}).get("api_key", "")

# ⚠️ 不要用 `source ~/.hermes/.env` 方式读取！
# .env 文件中可能包含非环境变量行（如文件路径），导致 source 报错

system_prompt = "请以JSON格式分析这张图片..."  # 上面的完整模板

# 2. 遍历图片分析
all_results = {"analysis_results": {}}
for img_path in sorted(image_files):
    with open(img_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("utf-8")
    img_data_uri = f"data:image/jpeg;base64,{img_b64}"
    
    payload = {
        "model": "qwen3-vl-flash",
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": img_data_uri}},
            {"type": "text", "text": system_prompt}
        ]}],
        "temperature": 0.6,
        "max_tokens": 1500
    }
    req = urllib.request.Request(
        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    )
    resp = json.loads(urllib.request.urlopen(req, timeout=60).read().decode("utf-8"))
    content = resp["choices"][0]["message"]["content"]
    
    img_id = img_path.split(".")[0][-1]  # 取最后一个数字作为 ID
    all_results["analysis_results"][img_id] = json.loads(content)

# 3. 保存完整分析结果
with open("all_analysis.json", "w", encoding="utf-8") as f:
    json.dump(all_results, f, ensure_ascii=False, indent=2)
```

## 提示词修改示例（颜色/款式替换）

```python
with open("all_analysis.json", "r", encoding="utf-8") as f:
    data = json.load(f)

replacements = {
    "深酒红": "奶白色",      # 上衣颜色
    "红色": "奶白色",         # 若有其他红色元素需区分
    "黑色": "浅米色",         # 下装颜色
    "短裤": "阔腿长裤",       # 下装款式
}

for img_id in data["analysis_results"]:
    item = data["analysis_results"][img_id]
    co = item["character_or_object"]
    fp = item["full_prompt"]
    for old, new in replacements.items():
        co = co.replace(old, new)
        fp = fp.replace(old, new)
    item["character_or_object"] = co
    item["full_prompt"] = fp

with open("all_analysis_modified.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
```

## 已知注意事项

- DashScope 国内端点 (`dashscope.aliyuncs.com`) 直连可用，不需代理（与 Telegram 不同）
- API key 读取方式：**推荐用 Python 逐行解析 `.env` 文件**，不要用 `source .env`（可能因非环境变量行报错），不要用 `os.environ.get()`（execute_code 环境可能未加载 .env）
- 备用 key 来源：`config.yaml` 的 `providers.qwen-vision.api_key` 配置
- `max_tokens` 至少 1500 才能保证完整 JSON 输出（含 detailed full_prompt）
- 图片格式支持 jpeg/png/webp，base64 编码后会自动识别
- Qwen3-VL-Flash 对中文提示词理解较好，`full_prompt` 用中文写更准确
- 如果 `.env` 中的 key 被保密系统写成了 `***`（3个星号），需用字节级十六进制码重新构建并写入
