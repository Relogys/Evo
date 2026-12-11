"""设置页扫码传战绩：校验同一份 CSV、一次性凭证、取消和超时。

弹窗 panel/static/phone_transfer.js、panel/templates/_phone_transfer.html 调的就是这里测的接口。
"""

import base64
from contextlib import closing
from hashlib import sha256
import http.client
import ipaddress
import ssl
from tempfile import TemporaryDirectory
from pathlib import Path
from time import sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

import fake_game  # noqa: F401  添加 code/ 到搜索路径
import panel_app
import panel_data
import phone_transfer
import qr
import storage


class PhoneTransferTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        path = Path(folder) / "evo.db"
        with closing(storage.connect(path)) as conn:
            storage.insert_match(conn, {"started_at": "2026-12-01 12:00:00",
                                        "player_name": "扫码玩家", "kills": 0})
        self.enterContext(patch.dict(panel_app.app.config, DB=path))
        self.enterContext(patch.object(phone_transfer, "interfaces",
                                       return_value={"127.0.0.1": ("测试", ipaddress.IPv4Network("127.0.0.0/8"))}))
        self.enterContext(patch.object(panel_data, "_phone_session", None))
        self.client = panel_app.app.test_client()
        self.session = str(uuid4())
        self.addCleanup(self.post, "cancel")

    def post(self, action, **fields):
        return self.client.post("/settings/phone-transfer", data={
            "action": action, "session": self.session, "token": panel_app.app.config["TOKEN"], **fields
        })

    def start(self):
        reply = self.post("start")
        self.assertEqual(reply.status_code, 200)
        transfer = panel_data._phone_session[1]
        image = reply.get_json()["image"]
        self.assertEqual(base64.b64decode(image.split(",", 1)[1]), qr.svg(transfer.code).encode())
        return transfer

    def fetch(self, transfer, authorized=True):
        _, _, host, port, fingerprint, token = transfer.code.split(":")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with closing(http.client.HTTPSConnection(host, int(port), context=context, timeout=3)) as connection:
            connection.connect()
            self.assertEqual(sha256(connection.sock.getpeercert(binary_form=True)).hexdigest(), fingerprint)
            headers = {"Authorization": "Bearer " + token} if authorized else {}
            connection.request("GET", "/records.csv", headers=headers)
            response = connection.getresponse()
            return response.status, response.read()

    def assert_closed(self, transfer):
        for _ in range(30):
            if transfer.server.socket.fileno() == -1:
                break
            sleep(.05)
        self.assertEqual(transfer.server.socket.fileno(), -1)
        self.assertFalse(transfer.payload)

    def test_same_csv_and_single_use(self):
        self.assertEqual(self.post("start", token="invalid").status_code, 403)
        transfer = self.start()
        self.assertEqual(self.fetch(transfer, authorized=False)[0], 404)
        self.assertEqual(self.post("state").get_json()["state"], "waiting")
        manual = self.client.get("/export.csv").data
        self.assertEqual(self.fetch(transfer), (200, manual))
        self.assertEqual(self.post("state").get_json()["state"], "sent")
        self.assert_closed(transfer)

    def test_cancel_and_expire(self):
        transfer = self.start()
        self.assertEqual(self.post("cancel").get_json()["state"], "cancelled")
        self.assert_closed(transfer)
        transfer = phone_transfer.Transfer("127.0.0.1", ipaddress.IPv4Network("127.0.0.0/8"), b"csv", ttl=.1)
        self.assert_closed(transfer)
        self.assertEqual(transfer.state(), "expired")


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PhoneTransferTest)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
