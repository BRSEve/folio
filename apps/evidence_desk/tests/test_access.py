"""Test peer, host, origin and login independently of a real LAN device."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from apps.evidence_desk import access

LAN = "192.168.20.3"
PHONE = "192.168.20.7"


def request(peer=PHONE, host=LAN + ":8371", method="GET", scheme="https", **headers):
    return SimpleNamespace(
        client=SimpleNamespace(host=peer),
        method=method,
        url=SimpleNamespace(scheme=scheme, hostname=host.split(":")[0]),
        headers={"host": host, **headers},
    )


class LANTests(unittest.TestCase):
    def test_private_peer_host_and_tls(self):
        with patch.object(access, "LAN", LAN):
            for peer in [PHONE, LAN, "192.168.20.8"]:
                self.assertIsNone(access.check_access(request(peer=peer)))
            for req in [request(peer="203.0.113.1"), request(host="localhost:8371"), request(scheme="http")]:
                self.assertEqual(access.check_access(req).status_code, 403)

    def test_browser_write_origin(self):
        with patch.object(access, "LAN", LAN):
            self.assertIsNone(
                access.check_access(
                    request(method="POST", origin="https://" + LAN + ":8371")
                )
            )
            for req in [
                request(method="POST"),
                request(method="PUT", origin="https://elsewhere.test"),
                request(method="DELETE"),
            ]:
                self.assertEqual(access.check_access(req).status_code, 403)

    def test_loopback_default_denies_remote_peer(self):
        with patch.object(access, "LAN", ""):
            self.assertIsNone(
                access.check_access(request(peer="127.0.0.1", host="localhost:8371"))
            )
            self.assertEqual(
                access.check_access(request(host="localhost:8371")).status_code, 403
            )
