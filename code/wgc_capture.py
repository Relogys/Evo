"""记录程序的截屏：默认截整个主显示器（capture.py：dxcam，再不行 mss），设置页"截屏方式"可以改成只抓 Apex 的窗口（Windows Graphics Capture）。

截屏方式（设置 capture_method，SCREEN / WINDOW，2026-12-02 用户定的）：
- 默认截整个屏幕：0.7.7、0.8.0 默认只抓窗口时，反馈版 #67、#78 两位（Apex 全屏、165 / 240 Hz 屏）一开 Evo 游戏就卡、
  关掉就好；#67 那台 0.7.6 用 dxcam 连打一晚没事。只抓窗口要一直开着一个抓这个窗口的会话（不管取不取图），
  推断是它让全屏游戏没法直接送上屏幕（见 docs/识别经验.md"只抓窗口让游戏卡"）
- 玩家可以自己选只抓窗口（开小窗盖住游戏时也认得出）；记录中途改了，几秒内就换过去（CHECK_SECONDS 看一眼设置）
- 选截整个屏幕时和 0.7.6 一样：dxcam，建不起来先把 Evo.exe 设成「节能」重开，再不行 mss（capture.open_camera），不偷偷换成只抓窗口
- 截整个屏幕时 dxcam 连续 SCREEN_ERROR_SECONDS 秒每张都出错：先重建一次截屏对象，还是这样就这次记录改用 mss（2026-12-05 群友日志：
  双显卡联想游戏本、Apex 全屏，每次 Apex 刚打开 dxcam 就"访问丢失"，dxcam 自己重建时 Windows 回"未指定的错误"，
  它先放掉了旧的、新的又没建成，之后每张都报 'NoneType' object has no attribute 'AcquireNextFrame'，再也不会自己好；
  以前 Evo 只是跳过这一张、下一秒还用它，一下午 4 段游戏一局没记。见 docs/识别经验.md）

只抓窗口（2026-11-30 用户定的：群友把截屏改成只抓窗口打了十几局，开局开小窗看视频时，截整个屏幕截到的是小窗，开局画面、
结算画面常认不出；只抓窗口截到的是游戏自己画的画面，挡住了也照样有）的好处：
- 不管游戏开在哪块显示器上、是不是窗口模式（窗口模式只给画游戏的那一块，标题栏、边框裁掉），截到的都是游戏画面
- 不走桌面复制（DXGI），没有"访问丢失"（2026-11-30 日志 2FEPU3：一次访问丢失以后 dxcam 截到的不再是游戏，
  卡了 82 分钟），双显卡的笔记本上屏幕接在哪块显卡上都截得到（dxcam 会报 DXGI_ERROR_UNSUPPORTED，见 capture.py）
- 本机实测（2560×1440，每 0.3 秒一张）：每张的 CPU 和 dxcam 一样（约 1.8 毫秒），整个进程多约 2% 个核，
  内存多约 10 MB；不取图时几乎不花 CPU（见 docs/识别经验.md）

不加新包：WinRT 的接口用 comtypes（dxcam 本来就带）按 Windows SDK 的定义直接调，显卡那部分用 dxcam 里现成的 D3D11 定义。
只向 Windows 要这个窗口合成好的画面（和截图工具、Xbox Game Bar、录像的 gfxcapture 一样），不打开游戏进程（原则 1）；
窗口按"归哪个进程"找（recorder.find_window）。

选了只抓窗口时，什么时候退回截整个主显示器（GameCamera，日志里写清楚为什么）：
- Windows 10（版本号 20348 以前）：抓的时候 Windows 在窗口外面画一圈黄框，关不掉（和 0.7.6 录像的决定一样，见 docs/录像.md）
- 还没找到 Apex 的窗口（刚启动）、窗口没了：先截整个屏幕，每隔几秒再找
- 只抓窗口出错；或者 Apex 在前台、却很久一张新画面都没有 / 一直全黑（可能是勾了"禁用全屏优化"的独占全屏）：
  这次记录不再用（出错的话出 3 次才不再用）

要的时候才从帧池里取（不注册每帧回调）：帧池满了 WGC 就不再往里写，不白干活；Windows 11 24H2 起再限一下频（MinUpdateInterval）。

职责拆分（纯结构拆分，行为与公开接口不变）：
- wgc_winrt.py：WinRT/COM 接口定义、D3D11 按需加载与 WgcWindowCamera 单窗口采集会话
- 本模块（wgc_capture.py）：截屏方式判定与 GameCamera 多后端切换/降级状态机

用法：python code/wgc_capture.py   → 找 Apex 的窗口（没开就用前台窗口）抓一张，打印尺寸和用时
"""

import sys
import time

import capture
import game_window
from recorder import BORDERLESS_BUILD, find_window
from wgc_winrt import (
    B8G8R8A8,
    DWMWA_EXTENDED_FRAME_BOUNDS,
    FRESH_WAIT,
    INTERVAL_BUILD,
    MIN_UPDATE_MS,
    POOL_SIZE,
    WINDOW_BUILD,
    WgcWindowCamera,
    WindowGone,
    _load_d3d,
    _user32,
    _window_bounds,
    client_box,
    windows_build,
)

SETTING_KEY = game_window.CAPTURE_KEY  # 设置页"截屏方式"（数据文件夹的 settings.json；定义在 game_window，面板也读）
SCREEN, WINDOW = game_window.CAPTURE_SCREEN, game_window.CAPTURE_WINDOW  # 截整个屏幕（dxcam，再不行 mss）、只抓 Apex 的窗口
CHOICES = game_window.CAPTURE_CHOICES
DEFAULT = SCREEN

__all__ = [
    "B8G8R8A8",
    "CHOICES",
    "DEFAULT",
    "DWMWA_EXTENDED_FRAME_BOUNDS",
    "FRESH_WAIT",
    "INTERVAL_BUILD",
    "MIN_UPDATE_MS",
    "POOL_SIZE",
    "SCREEN",
    "SETTING_KEY",
    "WINDOW",
    "WINDOW_BUILD",
    "GameCamera",
    "WgcWindowCamera",
    "WindowGone",
    "_load_d3d",
    "_window_bounds",
    "choice",
    "client_box",
    "game_window_handle",
    "main",
    "supported",
    "windows_build",
]


def supported(build=None):
    """这台电脑能不能只抓窗口：(能不能, 不能时的原因)。"""
    build = windows_build() if build is None else build
    if build < WINDOW_BUILD:
        return False, f"Windows 版本太旧（版本号 {build}，只抓窗口要 Windows 10 1903 起）"
    if build < BORDERLESS_BUILD:
        return False, "Windows 10 上只抓窗口时屏幕上会有一圈黄框（系统画的，关不掉）"
    return True, None


def choice():
    """设置页选的截屏方式：SCREEN（默认）或 WINDOW（game_window.capture_choice）。"""
    return game_window.capture_choice()


def game_window_handle():
    """Apex 的窗口句柄（它最大的那个看得见的顶层窗口），游戏没开、窗口还没出来返回 None。不打开游戏进程（原则 1）。"""
    try:
        import observer_testlab
    except ImportError:
        observer_testlab = None
    if observer_testlab is not None:
        target = observer_testlab.get_active_test_target()
        if target is not None:
            return target["hwnd"]
    return find_window(game_window.game_pid())


def _game_in_front():
    try:
        return game_window.game_in_front()
    except OSError:
        return None


class GameCamera:
    """记录程序用的截屏对象，按设置页的截屏方式（prefer() 给 SCREEN / WINDOW）：
    - SCREEN（默认）：截整个主显示器（capture.open_camera：dxcam，再不行 mss）
    - WINDOW：能只抓 Apex 的窗口就只抓窗口，不能就截整个主显示器
    记录中途改了设置：每隔 CHECK_SECONDS 看一眼，几秒内换过去（日志写一行）。
    用法和 capture.open_camera 给的一样（width、height、grab、release），外加：
    method（"wgc" / "dxcam" / "mss"）、label（日志里怎么写这种截法）、reset(为什么)、summary()。
    log：写日志；restart：同 capture.open_camera（第一次截整个屏幕时 dxcam 建不起来、刚设成「节能」→ 抛出 NeedRestart）。
    prefer、find_window、in_front、clock、build、open_window、open_screen：测试换成假的。"""

    CHECK_SECONDS = 5  # 每隔几秒看一眼设置和 Apex 的窗口：截屏方式改了；只抓窗口时窗口换了、没了、出来了
    NO_FRAME_SECONDS = 20  # 只抓窗口时，Apex 在前台、却这么久没有一张像样的新画面（没有新画面或全黑）：这次记录不再用
    MAX_FAILURES = 3  # 只抓窗口出错这么多次：这次记录不再用
    SCREEN_ERROR_SECONDS = 5  # 截整个屏幕时 dxcam 这么久每张都出错：先重建一次，还是这样就这次记录改用 mss

    def __init__(self, log, restart=True, prefer=None, find_window=None, in_front=None, clock=time.monotonic,
                 build=None, open_window=None, open_screen=None, open_mss=None):
        self.log, self.restart, self.clock = log, restart, clock
        self.prefer = prefer or choice
        self.find_window = find_window or game_window_handle
        self.in_front = in_front or _game_in_front
        self.open_window = open_window or WgcWindowCamera
        self.open_screen = open_screen or capture.open_camera
        self.open_mss = open_mss or capture.MssCamera
        self.screen_error_since = None  # 截整个屏幕从这一刻起每张都出错（clock()）；截到一张就清掉
        self.screen_error_last = None  # 最近一次截屏出错的时刻（clock()）；无错静帧满窗口后才清计时
        self.dxcam_rebuilt = False  # 这次记录里因为一直出错重建过 dxcam
        self.dxcam_broken = None  # dxcam 重建以后还是一直出错的原因：这次记录截整个屏幕改用 mss
        ok, why = supported(build)
        self.unsupported = None if ok else why  # 这台电脑不能只抓窗口的原因（Windows 10 等）
        self.blocked = self.unsupported  # 这次记录不用只抓窗口的原因（还有出错太多、一直没画面）
        self.wgc = self.hwnd = self.screen = None
        self.screen_method = None
        self.starting = True  # 还在建：只有这时截整个屏幕可以要求新开记录程序（capture.NeedRestart），记录中途不行
        self.failures = self.fallbacks = 0
        self.last_good = None  # 只抓窗口时最近一张像样的新画面（不是空、不是全黑）的时刻
        self.dark = None  # 刚交出去的那张是不是全黑（算过一次就留着，capture.FreshFrames 直接用，不再扫第二遍）
        self.front_since = self.next_front_check = None  # 没有像样的画面时：Apex 从什么时候起一直在前台
        self.used = set()  # 这次记录用过哪些截法（"本次记录"一行写）
        self.want = DEFAULT
        self.want = self._ask()  # 设置页选的截屏方式
        self.next_check = clock() + self.CHECK_SECONDS
        if self.want == WINDOW:
            self._find()
            if self.wgc is None and self.screen is None:
                self._open_screen()
                self.log(f"截屏：没有只抓 Apex 的窗口（{self.blocked or '还没找到 Apex 的窗口，过几秒再找'}），截整个主显示器")
        else:
            self._open_screen()
            self.log(f"截屏：截整个主显示器（{self.screen_method}；设置页的截屏方式是\"截整个屏幕\"）")
        self.starting = False

    def _ask(self):
        """设置页现在选的截屏方式；读设置出错时照旧。"""
        try:
            value = self.prefer()
        except Exception:  # noqa: BLE001 读设置出什么错都不能让截屏停下
            return self.want
        return value if value in CHOICES else DEFAULT

    def _apply_choice(self):
        """记录中途设置页改了截屏方式：换过去，写一行日志；返回本轮是否发生了模式切换。"""
        want = self._ask()
        if want == self.want:
            return False
        self.want = want
        if want == SCREEN:
            self._close_wgc()
            self._open_screen()
            self.log(f"截屏：设置页改成了\"截整个屏幕\"，换成截整个主显示器（{self.screen_method}）")
            return True
        if self.unsupported:
            self.log(f"截屏：设置页改成了\"只抓 Apex 的窗口\"，但 {self.unsupported}，照旧截整个主显示器")
            return True
        self.blocked, self.failures = None, 0  # 玩家自己选的：这次记录里出过错、退回过也再试
        self.log("截屏：设置页改成了\"只抓 Apex 的窗口\"")
        self._find()
        if self.wgc is None and not self.failures:
            self.log("截屏：还没找到 Apex 的窗口，先照旧截整个主显示器，过几秒再找")
        return True

    # ---------- 现在用的是哪种 ----------

    @property
    def method(self):
        return "wgc" if self.wgc is not None else self.screen_method

    @property
    def label(self):
        return "只抓 Apex 的窗口" if self.wgc is not None else self.screen_method

    @property
    def width(self):
        return (self.wgc or self.screen).width

    @property
    def height(self):
        return (self.wgc or self.screen).height

    def summary(self):
        names = {"wgc": "只抓 Apex 的窗口", "dxcam": "dxcam", "mss": "mss"}
        used = "、".join(names[m] for m in ("wgc", "dxcam", "mss") if m in self.used)
        return (f"截屏用了 {used}" + (f"（只抓窗口退回截整个屏幕 {self.fallbacks} 次）" if self.fallbacks else "")
                + ("（dxcam 一直出错，中途改用 mss）" if self.dxcam_broken else ""))

    # ---------- 打开、关掉 ----------

    def _open_screen(self):
        if self.screen is None:
            if self.dxcam_broken:  # dxcam 重建过还是一直出错：这次记录截整个屏幕只用 mss
                self.screen, self.screen_method = self.open_mss(), "mss"
            else:
                self.screen, notes = self.open_screen(log=self.log, restart=self.restart and self.starting)
                self.screen_method = notes["截法"]
        self.used.add(self.screen_method)

    def _close_screen(self):
        if self.screen is not None:
            try:
                self.screen.release()
            except Exception:  # noqa: BLE001 坏掉的 dxcam 关的时候也可能出错：不要紧，照样换新的
                pass
            self.screen = None
        self.screen_error_since = self.screen_error_last = None

    def _open_wgc(self, hwnd):
        try:
            camera = self.open_window(hwnd)
        except Exception as e:  # noqa: BLE001 WinRT、显卡出什么错都退回截整个屏幕
            self._failed(f"建不起来（{type(e).__name__}: {e}）")
            return
        self.wgc, self.hwnd = camera, hwnd
        self.last_good, self.front_since, self.next_front_check = self.clock(), None, None
        self.used.add("wgc")
        notes = "；".join(getattr(camera, "notes", []))
        self.log(f"截屏：只抓 Apex 的窗口（Windows Graphics Capture，游戏画面 {camera.width}×{camera.height}"
                 f"{'；' + notes if notes else ''}）")
        self._close_screen()  # 截整个屏幕的那个用不着了，还给系统

    def _close_wgc(self):
        if self.wgc is not None:
            try:
                self.wgc.release()
            except Exception:  # noqa: BLE001 关的时候出错不要紧
                pass
            self.wgc = self.hwnd = None

    def _failed(self, why, give_up=False):
        """只抓窗口不行了：退回截整个屏幕，写日志；出错太多次或 give_up 时这次记录不再用。"""
        had = self.wgc is not None
        self._close_wgc()
        self.failures += 1
        if give_up or self.failures >= self.MAX_FAILURES:
            self.blocked = why
        if had:
            self.fallbacks += 1
        self._open_screen()
        more = "，这次记录不再用只抓窗口" if self.blocked else "，过几秒再试"
        self.log(f"截屏：只抓 Apex 的窗口{why}，改成截整个主显示器（{self.screen_method}）{more}")

    def _find(self):
        """看一眼 Apex 的窗口：没在只抓窗口、窗口出来了 → 换成只抓窗口；窗口换了 → 跟着换；窗口没了 → 截整个屏幕。"""
        if self.blocked:
            return
        try:
            hwnd = self.find_window()
        except Exception:  # noqa: BLE001 列进程、找窗口出错：这次先不换，过几秒再找（不能让每一张都报截屏出错）
            return
        if self.wgc is not None:
            if hwnd == self.hwnd:
                return
            self._close_wgc()
            if hwnd is None:
                self._open_screen()
                self.log(f"截屏：Apex 的窗口没了，先截整个主显示器（{self.screen_method}），过几秒再找")
                return
        if hwnd is not None:
            self._open_wgc(hwnd)

    def reset(self, why):
        """截到的好像不是游戏画面（记录程序很久没看到游戏，见 live_collect.NoGameWatch）：重新建一次截屏对象。"""
        if self.wgc is not None:
            self._close_wgc()
            self.log(f"截屏：{why}，重新找 Apex 的窗口、重新开始只抓窗口")
            self._find()
            if self.wgc is None:
                self._open_screen()
            return
        self._close_screen()
        self.log(f"截屏：{why}，重新建截屏对象")
        if self.want == WINDOW:
            self._find()
        if self.wgc is None:
            self._open_screen()

    # ---------- 截一张 ----------

    def grab(self, new_frame_only=True):
        now = self.clock()
        if now >= self.next_check:
            self.next_check = now + self.CHECK_SECONDS
            if not self._apply_choice() and self.want == WINDOW:  # 刚切到 WINDOW 时 _apply_choice 已查过一次窗口
                self._find()
        if self.wgc is not None:
            try:
                frame = self.wgc.grab(new_frame_only=True)
            except WindowGone:
                self._close_wgc()
                failures_before = self.failures
                self._find()
                if self.wgc is not None:  # 换了个窗口：下一张再截
                    return None
                if self.failures == failures_before:  # 仅未找到窗口或找窗异常时写退回日志 建连失败已由 _failed 写明
                    self._open_screen()
                    self.log(f"截屏：Apex 的窗口没了，先截整个主显示器（{self.screen_method}），过几秒再找")
            except Exception as e:  # noqa: BLE001 显卡重置等：退回截整个屏幕
                self._failed(f"出错（{type(e).__name__}: {e}）")
            else:
                # 全黑只算一次，留着给 capture.FreshFrames（同一张图不用扫两遍）
                self.dark = None if frame is None else capture.is_black(frame)
                if frame is not None and not self.dark:
                    self.last_good, self.front_since = now, None
                elif self._stuck(now):
                    self._failed(f"已经 {self.NO_FRAME_SECONDS} 秒没截到画面（Apex 一直在前台，可能是独占全屏）",
                                 give_up=True)
                    return self._grab_screen(now, new_frame_only)
                return frame
        if self.screen is None:
            self._open_screen()
        return self._grab_screen(now, new_frame_only)

    def _grab_screen(self, now, new_frame_only):
        """截整个屏幕截一张。出错照旧抛出（记录程序写"截屏出错，跳过"）；dxcam 连续 SCREEN_ERROR_SECONDS 秒每张都出错时
        先重建一次，重建以后还是这样就这次记录改用 mss（见文件开头）。mss 出错（锁屏时 BitBlt 失败等）不换：没有更好的了。"""
        self.dark = None  # 这张是全屏截的：没算过全黑，让 capture.FreshFrames 自己算
        try:
            frame = self.screen.grab(new_frame_only=new_frame_only)
        except Exception as e:
            self._screen_error(now, e)
            raise
        if frame is not None:
            self.screen_error_since = self.screen_error_last = None
        elif (self.screen_error_last is not None
              and now - self.screen_error_last >= self.SCREEN_ERROR_SECONDS):
            self.screen_error_since = self.screen_error_last = None
        return frame

    def _screen_error(self, now, error):
        if self.screen_method != "dxcam":
            return
        self.screen_error_last = now
        if self.screen_error_since is None:
            self.screen_error_since = now
            return
        if now - self.screen_error_since < self.SCREEN_ERROR_SECONDS:
            return
        why = f"{type(error).__name__}: {error}"
        seconds = self.SCREEN_ERROR_SECONDS
        self._close_screen()
        if not self.dxcam_rebuilt:
            self.dxcam_rebuilt = True
            self.log(f"截屏：dxcam 连续 {seconds} 秒每张都出错（{why}），重新建截屏对象")
            self._open_screen()  # dxcam 建不起来时 capture.open_camera 自己换 mss，日志写"dxcam 用不了……改用 mss"
            return
        self.dxcam_broken = why
        self._open_screen()
        self.log(f"截屏：dxcam 重建以后还是连续 {seconds} 秒每张都出错（{why}），这次记录改用 mss"
                 "（Windows 自带的截屏，每张多花一点 CPU）")

    def _stuck(self, now):
        """只抓窗口时没有像样的画面：Apex 一直在前台已经 NO_FRAME_SECONDS 秒了吗。切出去、最小化时不算
        （那时本来就没有新画面）。问一次前台要列一遍进程，所以最多每 CHECK_SECONDS 秒问一次。"""
        if now - self.last_good < self.NO_FRAME_SECONDS / 2:
            return False
        if self.next_front_check is None or now >= self.next_front_check:
            self.next_front_check = now + self.CHECK_SECONDS
            if self.in_front() is True:
                self.front_since = self.front_since or now
            else:
                self.front_since = None
        return (self.front_since is not None and now - self.front_since >= self.NO_FRAME_SECONDS
                and now - self.last_good >= self.NO_FRAME_SECONDS)

    def release(self):
        self._close_wgc()
        self._close_screen()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    hwnd = game_window_handle()
    where = "Apex 的窗口"
    if hwnd is None:
        hwnd, where = _user32.GetForegroundWindow(), "前台窗口（Apex 没开）"
    ok, why = supported()
    print(f"抓{where}：句柄 {hwnd}；这台电脑{'能' if ok else '不能'}只抓窗口{'' if ok else '：' + why}")
    cam = WgcWindowCamera(hwnd)
    frame = None
    t0 = time.perf_counter()
    for _ in range(20):
        frame = cam.grab()
        if frame is not None:
            break
        time.sleep(0.05)
    took = (time.perf_counter() - t0) * 1000
    print(f"截到 {None if frame is None else frame.shape}，用时 {took:.0f} 毫秒；没设上的：{cam.notes or '无'}")
    cam.release()


if __name__ == "__main__":
    main()
