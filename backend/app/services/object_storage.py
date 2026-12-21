import re
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO
from urllib.parse import quote

from app.core.config import Settings, settings

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


class ObjectStorageError(RuntimeError):
    pass


class ObjectStorageNotConfigured(ObjectStorageError):
    pass


class ObjectStorageLimitExceeded(ObjectStorageError):
    pass


@dataclass(frozen=True)
class UploadedObject:
    etag: str


@dataclass(frozen=True)
class FileObjectMetadata:
    size_bytes: int
    etag: str
    operation_id: str
    sha256: str


@dataclass(frozen=True)
class StoredObject:
    key: str
    size_bytes: int
    last_modified: int


@dataclass(frozen=True)
class ObjectPage:
    objects: tuple[StoredObject, ...]
    next_marker: str | None


class ObjectStorage:
    def __init__(self, configuration: Settings):
        required = {
            "OSS_ENDPOINT": configuration.oss_endpoint,
            "OSS_BUCKET": configuration.oss_bucket,
            "OSS_ACCESS_KEY_ID": configuration.oss_access_key_id,
            "OSS_ACCESS_KEY_SECRET": configuration.oss_access_key_secret,
        }
        missing = [name for name, value in required.items() if not str(value).strip()]
        if missing:
            raise ObjectStorageNotConfigured(f"OSS 未配置：{', '.join(missing)}")

        try:
            import oss2

            auth = oss2.Auth(configuration.oss_access_key_id, configuration.oss_access_key_secret)
            bucket = oss2.Bucket(auth, configuration.oss_endpoint, configuration.oss_bucket)
        except ObjectStorageNotConfigured:
            raise
        except Exception as exc:
            raise ObjectStorageError("OSS 客户端初始化失败") from exc

        self._bucket = bucket
        self._prefix = _normalize_prefix(configuration.oss_prefix)
        self._expires = configuration.oss_signed_url_expires_seconds

    @classmethod
    def from_bucket(cls, bucket: Any, *, prefix: str, expires: int) -> "ObjectStorage":
        instance = cls.__new__(cls)
        instance._bucket = bucket
        instance._prefix = _normalize_prefix(prefix)
        instance._expires = expires
        return instance

    def put_object(self, key: str, fileobj: BinaryIO, content_type: str) -> UploadedObject:
        try:
            response = self._bucket.put_object(
                key,
                fileobj,
                headers={"Content-Type": content_type or "application/octet-stream"},
            )
        except Exception as exc:
            raise ObjectStorageError("OSS 上传失败") from exc
        _ensure_success(response, "上传")
        return UploadedObject(etag=str(getattr(response, "etag", "")).strip('"'))

    def put_object_if_absent(
        self, key: str, fileobj: BinaryIO, content_type: str, *, metadata: dict[str, str] | None = None,
    ) -> UploadedObject | None:
        """Create a durable source once; an existing key must be verified by callers."""
        try:
            response = self._bucket.put_object(key, fileobj, headers={
                "Content-Type": content_type or "application/octet-stream",
                "x-oss-forbid-overwrite": "true",
                **(metadata or {}),
            })
        except Exception as exc:
            if getattr(exc, "status", None) == 409 and getattr(exc, "code", None) == "FileAlreadyExists":
                return None
            raise ObjectStorageError("OSS 上传失败") from exc
        if int(getattr(response, "status", 200)) == 409:
            return None
        _ensure_success(response, "上传")
        return UploadedObject(etag=str(getattr(response, "etag", "")).strip('"'))

    def copy_object(self, source_key: str, target_key: str, *, headers: dict[str, str] | None = None) -> UploadedObject:
        try:
            response = self._bucket.copy_object(
                self._bucket.bucket_name,
                source_key,
                target_key,
                **({"headers": headers} if headers is not None else {}),
            )
        except Exception as exc:
            raise ObjectStorageError("OSS 复制失败") from exc
        _ensure_success(response, "复制")
        return UploadedObject(etag=str(getattr(response, "etag", "")).strip('"'))

    def file_metadata(self, key: str) -> FileObjectMetadata | None:
        try:
            result = self._bucket.head_object(key)
            if result.status == 404:
                return None
            _ensure_success(result, "读取元数据")
            return FileObjectMetadata(
                int(result.content_length), str(result.etag or "").strip('"'),
                result.headers.get("x-oss-meta-moyin-operation", ""),
                result.headers.get("x-oss-meta-moyin-sha256", ""),
            )
        except Exception as exc:
            if getattr(exc, "status", None) == 404:
                return None
            raise ObjectStorageError("OSS 元数据读取失败") from exc

    def open_download(self, key: str):
        try:
            response = self._bucket.get_object(key)
            try:
                _ensure_success(response, "下载")
            except ObjectStorageError:
                response.close()
                raise
            return response
        except Exception as exc:
            raise ObjectStorageError("OSS 下载失败") from exc

    def delete_object(self, key: str) -> None:
        try:
            response = self._bucket.delete_object(key)
        except Exception as exc:
            raise ObjectStorageError("OSS 删除失败") from exc
        _ensure_success(response, "删除")

    def download_to_file(self, key: str, destination: Path) -> None:
        try:
            response = self._bucket.get_object_to_file(key, str(destination))
        except Exception as exc:
            raise ObjectStorageError("OSS 下载失败") from exc
        _ensure_success(response, "下载")

    def read_object_bounded(self, key: str, max_bytes: int) -> bytes:
        data = bytearray()
        try:
            with self._bucket.get_object(key) as response:
                _ensure_success(response, "下载")
                while chunk := response.read(min(64 * 1024, max_bytes + 1 - len(data))):
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise ObjectStorageLimitExceeded("附件超过读取大小限制")
        except ObjectStorageError:
            raise
        except Exception as exc:
            raise ObjectStorageError("OSS 下载失败") from exc
        return bytes(data)

    def list_objects(self, prefix: str, *, marker: str = "", limit: int = 200) -> ObjectPage:
        """Read one bounded OSS page; callers retain the marker between sweeps."""
        if not 1 <= limit <= 1000:
            raise ValueError("OSS 列表页大小必须在 1 至 1000 之间")
        try:
            response = self._bucket.list_objects(prefix=prefix, marker=marker, max_keys=limit)
            _ensure_success(response, "列举")
            objects = tuple(
                StoredObject(
                    key=str(item.key), size_bytes=int(getattr(item, "size", 0)),
                    last_modified=int(getattr(item, "last_modified", 0)),
                )
                for item in response.object_list
            )
            next_marker = None
            if response.is_truncated:
                next_marker = str(getattr(response, "next_marker", "") or (objects[-1].key if objects else ""))
                if not next_marker or next_marker == marker:
                    raise ObjectStorageError("OSS 列表分页游标无效")
            return ObjectPage(objects=objects, next_marker=next_marker)
        except ObjectStorageError:
            raise
        except Exception as exc:
            raise ObjectStorageError("OSS 列举失败") from exc

    def signed_download_url(self, key: str, filename: str) -> str:
        safe_name = quote(filename, safe="")
        try:
            return self._bucket.sign_url(
                "GET",
                key,
                self._expires,
                params={
                    "response-content-disposition": f"attachment; filename*=UTF-8''{safe_name}",
                },
            )
        except Exception as exc:
            raise ObjectStorageError("OSS 下载链接生成失败") from exc

    def signed_inline_url(self, key: str) -> str:
        try:
            return self._bucket.sign_url(
                "GET",
                key,
                self._expires,
                params={
                    "response-content-disposition": "inline",
                },
            )
        except Exception as exc:
            raise ObjectStorageError("OSS 预览链接生成失败") from exc


def get_object_storage() -> ObjectStorage:
    return ObjectStorage(settings)


def object_key(prefix: str, *parts: str) -> str:
    normalized = [_safe_part(part) for part in parts]
    return str(PurePosixPath(_normalize_prefix(prefix), *normalized))


def timestamped_object_name(filename: str, sha256_hex: str) -> str:
    timestamp_ns = time.time_ns()
    return f"{timestamp_ns}_{sha256_hex[:8]}_{_safe_part(filename)}"


def _normalize_prefix(value: str) -> str:
    return "/".join(part for part in str(value).split("/") if part)


def _safe_part(value: str) -> str:
    filename = PurePosixPath(str(value).replace("\\", "/")).name
    return _CONTROL_CHARACTERS.sub("_", filename) or "unnamed"


def _ensure_success(response: Any, operation: str) -> None:
    status = int(getattr(response, "status", 200))
    if status >= 300:
        raise ObjectStorageError(f"OSS {operation}失败")
