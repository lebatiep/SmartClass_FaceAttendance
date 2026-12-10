from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
TOOLS_DIR = BASE_DIR / "tools"
CLOUDFLARED_EXE = TOOLS_DIR / "cloudflared.exe"
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)


def get_cloudflared_binary() -> str:
    in_path = shutil.which("cloudflared")
    if in_path:
        return in_path

    if CLOUDFLARED_EXE.exists() and CLOUDFLARED_EXE.stat().st_size > 5_000_000:
        return str(CLOUDFLARED_EXE)

    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    print("[1/3] Đang tải công cụ tạo HTTPS miễn phí (cloudflared.exe) cho iPhone Safari...")
    tmp_path = CLOUDFLARED_EXE.with_suffix(".exe.part")
    req = urllib.request.Request(
        CLOUDFLARED_URL, headers={"User-Agent": "SmartClass-iPhoneDemo/1.0"}
    )
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp_path, "wb") as out_f:
        while True:
            chunk = resp.read(512 * 1024)
            if not chunk:
                break
            out_f.write(chunk)
    tmp_path.replace(CLOUDFLARED_EXE)
    print("      -> Tải hoàn tất cloudflared.exe!")
    return str(CLOUDFLARED_EXE)


def main() -> None:
    cf_bin = get_cloudflared_binary()

    print("[2/3] Đang khởi động FastAPI AI Server tại cổng 8000...")
    api_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--reload",
        ],
        cwd=str(BASE_DIR),
    )

    tunnel_proc: subprocess.Popen[str] | None = None
    try:
        time.sleep(2.0)
        print("[3/3] Đang mở đường truyền HTTPS bảo mật cho Camera iPhone...")
        tunnel_proc = subprocess.Popen(
            [cf_bin, "tunnel", "--url", "http://127.0.0.1:8000"],
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        url_pattern = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
        public_url: str | None = None

        assert tunnel_proc.stdout is not None
        for line in tunnel_proc.stdout:
            match = url_pattern.search(line)
            if match and public_url is None:
                public_url = match.group(0)
                teacher_url = f"{public_url}/teacher"
                print("\n" + "=" * 70)
                print("  HỆ THỐNG ĐÃ TÁCH RIÊNG 3 CỔNG (PC GIẢNG VIÊN & IPHONE SINH VIÊN)!")
                print(f"  • App Giảng viên (trên PC):   {teacher_url}  (PIN demo: 123456)")
                print(f"  • App Sinh viên Điểm danh:    {public_url}/")
                print("  -> Trên màn hình PC (Giảng viên) có sẵn 2 nút chiếu QR riêng:")
                print("     1) QR Điểm danh Hàng ngày (sinh viên quét chỉ thấy trang điểm danh)")
                print("     2) QR Đăng ký Mặt Buổi đầu (thầy mở lúc đầu kỳ, xong bấm đóng lại)")
                print("  Nhấn Ctrl + C tại cửa sổ này khi muốn tắt Server.")
                print("=" * 70 + "\n")
                webbrowser.open(teacher_url)

    except KeyboardInterrupt:
        print("\nĐang đóng Server và Tunnel...")
    finally:
        if tunnel_proc and tunnel_proc.poll() is None:
            tunnel_proc.terminate()
        if api_proc.poll() is None:
            api_proc.terminate()


if __name__ == "__main__":
    main()
