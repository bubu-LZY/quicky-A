from __future__ import annotations

import ipaddress
import socket
from typing import Any, Iterable

try:
    import psutil
except Exception:  # pragma: no cover - 依赖缺失时退回系统主机名解析
    psutil = None

KIND_LABELS = {
    "lan": "局域网",
    "tailscale": "Tailscale",
    "easytier": "EasyTier",
    "zerotier": "ZeroTier",
}


def _is_cgnat(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10")
    except Exception:
        return False


def classify(name: str, ip: str) -> str:
    lower = str(name or "").lower()
    if "tailscale" in lower or _is_cgnat(ip):
        return "tailscale"
    if "easytier" in lower or lower.startswith("et_") or "easy tier" in lower:
        return "easytier"
    if "zerotier" in lower or lower.startswith("zt"):
        return "zerotier"
    return "lan"


def _fallback_interfaces() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    try:
        _, _, addresses = socket.gethostbyname_ex(socket.gethostname())
    except Exception:
        addresses = []
    for ip in addresses:
        if not ip or ip.startswith("127.") or ip.startswith("169.254."):
            continue
        kind = classify("", ip)
        items.append({
            "name": "本机网卡",
            "ip": ip,
            "is_up": True,
            "kind": kind,
            "label": KIND_LABELS.get(kind, "局域网"),
        })
    return items


def list_interfaces() -> list[dict[str, Any]]:
    if psutil is None:
        return _fallback_interfaces()
    try:
        stats = psutil.net_if_stats()
        addresses = psutil.net_if_addrs()
    except Exception:
        return _fallback_interfaces()
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_names: set[str] = set()
    for name, addrs in addresses.items():
        for addr in addrs:
            if getattr(addr, "family", None) != socket.AF_INET:
                continue
            ip = str(getattr(addr, "address", "") or "").strip()
            if not ip or ip.startswith("127.") or ip.startswith("169.254."):
                continue
            if ip in seen or name in seen_names:
                continue
            seen.add(ip)
            seen_names.add(name)
            stat = stats.get(name)
            is_up = bool(getattr(stat, "isup", True))
            kind = classify(name, ip)
            items.append({
                "name": str(name),
                "ip": ip,
                "is_up": is_up,
                "kind": kind,
                "label": KIND_LABELS.get(kind, "局域网"),
            })
    order = {"lan": 0, "tailscale": 1, "easytier": 2, "zerotier": 3}
    items.sort(key=lambda item: (not item["is_up"], order.get(item["kind"], 9), item["name"]))
    return items


def build_endpoints(
    selected_names: Iterable[str] | None,
    port: int,
    interfaces: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    items = interfaces if interfaces is not None else list_interfaces()
    by_name = {item["name"]: item for item in items}
    chosen: list[dict[str, Any]] = []
    for name in selected_names or []:
        item = by_name.get(str(name))
        if item and item.get("is_up"):
            chosen.append(item)
    if not chosen:
        # 未选择时默认展示局域网网卡，保持原有行为
        chosen = [item for item in items if item.get("is_up") and item.get("kind") == "lan"]
    if not chosen:
        chosen = [item for item in items if item.get("is_up")]
    endpoints: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in chosen:
        ip = item.get("ip", "")
        if not ip or ip in seen:
            continue
        seen.add(ip)
        endpoints.append({**item, "port": port, "url": f"http://{ip}:{port}"})
    return endpoints
