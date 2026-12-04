"""Restrict the listener and browser origin for the private workbench."""

import ipaddress
import os
import re

from fastapi.responses import JSONResponse

LAN = os.getenv("FOLIO_LAN_IP", "")
TLS_NAME = os.getenv("FOLIO_TLS_NAME", "")
PRIVATE = tuple(ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lan_address(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        return False
    return any(ip in net for net in PRIVATE)


if LAN and not lan_address(LAN):
    raise RuntimeError("FOLIO_LAN_IP 需要填写服务主机的局域网 IPv4 地址。")
if TLS_NAME and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,252}", TLS_NAME):
    raise RuntimeError("FOLIO_TLS_NAME 需要填写证书中的主机名。")


def check_access(request):
    host = request.headers.get("host", "")
    peer = request.client.host if request.client else ""
    if LAN:
        allowed_hosts = {f"{name}:8371" for name in (LAN, TLS_NAME) if name}
        allowed = host in allowed_hosts and lan_address(peer) and request.url.scheme == "https"
    else:
        allowed = peer in {"127.0.0.1", "::1"} and request.url.hostname in {"127.0.0.1", "::1", "localhost"}
    if not allowed:
        return JSONResponse({"detail": "访问地址不在工作台的服务范围内。"}, status_code=403)
    origin = request.headers.get("origin")
    if (origin is not None or request.method in {"POST", "PUT", "PATCH", "DELETE"}) and origin != f"{request.url.scheme}://{host}":
        return JSONResponse({"detail": "需要同源请求。"}, status_code=403)
    return None
