#!/usr/bin/env python3
"""
End-to-end Douyin production pipeline.

Goals:
- Route note/gallery posts directly to image extraction.
- Keep video handling as a separate path with download validation.
- Reuse existing Qwen3-VL analysis scripts and ComfyUI workflow runner.
- Write manifests at every stage for replay/debugging.

This script does NOT modify secrets or bot/provider configuration.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path


DEFAULT_COMFY_HOST = "http://192.168.1.136:7188"
DEFAULT_WORKFLOW = "/mnt/g/comfyui/comfyui api/api-01-zimage.json"
DEFAULT_RUNNER = "~/.hermes/skills/creative/comfyui/scripts/run_workflow.py"
DEFAULT_TMP_ROOT = "~/.hermes/tmp"
DEFAULT_XHS_REPO_ROOT = "~/.hermes/cache/XHS-Downloader"
DEFAULT_XHS_BRANCH = "develop"
DEFAULT_BATCH_SIZE = 3
DEFAULT_VIDEO_FRAMES = 4
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.douyin.com/",
}

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".webm"}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def extract_first_url(text: str) -> str:
    match = re.search(r"https?://[^\s]+", text)
    if not match:
        raise ValueError("no URL found in input text")
    url = match.group(0)
    if url.startswith("http://xhslink.com/"):
        return "https://" + url[len("http://"):]
    if url.startswith("http://www.xiaohongshu.com/"):
        return "https://" + url[len("http://"):]
    if url.startswith("http://xiaohongshu.com/"):
        return "https://" + url[len("http://"):]
    if url.startswith("http://rednote.com/"):
        return "https://" + url[len("http://"):]
    return url


def slugify(text: str, fallback: str = "douyin") -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", text).strip("-").lower()
    return clean or fallback


def is_xiaohongshu_url(url: str) -> bool:
    lowered = (url or "").lower()
    return any(
        marker in lowered
        for marker in (
            "xiaohongshu.com",
            "xhslink.com",
            "rednote.com",
        )
    )


def fetch_url(url: str) -> tuple[str, str]:
    req = urllib.request.Request(url, headers=REQUEST_HEADERS)
    with urllib.request.urlopen(req, timeout=45) as resp:
        html = resp.read().decode("utf-8", errors="replace")
        return resp.geturl(), html


def extract_json_blob(text: str, marker: str) -> str:
    idx = text.find(marker)
    if idx < 0:
        raise ValueError(f"marker not found: {marker}")
    start = text.find("{", idx)
    if start < 0:
        raise ValueError(f"no object after marker: {marker}")

    depth = 0
    in_string = False
    escape = False
    for pos in range(start, len(text)):
        ch = text[pos]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:pos + 1]
    raise ValueError(f"unterminated JSON after marker: {marker}")


def load_router_data(html: str) -> dict:
    last_error = None
    for marker in ("window._ROUTER_DATA =", "window.__ROUTER_DATA__ ="):
        try:
            return json.loads(extract_json_blob(html, marker))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    raise RuntimeError(f"failed to parse router data: {last_error}")


def iter_dicts(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from iter_dicts(value)
    elif isinstance(node, list):
        for value in node:
            yield from iter_dicts(value)


def find_aweme_detail(router_data: dict) -> dict:
    for candidate in iter_dicts(router_data):
        if not isinstance(candidate, dict):
            continue
        if "aweme_type" in candidate and ("images" in candidate or "video" in candidate):
            return candidate
        detail = candidate.get("aweme_detail")
        if isinstance(detail, dict) and ("images" in detail or "video" in detail):
            return detail
    raise RuntimeError("aweme detail not found in router data")


def choose_best_image_url(urls: list[str]) -> str:
    def score(url: str) -> tuple[int, int]:
        return (
            int("tplv-dy-lqen-new" in url) + int("q80" in url) + int(".jpeg" in url),
            len(url),
        )

    return sorted(urls, key=score, reverse=True)[0]


def guess_image_ext(url: str, content_type: str) -> str:
    lowered = url.lower()
    for suffix in IMAGE_SUFFIXES:
        if suffix in lowered:
            return suffix
    if "png" in content_type.lower():
        return ".png"
    if "webp" in content_type.lower():
        return ".webp"
    if "bmp" in content_type.lower():
        return ".bmp"
    return ".jpeg"


def _iter_url_candidates(item) -> list[str]:
    if isinstance(item, str):
        return [item]
    if isinstance(item, dict):
        candidates = []
        for key in ("url", "src", "originalSrc", "original_url", "displaySrc", "image"):
            value = item.get(key)
            if isinstance(value, str):
                candidates.append(value)
        return candidates
    return []


def load_image_url_entries(path: Path) -> list[str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        if isinstance(raw.get("images"), list):
            raw = raw["images"]
        else:
            raw = [raw]
    if not isinstance(raw, list):
        raise RuntimeError("image urls file must contain a JSON list or an object with an images list")

    urls = []
    seen = set()
    for item in raw:
        for candidate in _iter_url_candidates(item):
            candidate = candidate.strip()
            if not candidate.startswith("http"):
                continue
            if "douyinpic" not in candidate and "tos-cn-i-" not in candidate:
                continue
            if candidate in seen:
                continue
            seen.add(candidate)
            urls.append(candidate)
            break
    if not urls:
        raise RuntimeError(f"no usable image URLs found in {path}")
    return urls


def download_binary(url: str, path: Path) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=REQUEST_HEADERS)
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = resp.read()
        content_type = resp.headers.get("Content-Type", "")
    path.write_bytes(data)
    return len(data), content_type


def extract_note_images(detail: dict, refs_dir: Path) -> list[dict]:
    images = detail.get("images") or []
    if not images:
        raise RuntimeError("note/gallery post has no images")

    manifest = []
    for idx, image in enumerate(images, start=1):
        url_list = image.get("url_list") or []
        if not url_list:
            raise RuntimeError(f"image {idx} missing url_list")
        chosen_url = choose_best_image_url(url_list)
        temp_path = refs_dir / f"ref_{idx:02d}"
        size_bytes, content_type = download_binary(chosen_url, temp_path)
        if size_bytes <= 0:
            raise RuntimeError(f"downloaded empty image for ref_{idx:02d}")
        suffix = guess_image_ext(chosen_url, content_type)
        final_path = temp_path.with_suffix(suffix)
        temp_path.rename(final_path)
        manifest.append(
            {
                "index": idx,
                "path": str(final_path),
                "bytes": size_bytes,
                "url": chosen_url,
                "content_type": content_type,
            }
        )
    return manifest


def extract_images_from_urls(image_urls: list[str], refs_dir: Path) -> list[dict]:
    manifest = []
    for idx, image_url in enumerate(image_urls, start=1):
        temp_path = refs_dir / f"ref_{idx:02d}"
        size_bytes, content_type = download_binary(image_url, temp_path)
        if size_bytes <= 0:
            raise RuntimeError(f"downloaded empty image for ref_{idx:02d}")
        suffix = guess_image_ext(image_url, content_type)
        final_path = temp_path.with_suffix(suffix)
        temp_path.rename(final_path)
        manifest.append(
            {
                "index": idx,
                "path": str(final_path),
                "bytes": size_bytes,
                "url": image_url,
                "content_type": content_type,
            }
        )
    return manifest


def resolve_uv_binary() -> str | None:
    uv_path = shutil.which("uv")
    if uv_path:
        return uv_path
    candidate = Path.home() / ".local" / "bin" / "uv"
    if candidate.exists():
        return str(candidate)
    return None


def ensure_xhs_downloader(repo_root: Path) -> Path:
    if not repo_root.exists():
        ensure_dir(repo_root.parent)
        run_subprocess(
            [
                "git",
                "clone",
                "-b",
                DEFAULT_XHS_BRANCH,
                "https://github.com/JoeanAmier/XHS-Downloader.git",
                str(repo_root),
            ]
        )

    python_bin = repo_root / ".venv" / "bin" / "python"
    if not python_bin.exists():
        uv_bin = resolve_uv_binary()
        if uv_bin:
            run_subprocess([uv_bin, "venv"], cwd=repo_root)
            run_subprocess([uv_bin, "sync"], cwd=repo_root)
        else:
            run_subprocess(["python3", "-m", "venv", ".venv"], cwd=repo_root)
            pip_bin = repo_root / ".venv" / "bin" / "pip"
            run_subprocess([str(pip_bin), "install", "--upgrade", "pip"], cwd=repo_root)
            run_subprocess([str(pip_bin), "install", "-r", "requirements.txt"], cwd=repo_root)

    if not python_bin.exists():
        raise RuntimeError(f"XHS-Downloader virtualenv missing after setup: {python_bin}")
    return python_bin


def collect_xhs_downloaded_files(download_dir: Path) -> tuple[list[Path], list[Path]]:
    image_files = []
    for ext in sorted(IMAGE_SUFFIXES):
        image_files.extend(sorted(download_dir.rglob(f"*{ext}")))

    video_files = []
    for ext in sorted(VIDEO_SUFFIXES):
        video_files.extend(sorted(download_dir.rglob(f"*{ext}")))

    valid_images = [path for path in image_files if path.is_file() and path.stat().st_size > 0]
    valid_videos = [path for path in video_files if path.is_file() and path.stat().st_size > 0]
    return valid_images, valid_videos


def copy_reference_files(source_files: list[Path], refs_dir: Path, prefix: str) -> list[dict]:
    manifest = []
    for idx, src in enumerate(source_files, start=1):
        dst = refs_dir / f"{prefix}_{idx:02d}{src.suffix.lower()}"
        dst.write_bytes(src.read_bytes())
        manifest.append(
            {
                "index": idx,
                "path": str(dst),
                "source_path": str(src),
                "bytes": dst.stat().st_size,
            }
        )
    return manifest


def extract_xiaohongshu_content(
    source_url: str,
    source_text: str,
    run_root: Path,
    refs_dir: Path,
    video_frames: int,
    xhs_repo_root: Path,
) -> tuple[str, dict, dict]:
    python_bin = ensure_xhs_downloader(xhs_repo_root)
    xhs_work_root = ensure_dir(run_root / "xhs-volume")
    xhs_download_dir = ensure_dir(xhs_work_root / "Download")
    bridge_script = run_root / "_xhs_bridge.py"
    bridge_script.write_text(
        "\n".join(
            [
                "import asyncio",
                "import sys",
                "from pathlib import Path",
                "",
                f"PROJECT_DIR = Path({str(xhs_repo_root)!r})",
                "sys.path.insert(0, str(PROJECT_DIR))",
                "from source import XHS, Settings",
                "",
                "async def main(url: str, work_path: str) -> None:",
                "    settings = Settings()",
                "    params = settings.run()",
                "    params['script_server'] = False",
                "    params['folder_mode'] = True",
                "    params['record_data'] = False",
                "    params['work_path'] = work_path",
                "    settings.update(params)",
                "    async with XHS(**params) as xhs:",
                "        await xhs.extract_cli(url, download=True)",
                "",
                "if __name__ == '__main__':",
                "    asyncio.run(main(sys.argv[1], sys.argv[2]))",
            ]
        ),
        encoding="utf-8",
    )
    run_subprocess(
        [str(python_bin), str(bridge_script), source_url, str(xhs_work_root)],
        cwd=run_root,
    )

    image_files, video_files = collect_xhs_downloaded_files(xhs_download_dir)
    extraction_meta = {
        "platform": "xiaohongshu",
        "mode": "xhs_downloader",
        "xhs_repo_root": str(xhs_repo_root),
        "work_path": str(xhs_work_root),
        "download_dir": str(xhs_download_dir),
    }

    if image_files:
        refs_manifest = copy_reference_files(image_files, refs_dir, "ref")
        return (
            "xhs_note",
            {
                "input_text": source_text,
                "source_url": source_url,
                "platform": "xiaohongshu",
            },
            {
                **extraction_meta,
                "content_type": "xhs_note",
                "downloaded_images": len(image_files),
                "refs_manifest": refs_manifest,
            },
        )

    if video_files:
        video_path = max(video_files, key=lambda path: path.stat().st_size)
        refs_manifest = extract_video_frames(video_path, refs_dir, video_frames)
        return (
            "xhs_video",
            {
                "input_text": source_text,
                "source_url": source_url,
                "platform": "xiaohongshu",
            },
            {
                **extraction_meta,
                "content_type": "xhs_video",
                "video": {
                    "path": str(video_path),
                    "bytes": video_path.stat().st_size,
                },
                "refs_manifest": refs_manifest,
            },
        )

    raise RuntimeError(f"XHS-Downloader completed but no usable media files were found in {xhs_download_dir}")


def choose_video_url(detail: dict) -> str:
    video = detail.get("video") or {}
    candidate_paths = [
        ["play_addr", "url_list"],
        ["play_api", "url_list"],
        ["bit_rate", 0, "play_addr", "url_list"],
    ]
    for path in candidate_paths:
        cur = video
        ok = True
        for part in path:
            if isinstance(part, int):
                if not isinstance(cur, list) or len(cur) <= part:
                    ok = False
                    break
                cur = cur[part]
            else:
                if not isinstance(cur, dict) or part not in cur:
                    ok = False
                    break
                cur = cur[part]
        if ok and isinstance(cur, list) and cur:
            return cur[0]
    raise RuntimeError("video play URL not found in router data")


def ffprobe_duration(video_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return float(out)


def extract_video_frames(video_path: Path, refs_dir: Path, frame_count: int) -> list[dict]:
    duration = max(ffprobe_duration(video_path), 1.0)
    positions = []
    for idx in range(frame_count):
        ratio = (idx + 1) / (frame_count + 1)
        positions.append(max(0.3, min(duration - 0.3, duration * ratio)))

    manifest = []
    for idx, position in enumerate(positions, start=1):
        out_path = refs_dir / f"frame_{idx:02d}.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{position:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(out_path),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not out_path.exists() or out_path.stat().st_size <= 0:
            raise RuntimeError(f"failed to extract frame {idx}")
        manifest.append(
            {
                "index": idx,
                "path": str(out_path),
                "bytes": out_path.stat().st_size,
                "position_sec": round(position, 3),
            }
        )
    return manifest


def collect_reference_files(refs_dir: Path) -> list[Path]:
    files = []
    for ext in sorted(IMAGE_SUFFIXES):
        files.extend(sorted(refs_dir.glob(f"*{ext}")))
    return [path for path in files if path.is_file() and path.stat().st_size > 0]


def run_subprocess(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    log("CMD: " + " ".join(cmd))
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, text=True, capture_output=True, check=True)


def normalize_analysis_keys(analysis: dict, image_paths: list[Path]) -> dict:
    if not analysis:
        return {}

    expected = [path.stem for path in image_paths]
    if set(expected).issubset(set(analysis.keys())):
        return analysis

    normalized = {}
    ordered_items = list(analysis.items())
    for idx, path in enumerate(image_paths):
        key_candidates = [
            path.stem,
            path.name,
            f"{idx + 1}.jpg",
            f"{idx + 1}.jpeg",
            f"{idx + 1}.png",
            f"{idx + 1}.webp",
            f"{idx + 1}",
        ]
        selected = None
        for key in key_candidates:
            if key in analysis:
                selected = analysis[key]
                break
        if selected is None and idx < len(ordered_items):
            selected = ordered_items[idx][1]
        if selected is not None:
            normalized[path.stem] = selected
    return normalized or analysis


def analyze_with_fallback(
    script_dir: Path,
    image_paths: list[Path],
    out_dir: Path,
    batch_size: int,
) -> tuple[dict, list[dict]]:
    batch_output = out_dir / "batch_analysis.json"
    batch_cmd = [
        "python3",
        str(script_dir / "analyze_batch.py"),
        *[str(path) for path in image_paths],
        "--max-images",
        str(batch_size),
        "-o",
        str(batch_output),
    ]
    batch_proc = run_subprocess(batch_cmd, cwd=out_dir)
    (out_dir / "batch_analysis.stderr.log").write_text(batch_proc.stderr, encoding="utf-8")
    (out_dir / "batch_analysis.stdout.log").write_text(batch_proc.stdout, encoding="utf-8")
    results = json.loads(batch_output.read_text(encoding="utf-8"))
    analysis = normalize_analysis_keys(dict(results.get("analysis_results") or {}), image_paths)

    repaired = []
    for image_path in image_paths:
        image_id = image_path.stem
        item = analysis.get(image_id) or {}
        needs_repair = (
            not isinstance(item, dict)
            or "error" in item
            or not item.get("full_prompt")
        )
        if not needs_repair:
            continue
        single_output = out_dir / f"single_{image_id}.json"
        single_cmd = [
            "python3",
            str(script_dir / "analyze_prompt.py"),
            str(image_path),
            "-o",
            str(single_output),
        ]
        proc = run_subprocess(single_cmd, cwd=out_dir)
        (out_dir / f"single_{image_id}.stderr.log").write_text(proc.stderr, encoding="utf-8")
        (out_dir / f"single_{image_id}.stdout.log").write_text(proc.stdout, encoding="utf-8")
        single_data = json.loads(single_output.read_text(encoding="utf-8"))
        single_result = (single_data.get("analysis_results") or {}).get(image_id) or {}
        analysis[image_id] = single_result
        repaired.append({"image_id": image_id, "reason": "missing full_prompt or batch error"})

    return {"analysis_results": analysis}, repaired


def _clean_text(value: object) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip(" ,，\n\t")


def is_environment_only(item: dict) -> bool:
    blob = " ".join(
        _clean_text(item.get(key))
        for key in ("character_description", "character_or_object", "full_prompt")
    )
    if not blob:
        return False
    markers = (
        "无人物",
        "无人像",
        "纯自然景观",
        "自然景观",
        "无具体人物",
        "环境参考",
        "聚焦于光影",
    )
    return any(marker in blob for marker in markers)


def compose_generation_prompt(item: dict) -> str:
    base_prompt = _clean_text(item.get("full_prompt"))
    character = _clean_text(item.get("character_description"))
    clothing = _clean_text(item.get("character_or_object"))
    scene = _clean_text(item.get("scene_environment"))
    lighting = _clean_text(item.get("lighting_and_mood"))
    vibe = _clean_text(item.get("atmosphere_and_vibe"))
    composition = _clean_text(item.get("composition_and_angle"))
    photo_ref = _clean_text(item.get("photography_reference"))

    parts = []
    if base_prompt:
        parts.append(base_prompt)
    if character:
        parts.append(f"人物与姿态重点：{character}")
    if clothing:
        parts.append(f"穿搭与道具重点：{clothing}")
    if scene:
        parts.append(f"场景重点：{scene}")
    if lighting or vibe:
        parts.append(f"光线与氛围重点：{', '.join(x for x in (lighting, vibe) if x)}")
    if composition:
        parts.append(f"构图与机位重点：{composition}")
    if photo_ref:
        parts.append(f"摄影风格参考：{photo_ref}")
    parts.append(
        "严格保留这张参考图独有的姿势、视线方向、取景距离、镜头高低、人物在画面中的位置、前后景层次和情绪，不要泛化成通用自拍、通用站姿或统一杂志风。"
    )
    parts.append("真实写实，人物比例自然，服装纹理清晰，场景关系准确，高清细节，8k。")
    return "，".join(part for part in parts if part)


def build_workflow_args(
    analysis_results: dict,
    workflow_args_dir: Path,
    prefix_base: str,
) -> list[dict]:
    manifest = []
    ordered_items = sorted(analysis_results.items())
    for image_id, item in ordered_items:
        if is_environment_only(item or {}):
            continue
        prompt = compose_generation_prompt(item or {})
        if not prompt:
            raise RuntimeError(f"analysis result missing full_prompt for {image_id}")
        idx = len(manifest) + 1
        args_data = {
            "prompt": prompt,
            "seed": -1,
            "filename_prefix": f"zimage/{prefix_base}_{idx:02d}",
        }
        args_path = workflow_args_dir / f"args_{idx:02d}.json"
        write_json(args_path, args_data)
        manifest.append(
            {
                "index": idx,
                "image_id": image_id,
                "args": str(args_path),
                "prompt_preview": prompt[:240],
                "source_full_prompt_preview": _clean_text((item or {}).get("full_prompt"))[:240],
            }
        )
    if not manifest:
        raise RuntimeError("no usable portrait references remained after filtering environment-only images")
    return manifest


def list_relative_files(root: Path) -> set[str]:
    if not root.exists():
        return set()
    return {
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file()
    }


def run_comfy_jobs(
    workflow_manifest: list[dict],
    workflow_path: str,
    comfy_host: str,
    runner_path: str,
    output_dir: Path,
) -> list[dict]:
    results = []
    before = list_relative_files(output_dir)
    for item in workflow_manifest:
        args_path = item["args"]
        args_data = json.loads(Path(args_path).read_text(encoding="utf-8"))
        cmd = [
            "python3",
            os.path.expanduser(runner_path),
            "--workflow",
            workflow_path,
            "--host",
            comfy_host,
            "--args",
            json.dumps(args_data, ensure_ascii=False),
            "--output-dir",
            str(output_dir),
            "--ws",
        ]
        started_at = time.time()
        proc = run_subprocess(cmd)
        elapsed = round(time.time() - started_at, 2)
        (output_dir / f"run_{item['index']:02d}.stderr.log").write_text(proc.stderr, encoding="utf-8")
        (output_dir / f"run_{item['index']:02d}.stdout.log").write_text(proc.stdout, encoding="utf-8")
        after = list_relative_files(output_dir)
        new_files = sorted(after - before)
        before = after
        image_files = [name for name in new_files if name.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]
        if not image_files:
            raise RuntimeError(f"ComfyUI run {item['index']} produced no image file")
        results.append(
            {
                "index": item["index"],
                "image_id": item["image_id"],
                "elapsed_sec": elapsed,
                "outputs": image_files,
            }
        )
    return results


def pipeline(args: argparse.Namespace) -> Path:
    script_dir = Path(__file__).resolve().parent
    source_text = args.source
    started = time.time()

    run_label = time.strftime("douyin-run-%Y%m%d-%H%M%S")
    run_root = ensure_dir(Path(os.path.expanduser(args.run_root)) / run_label)
    refs_dir = ensure_dir(run_root / "refs")
    download_dir = ensure_dir(run_root / "download")
    workflow_args_dir = ensure_dir(run_root / "workflow_args")
    comfy_out_dir = ensure_dir(run_root / "comfy-out")

    detail = {}
    if args.refs_dir:
        provided_refs = Path(os.path.expanduser(args.refs_dir)).resolve()
        if not provided_refs.exists():
            raise RuntimeError(f"refs dir not found: {provided_refs}")
        copied = []
        for idx, src in enumerate(collect_reference_files(provided_refs), start=1):
            dst = refs_dir / f"ref_{idx:02d}{src.suffix.lower()}"
            dst.write_bytes(src.read_bytes())
            copied.append(
                {
                    "index": idx,
                    "path": str(dst),
                    "source_path": str(src),
                    "bytes": dst.stat().st_size,
                }
            )
        if not copied:
            raise RuntimeError(f"no images found in refs dir: {provided_refs}")
        content_type = "provided_refs"
        source_meta = {
            "input_text": source_text,
            "refs_dir": str(provided_refs),
            "aweme_id": None,
            "desc": "",
            "aweme_type": None,
        }
        write_json(run_root / "source.json", source_meta)
        write_json(refs_dir / "manifest.json", copied)
        write_json(
            run_root / "extraction.json",
            {
                "content_type": content_type,
                "mode": "refs_dir",
                "source_refs_dir": str(provided_refs),
            },
        )
    elif args.image_urls_file:
        image_urls_path = Path(os.path.expanduser(args.image_urls_file)).resolve()
        if not image_urls_path.exists():
            raise RuntimeError(f"image urls file not found: {image_urls_path}")
        image_urls = load_image_url_entries(image_urls_path)
        refs_manifest = extract_images_from_urls(image_urls, refs_dir)
        content_type = "browser_image_urls"
        source_meta = {
            "input_text": source_text,
            "image_urls_file": str(image_urls_path),
            "aweme_id": None,
            "desc": "",
            "aweme_type": None,
        }
        write_json(run_root / "source.json", source_meta)
        write_json(refs_dir / "manifest.json", refs_manifest)
        write_json(
            run_root / "extraction.json",
            {
                "content_type": content_type,
                "mode": "image_urls_file",
                "image_urls_file": str(image_urls_path),
                "image_count": len(image_urls),
            },
        )
    else:
        source_url = extract_first_url(source_text)
        if is_xiaohongshu_url(source_url):
            log("Detected Xiaohongshu link; delegating extraction to XHS-Downloader")
            content_type, source_meta, extraction_meta = extract_xiaohongshu_content(
                source_url=source_url,
                source_text=source_text,
                run_root=run_root,
                refs_dir=refs_dir,
                video_frames=args.video_frames,
                xhs_repo_root=Path(os.path.expanduser(args.xhs_repo_root)).resolve(),
            )
            write_json(run_root / "source.json", source_meta)
            refs_manifest = extraction_meta.pop("refs_manifest")
        else:
            final_url, html = fetch_url(source_url)
            router_data = load_router_data(html)
            detail = find_aweme_detail(router_data)

            description = detail.get("desc") or detail.get("preview_title") or ""
            source_meta = {
                "input_text": source_text,
                "source_url": source_url,
                "final_url": final_url,
                "aweme_id": detail.get("aweme_id"),
                "desc": description,
                "aweme_type": detail.get("aweme_type"),
            }
            write_json(run_root / "source.json", source_meta)
            (run_root / "page.html").write_text(html, encoding="utf-8")
            write_json(run_root / "router_data.json", router_data)

            has_images = bool(detail.get("images"))
            content_type = "note" if "/note/" in final_url or has_images else "video"
            extraction_meta = {"content_type": content_type, "platform": "douyin"}

            if content_type == "note":
                log("Detected note/gallery post; extracting original images")
                refs_manifest = extract_note_images(detail, refs_dir)
            else:
                log("Detected video post; downloading video and extracting frames")
                video_url = choose_video_url(detail)
                parsed = urllib.parse.urlparse(final_url)
                aweme_hint = detail.get("aweme_id") or Path(parsed.path).stem or "video"
                video_path = download_dir / f"{slugify(str(aweme_hint))}.mp4"
                size_bytes, content_type_header = download_binary(video_url, video_path)
                if size_bytes <= 0:
                    raise RuntimeError("downloaded video file is empty")
                extraction_meta["video"] = {
                    "url": video_url,
                    "path": str(video_path),
                    "bytes": size_bytes,
                    "content_type": content_type_header,
                }
                refs_manifest = extract_video_frames(video_path, refs_dir, args.video_frames)

        write_json(refs_dir / "manifest.json", refs_manifest)
        write_json(run_root / "extraction.json", extraction_meta)

    ref_files = collect_reference_files(refs_dir)
    if not ref_files:
        raise RuntimeError("no reference images available after extraction")

    log(f"Running Qwen analysis on {len(ref_files)} reference images")
    analysis_payload, repaired = analyze_with_fallback(
        script_dir=script_dir,
        image_paths=ref_files,
        out_dir=run_root,
        batch_size=args.batch_size,
    )
    write_json(run_root / "analysis.json", analysis_payload)
    write_json(
        run_root / "vision_manifest.json",
        {
            "batch_size": args.batch_size,
            "image_count": len(ref_files),
            "repair_count": len(repaired),
            "repaired": repaired,
        },
    )

    workflow_manifest = build_workflow_args(
        analysis_results=analysis_payload["analysis_results"],
        workflow_args_dir=workflow_args_dir,
        prefix_base=slugify(detail.get("aweme_id") or run_label),
    )
    write_json(run_root / "workflow_manifest.json", workflow_manifest)

    log(f"Submitting {len(workflow_manifest)} ComfyUI jobs")
    comfy_results = run_comfy_jobs(
        workflow_manifest=workflow_manifest,
        workflow_path=args.workflow,
        comfy_host=args.comfy_host,
        runner_path=args.runner,
        output_dir=comfy_out_dir,
    )
    write_json(run_root / "comfy_results.json", comfy_results)

    total_elapsed = round(time.time() - started, 2)
    summary = {
        "run_root": str(run_root),
        "content_type": content_type,
        "reference_count": len(ref_files),
        "analysis_repair_count": len(repaired),
        "generated_count": len(comfy_results),
        "elapsed_sec": total_elapsed,
    }
    write_json(run_root / "summary.json", summary)
    log(f"Pipeline complete in {total_elapsed}s: {run_root}")
    return run_root


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Run the Douyin production pipeline end to end")
    ap.add_argument("source", help="Douyin share text or URL")
    ap.add_argument("--run-root", default=DEFAULT_TMP_ROOT)
    ap.add_argument("--refs-dir", default="", help="Skip extraction and use an existing refs directory")
    ap.add_argument("--image-urls-file", default="", help="Use a JSON file of browser-extracted image URLs")
    ap.add_argument("--workflow", default=DEFAULT_WORKFLOW)
    ap.add_argument("--runner", default=DEFAULT_RUNNER)
    ap.add_argument("--comfy-host", default=DEFAULT_COMFY_HOST)
    ap.add_argument("--xhs-repo-root", default=DEFAULT_XHS_REPO_ROOT)
    ap.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    ap.add_argument("--video-frames", type=int, default=DEFAULT_VIDEO_FRAMES)
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    try:
        run_root = pipeline(args)
    except Exception as exc:  # noqa: BLE001
        log(f"ERROR: {exc}")
        return 1
    print(str(run_root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
