"""托盘退出：消息循环不中断、并发退出只收尾一次、停止消息丢失时仍能退出。

用 pystray 自己的隐藏窗口收测试消息，不在桌面上显示图标，不操作玩家的窗口或数据。
"""

import ctypes
import sys
import threading
import unittest
from ctypes import wintypes
from unittest import mock

import fake_game  # noqa: F401 先设置临时数据目录
import evo_app
from pystray import Icon
from pystray._util import win32


class TrayExitTests(unittest.TestCase):
    def setUp(self):
        self.icon, self.recorder, self.panel = mock.Mock(), mock.Mock(), mock.Mock()
        self.wake, self.logger = threading.Event(), mock.Mock()
        self.shutdown = evo_app.TrayShutdown(self.icon, self.recorder, self.panel, self.wake, self.logger)

    def test_message_loop(self):
        # 真的走 Win32 消息循环。第一条消息发起退出，第二条消息放行记录线程。
        # 若回调自己等记录线程，第二条消息只能等到超时后才收到。
        icon = Icon("EvoExitTest")
        self.shutdown.icon = icon
        entered, release = threading.Event(), threading.Event()
        completed = []

        def save():
            entered.set()
            completed.append(release.wait(5))

        def request(_w, _l):
            self.shutdown.request("退出")
            win32.PostMessage(icon._hwnd, win32.WM_USER + 102, 0, 0)

        def again(_w, _l):
            self.shutdown.request("再次退出")
            release.set()

        self.recorder.quit.side_effect = save
        icon._message_handlers[win32.WM_USER + 101] = request
        icon._message_handlers[win32.WM_USER + 102] = again
        with mock.patch.object(icon, "stop", wraps=icon.stop) as stop:
            try:
                icon.run(setup=lambda ic: win32.PostMessage(ic._hwnd, win32.WM_USER + 101, 0, 0))
            finally:
                self.shutdown.loop_finished()
        self.assertTrue(entered.is_set() and self.wake.is_set())
        self.assertEqual(completed, [True])
        self.panel.close.assert_called_once_with()
        stop.assert_called_once_with()
        self.logger.info.assert_called_once_with("退出")
        self.logger.warning.assert_not_called()

    def test_concurrent_requests(self):
        stopped = threading.Event()
        self.icon.stop.side_effect = stopped.set
        start = threading.Barrier(3)

        def request(reason):
            start.wait()
            self.shutdown.request(reason)

        threads = [threading.Thread(target=request, args=(r,)) for r in ("托盘", "更新", "搬家")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(3)
        self.assertTrue(stopped.wait(3))
        self.shutdown.loop_finished()
        self.assertTrue(self.shutdown.stopping.is_set())
        self.assertFalse(self.icon.visible)
        self.logger.info.assert_called_once()
        self.recorder.quit.assert_called_once_with()
        self.panel.close.assert_called_once_with()
        self.icon.stop.assert_called_once_with()

    def test_errors_do_not_skip_later_steps(self):
        self.recorder.quit.side_effect = RuntimeError("记录出错")
        self.panel.close.side_effect = RuntimeError("面板出错")
        self.icon.stop.side_effect = RuntimeError("托盘出错")
        self.shutdown._close("退出")
        self.assertEqual(self.logger.exception.call_count, 3)
        self.panel.close.assert_called_once_with()
        self.icon.stop.assert_called_once_with()
        self.assertTrue(self.shutdown._can_exit.is_set())

    def test_menu_during_exit(self):
        # 走 main 真正绑定的菜单和另外两个退出入口，不启动游戏检测、面板、联网或更新。
        import updater

        stopped = threading.Event()
        self.icon.stop.side_effect = stopped.set

        def run(setup):
            show, pause, _, quit_app = self.icon.menu.items
            quit_app(self.icon)
            show(self.icon)
            pause(self.icon)
            quit_app(self.icon)
            update.call_args.kwargs["quit_app"]()
            move.call_args.kwargs["quit_app"]()
            self.assertTrue(stopped.wait(3))

        self.icon.run.side_effect = run
        with (
            mock.patch.object(sys, "argv", ["evo_app.py", "--background"]),
            mock.patch.object(threading, "excepthook"),
            mock.patch.object(evo_app, "already_running", return_value=False),
            mock.patch.object(evo_app, "hold_app_mutex"),
            mock.patch.object(evo_app, "setup_logging", return_value=self.logger),
            mock.patch.object(evo_app.autostart, "after_start"),
            mock.patch.object(evo_app.pystray, "Icon", return_value=self.icon),
            mock.patch.object(evo_app, "Recorder", return_value=self.recorder),
            mock.patch.object(evo_app, "PanelServer", return_value=self.panel),
            mock.patch.object(updater, "connect") as update,
            mock.patch.object(evo_app.data_move, "connect") as move,
        ):
            evo_app.main()
        self.recorder.toggle_pause.assert_not_called()
        self.panel.open.assert_not_called()
        self.recorder.quit.assert_called_once_with()
        self.panel.close.assert_called_once_with()
        self.icon.stop.assert_called_once_with()
        self.logger.info.assert_called_with("Evo 已退出")

    def test_lost_stop_message(self):
        # pystray 已把 _running 清掉，实际消息循环还在。第二次 stop() 不会再投递消息。
        icon = Icon("EvoLostStopTest")
        self.shutdown.icon = icon
        self.shutdown.STOP_WAIT = 0.2
        with mock.patch.object(icon, "_stop") as lost:
            try:
                icon.run(setup=lambda _ic: self.shutdown.request("退出"))
            finally:
                self.shutdown.loop_finished()
        lost.assert_called_once_with()
        self.logger.warning.assert_called_once()
        self.logger.error.assert_not_called()

    def test_nested_loop_consumes_quit(self):
        # 模拟右键菜单的内层消息循环取走 WM_QUIT，外层 GetMessage 还在等。
        icon = Icon("EvoNestedLoopTest")
        self.shutdown.icon = icon
        self.shutdown.STOP_WAIT = 0.2
        consumed = threading.Event()

        def nested(_w, _l):
            self.shutdown.request("退出")
            message = wintypes.MSG()
            while win32.GetMessage(ctypes.byref(message), None, 0, 0) > 0:
                win32.DispatchMessage(ctypes.byref(message))
            if message.message == evo_app.WM_QUIT:
                consumed.set()

        icon._message_handlers[win32.WM_USER + 103] = nested
        try:
            icon.run(setup=lambda ic: win32.PostMessage(ic._hwnd, win32.WM_USER + 103, 0, 0))
        finally:
            self.shutdown.loop_finished()
        self.assertTrue(consumed.is_set())
        self.logger.warning.assert_called_once()
        self.logger.error.assert_not_called()

    def test_unresponsive_loop(self):
        self.shutdown.CLEANUP_WAIT = self.shutdown.STOP_WAIT = self.shutdown.QUIT_WAIT = 0
        with mock.patch.object(evo_app, "_user32") as windows, mock.patch.object(evo_app, "os") as system:
            windows.PostThreadMessageW.return_value = False
            self.shutdown._watch()
            windows.PostThreadMessageW.assert_called_once_with(threading.get_native_id(), evo_app.WM_QUIT, 0, 0)
            system._exit.assert_called_once_with(1)

    def test_recording_budget(self):
        recorder = evo_app.Recorder(self.logger.info)
        recorder._loop_thread = mock.Mock()
        recorder.quit()
        self.assertTrue(recorder._quit.is_set() and recorder._wake.is_set())
        wait = recorder._loop_thread.join.call_args.kwargs["timeout"]
        self.assertLess(evo_app.COLLECT_EXIT_WAIT, wait)
        self.assertLess(wait, self.shutdown.CLEANUP_WAIT)
        self.assertLess(self.shutdown.CLEANUP_WAIT + self.shutdown.STOP_WAIT + self.shutdown.QUIT_WAIT,
                        evo_app.data_move.OLD_EXIT_WAIT)


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TrayExitTests)
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
