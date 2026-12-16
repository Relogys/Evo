"""验证"认画面"的半分辨率模式：用真实录像抽帧，逐帧比对全分辨率和半分辨率的结论，必须完全一致（项目原则 7）。

用法：python tools/halfres_check.py [录像文件夹或若干 .mp4] [--frames 40] [--recordings 6] [--timing 40]

1. 从录像文件夹里读 mp4（默认是维护者本机的 E:\\Evo Tracker Data\\recordings\\2026-12，见 DEFAULT_DIR）
2. 每个录像按时长均匀取 --frames 个时刻，每个时刻抽一帧。这是为了不挑片：对局中、淘汰、结算、大厅、开局
   都按它们在录像里占的时间出现，抽到多少算多少
3. 每一帧两边各认一次：全分辨率的 GameScreens 和半分辨率的 GameScreens（和记录程序一样几种游戏语言一起认）。
   每帧开始前把两边"停在同一个画面上就不用再读"的记忆清掉，结论只取决于这一帧
4. 结论（画面名）不一样就列出来（时刻、两边的结论、两边的外观相似度），退出码 1
5. 认出来的那些帧（对局中以外的，也就是真跑过第 1 步、还进了第 2 步的）再各跑一遍计时：
   每种模式各跑两次、顺序反过来（全、半、半、全）取快的，算平均耗时和提速倍数
6. 结尾打印帧数、一致率、两边平均耗时、提速倍数

半分辨率怎么开（记录程序里）：screens.set_half_resolution(True)，或者环境变量 EVO_HALF_RES=1（默认关）。
这个脚本自己控制两边，不看环境变量。

半分辨率只改"认画面"的第 1 步（外观比对，每帧都跑）；第 2 步读关键字照旧全分辨率，OCR 的语义不动。
match 的 strict 两边都打开：半分辨率下像素少，没有一点纹理的窗口更容易被算成"不平"，
先减均值再比以后两边算得一样（见 screens.match）。
"""

import argparse
import sys
import time
from pathlib import Path

import cv2

import code_path  # noqa: F401  先把 code/ 加进搜索路径，下面才能 import 程序代码（见 code_path.py）
import screens
from ocr import SMALL_CROP_PARAMS, create_engine
from screens import GameScreens

DEFAULT_DIR = Path(r"E:\Evo Tracker Data\recordings\2026-12")  # 维护者本机的录像文件夹
SKIP = (0.03, 0.97)  # 均匀抽帧的时刻占比：太靠头尾的帧可能是黑屏、编码还没出画面
HEAD_TAIL = (2, 4, 6, 8, 10, 13, 16, 20, 24)  # 开头、结尾各在这些秒数上再抽一遍（见 sample_frames）


def recordings(paths):
    """要验证的录像：给了文件夹就用里面的 mp4，给了文件就用它们；按文件名排、去重。"""
    found = []
    for path in paths or [DEFAULT_DIR]:
        path = Path(path)
        found.extend(sorted(path.glob("*.mp4")) if path.is_dir() else [path])
    out, seen = [], set()
    for path in found:
        if path.name not in seen and path.is_file():
            seen.add(path.name)
            out.append(path)
    return out


def sample_frames(path, count):
    """一个录像里抽帧：[(秒, 帧), ...]；打不开的录像返回 None。
    中间按时长均匀取 count 个时刻，开头和结尾再各密一点：整局录像大部分时间是画面里没有这几种界面（对局中），
    开局横幅在头十几秒、淘汰画面和总结页、大厅在最后十几二十秒（这样不用看结论挑帧，挑片就不公平了）。"""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        return None
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    if total <= 0:
        cap.release()
        return None
    duration = total / fps
    start, end = SKIP
    times = [(start + (end - start) * (i + 0.5) / count) * duration for i in range(count)]
    times += [s for s in HEAD_TAIL if s < duration]  # 开头
    times += [duration - s for s in HEAD_TAIL if duration - s > 0]  # 结尾
    frames = []
    for second in sorted(set(round(s, 2) for s in times)):
        cap.set(cv2.CAP_PROP_POS_MSEC, second * 1000)
        ok, frame = cap.read()
        if ok and frame is not None and frame.size:
            frames.append((second, frame))
    cap.release()
    return frames


def fresh(detector):
    """把"停在同一个画面上就不用再读"的记忆清掉：每帧的结论只取决于这一帧，两边比的是同一件事。"""
    for d in detector.detectors.values():
        d.confirmed.clear()
        d.looked_alike = d.unchanged = 0


def run(detector, frame, half):
    """一种模式认一次：(结论, 毫秒)。"""
    fresh(detector)
    screens.set_half_resolution(half)
    start = time.perf_counter()
    name = detector.detect(frame)
    return name, (time.perf_counter() - start) * 1000


def mismatch_scores(full, half, frame):
    """返回不一致帧在全分辨率和半分辨率下的各画面外观相似度"""
    full_det = full.detectors[full.lang]
    half_det = half.detectors[half.lang]
    full_det.factor = screens.FULL
    half_det.factor = screens.HALF
    try:
        full_score = {n: full_det.similarity(frame, n) for n in full_det.cfg["screens"]}
        half_score = {n: half_det.similarity(frame, n) for n in half_det.cfg["screens"]}
        return full_score, half_score
    finally:
        full_det.factor = None
        half_det.factor = None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="用真录像抽帧验证半分辨率认画面的结论和全分辨率完全一致")
    parser.add_argument("paths", type=Path, nargs="*", help=f"录像或文件夹（默认 {DEFAULT_DIR}）")
    parser.add_argument("--frames", type=int, default=40, help="每个录像抽几个时刻（默认 40）")
    parser.add_argument("--recordings", type=int, default=6, help="最多验证几个录像（默认 6，按文件名排）")
    parser.add_argument("--timing", type=int, default=40, help="拿去计时的最多几帧（认出了画面的，默认 40）")
    parser.add_argument("--timing-in-match", type=int, default=40,
                        help="拿去计时的最多几帧（对局中的，默认 40；对局中每 0.3 秒一张，平时省的就是这里）")
    parser.add_argument("--loose-match", action="store_true",
                        help="match 不用严格的那种（只是看看差别多大；结论要求一样，不建议）")
    args = parser.parse_args()

    found = recordings(args.paths)
    if not found:
        print(f"没找到录像：{args.paths or DEFAULT_DIR}")
        return 2
    if args.recordings > 0:
        found = found[:args.recordings]
    print(f"录像 {len(found)} 个，每个抽 {args.frames} 个时刻：" + "、".join(p.name for p in found))

    engine = create_engine(SMALL_CROP_PARAMS)  # 一个引擎给两边用（模型加载一次，不计入耗时）
    full, half = GameScreens(engine), GameScreens(engine)
    if not args.loose_match:
        for d in [*full.detectors.values(), *half.detectors.values()]:
            d.strict = True

    rows = []  # (录像, 秒, 全结论, 半结论, 帧)
    for path in found:
        frames = sample_frames(path, args.frames)
        if not frames:
            print(f"⚠ 打不开或读不到帧，跳过：{path.name}")
            continue
        quiet = 0  # 两边都说"都不是"（对局中）的帧数。只在最后统计，不打印
        for second, frame in frames:
            full_name, _ = run(full, frame, False)
            half_name, _ = run(half, frame, True)
            rows.append((path.name, second, full_name, half_name, frame))
            if full_name is None and half_name is None:
                quiet += 1
                continue
            mark = "✅" if full_name == half_name else "❌"
            print(f"{mark} {path.name[:28]:28s} {second:7.1f}s  全 {str(full_name):12s} 半 {str(half_name):12s}")
        print(f"   {path.name[:28]:28s} 抽到 {len(frames)} 帧，其中对局中（两边都不是）{quiet} 帧")
    screens.set_half_resolution(False)

    if not rows:
        print("一帧都没抽到：检查录像文件夹和 OpenCV 的解码")
        return 2

    bad = [r for r in rows if r[2] != r[3]]
    total, ok = len(rows), len(rows) - len(bad)
    print(f"\n总帧数 {total}，一致 {ok}，不一致 {len(bad)}，一致率 {ok / total * 100:.1f}%")
    if bad:
        print("不一致的帧：")
        for name, second, full_name, half_name, frame in bad:
            full_score, half_score = mismatch_scores(full, half, frame)
            top = sorted(((max(v or -1, -1), n) for n, v in full_score.items()), reverse=True)[:3]
            print(f"  {name} 第 {second:.1f} 秒：全分辨率 {full_name or '都不是'} / 半分辨率 {half_name or '都不是'}")
            print("    全分辨率最像的：" + "、".join(
                f"{n} {v:.2f}/半 {(half_score.get(n) if half_score.get(n) is not None else -1):.2f}"
                for v, n in top))

    # 计时：两边各跑两次、顺序反过来（全、半、半、全），取两次里快的（消掉热身和缓存偏差）。
    # 分两类：①认出画面的（第 1 步通过、还进了第 2 步读字）；②对局中的（第 1 步就排除了，只有外观比对，
    # 对局中每 0.3 秒一张都是这一种，平时省的就是这里）
    def measure(frames, title):
        if not frames:
            return None
        pairs = []
        try:
            for frame in frames:
                _, full_a = run(full, frame, False)
                _, half_a = run(half, frame, True)
                _, half_b = run(half, frame, True)
                _, full_b = run(full, frame, False)
                pairs.append((min(full_a, full_b), min(half_a, half_b)))
        finally:
            screens.set_half_resolution(False)
        full_avg = sum(p[0] for p in pairs) / len(pairs)
        half_avg = sum(p[1] for p in pairs) / len(pairs)
        speedup = full_avg / half_avg if half_avg else 0.0
        print(f"{title} {len(pairs)} 帧：半分辨率平均 {half_avg:.2f} ms / 全分辨率平均 {full_avg:.2f} ms / "
              f"提速 {speedup:.2f} 倍")
        return full_avg, half_avg, speedup

    found_frames = [r[4] for r in rows if r[2] is not None or r[3] is not None][:args.timing]
    quiet_frames = [r[4] for r in rows if r[2] is None and r[3] is None][:args.timing_in_match]
    measure(found_frames, "认出画面的（外观比对 + 读关键字）")
    measure(quiet_frames, "对局中的（只有外观比对，平时每 0.3 秒一张都是这种）")
    if not found_frames and not quiet_frames:
        print("⚠ 一帧都没抽到，没法比耗时：检查录像文件夹和 OpenCV 的解码")
    print("结论：" + ("一致，建议先在小范围打开（还要在玩家机器上看实际对局）" if not bad else "不一致，默认保持关闭"))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())