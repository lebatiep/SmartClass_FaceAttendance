from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import struct
import time
from typing import Any

from fastapi import Request

TOTP_STEP_SECONDS = 10


def extract_client_ip(request: Request) -> str:
    """Trích xuất địa chỉ IP thực của thiết bị (hỗ trợ LAN, Cloudflare Tunnel, Ngrok & Reverse Proxy)."""
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip and cf_ip.strip():
        return normalize_ip(cf_ip.strip())

    xff = request.headers.get("x-forwarded-for")
    if xff:
        candidate = xff.split(",")[0].strip()
        if candidate:
            return normalize_ip(candidate)

    x_real = request.headers.get("x-real-ip")
    if x_real:
        return normalize_ip(x_real.strip())

    host = request.client.host if request.client else "127.0.0.1"
    return normalize_ip(host)


def normalize_ip(raw_ip: str) -> str:
    try:
        ip_obj = ipaddress.ip_address(raw_ip)
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
            return str(ip_obj.ipv4_mapped)
        return str(ip_obj)
    except ValueError:
        return "127.0.0.1"


def derive_school_cidr(teacher_ip: str, custom_cidr: str | None = None) -> str:
    """
    Tự động suy ra dải mạng Wi-Fi trường từ IP máy giảng viên:
    - Nếu giảng viên nhập sẵn dải CIDR của trường (VD: '115.78.12.0/24') -> dùng trực tiếp.
    - Nếu chạy localhost -> cho phép loopback & mạng LAN nội bộ để test.
    - Nếu IPv4 Public/LAN -> khóa theo subnet /24 của cổng NAT Wi-Fi trường.
    """
    if custom_cidr and custom_cidr.strip():
        net = ipaddress.ip_network(custom_cidr.strip(), strict=False)
        return str(net)

    ip_obj = ipaddress.ip_address(normalize_ip(teacher_ip))
    if ip_obj.is_loopback:
        return "LOCAL_AND_LAN"
    if isinstance(ip_obj, ipaddress.IPv4Address):
        net = ipaddress.ip_network(f"{ip_obj}/24", strict=False)
        return str(net)
    net6 = ipaddress.ip_network(f"{ip_obj}/64", strict=False)
    return str(net6)


def verify_school_wifi(
    client_ip: str,
    allowed_cidr: str,
    require_wifi_match: bool = True,
) -> dict[str, Any]:
    norm_ip = normalize_ip(client_ip)
    if not require_wifi_match:
        return {
            "allowed": True,
            "client_ip": norm_ip,
            "allowed_cidr": allowed_cidr,
            "reason": "Chế độ khóa Wi-Fi đang tạm tắt bởi giảng viên.",
        }

    try:
        ip_obj = ipaddress.ip_address(norm_ip)
    except ValueError:
        return {
            "allowed": False,
            "client_ip": norm_ip,
            "allowed_cidr": allowed_cidr,
            "reason": "Không xác định được địa chỉ IP hợp lệ của thiết bị.",
        }

    # Luôn cho phép máy chủ cục bộ (localhost) trên chính máy tính của giảng viên
    if ip_obj.is_loopback:
        return {
            "allowed": True,
            "client_ip": norm_ip,
            "allowed_cidr": allowed_cidr,
            "reason": "Truy cập trực tiếp từ máy chủ Giảng viên (Localhost).",
        }

    if allowed_cidr == "LOCAL_AND_LAN":
        ok = ip_obj.is_loopback or ip_obj.is_private
        return {
            "allowed": ok,
            "client_ip": norm_ip,
            "allowed_cidr": "Mạng nội bộ / Localhost (LAN)",
            "reason": (
                "Đã kết nối mạng nội bộ hợp lệ."
                if ok
                else f"Thiết bị ({norm_ip}) không nằm trong mạng LAN nội bộ của lớp."
            ),
        }

    # Hỗ trợ nhiều dải CIDR cách nhau bằng dấu phẩy
    cidrs = [c.strip() for c in allowed_cidr.split(",") if c.strip()]
    for cidr in cidrs:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
            if ip_obj in net:
                return {
                    "allowed": True,
                    "client_ip": norm_ip,
                    "allowed_cidr": allowed_cidr,
                    "reason": f"Hợp lệ: Thiết bị đang đi qua cổng Wi-Fi trường ({cidr}).",
                }
        except ValueError:
            continue

    return {
        "allowed": False,
        "client_ip": norm_ip,
        "allowed_cidr": allowed_cidr,
        "reason": (
            f"Từ chối: IP của bạn ({norm_ip}) không thuộc mạng Wi-Fi trường ({allowed_cidr}). "
            "Vui lòng tắt 4G/5G và kết nối đúng Wi-Fi trường!"
        ),
    }


def generate_totp_secret() -> str:
    return secrets.token_hex(20)


def generate_dynamic_code(
    secret_hex: str,
    timestamp: float | None = None,
    step_seconds: int = TOTP_STEP_SECONDS,
) -> dict[str, Any]:
    now = time.time() if timestamp is None else timestamp
    counter = int(now // step_seconds)
    expires_in = step_seconds - (now % step_seconds)

    key = bytes.fromhex(secret_hex)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    code = f"{binary % 1_000_000:06d}"

    return {
        "code": code,
        "step_seconds": step_seconds,
        "expires_in": round(expires_in, 1),
        "counter": counter,
    }


def verify_dynamic_code(
    secret_hex: str,
    submitted_code: str,
    timestamp: float | None = None,
    step_seconds: int = TOTP_STEP_SECONDS,
    allowed_drift_steps: int = 1,
) -> bool:
    """
    Xác thực mã QR / OTP động 6 chữ số.
    Cho phép trễ tối đa 1 nhịp (10s) để bù thời gian sinh viên thực hiện thao tác quét mặt trong khung Oval.
    """
    clean = (submitted_code or "").strip()
    if len(clean) != 6 or not clean.isdigit():
        return False

    now = time.time() if timestamp is None else timestamp
    for shift in range(-allowed_drift_steps, 1):
        expected = generate_dynamic_code(
            secret_hex, timestamp=now + shift * step_seconds, step_seconds=step_seconds
        )["code"]
        if hmac.compare_digest(clean, expected):
            return True
    return False
