"""Local engineering export/quality/backup entry. Not a teacher or student API.

Run with deploy/run_isolated.ps1 -Project moyin and -B. Outputs must stay in
the private operator workspace; never publish them through the web server.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def main():
    parser = argparse.ArgumentParser(description="墨印认知序列受控运维入口")
    parser.add_argument("action", choices=["export", "quality", "backup"])
    parser.add_argument("--account-id", type=int)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output:
        args.output = args.output.resolve()
    # Match the running backend's relative .env/database/storage configuration.
    os.chdir(Path(__file__).resolve().parents[1] / "backend")
    if args.action == "backup":
        from app.core.extension_migration import backup_application_state
        print(json.dumps(backup_application_state(), ensure_ascii=False))
        return
    if not args.account_id:
        parser.error("需明确 --account-id")
    from app.repositories.cognitive_sequence import export_index_page, export_event_slice, quality_report
    report = quality_report(args.account_id)
    if args.action == "quality":
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if not args.output:
        parser.error("需提供尚不存在的私有 --output 目录")
    target = args.output.resolve()
    if target.exists():
        parser.error("输出目录已存在，禁止覆盖")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial-" + uuid.uuid4().hex)
    partial.mkdir(mode=0o700)
    count, first, cursor, watermark, subject, revision = 0, True, None, None, None, None
    try:
        with (partial / "sequence.json").open("xb") as stream:
            os.chmod(stream.name, 0o600)
            stream.write(b"[")
            while True:
                page = export_index_page(args.account_id, cursor, watermark, expected_subject=subject, expected_revision=revision)
                watermark, subject, revision = page["watermark"], page["subjectKey"], page["archiveRevision"]
                for entry in page["entries"]:
                    if not first:
                        stream.write(b",")
                    first = False
                    offset, checksum = 0, hashlib.sha256()
                    while True:
                        part = export_event_slice(args.account_id, subject, entry["eventId"], offset)
                        import base64
                        chunk = base64.b64decode(part["data"], validate=True)
                        checksum.update(chunk)
                        stream.write(chunk)
                        offset += len(chunk)
                        if part["done"]:
                            if checksum.hexdigest() != part["sha256"]:
                                raise RuntimeError("导出事件校验失败")
                            break
                    count += 1
                cursor = page["cursor"]
                if page["done"]:
                    break
            stream.write(b"]")
            stream.flush(); os.fsync(stream.fileno())
        # Validate the fence after the last byte; partial output is removed on deletion/change.
        final_report = quality_report(args.account_id, expected_subject=subject, expected_revision=revision)
        hasher = hashlib.sha256()
        with (partial / "sequence.json").open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                hasher.update(chunk)
        manifest = {"schemaVersion": 1, "subjectKey": subject, "watermark": watermark, "archiveRevision": revision,
            "eventCount": count, "sequenceSha256": hasher.hexdigest(), "rawMode": "fully_inlined_verified_segments",
            "coverage": final_report, "containsPrivateData": True,
            "deletionPolicy": "operator_must_remove_export_when_subject_deleted; never_publish"}
        with (partial / "manifest.json").open("x", encoding="utf-8") as out:
            os.chmod(out.name, 0o600)
            json.dump(manifest, out, ensure_ascii=False, indent=2)
            out.flush(); os.fsync(out.fileno())
        os.rename(partial, target)
        print(json.dumps({"output": str(target), "eventCount": count, "watermark": watermark}, ensure_ascii=False))
    finally:
        if partial.exists():
            shutil.rmtree(partial)


if __name__ == "__main__":
    main()
