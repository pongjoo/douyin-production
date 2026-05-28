#!/usr/bin/env python3
"""
Douyin outfit analysis script using Qwen3-VL-Flash.

Extracts structured JSON (8 fields: scene, character, outfit, lighting,
atmosphere, composition, photography, full_prompt) for color/style editing
followed by ComfyUI txt2img.

Usage:
  python3 scripts/analyze_prompt.py <dir> [--output analysis.json]
  python3 scripts/analyze_prompt.py img1.webp img2.webp -o result.json
"""

import base64, json, sys, urllib.request
from pathlib import Path

API_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODEL = "qwen3-vl-flash"
TEMP = 0.6
MAX_TOK = 1500

SYSTEM_PROMPT = """请以JSON格式分析这张图片，输出结构化的提示词信息。

图片分析要求：
1. 提取场景环境（室内/室外、背景、天气等）
2. 详细描述人物（年龄、性别、发型、表情、姿势、动作、视线方向、肢体状态）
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
- full_prompt: 350-650字，综合以上全部信息的中文提示词
- 所有值必须用中文
- 必须输出有效的JSON（可被json.loads解析）
- 不要把不同图片统一成通用的“半身自拍 / 站姿摆拍 / 杂志感”描述
- 必须把这张图特有的姿势、视线方向、机位高低、远近景别、人物在画面中的位置、前后景层次写清楚
- full_prompt 必须保留原图的构图差异、姿势差异和氛围差异，不要为了简洁而泛化
- 如果图片没有人物，要明确写“无人像/环境参考”，不要伪造人物"""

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
    """Read DASHSCOPE_API_KEY from ~/.hermes/.env"""
    k = read_env_key("DASHSCOPE_API_KEY")
    if not k:
        print("ERROR: DASHSCOPE_API_KEY not found", file=sys.stderr); sys.exit(1)
    return k


def analyze(api_key, img_path, timeout=60):
    """Analyze one image, return structured JSON dict."""
    with open(img_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")
    mime_type = MIME_BY_EXT.get(Path(img_path).suffix.lower(), "image/jpeg")
    uri = f"data:{mime_type};base64,{b64}"
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": uri}},
            {"type": "text", "text": SYSTEM_PROMPT}
        ]}],
        "temperature": TEMP, "max_tokens": MAX_TOK
    }
    req = urllib.request.Request(
        API_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    )
    print(f"  Uploading: {Path(img_path).name}", file=sys.stderr)
    resp = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    raw = strip_json_fence(resp["choices"][0]["message"]["content"])
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        debug_path = Path("single_raw_response.json")
        debug_path.write_text(raw, encoding="utf-8")
        raise RuntimeError(
            f"failed to parse model JSON: {e}; raw response saved to {debug_path}"
        ) from e


def collect(inputs):
    """Collect all image file paths from args (files/dirs)."""
    imgs = []
    for inp in inputs:
        p = Path(inp)
        if p.is_file() and p.suffix.lower() in (".jpg",".jpeg",".png",".webp",".bmp"):
            imgs.append(str(p.resolve()))
        elif p.is_dir():
            for ext in ("*.jpg","*.jpeg","*.png","*.webp","*.bmp"):
                imgs.extend(str(f) for f in sorted(p.glob(ext)))
    seen = set()
    return [x for x in imgs if not (x in seen or seen.add(x))]


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Analyze outfit images with Qwen3-VL-Flash")
    ap.add_argument("inputs", nargs="+", help="image path(s) or directory")
    ap.add_argument("-o", "--output", default="all_analysis.json")
    ap.add_argument("--timeout", type=int, default=60)
    args = ap.parse_args()

    images = collect(args.inputs)
    if not images:
        print("ERROR: no images found", file=sys.stderr); sys.exit(1)

    print(f"Total: {len(images)} images", file=sys.stderr)
    key = get_api_key()
    results = {"analysis_results": {}}

    for i, path in enumerate(images, 1):
        img_id = Path(path).stem
        print(f"[{i}/{len(images)}] {Path(path).name}", file=sys.stderr)
        try:
            data = analyze(key, path, args.timeout)
            results["analysis_results"][img_id] = data
            print(f"  OK: {data.get('full_prompt','')[:60]}...", file=sys.stderr)
        except Exception as e:
            print(f"  FAIL: {e}", file=sys.stderr)
            results["analysis_results"][img_id] = {"error": str(e)}

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\nSaved: {args.output}  ({len(results['analysis_results'])} images)", file=sys.stderr)

    # stdout summary for piping
    s = {k: {"full_prompt": v.get("full_prompt","")[:80]} for k, v in results["analysis_results"].items() if "full_prompt" in v}
    print(json.dumps(s, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
