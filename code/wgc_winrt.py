"""Windows Graphics Capture (WGC) WinRT/COM 底层定义与单窗口采集会话。

按 Windows SDK 定义封装 WGC WinRT 接口、D3D11 按需加载与 WgcWindowCamera，
不导入 wgc_capture / capture / recorder，避免与上层截屏选择器耦合。
"""

import ctypes
import sys
import time
from ctypes import POINTER, byref, c_int32, c_int64, c_ubyte, c_void_p, wintypes
from types import SimpleNamespace

import comtypes
import cv2
import numpy as np
from comtypes import GUID, HRESULT, IUnknown, STDMETHOD

import game_window
import hdr_tonemap

WINDOW_BUILD = 18362  # 按窗口抓（CreateForWindow）要 Windows 10 1903 起
INTERVAL_BUILD = 26100  # 限频（MinUpdateInterval）要 Windows 11 24H2 起
B8G8R8A8 = 87  # DirectXPixelFormat_B8G8R8A8UIntNormalized（= DXGI_FORMAT_B8G8R8A8_UNORM）
POOL_SIZE = 2  # 帧池里几张：取的时候留下最新的一张、空出一格等更新的
MIN_UPDATE_MS = 250  # Win11 24H2 起生效 比 0.3 秒采样间隔短 50ms 留给 FRESH_WAIT 的余量
FRESH_WAIT = 0.05  # 帧池里最新的那张可能是上次取完以后的第一张（最多旧一个截屏间隔）：再等这么久看有没有更新的（秒）
DWMWA_EXTENDED_FRAME_BOUNDS = 9


class WindowGone(Exception):
    """要抓的窗口没了（游戏关了、窗口重建了）。"""


# ---------- WinRT 接口（按 Windows SDK 的 windows.graphics.capture.h 等，方法顺序不能动） ----------

class SizeInt32(ctypes.Structure):
    _fields_ = [("Width", c_int32), ("Height", c_int32)]


class IInspectable(IUnknown):
    _iid_ = GUID("{AF86E2E0-B12D-4C6A-9C5A-D7AA65101E90}")
    _methods_ = [STDMETHOD(HRESULT, "GetIids", [POINTER(wintypes.ULONG), POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetRuntimeClassName", [POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetTrustLevel", [POINTER(c_int32)])]


class IClosable(IInspectable):
    _iid_ = GUID("{30D5A829-7FA4-4026-83BB-D75BAE4EA99E}")
    _methods_ = [STDMETHOD(HRESULT, "Close")]


class IGraphicsCaptureItem(IInspectable):
    _iid_ = GUID("{79C3F95B-31F7-4EC2-A464-632EF5D30760}")
    _methods_ = [STDMETHOD(HRESULT, "get_DisplayName", [POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "get_Size", [POINTER(SizeInt32)]),
                 STDMETHOD(HRESULT, "add_Closed", [c_void_p, POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "remove_Closed", [c_int64])]


class IGraphicsCaptureItemInterop(IUnknown):
    _iid_ = GUID("{3628E81B-3CAC-4C60-B7F4-23CE0E0C3356}")
    _methods_ = [STDMETHOD(HRESULT, "CreateForWindow", [wintypes.HWND, POINTER(GUID), c_void_p]),
                 STDMETHOD(HRESULT, "CreateForMonitor", [wintypes.HMONITOR, POINTER(GUID), c_void_p])]


class IDirect3DDevice(IInspectable):
    _iid_ = GUID("{A37624AB-8D5F-4650-9D3E-9EAE3D9BC670}")
    _methods_ = [STDMETHOD(HRESULT, "Trim")]


class IDirect3DSurface(IInspectable):
    _iid_ = GUID("{0BF4A146-13C1-4694-BEE3-7ABF15EAF586}")
    _methods_ = [STDMETHOD(HRESULT, "get_Description", [c_void_p])]


class IDirect3DDxgiInterfaceAccess(IUnknown):
    _iid_ = GUID("{A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1}")
    _methods_ = [STDMETHOD(HRESULT, "GetInterface", [POINTER(GUID), c_void_p])]


class IDirect3D11CaptureFrame(IInspectable):
    _iid_ = GUID("{FA50C623-38DA-4B32-ACF3-FA9734AD800E}")
    _methods_ = [STDMETHOD(HRESULT, "get_Surface", [POINTER(POINTER(IDirect3DSurface))]),
                 STDMETHOD(HRESULT, "get_SystemRelativeTime", [POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "get_ContentSize", [POINTER(SizeInt32)])]


class IGraphicsCaptureSession(IInspectable):
    _iid_ = GUID("{814E42A9-F70F-4AD7-939B-FDDCC6EB880D}")
    _methods_ = [STDMETHOD(HRESULT, "StartCapture")]


class IGraphicsCaptureSession2(IInspectable):  # 抓不抓鼠标：Windows 10 2004 起
    _iid_ = GUID("{2C39AE40-7D2E-5044-804E-8B6799D4CF9E}")
    _methods_ = [STDMETHOD(HRESULT, "get_IsCursorCaptureEnabled", [POINTER(c_ubyte)]),
                 STDMETHOD(HRESULT, "put_IsCursorCaptureEnabled", [c_ubyte])]


class IGraphicsCaptureSession3(IInspectable):  # 黄框：版本号 20348 起
    _iid_ = GUID("{F2CDD966-22AE-5EA1-9596-3A289344C3BE}")
    _methods_ = [STDMETHOD(HRESULT, "get_IsBorderRequired", [POINTER(c_ubyte)]),
                 STDMETHOD(HRESULT, "put_IsBorderRequired", [c_ubyte])]


class IGraphicsCaptureSession5(IInspectable):  # 限频：Windows 11 24H2 起（IID 同 ffmpeg 的 vsrc_gfxcapture_winrt.hpp）
    _iid_ = GUID("{67C0EA62-1F85-5061-925A-239BE0AC09CB}")
    _methods_ = [STDMETHOD(HRESULT, "get_MinUpdateInterval", [POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "put_MinUpdateInterval", [c_int64])]


class IDirect3D11CaptureFramePool(IInspectable):
    _iid_ = GUID("{24EB6D22-1975-422E-82E7-780DBD8DDF24}")
    _methods_ = [STDMETHOD(HRESULT, "Recreate", [POINTER(IDirect3DDevice), c_int32, c_int32, SizeInt32]),
                 STDMETHOD(HRESULT, "TryGetNextFrame", [POINTER(POINTER(IDirect3D11CaptureFrame))]),
                 STDMETHOD(HRESULT, "add_FrameArrived", [c_void_p, POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "remove_FrameArrived", [c_int64]),
                 STDMETHOD(HRESULT, "CreateCaptureSession",
                           [POINTER(IGraphicsCaptureItem), POINTER(POINTER(IGraphicsCaptureSession))]),
                 STDMETHOD(HRESULT, "get_DispatcherQueue", [POINTER(c_void_p)])]


class IDirect3D11CaptureFramePoolStatics2(IInspectable):
    _iid_ = GUID("{589B103F-6BBC-5DF5-A991-02E28B3B66D5}")
    _methods_ = [STDMETHOD(HRESULT, "CreateFreeThreaded",
                           [POINTER(IDirect3DDevice), c_int32, c_int32, SizeInt32,
                            POINTER(POINTER(IDirect3D11CaptureFramePool))])]


_combase = ctypes.WinDLL("combase")
_combase.WindowsCreateString.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, POINTER(c_void_p)]
_combase.WindowsCreateString.restype = HRESULT
_combase.WindowsDeleteString.argtypes = [c_void_p]
_combase.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), c_void_p]
_combase.RoGetActivationFactory.restype = HRESULT
_d3d11 = ctypes.WinDLL("d3d11")
_d3d11.D3D11CreateDevice.restype = HRESULT
_d3d11.CreateDirect3D11DeviceFromDXGIDevice.argtypes = [c_void_p, c_void_p]
_d3d11.CreateDirect3D11DeviceFromDXGIDevice.restype = HRESULT
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, POINTER(wintypes.RECT)]
_user32.GetForegroundWindow.restype = wintypes.HWND
_dwmapi = ctypes.WinDLL("dwmapi")
_dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, c_void_p, wintypes.DWORD]


def _factory(class_name, interface):
    """WinRT 类的静态接口（RoGetActivationFactory）。"""
    hstring = c_void_p()
    _combase.WindowsCreateString(class_name, len(class_name), byref(hstring))
    try:
        factory = POINTER(interface)()
        _combase.RoGetActivationFactory(hstring, byref(interface._iid_), byref(factory))
        return factory
    finally:
        _combase.WindowsDeleteString(hstring)


def windows_build():
    return sys.getwindowsversion().build


def client_box(bounds, client, size):
    """窗口画面里，画游戏的那一块（客户区）在哪：(左, 上, 宽, 高)。
    bounds：WGC 抓的那个窗口外框在屏幕上的位置 (左, 上, 右, 下)（DWM 的 EXTENDED_FRAME_BOUNDS，不含阴影）；
    client：客户区在屏幕上的位置；size：抓到的画面 (宽, 高)。都是实际像素。读不到客户区时给整张。
    全屏、无边框窗口时客户区就是整张；窗口模式时去掉标题栏和边框。"""
    w, h = size
    if w <= 0 or h <= 0:
        return 0, 0, 0, 0
    if client is None or bounds is None:
        return 0, 0, w, h
    left, top = max(0, client[0] - bounds[0]), max(0, client[1] - bounds[1])
    width, height = min(client[2] - client[0], w - left), min(client[3] - client[1], h - top)
    if width <= 0 or height <= 0:
        return 0, 0, w, h
    return left, top, width, height


def _window_bounds(hwnd):
    rect = wintypes.RECT()
    if _dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, byref(rect), ctypes.sizeof(rect)) != 0:
        if not _user32.GetWindowRect(hwnd, byref(rect)):
            return None
    return rect.left, rect.top, rect.right, rect.bottom


def _load_d3d():
    """按需导入 dxcam 的 D3D11/DXGI 定义：避免仅 import wgc_capture 时触发 dxcam.__init__ 的 DXGI 初始化。"""
    from dxcam._libs.d3d11 import (D3D11_CPU_ACCESS_READ, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING, ID3D11Device,
                                   ID3D11DeviceContext, ID3D11Multithread, ID3D11Texture2D)
    from dxcam._libs.dxgi import DXGI_MAPPED_RECT, IDXGIDevice, IDXGISurface
    return SimpleNamespace(
        D3D11_CPU_ACCESS_READ=D3D11_CPU_ACCESS_READ,
        D3D11_TEXTURE2D_DESC=D3D11_TEXTURE2D_DESC,
        D3D11_USAGE_STAGING=D3D11_USAGE_STAGING,
        ID3D11Device=ID3D11Device,
        ID3D11DeviceContext=ID3D11DeviceContext,
        ID3D11Multithread=ID3D11Multithread,
        ID3D11Texture2D=ID3D11Texture2D,
        DXGI_MAPPED_RECT=DXGI_MAPPED_RECT,
        IDXGIDevice=IDXGIDevice,
        IDXGISurface=IDXGISurface,
    )


class WgcWindowCamera:
    """只抓一个窗口。用法和 dxcam 的截屏对象一样：width、height、grab(new_frame_only)、release()；
    grab 给 BGR 的 numpy 数组（只有客户区），没有新画面（游戏画面没变、窗口最小化了）给 None，窗口没了抛出 WindowGone。
    要在建它的那个线程里用（记录程序只有一个线程）。"""

    def __init__(self, hwnd, min_update_ms=MIN_UPDATE_MS, fresh_wait=FRESH_WAIT, build=None,
                 log=None, hdr_probe=None, clock=time.monotonic):
        self.hwnd, self.fresh_wait = hwnd, fresh_wait
        self.notes = []  # 建的时候哪些设置没设上（写进日志）
        self._hdr_log = log
        self._hdr_probe = hdr_tonemap.is_windows_hdr_enabled if hdr_probe is None else hdr_probe
        self._hdr_clock = clock
        self._hdr_enabled = None
        self._hdr_next_check = None
        d3d = self._d3d = _load_d3d()
        # 显卡设备：默认显卡；WGC 会把窗口的画面送到这块显卡上（屏幕接在别的显卡上也行，本机 N 卡 + AMD 核显实测）
        self.device = POINTER(d3d.ID3D11Device)()
        self.context = POINTER(d3d.ID3D11DeviceContext)()
        levels = (ctypes.c_uint * 3)(0xB000, 0xA100, 0xA000)  # 11.0、10.1、10.0
        _d3d11.D3D11CreateDevice(None, 1, None, 0x20, levels, 3, 7, byref(self.device), None, byref(self.context))
        self.device.QueryInterface(d3d.ID3D11Multithread).SetMultithreadProtected(True)  # 帧池在别的线程上也用这个设备
        inspectable = POINTER(IInspectable)()
        _d3d11.CreateDirect3D11DeviceFromDXGIDevice(self.device.QueryInterface(d3d.IDXGIDevice), byref(inspectable))
        self.wrt_device = inspectable.QueryInterface(IDirect3DDevice)

        interop = _factory("Windows.Graphics.Capture.GraphicsCaptureItem", IGraphicsCaptureItemInterop)
        self.item = POINTER(IGraphicsCaptureItem)()
        interop.CreateForWindow(hwnd, byref(IGraphicsCaptureItem._iid_), byref(self.item))
        size = SizeInt32()
        self.item.get_Size(byref(size))
        if size.Width <= 0 or size.Height <= 0:
            raise ValueError(f"窗口初始捕获尺寸无效：{size.Width}×{size.Height}")
        self.pool_size = (size.Width, size.Height)
        statics = _factory("Windows.Graphics.Capture.Direct3D11CaptureFramePool", IDirect3D11CaptureFramePoolStatics2)
        self.pool = POINTER(IDirect3D11CaptureFramePool)()
        statics.CreateFreeThreaded(self.wrt_device, B8G8R8A8, POOL_SIZE, size, byref(self.pool))
        self.session = POINTER(IGraphicsCaptureSession)()
        self.pool.CreateCaptureSession(self.item, byref(self.session))
        self._set(IGraphicsCaptureSession2, "put_IsCursorCaptureEnabled", 0, "鼠标")
        self._set(IGraphicsCaptureSession3, "put_IsBorderRequired", 0, "黄框")  # 失败了也可能关掉了（ffmpeg 的注释）
        if min_update_ms and (windows_build() if build is None else build) >= INTERVAL_BUILD:
            self._set(IGraphicsCaptureSession5, "put_MinUpdateInterval", int(min_update_ms * 10000), "限频")
        self.session.StartCapture()
        self.staging, self.staging_size = None, None
        self.width, self.height = self._client_size() or self.pool_size
        self._sync_hdr_state(initial=True)

    def _sync_hdr_state(self, initial=False):
        probe = getattr(self, "_hdr_probe", None)
        if probe is None:
            return
        clock = getattr(self, "_hdr_clock", time.monotonic)
        now = clock()
        next_check = getattr(self, "_hdr_next_check", None)
        if not initial and next_check is not None and now < next_check:
            return
        self._hdr_next_check = now + hdr_tonemap.DEFAULT_CHECK_SECONDS
        try:
            enabled = bool(probe())
        except Exception:  # noqa: BLE001 查询显示 HDR 状态失败时保持原状
            return
        prev = getattr(self, "_hdr_enabled", None)
        if initial:
            self._hdr_enabled = enabled
            if enabled:
                self.notes.append("检测到 Windows HDR（B8G8R8A8）")
                if callable(self._hdr_log):
                    self._hdr_log("截屏：WGC 检测到显示器已开启 Windows HDR（保持 B8G8R8A8 帧池）")
            return
        if enabled != prev:
            self._hdr_enabled = enabled
            if callable(self._hdr_log):
                msg = ("截屏：WGC 检测到 Windows HDR 已开启（保持 B8G8R8A8 帧池）" if enabled
                       else "截屏：WGC 检测到 Windows HDR 已关闭")
                self._hdr_log(msg)

    def _set(self, interface, method, value, label):
        try:
            getattr(self.session.QueryInterface(interface), method)(value)
        except (comtypes.COMError, OSError) as e:
            self.notes.append(f"{label}没设上（{e}）")

    def _client_size(self):
        with game_window.physical_pixels():
            inner = game_window.client_rect(self.hwnd)
        if inner is None:
            return None
        w, h = inner[2] - inner[0], inner[3] - inner[1]
        return (w, h) if w > 0 and h > 0 else None

    def _take(self):
        frame = POINTER(IDirect3D11CaptureFrame)()
        self.pool.TryGetNextFrame(byref(frame))
        return frame if frame else None

    @staticmethod
    def _close(frame):
        frame.QueryInterface(IClosable).Close()  # 马上还给帧池（不等 Python 回收）

    def grab(self, new_frame_only=True):
        """new_frame_only 只为和 dxcam 一样的用法：没有新画面时总是给 None（沿用上一张由 capture.FreshFrames 做）。"""
        if not _user32.IsWindow(self.hwnd):
            raise WindowGone("Apex 的窗口没了")
        self._sync_hdr_state()
        if _user32.IsIconic(self.hwnd):  # 最小化了：帧池里可能还有一张没用的，不要
            while (frame := self._take()) is not None:
                self._close(frame)
            return None
        latest = None
        while (frame := self._take()) is not None:  # 排着的只留最新的
            if latest is not None:
                self._close(latest)
            latest = frame
        if latest is None:
            return None
        if self.fresh_wait:  # 空出了一格：游戏一直在画的话，很快就有更新的一张
            end = time.perf_counter() + self.fresh_wait
            while time.perf_counter() < end:
                frame = self._take()
                if frame is not None:
                    self._close(latest)
                    latest = frame
                    break
                time.sleep(0.003)
        try:
            return self._copy(latest)
        finally:
            self._close(latest)

    def _copy(self, frame):
        d3d = self._d3d
        content = SizeInt32()
        frame.get_ContentSize(byref(content))
        if content.Width <= 0 or content.Height <= 0:
            return None
        surface = POINTER(IDirect3DSurface)()
        frame.get_Surface(byref(surface))
        texture = POINTER(d3d.ID3D11Texture2D)()
        surface.QueryInterface(IDirect3DDxgiInterfaceAccess).GetInterface(byref(d3d.ID3D11Texture2D._iid_), byref(texture))
        desc = d3d.D3D11_TEXTURE2D_DESC()
        texture.GetDesc(byref(desc))
        if desc.Width <= 0 or desc.Height <= 0:
            return None
        if self.staging_size != (desc.Width, desc.Height):  # 拷到内存用的那张，跟着大小换
            staging = d3d.D3D11_TEXTURE2D_DESC()
            ctypes.memmove(byref(staging), byref(desc), ctypes.sizeof(desc))
            staging.Usage, staging.CPUAccessFlags = d3d.D3D11_USAGE_STAGING, d3d.D3D11_CPU_ACCESS_READ
            staging.BindFlags = staging.MiscFlags = 0
            staging.MipLevels = staging.ArraySize = 1
            self.staging = POINTER(d3d.ID3D11Texture2D)()
            self.device.CreateTexture2D(byref(staging), None, byref(self.staging))
            self.staging_size = (desc.Width, desc.Height)
        self.context.CopyResource(self.staging, texture)
        if (content.Width, content.Height) != self.pool_size:  # 窗口大小变了（改分辨率、改显示模式）：帧池按新大小重建
            self.pool.Recreate(self.wrt_device, B8G8R8A8, POOL_SIZE, content)
            self.pool_size = (content.Width, content.Height)
        cw, ch = min(content.Width, desc.Width), min(content.Height, desc.Height)
        with game_window.physical_pixels():
            left, top, w, h = client_box(_window_bounds(self.hwnd), game_window.client_rect(self.hwnd), (cw, ch))
        if w <= 0 or h <= 0:
            return None
        surf = self.staging.QueryInterface(d3d.IDXGISurface)
        rect = d3d.DXGI_MAPPED_RECT()
        surf.Map(byref(rect), 1)  # 1 = 读；会等显卡拷完
        try:
            rows = np.ctypeslib.as_array(rect.pBits, shape=(desc.Height, rect.Pitch))
            bgra = rows[top:top + h, left * 4:(left + w) * 4].reshape(h, w, 4)
            out = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)  # 新数组，Unmap 以后照样能用
        finally:
            surf.Unmap()
        self.width, self.height = w, h
        return out

    def release(self):
        for obj in (self.session, self.pool):
            if obj:
                try:
                    obj.QueryInterface(IClosable).Close()
                except (comtypes.COMError, OSError, ValueError):
                    pass
        self.session = self.pool = self.item = self.staging = None
