"""Private P1 operator: prepare a frozen candidate, inspect status, fit BKT offline."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def main():
    parser = argparse.ArgumentParser(description="墨印P1本机评估运维；不发布模型、不发送聊天")
    parser.add_argument("action", choices=["prepare-model", "status", "fit-bkt"])
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.dataset:
        args.dataset = args.dataset.resolve()
    if args.output:
        args.output = args.output.resolve()
    if args.manifest:
        args.manifest = args.manifest.resolve()
    if args.action == "fit-bkt" and any(path is not None and path.drive.upper() != "D:"
            for path in (args.dataset, args.manifest, args.output)):
        parser.error("评估数据、授权清单与候选参数必须保存在 D 盘")
    os.chdir(ROOT / "backend")
    from app.services.local_semantic_model import FILES, REPOSITORY, REVISION, model_root, release_status, verify_artifacts
    from app.core.extension_state import _atomic_file
    if args.action == "prepare-model":
        root = model_root()
        root.mkdir(parents=True, exist_ok=True)
        for name, spec in FILES.items():
            target = root / name
            if target.is_symlink() or not target.resolve().is_relative_to(root):
                raise ValueError("模型路径无效")
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_suffix(target.suffix + ".partial")
            if partial.exists():
                raise ValueError("存在未完成下载，请由运维核查后移除：" + str(partial))
            try:
                with urllib.request.urlopen(f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{name}", timeout=30) as response, partial.open("xb") as stream:
                    size = 0
                    while chunk := response.read(1024 * 1024):
                        size += len(chunk)
                        if size > spec["size"]:
                            raise ValueError("模型文件超过固定大小")
                        stream.write(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                if size != spec["size"]:
                    raise ValueError("模型下载不完整")
                os.replace(partial, target)
            finally:
                partial.unlink(missing_ok=True)
        verify_artifacts(root)
        manifest = {**release_status(), "repository": REPOSITORY, "revision": REVISION, "files": FILES,
            "license": "MIT (upstream model card; conversion provenance requires review)",
            "sourceLicenseUrl": "https://huggingface.co/MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli/blob/0a71e92a985b6e1ad1828cf67ce9c459639c1dca/README.md",
            "networkAtInference": False, "calibrated": False}
        _atomic_file(root / "candidate.json", manifest)
        print(json.dumps({"prepared": True, **release_status()}, ensure_ascii=False))
    elif args.action == "status":
        print(json.dumps(release_status(), ensure_ascii=False))
    else:
        if not args.dataset or not args.manifest or not args.output or args.output.exists() or args.output.is_symlink():
            parser.error("fit-bkt需提供 --dataset、授权 --manifest 和尚不存在的私有 --output JSON路径")
        if args.dataset.stat().st_size > 32 * 1024 * 1024 or args.manifest.stat().st_size > 1024 * 1024:
            parser.error("拟合数据超过32MiB")
        from app.domain.knowledge_tracing import fit_baseline
        result = fit_baseline(json.loads(args.dataset.read_bytes()), json.loads(args.manifest.read_bytes()))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        _atomic_file(args.output, result)
        print(json.dumps({"output": str(args.output), "releaseStatus": result["releaseStatus"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
