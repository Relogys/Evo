"""虚拟局域网单端口 Keep-Alive TLS 双向零落盘分段流直连复盘测试。"""

import hashlib
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fake_game import _TEMP  # noqa: F401 隔离临时数据目录

import panel_app
import panel_duo_vlan
import panel_recordings
import recording_duo_vlan as vlan
import recording_duo_vlan_net as vlan_net
import recording_room_media as rrm
import recording_share_pack as rsp
import storage

_FakeAddr = namedtuple("_FakeAddr", ["family", "address", "netmask"])
_FakeStat = namedtuple("_FakeStat", ["isup"])

FORBIDDEN_PRIVACY_TOKENS = (
    "player_name",
    "evo_db",
    "identity_short",
    "platform",
    "account",
    "obs",
    "options",
    "encoder",
    ":\\",
)


def _fake_fmp4(tag: bytes = b"host", size: int = 8192) -> bytes:
    head = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomavc1moov....moof....mdat"
    body = (tag * ((size // max(1, len(tag))) + 1))[:size]
    return head + body


class _FakeEncoder:
    def __init__(self, tag: bytes = b"part", duration: float = 90.0, game_track: int | None = 0):
        self.tag = tag
        self.clip_duration = duration
        self.game_track = game_track
        self.calls = []
        self.cancelled = False

    def cancel_current(self):
        self.cancelled = True

    def encode_part(self, index: int, *, rate: int = 1500, serial: int | None = None, cancel=None) -> dict:
        lo, hi = rrm.segment(index, self.clip_duration)
        data = _fake_fmp4(self.tag + f"-{index}-{rate}".encode("ascii"), size=8192)
        self.calls.append((index, rate, serial))
        return {
            "index": index,
            "lo": lo,
            "hi": hi,
            "rate": rate,
            "serial": serial or 1,
            "size": len(data),
            "hash": hashlib.sha256(data).hexdigest(),
            "bytes": data,
            "audio": self.game_track is not None,
            "encoder": "h264_nvenc",
        }


class _FakeHttpSocket:
    def __init__(self, payload: bytes):
        self._payload = memoryview(payload)
        self._offset = 0
        self.bytes_read = 0
        self.recv_calls = 0
        self.closed = False

    def settimeout(self, timeout):
        pass

    def sendall(self, data: bytes):
        pass

    def recv(self, size: int) -> bytes:
        self.recv_calls += 1
        if self._offset >= len(self._payload):
            return b""
        end = min(len(self._payload), self._offset + size)
        chunk = bytes(self._payload[self._offset:end])
        self._offset = end
        self.bytes_read += len(chunk)
        return chunk

    def shutdown(self, how):
        pass

    def close(self):
        self.closed = True


def _port_open(ip: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _raw_pinned_request(ip: str, port: int, fingerprint: str, method: str, path: str, headers: dict, body: bytes = b""):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = socket.create_connection((ip, port), timeout=3.0)
    tls = ctx.wrap_socket(raw, server_hostname=ip)
    try:
        peer_der = tls.getpeercert(binary_form=True) or b""
        actual = hashlib.sha256(peer_der).hexdigest()
        if not secrets.compare_digest(actual, fingerprint):
            raise AssertionError("unexpected cert fingerprint")
        req_headers = {"Host": f"{ip}:{port}", "Connection": "close", **headers}
        if body:
            req_headers["Content-Length"] = str(len(body))
        head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in req_headers.items()) + "\r\n"
        tls.sendall(head.encode("latin-1") + body)
        buf = bytearray()
        while True:
            chunk = tls.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
        sep = buf.find(b"\r\n\r\n")
        head_lines = buf[:sep].decode("latin-1").split("\r\n")
        status = int(head_lines[0].split(" ", 2)[1])
        resp_body = bytes(buf[sep + 4:])
        return status, resp_body
    finally:
        try:
            tls.close()
        except OSError:
            pass


def _clean_raw_meta(started: datetime | None = None) -> dict:
    ts = (started or datetime(2026, 12, 26, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))).isoformat()
    return {
        "started": ts,
        "first_frame": 0.25,
        "audio": {"tracks": ["game"], "device": "SecretMic"},
        "size": [1920, 1080],
        "obs": {"path": r"C:\Users\secret\obs"},
        "options": {"fps": 60},
        "encoder": "obs_nvenc_h264_tex",
        "match": {
            "legend": "恶灵",
            "map": "世界尽头",
            "mode": "ranked",
            "account": {
                "player_name": "SecretPilot",
                "evo_db": "evo.db",
                "identity_short": "deadbeef",
                "platform": "steam",
            },
        },
        "events": [
            {"t": 10.0, "kind": "kill", "kills": 1},
            {"t": 22.0, "kind": "knocked", "extra": "drop"},
            {"t": 45.0, "kind": "champion"},
        ],
    }


class VlanUnitTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="evo-vlan-unit-")).resolve()
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def test_modular_split_and_light_imports(self):
        code_dir = Path(__file__).resolve().parent.parent / "code"
        for name in (
            "recording_room_media.py",
            "recording_duo_vlan_net.py",
            "recording_duo_vlan_stream.py",
            "recording_duo_vlan_host.py",
            "recording_duo_vlan_guest.py",
            "recording_duo_vlan.py",
            "panel_duo_vlan.py",
        ):
            self.assertTrue((code_dir / name).is_file(), f"缺少模块文件 code/{name}")
        heavy = ("numpy", "cv2", "recording_alignment", "recording_alignment_media", "recording_matching", "psutil", "cryptography")
        probe = (
            "import sys, recording_room_media, recording_duo_vlan_net, recording_duo_vlan_stream, "
            "recording_duo_vlan_host, recording_duo_vlan_guest, recording_duo_vlan, panel_duo_vlan; "
            f"print(','.join(m for m in {heavy!r} if m in sys.modules))"
        )
        proc = subprocess.run([sys.executable, "-c", probe], cwd=code_dir, capture_output=True, text=True, check=True)
        loaded = [m for m in proc.stdout.strip().split(",") if m]
        self.assertEqual(loaded, [], f"直连模块不应在顶层加载重依赖：{loaded}")

    def test_vlan_interfaces_five_tier_ranking_proxy_filter_and_cross_subnet(self):
        stats = {
            "Tailscale": _FakeStat(True),
            "EasyTier": _FakeStat(True),
            "ZeroTier One": _FakeStat(True),
            "OrayBoxVPN": _FakeStat(True),
            "WLAN": _FakeStat(True),
            "Ethernet2": _FakeStat(True),
            "UnknownCGNAT": _FakeStat(True),
            "UU Accelerator TUN": _FakeStat(True),
            "UU Stub": _FakeStat(True),
            "WireGuard0": _FakeStat(True),
            "Clash Meta": _FakeStat(True),
            "mihomo-tun": _FakeStat(True),
            "sing-box": _FakeStat(True),
            "Radmin VPN": _FakeStat(True),
            "EthernetBad26": _FakeStat(True),
            "PublicNIC": _FakeStat(True),
        }
        addrs = {
            "Tailscale": [_FakeAddr(socket.AF_INET, "100.64.12.34", "255.255.255.255")],
            "EasyTier": [_FakeAddr(socket.AF_INET, "192.168.191.2", "255.255.255.0")],
            "ZeroTier One": [_FakeAddr(socket.AF_INET, "10.147.17.4", "255.255.255.0")],
            "OrayBoxVPN": [_FakeAddr(socket.AF_INET, "172.16.10.3", "255.255.255.0")],
            "WLAN": [_FakeAddr(socket.AF_INET, "192.168.1.50", "255.255.255.0")],
            "Ethernet2": [_FakeAddr(socket.AF_INET, "192.168.50.8", "255.255.255.0")],
            "UnknownCGNAT": [_FakeAddr(socket.AF_INET, "100.88.1.2", "255.255.255.0")],
            "UU Accelerator TUN": [_FakeAddr(socket.AF_INET, "10.144.0.5", "255.255.255.255")],
            "UU Stub": [_FakeAddr(socket.AF_INET, "10.255.0.1", "255.255.255.252")],  # /30 代理存根
            "WireGuard0": [_FakeAddr(socket.AF_INET, "10.99.0.2", "255.255.255.0")],
            "Clash Meta": [_FakeAddr(socket.AF_INET, "198.18.0.1", "255.255.255.0"), _FakeAddr(socket.AF_INET, "10.0.0.2", "255.255.255.252")],
            "mihomo-tun": [_FakeAddr(socket.AF_INET, "172.19.0.1", "255.255.255.252")],
            "sing-box": [_FakeAddr(socket.AF_INET, "172.20.0.1", "255.255.255.0")],
            "Radmin VPN": [_FakeAddr(socket.AF_INET, "26.1.2.3", "255.0.0.0")],
            "EthernetBad26": [_FakeAddr(socket.AF_INET, "26.9.9.9", "255.0.0.0")],
            "PublicNIC": [_FakeAddr(socket.AF_INET, "8.8.8.8", "255.255.255.0")],
        }
        with (
            patch("psutil.net_if_stats", return_value=stats),
            patch("psutil.net_if_addrs", return_value=addrs),
            patch.object(vlan_net, "_default_route_ip", return_value="192.168.1.50"),
        ):
            items = vlan.vlan_interfaces()

        by_ip = {item["ip"]: item for item in items}
        # P2P 虚拟组网 priority=0
        for ip in ("100.64.12.34", "192.168.191.2", "10.147.17.4", "172.16.10.3"):
            self.assertEqual(by_ip[ip]["priority"], 0)
            self.assertIn("192.168.0.0/16", by_ip[ip]["allowed_networks"])
            self.assertNotIn("26.0.0.0/8", by_ip[ip]["allowed_networks"])
        # 默认出口真实局域网 priority=1
        self.assertEqual(by_ip["192.168.1.50"]["priority"], 1)
        # 其他真实局域网与未知 CGNAT priority=2
        self.assertEqual(by_ip["192.168.50.8"]["priority"], 2)
        self.assertEqual(by_ip["100.88.1.2"]["priority"], 2)
        # UU 与泛 WireGuard 沉降 priority=3 且 UU 带通用局域网提示
        self.assertEqual(by_ip["10.144.0.5"]["priority"], 3)
        self.assertIn("UU 通用局域网组网", by_ip["10.144.0.5"]["label"])
        self.assertEqual(by_ip["10.99.0.2"]["priority"], 3)
        # Radmin priority=4 且严格隔离
        self.assertEqual(by_ip["26.1.2.3"]["priority"], 4)
        self.assertIs(by_ip["26.1.2.3"]["risk_note"], True)
        self.assertEqual(by_ip["26.1.2.3"]["allowed_networks"], ["26.0.0.0/8"])
        # 代理存根与代理网卡全部过滤
        for excluded_ip in ("10.255.0.1", "10.0.0.2", "172.19.0.1", "172.20.0.1", "26.9.9.9", "8.8.8.8"):
            self.assertNotIn(excluded_ip, by_ip)

    def test_cross_timezone_started_and_combat_event_whitelist(self):
        # 洛杉矶 UTC-8 与东八区 UTC+8 同一瞬间仅差 4.5 秒 绝不出现 16 小时错位
        la = datetime(2026, 12, 26, 4, 0, 0, tzinfo=timezone(timedelta(hours=-8)))
        cn = datetime(2026, 12, 26, 20, 0, 4, 500000, tzinfo=timezone(timedelta(hours=8)))
        host_meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(_clean_raw_meta(la), cut_start=0.0, clip_duration=90.0))
        guest_meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(_clean_raw_meta(cn), cut_start=0.0, clip_duration=90.0))
        self.assertEqual(panel_duo_vlan._vlan_meta_offset(host_meta, guest_meta), 4.5)

        # naive 时间戳自动附带本机时区偏移
        naive_raw = {**_clean_raw_meta(), "started": "2026-12-26T20:00:00"}
        built_naive = rsp.build_duo_meta(naive_raw, cut_start=0.0, clip_duration=90.0)
        self.assertIsNotNone(datetime.fromisoformat(built_naive["started"]).tzinfo)

        # 9 类战况事件白名单通过 额外字段或玩家名立即拒绝
        self.assertEqual(
            host_meta["events"],
            [{"t": 10.0, "kind": "kill"}, {"t": 22.0, "kind": "knocked"}, {"t": 45.0, "kind": "champion"}],
        )
        with self.assertRaises(vlan.VlanError):
            vlan.sanitize_vlan_meta({**host_meta, "events": [{"t": 5.0, "kind": "kill", "player": "Alice"}]})
        with self.assertRaises(vlan.VlanError):
            vlan.sanitize_vlan_meta({**host_meta, "events": [{"t": float(i), "kind": "kill"} for i in range(257)]})

    def test_token_pacer_and_segment_cache_bounds(self):
        now = [100.0]
        pacer = vlan.TokenPacer(2.0, clock=lambda: now[0])
        self.assertEqual(pacer.block_size(0), 32768)
        self.assertEqual(pacer.block_size(1.0), 4096)
        self.assertEqual(pacer.block_size(4.0), 8000)
        self.assertEqual(pacer.block_size(32.0), 32768)

        # 空闲后不攒令牌
        now[0] += 10.0
        pacer.charge(16000)  # 64ms @ 2 Mbps
        self.assertGreater(pacer._due - now[0], 0.04)

        sent = []
        pacer.set_cap(0.0)
        pacer.write_paced(sent.append, b"x" * 70000)
        self.assertEqual(sum(len(c) for c in sent), 70000)

        # LRU 严格限 32 MB 且最多 20 段
        cache = vlan.SegmentCache(max_bytes=5000, max_parts=3)
        for i in range(4):
            self.assertTrue(cache.put(1, i, {"bytes": b"a" * 1500}))
        self.assertIsNone(cache.get(1, 0))
        self.assertEqual(cache.stats()["parts"], 3)
        self.assertLessEqual(cache.stats()["bytes"], 5000)
        cache.clear()
        self.assertEqual(cache.stats()["parts"], 0)
        self.assertEqual(cache.stats()["bytes"], 0)

    def test_guest_request_rejects_oversized_content_length_before_reading_body(self):
        invite = vlan_net.format_invite("127.0.0.1", 43210, "a" * 64, "token_1234567890abcd")
        guest = vlan.GuestSession(invite, allow_loopback=True)
        self.addCleanup(guest.close, "closed")

        oversized_len = vlan_net.MAX_JSON_BYTES + 1024
        raw_resp = (
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {oversized_len}\r\nConnection: keep-alive\r\n\r\n"
        ).encode("latin-1") + (b"x" * oversized_len)
        sock = _FakeHttpSocket(raw_resp)
        guest._active_sockets.add(sock)
        guest._pool.append((sock, time.monotonic()))

        # 复用连接触发响应体超限时立即断连且不得二次重连重试
        with patch.object(guest, "_open_pinned_socket", side_effect=AssertionError("超限响应不应触发重连重试")):
            with self.assertRaises(vlan.VlanError) as ctx:
                guest._request_json("GET", "/vlan/state")
        self.assertEqual(ctx.exception.code, "refused")
        self.assertTrue(sock.closed)
        self.assertEqual(guest._pool, [])
        self.assertNotIn(sock, guest._active_sockets)
        self.assertLess(sock.bytes_read, vlan_net.MAX_JSON_BYTES)

        # 恰好等于 MAX_JSON_BYTES 的合法响应必须放行并可复用
        prefix = b'{"ok":true,"pad":"'
        suffix = b'"}'
        exact_body = prefix + (b"a" * (vlan_net.MAX_JSON_BYTES - len(prefix) - len(suffix))) + suffix
        exact_resp = (
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(exact_body)}\r\nConnection: keep-alive\r\n\r\n"
        ).encode("latin-1") + exact_body
        exact_sock = _FakeHttpSocket(exact_resp)
        with patch.object(guest, "_open_pinned_socket", return_value=exact_sock):
            res = guest._request_json("GET", "/vlan/state")
        self.assertIs(res.get("ok"), True)
        self.assertFalse(exact_sock.closed)
        self.assertEqual(len(guest._pool), 1)

    def test_guest_request_rejects_oversized_streaming_response_without_content_length(self):
        invite = vlan_net.format_invite("127.0.0.1", 43210, "a" * 64, "token_1234567890abcd")
        guest = vlan.GuestSession(invite, allow_loopback=True)
        self.addCleanup(guest.close, "closed")

        stream_body = b"y" * (vlan_net.MAX_JSON_BYTES + 256 * 1024)
        raw_resp = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + stream_body
        sock = _FakeHttpSocket(raw_resp)
        with patch.object(guest, "_open_pinned_socket", return_value=sock):
            with self.assertRaises(vlan.VlanError) as ctx:
                guest._request_json("GET", "/vlan/state")
        self.assertEqual(ctx.exception.code, "refused")
        self.assertTrue(sock.closed)
        self.assertEqual(guest._pool, [])
        self.assertNotIn(sock, guest._active_sockets)
        self.assertLess(sock.bytes_read, len(raw_resp))

        # 响应头首包附带的 leftover 超限时必须在进入 recv 循环前直接拦截
        leftover_resp = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + (b"z" * 64)
        leftover_sock = _FakeHttpSocket(leftover_resp)
        with patch.object(guest, "_open_pinned_socket", return_value=leftover_sock):
            with self.assertRaises(vlan.VlanError) as ctx2:
                guest._request_raw("GET", "/vlan/state", max_bytes=16)
        self.assertEqual(ctx2.exception.code, "refused")
        self.assertTrue(leftover_sock.closed)
        self.assertEqual(leftover_sock.recv_calls, 1)


class VlanTlsEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="evo-vlan-e2e-")).resolve()
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        self._sessions = []
        self.addCleanup(self._close_all)

    def _close_all(self):
        for sess in reversed(self._sessions):
            try:
                sess.close(reason="closed")
            except Exception:
                pass

    def _new_host(self, **kwargs) -> vlan.HostSession:
        host = vlan.HostSession("127.0.0.1", "127.0.0.0/8", allow_loopback=True, **kwargs)
        self._sessions.append(host)
        return host

    def _new_guest(self, invite: str, **kwargs) -> vlan.GuestSession:
        guest = vlan.GuestSession(invite, allow_loopback=True, **kwargs)
        self._sessions.append(guest)
        return guest

    def test_security_gates_fingerprint_origin_lockout(self):
        host = self._new_host()
        parts = host.invite.split(":")
        parts[4] = ("0" if parts[4][0] != "0" else "1") + parts[4][1:]
        guest = self._new_guest(":".join(parts))
        with self.assertRaises(vlan.VlanError) as ctx:
            guest.connect()
        self.assertEqual(ctx.exception.code, "fingerprint_mismatch")
        self.assertEqual(host._auth_failures, 0)

        parsed = vlan.parse_invite(host.invite, allow_loopback=True)
        status, _ = _raw_pinned_request(
            parsed["ip"], parsed["port"], parsed["fingerprint"], "GET", "/vlan/state",
            {"Authorization": f"Bearer {parsed['token']}", "Origin": "http://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(host._auth_failures, 0)

        for i in range(4):
            st, body = _raw_pinned_request(
                parsed["ip"], parsed["port"], parsed["fingerprint"], "GET", "/vlan/state",
                {"Authorization": f"Bearer wrong_token_{i:02d}"},
            )
            self.assertEqual(st, 401)
            self.assertEqual(json.loads(body.decode("utf-8"))["code"], "unauthorized")
        st, body = _raw_pinned_request(
            parsed["ip"], parsed["port"], parsed["fingerprint"], "GET", "/vlan/state",
            {"Authorization": "Bearer wrong_token_04"},
        )
        self.assertEqual(st, 403)
        self.assertEqual(json.loads(body.decode("utf-8"))["code"], "locked")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and host.status()["state"] != "closed":
            time.sleep(0.05)
        self.assertEqual(host.status()["close_reason"], "locked")
        self.assertFalse(_port_open(parsed["ip"], parsed["port"]))

    def test_keepalive_bidirectional_zero_disk_pause_and_reselect(self):
        temp_root = Path(tempfile.gettempdir())
        before_entries = set(os.listdir(temp_root))
        host = self._new_host(lease=8.0)
        guest = self._new_guest(host.invite, name="流式队友", heartbeat_interval=0.25)

        host_meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(_clean_raw_meta(), cut_start=0.0, clip_duration=90.0))
        guest_meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(
            _clean_raw_meta(datetime(2026, 12, 26, 20, 0, 3, tzinfo=timezone(timedelta(hours=8)))),
            cut_start=0.0, clip_duration=90.0,
        ))
        enc_host = _FakeEncoder(b"HOST", 90.0, game_track=0)
        enc_guest = _FakeEncoder(b"GUEST", 90.0, game_track=None)

        host.set_host_clip(None, host_meta, 90.0, encoder=enc_host, has_audio=True)
        self.assertEqual(guest.connect()["state"], "pending_approval")
        host.approve(True)
        gst = guest.confirm_clip(None, guest_meta, 90.0, encoder=enc_guest, has_audio=False)
        self.assertEqual(gst["state"], "ready")
        self.assertEqual(host.status()["state"], "ready")

        # 访客拉取房主分段 + 多次请求验证 Keep-Alive 连接复用
        p0 = guest.get_host_part(host.status()["host_gen"], 0, rate=850, serial=1)
        p1 = guest.get_host_part(host.status()["host_gen"], 1, rate=1500, serial=2)
        self.assertTrue(rrm.validate_fmp4(p0["bytes"]))
        self.assertTrue(rrm.validate_fmp4(p1["bytes"]))
        self.assertGreater(guest.status()["reused_count"], 0, "应复用 Keep-Alive TLS 连接")

        # 房主向访客点单 访客出站长轮询编码并经令牌桶推回房主纯内存缓存
        gp0 = host.get_guest_part(host.status()["guest_gen"], 0, rate=850, serial=1, timeout=6.0)
        self.assertTrue(rrm.validate_fmp4(gp0["bytes"]))
        self.assertIn(b"GUEST-0-850", gp0["bytes"])
        self.assertEqual(host.status()["cache"]["peer"]["parts"], 1)

        # 双方一键暂停与恢复传输
        guest.update_control(pause_transfer=True, cap_mbps=2.0)
        self.assertIs(host.status()["pause_transfer"], True)
        self.assertEqual(host.status()["cap_mbps"], 2.0)
        with self.assertRaises(vlan.VlanError) as p_err:
            host.get_guest_part(host.status()["guest_gen"], 2, rate=850, serial=3, timeout=1.0)
        self.assertEqual(p_err.exception.code, "paused")
        # 已缓存段在暂停时仍可播放
        cached_hit = host.get_guest_part(host.status()["guest_gen"], 0, rate=850, serial=4, timeout=1.0)
        self.assertEqual(cached_hit["hash"], gp0["hash"])

        host.update_control(pause_transfer=False)
        self.assertIs(host.status()["pause_transfer"], False)

        # ready 态不关房换段 递增 clip_gen 并清空旧缓存
        old_gen = host.status()["clip_gen"]
        old_port = host.port
        enc_host_2 = _FakeEncoder(b"HOST2", 60.0, game_track=0)
        host.set_host_clip(None, host_meta, 60.0, encoder=enc_host_2, has_audio=True)
        self.assertEqual(host.status()["state"], "ready")
        self.assertEqual(host.port, old_port)
        self.assertGreater(host.status()["clip_gen"], old_gen)
        self.assertEqual(host.status()["cache"]["local"]["parts"], 0)

        # 全程双向不落盘到系统临时目录
        after_entries = set(os.listdir(temp_root))
        self.assertEqual(
            {n for n in (after_entries - before_entries) if n.startswith("evo-duo-vlan")},
            set(),
        )
        host.close(reason="closed")
        self.assertFalse(_port_open(host.ip, old_port))

    def test_sliding_ttl_and_hard_cap(self):
        host = self._new_host(ttl=1.2, max_ttl=2.2, lease=10.0)
        host_meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(_clean_raw_meta(), cut_start=0.0, clip_duration=90.0))
        host.set_host_clip(None, host_meta, 90.0, encoder=_FakeEncoder(b"H", 90.0))
        guest = self._new_guest(host.invite, heartbeat_interval=0.2)
        guest.connect()
        host.approve(True)
        guest.confirm_clip(None, host_meta, 90.0, encoder=_FakeEncoder(b"G", 90.0))

        # 活跃同步把 1.2s 滑动 TTL 续期超过 1.4s 但仍在 2.2s 硬上限强制关闭
        time.sleep(0.7)
        host.update_sync("play", pos=1.0)
        time.sleep(0.7)
        self.assertEqual(host.status()["state"], "ready")

        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and host.status()["state"] != "closed":
            time.sleep(0.05)
        self.assertEqual(host.status()["state"], "closed")
        self.assertEqual(host.status()["close_reason"], "expired")

    def test_concurrent_slot_overflow_returns_503_instead_of_dropping(self):
        host = self._new_host(slot_timeout=0.15)
        parsed = vlan.parse_invite(host.invite, allow_loopback=True)
        # 占满所有并发槽位 验证返回 HTTP 503 JSON 而非直接断 TCP
        held = 0
        while host._server._slots.acquire(blocking=False):
            held += 1
        try:
            st, body = _raw_pinned_request(
                parsed["ip"], parsed["port"], parsed["fingerprint"], "GET", "/vlan/state",
                {"Authorization": f"Bearer {parsed['token']}"},
            )
            self.assertEqual(st, 503)
            self.assertEqual(json.loads(body.decode("utf-8"))["code"], "busy")
        finally:
            for _ in range(held):
                host._server._slots.release()


class VlanPanelApiTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="evo-vlan-panel-")).resolve()
        self.db = self.work / "evo.db"
        self.conn = storage.connect(self.db)
        self.old_db = panel_app.app.config.get("DB")
        panel_app.app.config["DB"] = str(self.db)
        self.client = panel_app.app.test_client()
        self.token = panel_app.app.config["TOKEN"]
        self.created_sessions = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        panel_recordings.stop_duo_vlan(reason="closed")
        for sess in self.created_sessions:
            try:
                sess.close(reason="closed")
            except Exception:
                pass
        self.conn.close()
        if self.old_db is None:
            panel_app.app.config.pop("DB", None)
        else:
            panel_app.app.config["DB"] = self.old_db
        shutil.rmtree(self.work, ignore_errors=True)

    def _current_scope(self):
        with panel_app.app.test_request_context("/"):
            return panel_recordings._duo_scope()

    def _install_active_host(self) -> vlan.HostSession:
        host = vlan.HostSession("127.0.0.1", "127.0.0.0/8", allow_loopback=True, scope=self._current_scope())
        self.created_sessions.append(host)
        meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(_clean_raw_meta(), cut_start=0.0, clip_duration=90.0))
        host.set_host_clip(None, meta, 90.0, encoder=_FakeEncoder(b"PANEL", 90.0))
        panel_recordings._vlan_manager.set(host, self._current_scope())
        return host

    def test_vlan_stream_routes_csrf_part_and_control(self):
        self.assertEqual(self.client.get("/tools/duo-review/vlan/interfaces").status_code, 403)
        self.assertEqual(self.client.get("/tools/duo-review/vlan/part").status_code, 403)
        self.assertEqual(self.client.post("/tools/duo-review/vlan/control").status_code, 403)

        host = self._install_active_host()
        guest = vlan.GuestSession(host.invite, allow_loopback=True, heartbeat_interval=0.4, scope=self._current_scope())
        self.created_sessions.append(guest)
        meta = vlan.sanitize_vlan_meta(rsp.build_duo_meta(_clean_raw_meta(), cut_start=0.0, clip_duration=90.0))
        guest.connect()
        host.approve(True)
        guest.confirm_clip(None, meta, 90.0, encoder=_FakeEncoder(b"PGUEST", 90.0))

        # 状态带 initial_offset 和 part_url
        st = self.client.get("/tools/duo-review/vlan/status", query_string={"t": self.token}).get_json()
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["initial_offset"], 0.0)
        self.assertTrue(st["part_url"].endswith("/tools/duo-review/vlan/part"))

        # 拉取房主与访客分段
        r_host = self.client.get(
            "/tools/duo-review/vlan/part",
            query_string={"side": "host", "gen": st["host_gen"], "index": 0, "rate": 850, "t": self.token},
        )
        self.assertEqual(r_host.status_code, 200)
        self.assertEqual(r_host.headers.get("Cache-Control"), "private, no-store")
        self.assertTrue(rrm.validate_fmp4(r_host.data))

        r_guest = self.client.get(
            "/tools/duo-review/vlan/part",
            query_string={"side": "guest", "gen": st["guest_gen"], "index": 0, "rate": 850, "t": self.token},
        )
        self.assertEqual(r_guest.status_code, 200)
        self.assertTrue(rrm.validate_fmp4(r_guest.data))

        # 切换限速与暂停传输
        r_ctrl = self.client.post(
            "/tools/duo-review/vlan/control",
            data={"token": self.token, "pause_transfer": "1", "cap_mbps": "4"},
        )
        self.assertEqual(r_ctrl.status_code, 200)
        ctrl_json = r_ctrl.get_json()
        self.assertIs(ctrl_json["status"]["pause_transfer"], True)
        self.assertEqual(ctrl_json["status"]["cap_mbps"], 4.0)

        # 旧 /vlan/align 与 /vlan/media 已彻底删除
        self.assertEqual(self.client.post("/tools/duo-review/vlan/align", data={"token": self.token}).status_code, 404)
        self.assertEqual(self.client.get("/tools/duo-review/vlan/media/host", query_string={"t": self.token}).status_code, 404)

    def _seed_accounts_for_mutations(self):
        storage.insert_match(self.conn, {"player_name": "AlphaMain", "ended_at": "2026-12-20 20:00:00", "placement": 1})
        storage.insert_match(self.conn, {"player_name": "BetaAlt", "ended_at": "2026-12-21 20:00:00", "placement": 2})
        pending = storage.accounts(self.conn)
        beta = next(a for a in pending if a["name"] == "BetaAlt")
        storage.answer_account(self.conn, beta["id"])
        storage.insert_match(self.conn, {"player_name": "GammaNew", "ended_at": "2026-12-22 20:00:00", "placement": 3})
        accts = storage.accounts(self.conn)
        alpha = next(a for a in accts if a["name"] == "AlphaMain")
        beta = next(a for a in accts if a["name"] == "BetaAlt")
        gamma = next(a for a in accts if a["name"] == "GammaNew")
        return alpha, beta, gamma

    def test_all_account_mutations_and_data_clear_revoke_room(self):
        routes = (
            ("select_account", "/account", lambda a, b, g: {"token": self.token, "account": str(b["id"])}),
            ("delete_account", "/accounts/delete", lambda a, b, g: {"token": self.token, "account": str(b["id"])}),
            ("merge_accounts", "/accounts/merge", lambda a, b, g: {"token": self.token, "source": str(b["id"]), "target": str(a["id"])}),
            ("answer_name", "/accounts/answer", lambda a, b, g: {"token": self.token, "name": "GammaNew", "account": "new"}),
            ("move_name", "/accounts/move", lambda a, b, g: {"token": self.token, "name": "GammaNew", "account": "new"}),
        )
        for label, endpoint, build_data in routes:
            with self.subTest(route=label):
                sub_db = self.work / f"acct_{label}.db"
                sub_conn = storage.connect(sub_db)
                old_conn = self.conn
                self.conn = sub_conn
                panel_app.app.config["DB"] = str(sub_db)
                try:
                    alpha, beta, gamma = self._seed_accounts_for_mutations()
                    host = self._install_active_host()
                    host_ip, host_port = host.ip, host.port
                    self.assertTrue(_port_open(host_ip, host_port))
                    resp = self.client.post(endpoint, data=build_data(alpha, beta, gamma))
                    self.assertIn(resp.status_code, (200, 302))
                    self.assertIs(host.status()["active"], False)
                    self.assertEqual(host.status()["close_reason"], "account_changed")
                    self.assertFalse(_port_open(host_ip, host_port))
                finally:
                    sub_conn.close()
                    self.conn = old_conn
                    panel_app.app.config["DB"] = str(self.db)

        storage.insert_match(self.conn, {"player_name": "ClearPilot", "ended_at": "2026-12-20 20:00:00", "placement": 1})
        host_clear = self._install_active_host()
        resp_clear = self.client.post("/settings/clear", data={"token": self.token})
        self.assertIn(resp_clear.status_code, (200, 302))
        self.assertEqual(host_clear.status()["close_reason"], "data_cleared")
        self.assertFalse(_port_open(host_clear.ip, host_clear.port))

    def test_template_elements_and_static_js_security(self):
        resp = self.client.get("/tools/duo-review")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for needle in (
            'id="duo-mode-seg"',
            'id="duo-layout-toggle"',
            'id="duo-track-a"',
            'id="duo-track-b"',
            'id="duo-waves"',
            'id="duo-vlan-stream-bar"',
            'id="duo-vlan-cap"',
            'id="duo-vlan-pause-transfer"',
            'id="duo-vlan-reselect-clip"',
            "recording_stream.js",
            "recording_duo_vlan.js",
        ):
            self.assertIn(needle, html)

        root = Path(__file__).resolve().parent.parent
        forbidden_js = ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "new Function")
        for rel in ("panel/static/recording_stream.js", "panel/static/recording_duo_vlan.js", "panel/static/recording_duo.js"):
            content = (root / rel).read_text(encoding="utf-8")
            for pattern in forbidden_js:
                self.assertNotIn(pattern, content, f"{rel} 不应包含 {pattern}")


def main():
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite([
        loader.loadTestsFromTestCase(VlanUnitTests),
        loader.loadTestsFromTestCase(VlanTlsEndToEndTests),
        loader.loadTestsFromTestCase(VlanPanelApiTests),
    ])
    return unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
