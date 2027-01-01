"""公共按需 HDR LUT 归一化与大厅、经验值页接入的离线契约测试（不依赖本地截图）。"""

from contextlib import ExitStack
import ctypes
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from _bootstrap import CODE, ensure_path

ensure_path(CODE)


def _import_modules():
    with ExitStack() as stack:
        if sys.platform != "win32" and not hasattr(ctypes, "WinDLL"):
            # 非 Windows 环境仅在导入期间临时打桩 退出后恢复避免污染同进程其他测试
            stack.enter_context(
                mock.patch.object(ctypes, "WinDLL", mock.MagicMock(return_value=mock.MagicMock()), create=True)
            )
        import lobby
        import ocr
        import pack_ocr
        import xp_page

    return lobby, ocr, pack_ocr, xp_page


lobby, ocr, pack_ocr, xp_page = _import_modules()


def _make_unmapped_hdr_frame(height=1080, width=1920):
    frame = np.full((height, width, 3), 52, dtype=np.uint8)
    frame[:700, :80] = 1
    mid_gray = np.linspace(85, 115, width // 2, dtype=np.uint8)[None, :, None]
    frame[300:, width // 4:width // 4 + width // 2] = mid_gray
    frame[500:512, 900:912] = 255
    frame[380:460, 600:960] = (179, 179, 179)
    return frame


def _make_sdr_frame(height=1080, width=1920):
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[: height // 2, :] = 12
    frame[height // 2 :, : width // 2] = 120
    frame[height // 2 :, width // 2 :] = 248
    return frame


class OcrHdrNormalizationTests(unittest.TestCase):
    def test_shared_normalize_hdr_frame_matches_pack_ocr_and_preserves_sdr_zero_copy(self):
        """ocr.normalize_hdr_frame 与 pack_ocr 复用同一实现 且对 SDR 与异常帧零拷贝直通。"""
        self.assertIs(pack_ocr.normalize_hdr_frame, ocr.normalize_hdr_frame)

        hdr = _make_unmapped_hdr_frame()
        mapped = ocr.normalize_hdr_frame(hdr)
        self.assertIsNot(mapped, hdr)
        self.assertGreaterEqual(int(mapped[420, 700, 0]), 250)
        self.assertIs(ocr.normalize_hdr_frame(mapped), mapped)

        sdr = _make_sdr_frame()
        dark = np.full((720, 1280, 3), 12, dtype=np.uint8)
        dark[:80, :80] = 40
        bright_sdr = np.full((720, 1280, 3), 48, dtype=np.uint8)
        bright_sdr[:160, :] = 245
        flat_gray = np.full((720, 1280, 3), 60, dtype=np.uint8)
        dark_ui_32 = np.full((1440, 2560, 3), 32, dtype=np.uint8)
        dark_ui_32[200:260, 300:420] = 89
        dark_ui_32[400:460, 300:420] = 173
        dim_gray = np.full((1080, 1920, 3), 42, dtype=np.uint8)
        dim_gray[200:260, 300:420] = 89
        for sample in (sdr, dark, bright_sdr, flat_gray, dark_ui_32, dim_gray, None):
            with self.subTest(kind=type(sample).__name__):
                self.assertIs(ocr.normalize_hdr_frame(sample), sample)

    def test_lobby_reader_normalizes_hdr_once_and_keeps_sdr_zero_copy(self):
        """LobbyReader.read 对未映射 HDR 帧仅执行一次按需归一化 正常 SDR 帧原样透传。"""
        cfg = ocr.load_config(lobby.CONFIG_NAME, "zh-CN")
        empty = SimpleNamespace(txts=(), scores=(), boxes=None)
        engine = mock.Mock(return_value=empty)
        reader = lobby.LobbyReader(engine, cfg)

        hdr = _make_unmapped_hdr_frame()
        seen_frames = []
        real_crop = lobby.crop

        def spy_crop(img, *args, **kwargs):
            seen_frames.append(img)
            return real_crop(img, *args, **kwargs)

        with (
            mock.patch.object(lobby, "normalize_hdr_frame", wraps=ocr.normalize_hdr_frame) as norm_spy,
            mock.patch.object(lobby, "crop", side_effect=spy_crop),
            mock.patch.object(lobby, "read_name", return_value=None),
        ):
            reader.read(hdr)
            self.assertEqual(norm_spy.call_count, 1)
            self.assertTrue(seen_frames)
            self.assertTrue(all(f is not hdr for f in seen_frames))
            self.assertEqual(len({id(f) for f in seen_frames}), 1)

        sdr = _make_sdr_frame()
        seen_frames.clear()
        with (
            mock.patch.object(lobby, "normalize_hdr_frame", wraps=ocr.normalize_hdr_frame) as norm_spy,
            mock.patch.object(lobby, "crop", side_effect=spy_crop),
            mock.patch.object(lobby, "read_name", return_value=None),
        ):
            reader.read(sdr)
            self.assertEqual(norm_spy.call_count, 1)
            self.assertTrue(seen_frames)
            self.assertTrue(all(f is sdr for f in seen_frames))

    def test_xp_page_normalizes_hdr_once_in_read_rp_and_read_xp(self):
        """xp_page.read_rp 与 read_xp 对未映射 HDR 帧各执行一次按需归一化 正常 SDR 帧零拷贝透传。"""
        cfg = ocr.load_config(xp_page.CONFIG_NAME, "zh-CN")
        empty = SimpleNamespace(txts=(), scores=(), boxes=None)
        engine = mock.Mock(return_value=empty)

        for fn in (xp_page.read_rp, xp_page.read_xp):
            hdr = _make_unmapped_hdr_frame()
            seen_frames = []

            def spy_read_field(_eng, img, *_args, **_kwargs):
                seen_frames.append(img)
                return ""

            with (
                mock.patch.object(xp_page, "normalize_hdr_frame", wraps=ocr.normalize_hdr_frame) as norm_spy,
                mock.patch.object(xp_page, "read_field", side_effect=spy_read_field),
            ):
                fn(engine, hdr, cfg)
                self.assertEqual(norm_spy.call_count, 1, f"{fn.__name__} should normalize HDR once")
                self.assertTrue(seen_frames)
                self.assertTrue(all(f is not hdr for f in seen_frames))
                self.assertEqual(len({id(f) for f in seen_frames}), 1)

            sdr = _make_sdr_frame()
            seen_frames.clear()
            with (
                mock.patch.object(xp_page, "normalize_hdr_frame", wraps=ocr.normalize_hdr_frame) as norm_spy,
                mock.patch.object(xp_page, "read_field", side_effect=spy_read_field),
            ):
                fn(engine, sdr, cfg)
                self.assertEqual(norm_spy.call_count, 1, f"{fn.__name__} should check SDR once")
                self.assertTrue(seen_frames)
                self.assertTrue(all(f is sdr for f in seen_frames))


def main():
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
