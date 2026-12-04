"""Bind Folio to a private interface and serve HTTPS directly."""

import os
from pathlib import Path

import uvicorn

from .access import TLS_NAME, lan_address


def main():
    host = os.getenv("FOLIO_LAN_IP", "")
    if not lan_address(host):
        raise SystemExit("请设置 FOLIO_LAN_IP 为主机当前的局域网 IPv4 地址。")
    cert, key = (os.getenv(name) for name in ("FOLIO_TLS_CERT", "FOLIO_TLS_KEY"))
    if not cert or not key or not all(Path(p).is_file() for p in (cert, key)):
        raise SystemExit("请设置 FOLIO_TLS_CERT 和 FOLIO_TLS_KEY，使用手机和电脑均信任的证书。")
    print(f"Folio · https://{TLS_NAME or host}:8371/", flush=True)
    uvicorn.run("apps.evidence_desk.app:app", host=host, port=8371, workers=1, proxy_headers=False, access_log=False, ssl_certfile=cert, ssl_keyfile=key)


if __name__ == "__main__":
    main()
