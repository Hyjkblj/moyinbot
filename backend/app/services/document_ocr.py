"""Offline OCR with a shared workspace budget and a killable isolated worker."""
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

VENDOR_NAME = "rapidocr-1.4.4-py311-linux-x86_64"
MAX_OCR_PAGES = 30
MAX_PIXELS = 4_000_000
MAX_SECONDS = 180
PAGE_SECONDS = 30


def vendor_directory():
    return Path(__file__).resolve().parents[3] / ".local/document-ocr" / VENDOR_NAME


@contextmanager
def _slot(vendor, deadline):
    # All backend/AstrBot processes on this host share one CPU OCR slot.
    if sys.platform != "linux":
        raise ValueError("自动 OCR 需要部署包内的 Linux CPU 识别依赖；文字型 PDF 仍可直接导入")
    import fcntl
    path = vendor.parent / "recognition.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        until = min(deadline, time.monotonic() + 5)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise ValueError("扫描识别服务正忙，请稍后重试") from None
                time.sleep(.1)
        yield
    finally:
        os.close(fd)


class OcrBudget:
    def __init__(self):
        self.pages = 0
        self.deadline = time.monotonic() + MAX_SECONDS

    def recognize(self, page, page_no):
        self.pages += 1
        if self.pages > MAX_OCR_PAGES:
            raise ValueError("一次导入最多识别 30 个扫描页，请拆分文档；不会跳过未识别页")
        if time.monotonic() >= self.deadline:
            raise ValueError("扫描识别总用时超过 180 秒，请拆分文档后重试")
        vendor = vendor_directory()
        if vendor.is_symlink() or not (vendor / "moyin-ocr-ready.json").is_file():
            raise ValueError("服务器 OCR 依赖尚未准备，请管理员执行更新包的 --prepare-ocr；无需修改原文件")
        import fitz
        area = page.rect.width * page.rect.height
        if not math.isfinite(area) or area <= 0:
            raise ValueError(f"PDF 第 {page_no} 页尺寸无效")
        scale = min(2.0, math.sqrt((MAX_PIXELS - 10000) / area))
        with _slot(vendor, self.deadline), tempfile.TemporaryDirectory(prefix="moyin-ocr-") as directory:
            image = Path(directory) / "page.png"
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
            if pix.width * pix.height > MAX_PIXELS or max(pix.width, pix.height) > 12000:
                raise ValueError(f"PDF 第 {page_no} 页渲染尺寸过大，请调整后上传")
            pix.save(str(image))
            pix = None
            environment = {key: value for key, value in os.environ.items()
                           if key in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"}}
            environment.update(PYTHONNOUSERSITE="1", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
            timeout = min(PAGE_SECONDS, self.deadline - time.monotonic())
            if timeout <= 0:
                raise ValueError("扫描识别总用时超过 180 秒，请拆分文档后重试")
            try:
                result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("document_ocr_worker.py")),
                                         str(vendor), str(image)], env=environment, cwd=directory,
                                        capture_output=True, timeout=timeout, check=True)
                if len(result.stdout) > 2 * 1024 * 1024:
                    raise ValueError("OCR 输出超过安全限制")
                rows = json.loads(result.stdout)
            except subprocess.TimeoutExpired:
                raise ValueError(f"PDF 第 {page_no} 页识别超时，请拆分或调整清晰度后重试") from None
            except (subprocess.CalledProcessError, json.JSONDecodeError, OSError):
                raise ValueError(f"PDF 第 {page_no} 页 OCR 服务执行失败，请管理员检查离线识别依赖") from None
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"PDF 第 {page_no} 页未能识别文字，请上传更清晰的扫描件或文字版；不会跳过本页")
        rows.sort(key=lambda row: (row["bbox"][1], row["bbox"][0]))
        for row in rows:
            row["bbox"] = [round(value / scale, 2) for value in row["bbox"]]
        return rows
