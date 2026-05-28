#!/usr/bin/env python3
"""
Batch visual analysis with Qwen3-VL-Flash.

Sends ALL images in ONE API call instead of N separate calls.
Expected savings: ~40-50% on vision API costs (one prompt overhead vs. N).

Usage:
  python3 scripts/analyze_batch.py <dir>
  python3 scripts/analyze_batch.py img1.webp img2.webp ... -o batch_analysis.json
"""

import base64, json, sys, urllib.request, time
from pathlib import Path

API_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODEL = "qwen3-vl-flash"
TEMP = 0.6
MAX_TOK = 8000  # 5 images × ~1600 tok each

BATCH_PROMPT = """你是图片分析专家。下面我会给你多张图片，请你对每一张图片进行独立的结构化分析。

对于每一张图片，严格按照以下JSON结构输出（所有字段用中文，要简洁精炼）：

{
  "image_id": "图片文件名",
  "scene_environment": "场景环境简要描述（120字以内）",
  "character_description": "人物基础描述（年龄/性别/发型/表情/姿势/视线方向，150字以内）",
  "character_or_object": "详细穿搭/配件描述（颜色/材质/款式/品牌元素/配饰，250字以内，最重要字段）",
  "lighting_and_mood": "光线和色调（100字以内）",
  "atmosphere_and_vibe": "氛围感和情绪（100字以内）",
  "composition_and_angle": "构图和拍摄角度（150字以内，必须写清楚景别/机位/人物位置/层次）",
  "photography_reference": "摄影参考类型（50字以内）",
  "full_prompt": "综合以上信息的中文txt2img提示词，包含全部要素用逗号分隔，不能泛化原图的姿势/构图/氛围（350-650字）"
}

现在我有 N 张图片（按文件顺序排列）。请输出一个 JSON 数组，数组长度为 N，每个元素是对应图片的分析结果。

具体要求：
- 输出格式：严格有效的 JSON 数组，可以被 json.loads() 解析
- 不要输出任何其他文字（markdown 代码块、注释都不需要）
- 每个元素中的 image_id 必须是图片的文件名（不含路径）
- 分析要详细深入，尤其是 character_or_object 和 full_prompt
- 不要把多张图统一写成相似的“自拍/站姿/杂志风”模板；每张图都要保留自己特有的姿势、视线、机位、景别和情绪
- 如果某张图没有人物，要明确写成“无人像/环境参考”，不要伪造人物"""

MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


def read_env_key(key_name):
    env = Path.home() / ".hermes" / ".env"
    if not env.exists():
        return ""
    for raw_line in env.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() != key_name:
            continue
        return value.strip().strip('"').strip("'")
    return ""


def strip_json_fence(raw_text):
    raw = raw_text.strip()
    if raw.startswith("```json"):
        raw = raw.split("```json", 1)[1]
        if "```" in raw:
            raw = raw.split("```", 1)[0]
    elif raw.startswith("```"):
        raw = raw.split("```", 1)[1]
        if "```" in raw:
            raw = raw.split("```", 1)[0]
    return raw.strip()


def get_api_key():
    k = read_env_key("DASHSCOPE_API_KEY")
    if not k:
        print("ERROR: DASHSCOPE_API_KEY not set", file=sys.stderr)
        sys.exit(1)
    return k


def analyze_batch(api_key, img_paths, timeout=120):
    """Send ALL images in a single API call. Returns list of dicts."""
    content = [
        {"type": "text", "text": BATCH_PROMPT}
    ]
    for path in img_paths:
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("utf-8")
        mime_type = MIME_BY_EXT.get(Path(path).suffix.lower(), "image/jpeg")
        uri = f"data:{mime_type};base64,{b64}"
        content.append({"type": "image_url", "image_url": {"url": uri}})

    # Add a reminder after the images
    n = len(img_paths)
    content.append({
        "type": "text",
        "text": (
            f"以上共 {n} 张图片。请严格输出一个包含 {n} 个元素的JSON数组，第i个元素对应第i张图片。"
            f"图片顺序与文件名如下：{', '.join(Path(p).name for p in img_paths)}。"
            "每个元素包含 image_id 字段（文件名）。不要输出任何其他文字。"
        )
    })

    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": content}],
        "temperature": TEMP,
        "max_tokens": MAX_TOK,
    }

    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )

    names = ", ".join(Path(p).name for p in img_paths)
    print(f"  Batch ({n} imgs): {names}", file=sys.stderr)
    t0 = time.time()
    resp_data = urllib.request.urlopen(req, timeout=timeout).read()
    elapsed = time.time() - t0
    resp = json.loads(resp_data)
    raw = resp["choices"][0]["message"]["content"]
    print(f"  Response received ({elapsed:.1f}s, {len(raw)} chars)", file=sys.stderr)

    # Try to parse JSON from response
    # First attempt: direct parse
    raw = strip_json_fence(raw)

    try:
        results = json.loads(raw)
        if isinstance(results, dict):
            # Single object returned — wrap in list
            results = [results]
        return results
    except json.JSONDecodeError as e:
        print(f"  WARN: Failed to parse response: {e}", file=sys.stderr)
        print(f"  Raw start: {raw[:300]}...", file=sys.stderr)
        # Save raw response for debugging
        with open("batch_raw_response.json", "w", encoding="utf-8") as f:
            f.write(raw)
        print(f"  Saved raw response to batch_raw_response.json for inspection", file=sys.stderr)
        return {"error": str(e), "raw": raw[:2000]}


def collect(inputs):
    imgs = []
    for inp in inputs:
        p = Path(inp)
        if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
            imgs.append(str(p.resolve()))
        elif p.is_dir():
            for ext in ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.bmp"):
                imgs.extend(str(f) for f in sorted(p.glob(ext)))
    seen = set()
    return [x for x in imgs if not (x in seen or seen.add(x))]


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Batch-analyze multiple images with Qwen3-VL-Flash in ONE call")
    ap.add_argument("inputs", nargs="+", help="image path(s) or directory")
    ap.add_argument("-o", "--output", default="batch_analysis.json")
    ap.add_argument("--timeout", type=int, default=120)
    ap.add_argument("--max-images", type=int, default=5,
                    help="Max images per batch (split if exceeded)")
    args = ap.parse_args()

    images = collect(args.inputs)
    if not images:
        print("ERROR: no images found", file=sys.stderr)
        sys.exit(1)

    print(f"Total: {len(images)} images", file=sys.stderr)
    key = get_api_key()

    # Split into batches if needed (Qwen3-VL handles ~5 images gracefully)
    batch_size = args.max_images
    all_results = []

    for batch_idx in range(0, len(images), batch_size):
        batch = images[batch_idx:batch_idx + batch_size]
        print(f"\nBatch {batch_idx // batch_size + 1}/{(len(images) - 1) // batch_size + 1} ({len(batch)} images)", file=sys.stderr)
        try:
            data = analyze_batch(key, batch, args.timeout)
            if isinstance(data, list):
                # Merge image_id into each result
                for item, path in zip(data, batch):
                    expected_stem = Path(path).stem
                    expected_name = Path(path).name
                    returned_id = str(item.get("image_id", "")).strip()
                    if returned_id not in {expected_stem, expected_name}:
                        item["image_id"] = expected_stem
                    else:
                        item["image_id"] = returned_id or expected_stem
                    all_results.append(item)
            else:
                all_results.append(data)
        except Exception as e:
            print(f"  FAIL: {e}", file=sys.stderr)
            for path in batch:
                all_results.append({"error": str(e), "image_id": Path(path).stem})

    # Build output in same format as original script
    results = {"analysis_results": {}}
    for item in all_results:
        if isinstance(item, dict) and "image_id" in item:
            img_id = item.pop("image_id")
            results["analysis_results"][img_id] = item

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\nSaved: {args.output}  ({len(results['analysis_results'])} images)", file=sys.stderr)

    # stdout summary
    s = {
        k: {"full_prompt": v.get("full_prompt", "")[:80]}
        for k, v in results["analysis_results"].items()
        if "full_prompt" in v
    }
    print(json.dumps(s, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
