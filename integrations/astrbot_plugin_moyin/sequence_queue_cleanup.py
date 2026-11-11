"""Explicit offline erasure of a revoked student's plugin archive queue.

Run with AstrBot/plugin stopped. Default is a content-free dry run. No server,
credentials or student message bodies are printed or sent anywhere.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import uuid
from pathlib import Path


def _files(root: Path):
    for directory in (root, root / "quarantine"):
        if directory.is_symlink():
            raise ValueError("refusing symlink directory")
        if directory.exists():
            for path in directory.glob("*.json"):
                if path.name == "coverage.json":
                    continue
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise ValueError("refusing archive entry outside queue")
                yield path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", required=True, type=Path, help="Absolute plugin data/sequence-pending directory")
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("--binding-id")
    selector.add_argument("--account-id")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plugin-stopped", action="store_true", help="Required assertion for erasure")
    args = parser.parse_args()
    if not args.queue.is_absolute() or args.queue.name != "sequence-pending" or args.queue.is_symlink():
        parser.error("--queue must be the absolute nonsymlink sequence-pending directory")
    root = args.queue.resolve(strict=True)
    if args.apply and not args.plugin_stopped:
        parser.error("stop the plugin first and pass --plugin-stopped")
    selected: list[Path] = []
    bindings = {args.binding_id} if args.binding_id else set()
    invalid = 0
    for path in _files(root):
        try:
            identity = json.loads(path.read_text(encoding="utf-8"))["identity"]
            match = (str(identity.get("bindingId")) == args.binding_id if args.binding_id
                     else str(identity.get("accountId")) == args.account_id)
            if match:
                selected.append(path)
                bindings.add(str(identity["bindingId"]))
        except (ValueError, KeyError, TypeError, OSError):
            invalid += 1
    if args.apply:
        barrier_dir = root / "deletion-barriers"
        if barrier_dir.is_symlink():
            raise ValueError("refusing symlink deletion barrier")
        barrier_dir.mkdir(exist_ok=True)
        for binding in bindings:
            target = barrier_dir / (hashlib.sha256(binding.encode()).hexdigest() + ".json")
            temp = target.with_suffix(".tmp-" + uuid.uuid4().hex)
            with temp.open("x", encoding="utf-8") as stream:
                os.chmod(temp, 0o600)
                json.dump({"bindingId": binding, "deletedAt": dt.datetime.now(dt.timezone.utc).isoformat()}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, target)
        for path in selected:
            path.unlink()
        if os.name != "nt":
            for directory in {root, barrier_dir, root / "quarantine"}:
                if directory.exists():
                    fd = os.open(directory, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
    print(json.dumps({"mode": "applied" if args.apply else "dry_run", "matchedEntries": len(selected),
                      "blockedBindings": len(bindings), "invalidEntriesRequireReview": invalid}))


if __name__ == "__main__":
    main()
