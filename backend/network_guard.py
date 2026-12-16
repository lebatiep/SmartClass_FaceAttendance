from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import struct
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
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


def _parse_single_cidr_token(token: str) -> str:
    clean = token.strip()
    if not clean:
        raise ValueError("Dải mạng trống.")
    if clean.upper() in ("LOCAL_AND_LAN", "AUTO"):
        return clean.upper()
    if "/" in clean:
        net = ipaddress.ip_network(clean, strict=False)
        return str(net)
    # Nếu người dùng nhập 1 IP lẻ (VD: 222.252.253.123), tự quy đổi về subnet /24 (IPv4) hoặc /64 (IPv6)
    ip_obj = ipaddress.ip_address(clean)
    if ip_obj.is_loopback:
        return "LOCAL_AND_LAN"
    prefix = 24 if isinstance(ip_obj, ipaddress.IPv4Address) else 64
    return str(ipaddress.ip_network(f"{ip_obj}/{prefix}", strict=False))


def merge_cidrs(*cidr_groups: str) -> str:
    """Gộp nhiều chuỗi dải mạng CIDR (cách nhau bằng dấu phẩy), loại bỏ trùng lặp và giữ thứ tự."""
    ordered: list[str] = []
    seen: set[str] = set()
    for grp in cidr_groups:
        if not grp:
            continue
        for raw in grp.replace(";", ",").replace("\n", ",").split(","):
            tok = raw.strip()
            if not tok or tok.upper() in ("AUTO",):
                continue
            parsed = _parse_single_cidr_token(tok)
            if parsed not in seen:
                seen.add(parsed)
                ordered.append(parsed)

    # Nếu đã có dải mạng Public cụ thể thì bỏ LOCAL_AND_LAN thừa (vẫn giữ loopback tự động ở verify_school_wifi)
    concrete = [c for c in ordered if c != "LOCAL_AND_LAN"]
    if concrete:
        return ", ".join(concrete)
    return ", ".join(ordered) if ordered else "LOCAL_AND_LAN"


def derive_school_cidr(teacher_ip: str, custom_cidr: str | None = None) -> str:
    """
    Tự động suy ra dải mạng Wi-Fi trường từ IP máy giảng viên:
    - Nếu giảng viên nhập sẵn 1 hoặc nhiều dải CIDR cách nhau bằng dấu phẩy -> chuẩn hóa & giữ nguyên danh sách.
    - Nếu chạy localhost -> cho phép loopback & mạng LAN nội bộ để test.
    - Nếu IPv4/IPv6 Public -> khóa theo subnet /24 (IPv4) hoặc /64 (IPv6) của cổng NAT Wi-Fi trường.
    """
    if custom_cidr and custom_cidr.strip():
        return merge_cidrs(custom_cidr.strip())

    ip_obj = ipaddress.ip_address(normalize_ip(teacher_ip))
    if ip_obj.is_loopback:
        return "LOCAL_AND_LAN"
    if isinstance(ip_obj, ipaddress.IPv4Address):
        net = ipaddress.ip_network(f"{ip_obj}/24", strict=False)
        return str(net)
    net6 = ipaddress.ip_network(f"{ip_obj}/64", strict=False)
    return str(net6)


_WAN_PROBE_URLS = (
    "https://api4.ipify.org",
    "https://ipv4.icanhazip.com",
    "https://checkip.amazonaws.com",
    "https://ipinfo.io/ip",
    "https://api64.ipify.org",
)


def _fetch_one_public_ip(url: str, timeout: float = 1.8) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "SmartClass-NetProbe/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(128).decode("utf-8", errors="ignore").strip()
        ip_obj = ipaddress.ip_address(raw)
        if ip_obj.is_loopback or ip_obj.is_private:
            return None
        prefix = 24 if isinstance(ip_obj, ipaddress.IPv4Address) else 64
        return str(ipaddress.ip_network(f"{ip_obj}/{prefix}", strict=False))
    except Exception:
        return None


def discover_local_wan_cidrs(timeout: float = 1.8) -> list[str]:
    """
    Thăm dò nhanh nhiều máy chủ phản hồi IP khác nhau từ máy chủ Giảng viên để phát hiện
    trường hợp mạng Wi-Fi trường chạy cân bằng tải nhiều đường truyền (Multi-WAN) hoặc IPv4 + IPv6.
    """
    found: list[str] = []
    seen: set[str] = set()
    with ThreadPoolExecutor(max_workers=len(_WAN_PROBE_URLS)) as pool:
        futs = [pool.submit(_fetch_one_public_ip, u, timeout) for u in _WAN_PROBE_URLS]
        try:
            for fut in as_completed(futs, timeout=timeout + 0.4):
                cidr = fut.result()
                if cidr and cidr not in seen:
                    seen.add(cidr)
                    found.append(cidr)
        except Exception:
            pass
    return found


class BlockedAttemptTracker:
    """Ghi nhận các IP/thiết bị vừa bị chặn Wi-Fi để Giảng viên duyệt nhanh nếu cùng cổng WAN phụ của trường."""

    def __init__(self, max_entries: int = 12) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}  # suggested_cidr -> info
        self._max_entries = max_entries

    def record(self, client_ip: str, user_agent: str = "") -> None:
        norm = normalize_ip(client_ip)
        try:
            ip_obj = ipaddress.ip_address(norm)
        except ValueError:
            return
        if ip_obj.is_loopback:
            return
        prefix = 24 if isinstance(ip_obj, ipaddress.IPv4Address) else 64
        suggested_cidr = str(ipaddress.ip_network(f"{ip_obj}/{prefix}", strict=False))

        ua_low = (user_agent or "").lower()
        if "iphone" in ua_low or "ipad" in ua_low:
            device_hint = "iPhone / iPad"
        elif "android" in ua_low:
            device_hint = "Android"
        elif "windows" in ua_low or "macintosh" in ua_low:
            device_hint = "Laptop / PC"
        else:
            device_hint = "Thiết bị di động"

        now_str = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            existing = self._entries.get(suggested_cidr)
            self._entries[suggested_cidr] = {
                "client_ip": norm,
                "suggested_cidr": suggested_cidr,
                "last_seen": now_str,
                "last_ts": time.time(),
                "count": (existing["count"] + 1) if existing else 1,
                "device_hint": device_hint,
            }
            if len(self._entries) > self._max_entries:
                oldest_key = min(self._entries.keys(), key=lambda k: self._entries[k]["last_ts"])
                del self._entries[oldest_key]

    def list_unallowed(self, allowed_cidr: str, max_age_sec: float = 1800.0) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            items = [
                dict(v)
                for v in self._entries.values()
                if (now - v["last_ts"]) <= max_age_sec
            ]
        out: list[dict[str, Any]] = []
        for item in sorted(items, key=lambda x: x["last_ts"], reverse=True):
            res = verify_school_wifi(item["client_ip"], allowed_cidr, True)
            if not res["allowed"]:
                out.append(item)
        return out


blocked_wifi_tracker = BlockedAttemptTracker()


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
