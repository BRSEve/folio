"""Restrict the listener and browser origin while sharing one LAN library."""

import ipaddress
import os

from fastapi.responses import JSONResponse

LAN = os.getenv("FOLIO_LAN_IP", "")
PRIVATE = tuple(
    ipaddress.ip_network(net)
    for net in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
    )
)


def lan_address(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return any(ip in net for net in PRIVATE)


if LAN and not lan_address(LAN):
    raise RuntimeError("FOLIO_LAN_IP 需要填写服务主机的局域网 IPv4 地址。")


def check_access(request):
    host = request.headers.get("host", "")
    peer = request.client.host if request.client else ""
    if LAN:
        allowed = host == f"{LAN}:8371" and lan_address(peer)
    else:
        allowed = peer in {"127.0.0.1", "::1"} and request.url.hostname in {
            "127.0.0.1",
            "::1",
            "localhost",
        }
    if not allowed:
        return JSONResponse(
            {"detail": "访问地址不在工作台的服务范围内。"}, status_code=403
        )
    origin = request.headers.get("origin")
    if (
        origin is not None or (LAN and request.method == "POST")
    ) and origin != f"{request.url.scheme}://{host}":
        return JSONResponse({"detail": "需要同源请求。"}, status_code=403)
    return None
