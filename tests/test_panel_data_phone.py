"""设置页手机传战绩并发契约测试：锁外准备资源、原子切换会话与并发取消防滞留。

运行：python tests/test_panel_data_phone.py
"""

from contextlib import closing
import ctypes
import ipaddress
import mimetypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import _bootstrap

_bootstrap.ensure_path(_bootstrap.CODE)

if sys.platform != "win32":
    # 此处有意为之 仅非 Windows 环境补齐顶层导入所需的标准库占位
    mimetypes.init()
    _fake_winreg = MagicMock()
    _fake_winreg.OpenKey.side_effect = OSError
    _fake_winreg.CreateKeyEx.side_effect = OSError
    sys.modules.setdefault("winreg", _fake_winreg)
    sys.modules.setdefault("msvcrt", MagicMock())
    sys.modules.setdefault("winsound", MagicMock())
    if not hasattr(ctypes, "WinDLL"):
        ctypes.WinDLL = MagicMock(return_value=MagicMock())
    if not hasattr(ctypes, "windll"):
        ctypes.windll = MagicMock()
    if not hasattr(ctypes, "WINFUNCTYPE"):
        ctypes.WINFUNCTYPE = ctypes.CFUNCTYPE

import panel_app  # noqa: E402
import panel_data  # noqa: E402
import phone_transfer  # noqa: E402
import storage  # noqa: E402


class PanelDataPhoneConcurrencyTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        path = Path(folder) / "evo.db"
        with closing(storage.connect(path)) as conn:
            storage.insert_match(
                conn,
                {"started_at": "2026-12-01 12:00:00", "player_name": "并发测试玩家", "kills": 2},
            )
        self.enterContext(patch.dict(panel_app.app.config, DB=path))
        self.enterContext(
            patch.object(
                phone_transfer,
                "interfaces",
                return_value={"127.0.0.1": ("测试网卡", ipaddress.IPv4Network("127.0.0.0/8"))},
            )
        )
        self.enterContext(patch.object(panel_data, "_phone_session", None))
        self.addCleanup(self._cleanup_active_session)

    def _cleanup_active_session(self):
        current = panel_data._phone_session
        panel_data._phone_session = None
        if current is not None:
            current[1].stop()

    def _post(self, action, session_id, **fields):
        with panel_app.app.test_client() as client:
            return client.post(
                "/settings/phone-transfer",
                data={
                    "action": action,
                    "session": session_id,
                    "token": panel_app.app.config["TOKEN"],
                    **fields,
                },
            )

    def _assert_closed(self, transfer):
        closed = _bootstrap.wait_until(lambda: transfer.server.socket.fileno() == -1, timeout=3.0)
        self.assertTrue(closed, "传输监听套接字应在取消后及时关闭")
        self.assertFalse(transfer.payload)

    def test_state_and_cancel_do_not_block_during_write_csv_and_cancel_stops_stale_transfer(self):
        session_id = str(uuid4())
        entered_csv = threading.Event()
        release_csv = threading.Event()
        real_write_csv = storage.write_csv
        created_transfers = []
        stop_lock_states = []
        real_transfer_cls = phone_transfer.Transfer

        def gated_write_csv(conn, buf):
            entered_csv.set()
            release_csv.wait(timeout=2.0)
            return real_write_csv(conn, buf)

        def tracked_transfer(*args, **kwargs):
            transfer = real_transfer_cls(*args, **kwargs)
            orig_stop = transfer.stop

            def wrapped_stop(*stop_args, **stop_kwargs):
                stop_lock_states.append(panel_data._phone_lock.locked())
                return orig_stop(*stop_args, **stop_kwargs)

            transfer.stop = wrapped_stop
            created_transfers.append(transfer)
            return transfer

        start_result = {}

        def run_start():
            start_result["reply"] = self._post("start", session_id)

        with (
            patch.object(storage, "write_csv", side_effect=gated_write_csv),
            patch.object(phone_transfer, "Transfer", side_effect=tracked_transfer),
        ):
            worker = threading.Thread(target=run_start, daemon=True)
            worker.start()
            self.assertTrue(entered_csv.wait(timeout=2.0), "start 应进入 write_csv")

            state_done = threading.Event()
            state_box = {}

            def run_state():
                t0 = time.monotonic()
                state_box["reply"] = self._post("state", session_id)
                state_box["elapsed_ms"] = (time.monotonic() - t0) * 1000.0
                state_done.set()

            cancel_done = threading.Event()
            cancel_box = {}

            def run_cancel():
                t0 = time.monotonic()
                cancel_box["reply"] = self._post("cancel", session_id)
                cancel_box["elapsed_ms"] = (time.monotonic() - t0) * 1000.0
                cancel_done.set()

            try:
                t_state = threading.Thread(target=run_state, daemon=True)
                t_state.start()
                self.assertTrue(state_done.wait(timeout=0.2), "write_csv 期间 state 不应被 _phone_lock 阻塞")
                self.assertLess(state_box["elapsed_ms"], 50.0)
                self.assertEqual(state_box["reply"].status_code, 200)
                self.assertEqual(state_box["reply"].get_json()["state"], "cancelled")

                t_cancel = threading.Thread(target=run_cancel, daemon=True)
                t_cancel.start()
                self.assertTrue(cancel_done.wait(timeout=0.2), "write_csv 期间 cancel 不应被 _phone_lock 阻塞")
                self.assertLess(cancel_box["elapsed_ms"], 50.0)
                self.assertEqual(cancel_box["reply"].status_code, 200)
                self.assertEqual(cancel_box["reply"].get_json()["state"], "cancelled")
            finally:
                release_csv.set()
                worker.join(timeout=3.0)

        self.assertFalse(worker.is_alive(), "start 线程应正常退出")
        self.assertIsNone(panel_data._phone_session, "启动期间被 cancel 后不应残留活跃会话")
        self.assertEqual(len(created_transfers), 1)
        self.assertEqual(created_transfers[0].state(), "cancelled")
        self.assertEqual(stop_lock_states, [False], "过期的 Transfer 应在锁外调用 stop")
        self._assert_closed(created_transfers[0])

    def test_failed_start_preserves_existing_session_and_cancel_during_transfer_init_stops_stale(self):
        first_session = str(uuid4())
        first_reply = self._post("start", first_session)
        self.assertEqual(first_reply.status_code, 200)
        first_transfer = panel_data._phone_session[1]

        # 第二次 start 在导出失败时不得提前停止已有会话
        second_session = str(uuid4())
        with patch.object(storage, "write_csv", return_value=False):
            failed_reply = self._post("start", second_session)
        self.assertEqual(failed_reply.status_code, 409)
        self.assertIs(panel_data._phone_session[1], first_transfer)
        self.assertEqual(first_transfer.state(), "waiting")
        self.assertEqual(self._post("state", first_session).get_json()["state"], "waiting")

        # start 阻塞在 Transfer 构造阶段时 并发 cancel 应立即返回并阻止新会话滞留且不破坏已有会话
        third_session = str(uuid4())
        entered_transfer = threading.Event()
        release_transfer = threading.Event()
        real_transfer_cls = phone_transfer.Transfer
        created = []

        def gated_transfer(*args, **kwargs):
            entered_transfer.set()
            release_transfer.wait(timeout=2.0)
            t = real_transfer_cls(*args, **kwargs)
            created.append(t)
            return t

        def run_third_start():
            self._post("start", third_session)

        with patch.object(phone_transfer, "Transfer", side_effect=gated_transfer):
            worker = threading.Thread(target=run_third_start, daemon=True)
            worker.start()
            self.assertTrue(entered_transfer.wait(timeout=2.0), "start 应进入 Transfer 构造")

            cancel_done = threading.Event()
            cancel_box = {}

            def run_cancel():
                t0 = time.monotonic()
                cancel_box["reply"] = self._post("cancel", third_session)
                cancel_box["elapsed_ms"] = (time.monotonic() - t0) * 1000.0
                cancel_done.set()

            try:
                t_cancel = threading.Thread(target=run_cancel, daemon=True)
                t_cancel.start()
                self.assertTrue(cancel_done.wait(timeout=0.2), "Transfer 构造期间 cancel 不应被 _phone_lock 阻塞")
                self.assertLess(cancel_box["elapsed_ms"], 50.0)
                self.assertEqual(cancel_box["reply"].status_code, 200)
            finally:
                release_transfer.set()
                worker.join(timeout=3.0)

        self.assertFalse(worker.is_alive())
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].state(), "cancelled")
        self._assert_closed(created[0])
        self.assertIs(panel_data._phone_session[1], first_transfer)
        self.assertEqual(first_transfer.state(), "waiting")

        # 清理第一个有效会话并确认 stop 在锁外执行
        first_stop_locked = []
        orig_first_stop = first_transfer.stop

        def tracked_first_stop(*args, **kwargs):
            first_stop_locked.append(panel_data._phone_lock.locked())
            return orig_first_stop(*args, **kwargs)

        first_transfer.stop = tracked_first_stop
        cancel_first = self._post("cancel", first_session)
        self.assertEqual(cancel_first.status_code, 200)
        self.assertEqual(cancel_first.get_json()["state"], "cancelled")
        self.assertEqual(first_stop_locked, [False])
        self._assert_closed(first_transfer)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PanelDataPhoneConcurrencyTest)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
