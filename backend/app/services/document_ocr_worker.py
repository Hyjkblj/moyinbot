"""Isolated CPU OCR entry point. No application imports, secrets, network or writes."""
import json
import os
import sys
from pathlib import Path


def main():
    vendor, image = (Path(value).resolve(strict=True) for value in sys.argv[1:3])
    sys.path.insert(0, str(vendor))
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[key] = "1"
    if sys.platform == "linux":
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (25, 25))
        resource.setrlimit(resource.RLIMIT_AS, (3 * 1024**3, 3 * 1024**3))
    import cv2
    from rapidocr_onnxruntime import RapidOCR
    cv2.setNumThreads(1)
    engine = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1,
                      det_use_cuda=False, cls_use_cuda=False, rec_use_cuda=False,
                      print_verbose=False, text_score=0.0)
    result, _ = engine(str(image), text_score=0.0)
    rows = []
    for box, text, score in result or []:
        rows.append({"text": str(text), "confidence": round(float(score), 4),
                     "bbox": [round(min(point[0] for point in box), 2),
                              round(min(point[1] for point in box), 2),
                              round(max(point[0] for point in box), 2),
                              round(max(point[1] for point in box), 2)]})
    output = json.dumps(rows, ensure_ascii=False, allow_nan=False)
    if len(output.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("OCR output exceeds bound")
    print(output)


if __name__ == "__main__":
    main()
