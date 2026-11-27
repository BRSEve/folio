"""Bind Folio to a specific private interface."""

import os
import uvicorn

from .access import lan_address


def main():
    host = os.getenv("FOLIO_LAN_IP", "")
    if not lan_address(host):
        raise SystemExit("请先设置 FOLIO_LAN_IP 为主机当前的局域网 IPv4 地址。")
    print(f"Folio 共享文件库 · http://{host}:8371/", flush=True)
    uvicorn.run(
        "apps.evidence_desk.app:app",
        host=host,
        port=8371,
        workers=1,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
