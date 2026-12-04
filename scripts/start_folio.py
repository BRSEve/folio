"""Start this Mac's installed Folio LAN service on its current private address."""

import fcntl
import http.client
import ipaddress
import os
from pathlib import Path
import plistlib
import re
import secrets
import ssl
import subprocess
import tempfile
import time


ROOT = Path.home() / "Library/Application Support/Folio LAN"
LABEL = "local.folio.evidence-desk-private-lan"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
DOMAIN = f"gui/{os.getuid()}"
JOB = DOMAIN + "/" + LABEL
CA = ROOT / "certs/Folio-LAN-CA.pem"
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def lan_ip(previous):
    interfaces = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True)
    candidates = {}
    for block in re.split(r"\n(?=\S)", interfaces):
        device = re.match(r"(en\d+|bridge\d+):", block)
        for value in re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", block):
            if device and any(ipaddress.ip_address(value) in net for net in PRIVATE):
                candidates[device[1]] = value
    if previous in candidates.values():
        return previous
    route = subprocess.run(["/sbin/route", "-n", "get", "default"], capture_output=True, text=True)
    default = re.search(r"interface:\s+(\S+)", route.stdout)
    if default and default[1] in candidates:
        return candidates[default[1]]
    if len(set(candidates.values())) == 1:
        return next(iter(candidates.values()))
    raise SystemExit(f"无法确定唯一的局域网地址。当前接口 {candidates}")


def certificate(env, name):
    current = Path(env["FOLIO_TLS_CERT"])
    openssl = "/usr/bin/openssl"
    verify = subprocess.run([openssl, "verify", "-CAfile", str(CA), str(current)], capture_output=True)
    if verify.returncode == 0:
        cert = ssl._ssl._test_decode_cert(str(current))
        names = set(cert.get("subjectAltName", ()))
        if ("DNS", name) in names and ssl.cert_time_to_seconds(cert["notAfter"]) > time.time() + 86400:
            return current
    with tempfile.TemporaryDirectory(dir=CA.parent) as tmp:
        directory = Path(tmp)
        csr, pem, extensions = (directory / part for part in ("server.csr", "server.pem", "extensions"))
        extensions.write_text(f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                              f"extendedKeyUsage=serverAuth\nsubjectAltName=DNS:{name}\n")
        subprocess.run([openssl, "req", "-new", "-key", env["FOLIO_TLS_KEY"],
                        "-subj", "/CN=" + name, "-out", csr], check=True)
        serial = secrets.token_hex(16)
        subprocess.run([openssl, "x509", "-req", "-in", csr, "-CA", CA, "-CAkey", CA.parent / "lan-ca.key",
                        "-set_serial", "0x" + serial, "-days", "365", "-sha256", "-extfile", extensions,
                        "-out", pem], check=True)
        subprocess.run([openssl, "verify", "-CAfile", CA, pem], check=True, stdout=subprocess.DEVNULL)
        target = CA.parent / ("folio-server-" + serial + ".pem")
        pem.replace(target)
        return target


def launch(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], check=check, capture_output=True)


def bootstrap():
    for _ in range(20):
        result = launch("bootstrap", DOMAIN, str(PLIST), check=False)
        if not result.returncode:
            return
        time.sleep(.5)
    raise RuntimeError(result.stderr.decode().strip())


def write_plist(payload):
    with tempfile.NamedTemporaryFile(dir=PLIST.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, PLIST)


def healthy(name, sha):
    conn = http.client.HTTPSConnection(name, 8371, timeout=2, context=ssl.create_default_context(cafile=str(CA)))
    try:
        conn.request("GET", "/")
        response = conn.getresponse()
        return response.status == 200 and (not sha or response.getheader("X-Folio-Commit") == sha)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def start():
    original = PLIST.read_bytes()
    config = plistlib.loads(original)
    env = config["EnvironmentVariables"]
    ip = lan_ip(env["FOLIO_LAN_IP"])
    hostname = subprocess.check_output(["/usr/sbin/scutil", "--get", "LocalHostName"], text=True).strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,61}[a-z0-9]|[a-z0-9]", hostname):
        raise SystemExit("Mac 本地主机名无效。")
    name = hostname + ".local"
    cert = certificate(env, name)
    settings = dict(FOLIO_LAN_IP=ip, FOLIO_TLS_NAME=name, FOLIO_TLS_CERT=str(cert))
    changed = any(env.get(key) != value for key, value in settings.items())
    loaded = launch("print", JOB, check=False).returncode == 0
    sha = env.get("FOLIO_RELEASE_SHA")
    if changed or not loaded or not healthy(name, sha):
        if loaded:
            launch("bootout", JOB)
        try:
            if changed:
                env.update(settings)
                write_plist(plistlib.dumps(config))
            bootstrap()
            for _ in range(50):
                if healthy(name, sha):
                    break
                time.sleep(.4)
            else:
                raise RuntimeError("Folio 未通过 HTTPS 启动检查。")
        except BaseException:
            launch("bootout", JOB, check=False)
            if changed:
                write_plist(original)
            if loaded:
                bootstrap()
            raise
    print(f"Folio 已启动  https://{name}:8371/  (监听 {ip}:8371)")


if __name__ == "__main__":
    with (ROOT / "start.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        start()
