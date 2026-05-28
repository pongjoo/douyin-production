# 批量视觉分析成本优化

## 对比数据

| 指标 | 逐张模式 (analyze_prompt.py) | 批量模式 (analyze_batch.py) | 提升 |
|------|------|------|------|
| API 调用次数 | 5 次/轮 | **1 次/轮** | -80% |
| 耗时 (5张) | ~200s | **~32s** | 6.3x 更快 |
| 输入 token (prompt) | 5× 系统提示词 | 1× 系统提示词 | -80% |
| 输出 token | 5× 独立输出 | 1× 合并输出 | 略少 ~10% |

## 实际测试数据

测试环境：5 张 1000×1200 webp 图片，Qwen3-VL-Flash，国内 DashScope 端点。

- 逐张 5 次：平均 40s/次 × 5 = 200s
- 批量 1 次：32s（含上传 5 张 base64 图片）
- 响应大小：~4,700 chars（批量）vs ~2,000 chars/图 × 5 = ~10,000 chars（逐张）
- 字符节省主要来自：系统提示词只写一次，字段描述更紧凑

## 参数调优指南

### max_tokens 设置

| 批量大小 | 推荐 max_tokens | 字段完整性 |
|----------|----------------|-----------|
| 2 张 | 3000 | 全部完整 |
| 3 张 | 4000 | 全部完整 |
| 5 张 | 8000 | full_prompt 完整，末尾 1-2 张 character_or_object 可能截断 |

### 字段长度控制

批量模式 prompt 使用以下更紧凑的限制（比逐张模式收紧约 30%）：

```
scene_environment:     120字 (原200)
character_description: 120字 (原200)
character_or_object:   250字 (原300)  ← 最重要字段，可能截断
lighting_and_mood:     100字 (原150)
atmosphere_and_vibe:   100字 (原150)
composition_and_angle: 100字 (原150)
photography_reference:  50字 (原100)
full_prompt:          200-350字 (原300-500) ← 喂 ComfyUI 的字段，始终完整
```

如需长版本的 prompt（逐张模式），在 `analyze_prompt.py` 中仍是原来的宽松限制。

## 选型决策树

```
需要分析 N 张图
    ↓
N ≤ 3？
    ├── 是 → analyze_batch.py --max-images N （所有字段完整）
    └── 否
         ↓
        改色/改款场景？
        ├── 是 → analyze_batch.py --max-images 3 （分批跑，保证完整）
        └── 否 → analyze_batch.py --max-images 5 （一次跑完，更快更省）
```

## 技术细节

### 实现原理

批量模式将所有图片的 base64 数据 URI 拼入同一个 `messages[0].content` 数组：

```python
content = [{"type": "text", "text": batch_prompt}]
for path in img_paths:
    content.append({"type": "image_url", "image_url": {"url": data_uri}})
content.append({"type": "text", "text": "请严格输出 JSON 数组..."})
```

模型一次接收所有图片，输出一个 JSON 数组，第 i 个元素对应第 i 张图。

### Qwen3-VL-Flash 的多图能力

- 支持同一 message 中包含多个 `image_url` 条目
- 按顺序处理图片，索引对应关系稳定
- 对 5 张图以内的批量，图片理解质量与单图持平
- 超过 5 张建议分批（`--max-images` 参数）
