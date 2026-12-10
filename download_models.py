from __future__ import annotations

import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"

MODEL_SOURCES: dict[str, list[str]] = {
    "face_detection_yunet_2023mar.onnx": [
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
    ],
    "face_recognition_sface_2021dec.onnx": [
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "https://huggingface.co/opencv/face_recognition_sface/resolve/main/face_recognition_sface_2021dec.onnx",
    ],
}


def ensure_models(models_dir: Path = MODELS_DIR) -> dict[str, Path]:
    models_dir.mkdir(parents=True, exist_ok=True)
    resolved: dict[str, Path] = {}

    for filename, urls in MODEL_SOURCES.items():
        target = models_dir / filename
        if target.exists() and target.stat().st_size > 50_000:
            print(f"[OK] Đã có sẵn model: {filename} ({target.stat().st_size / (1024 * 1024):.2f} MB)")
            resolved[filename] = target
            continue

        last_err: Exception | None = None
        for url in urls:
            try:
                print(f"[DOWNLOAD] Đang tải {filename} từ:\n  {url}")
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "SmartClass-FaceAttendance/1.0"},
                )
                tmp_path = target.with_suffix(".onnx.part")
                with urllib.request.urlopen(req, timeout=90) as resp, open(tmp_path, "wb") as out_f:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out_f.write(chunk)
                tmp_path.replace(target)
                print(f"[OK] Tải hoàn tất {filename} ({target.stat().st_size / (1024 * 1024):.2f} MB)")
                resolved[filename] = target
                break
            except Exception as exc:
                last_err = exc
                print(f"[WARN] Nguồn tải lỗi ({exc}), đang thử nguồn dự phòng...")
        else:
            raise RuntimeError(f"Không thể tải model {filename}: {last_err}")

    return resolved


if __name__ == "__main__":
    ensure_models()
