#! python 3
# -*- coding: utf-8 -*-
"""Rhino 8.5+: Named Views 原生镜头采样 -> PNG 帧 -> MP4。

在 Rhino 的 ScriptEditor 中运行。动画参数应与 Named Views > Animation
Settings 相同；本脚本不读取或修改该面板的动画参数。相邻视图之间调用
Rhino 的 RestoreAnimatedConstantTime / RestoreAnimatedConstantSpeed，
在 DrawForeground 事件中复制完整 ViewportInfo，再独立截图。不自行插值。

原生采样事件在当前 Rhino 版本/显示模式下是否完整，仍需实际模型验证。
重绘不等于读取屏幕像素，动态降级、实时渲染和有损编码可能造成画面差异。
默认使用实测采样时间，精度为毫秒；固定帧率选项会改变播放节奏。
输出到全新文件夹，保留 PNG、镜头 JSON、时间表及 FFmpeg 日志。
"""

import io
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import traceback


TITLE = "Named Views 原生动画导出"
STICKY_KEY = "EXPORT_NAMED_VIEWS_MP4_V1"
MAX_SAMPLES = 25000


class ExportCancelled(Exception):
    pass


def frame_durations(timestamps, end_time, tail_duration, hold=0.0):
    """保留每个不同状态的展示时间；同状态的连续重绘合并为停留。"""
    if not timestamps or timestamps[0] != 0.0:
        raise ValueError("时间表必须从 0 开始。")
    values = list(timestamps) + [end_time, tail_duration, hold]
    if not all(math.isfinite(float(value)) for value in values):
        raise ValueError("时间参数必须是有限数字。")
    if tail_duration <= 0.0 or hold < 0.0 or end_time < timestamps[-1]:
        raise ValueError("结束时间、末帧时长或停留时间无效。")
    if any(b <= a for a, b in zip(timestamps, timestamps[1:])):
        raise ValueError("采样时间必须严格递增。")
    # FFmpeg 时间基准为 1ms：舍入累计边界，避免逐帧舍入误差累积。
    boundaries = [0]
    for stamp in timestamps[1:]:
        boundaries.append(max(boundaries[-1] + 1, int(round(stamp * 1000))))
    finish = max(boundaries[-1] + 1,
                 int(round((end_time + tail_duration + hold) * 1000)))
    boundaries.append(finish)
    return [(b - a) / 1000.0 for a, b in zip(boundaries, boundaries[1:])]


def concat_text(durations):
    """仅使用我们生成的 ASCII 相对文件名，支持中文/空格输出目录。"""
    if not durations or any(not math.isfinite(d) or d <= 0 for d in durations):
        raise ValueError("每帧播放时长必须为正数。")
    lines = ["ffconcat version 1.0"]
    for index, duration in enumerate(durations):
        lines.extend([
            "file 'frames/frame_{:06d}.png'".format(index),
            "option framerate 1000",
            "duration {:.6f}".format(duration),
        ])
    # concat demuxer 需要下一帧来表达末帧的持续时间。
    lines.extend(["file 'frames/frame_{:06d}.png'".format(len(durations) - 1),
                  "option framerate 1000"])
    return "\n".join(lines) + "\n"


def ffmpeg_command(executable, directory, duration, lossless=False):
    command = [executable, "-hide_banner", "-nostdin", "-n", "-f", "concat",
               "-safe", "0", "-i", os.path.join(directory, "frames.ffconcat"),
               "-an", "-fps_mode", "vfr", "-bf", "0", "-enc_time_base", "1:1000",
               "-video_track_timescale", "1000"]
    if lossless:
        command.extend(["-c:v", "libx264rgb", "-crf", "0", "-preset", "medium",
                        "-pix_fmt", "rgb24"])
    else:
        # 只补充至偶数尺寸，不裁剪、不缩放截图。右/下最多补 1px 黑边。
        command.extend(["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                        "-c:v", "libx264", "-crf", "16", "-preset", "medium",
                        "-pix_fmt", "yuv420p"])
    # 保留位于总时长处的末帧副本，否则编码器会丢失上一帧的停留时长。
    # 该副本持续 1ms；关闭 B 帧可避免 VFR 重排造成 MP4 总时长错误。
    command.extend(["-t", "{:.6f}".format(duration + 0.001), "-movflags", "+faststart",
                    os.path.join(directory, "animation.partial.mp4")])
    return command


def find_ffmpeg():
    directory = os.path.dirname(os.path.abspath(__file__))
    candidates = [os.path.join(directory, ".tools", "ffmpeg.exe"),
                  os.path.join(directory, "ffmpeg.exe"),
                  shutil.which("ffmpeg")]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def point_values(value):
    return [float(value.X), float(value.Y), float(value.Z)]


def cancelled():
    if sc.escape_test(throw_exception=False):
        raise ExportCancelled("用户按 Esc 取消。")


class ViewState:
    """完整投影 + 原生恢复可能改变的视图显示状态。"""

    def __init__(self, doc, viewport, clipping_ids):
        self.projection = Rhino.DocObjects.ViewportInfo(viewport)
        self.target = viewport.CameraTarget
        self.cplane = viewport.GetConstructionPlane()
        self.mode = viewport.DisplayMode
        self.name = viewport.Name
        self.grid = viewport.ConstructionGridVisible
        self.grid_axes = viewport.ConstructionAxesVisible
        self.world_axes = viewport.WorldAxesVisible
        self.clips = []
        for object_id in clipping_ids:
            obj = doc.Objects.FindId(object_id)
            if obj is not None and viewport.Id in obj.ClippingPlaneGeometry.ViewportIds():
                self.clips.append(object_id)
        self.data = self.describe()
        self.signature = json.dumps(self.data, sort_keys=True, separators=(",", ":"))

    def describe(self):
        p = self.projection
        # Rhino 的返回序列可能是 .NET 数组，只接受整数下标。
        frustum = list(p.GetFrustum())
        if not frustum[0] or not p.IsValidCamera or not p.IsValidFrustum:
            raise RuntimeError("Rhino 返回了无效的相机或视锥。")
        plane = self.cplane.Plane
        return {
            "camera": point_values(p.CameraLocation),
            "direction": point_values(p.CameraDirection),
            "up": point_values(p.CameraUp),
            "target": point_values(self.target),
            "perspective": bool(p.IsPerspectiveProjection),
            "two_point_perspective": bool(p.IsTwoPointPerspectiveProjection),
            "frustum": [float(v) for v in frustum[1:]],
            "cplane": {"origin": point_values(plane.Origin),
                       "x": point_values(plane.XAxis), "y": point_values(plane.YAxis),
                       "grid_spacing": self.cplane.GridSpacing,
                       "snap_spacing": self.cplane.SnapSpacing,
                       "grid_count": self.cplane.GridLineCount,
                       "thick_frequency": self.cplane.ThickLineFrequency,
                       "depth_buffered": bool(self.cplane.DepthBuffered)},
            "display_mode": str(self.mode.Id),
            "grid": bool(self.grid), "grid_axes": bool(self.grid_axes),
            "world_axes": bool(self.world_axes),
            "clipping_planes": [str(v) for v in self.clips],
        }

    def apply(self, doc, viewport, clipping_ids):
        if not viewport.SetViewProjection(self.projection, False):
            raise RuntimeError("无法恢复采样的视图投影。")
        # SetViewProjection(False) 不更新 target，须单独恢复且不移动相机。
        viewport.SetCameraTarget(self.target, False)
        viewport.SetConstructionPlane(self.cplane)
        viewport.DisplayMode = self.mode
        viewport.ConstructionGridVisible = self.grid
        viewport.ConstructionAxesVisible = self.grid_axes
        viewport.WorldAxesVisible = self.world_axes
        viewport.Name = self.name
        for object_id in clipping_ids:
            obj = doc.Objects.FindId(object_id)
            if obj is None:
                raise RuntimeError("采样时存在的裁剪平面已被删除。")
            active = viewport.Id in obj.ClippingPlaneGeometry.ViewportIds()
            wanted = object_id in self.clips
            if active != wanted:
                success = (obj.AddClipViewport(viewport, True) if wanted
                           else obj.RemoveClipViewport(viewport, True))
                if not success:
                    raise RuntimeError("无法恢复裁剪平面对当前视图的启用状态。")

    def dispose(self):
        self.projection.Dispose()


class NativeSampler:
    def __init__(self, doc, view, clipping_ids, size):
        self.doc = doc
        self.view = view
        self.viewport = view.MainViewport
        self.clipping_ids = clipping_ids
        self.size = size
        self.samples = []
        self.raw_draw_count = 0
        self.error = None
        self.clock = System.Diagnostics.Stopwatch()
        self.handler = self.on_draw  # 保留委托引用以便可靠退订。

    def append(self, stamp, viewport=None):
        state = ViewState(self.doc, viewport if viewport is not None else self.viewport,
                          self.clipping_ids)
        if self.samples and state.signature == self.samples[-1][1].signature:
            state.dispose()
            return
        if len(self.samples) >= MAX_SAMPLES:
            state.dispose()
            raise RuntimeError("采样超过 {} 帧，请降低过渡帧数。".format(MAX_SAMPLES))
        if self.samples:
            stamp = max(stamp, self.samples[-1][0] + 0.000001)
        self.samples.append((stamp, state))

    def on_draw(self, sender, event):
        if self.error is not None:
            return
        try:
            display = event.Display
            if (event.Viewport.Id != self.viewport.Id or display.NestLevel != 0
                    or display.IsInViewCapture or display.IsPrinting):
                return
            if event.RhinoDoc is None or event.RhinoDoc.RuntimeSerialNumber != self.doc.RuntimeSerialNumber:
                return
            if (self.view.ClientRectangle.Width, self.view.ClientRectangle.Height) != self.size:
                raise RuntimeError("采样期间视口尺寸改变，请保持窗口大小后重新运行。")
            self.raw_draw_count += 1
            # 使用当前绘制管线中的视口，避免错过原生绘制所用的临时投影。
            self.append(self.clock.Elapsed.TotalSeconds, event.Viewport)
        except Exception as error:
            # 不让异常跨越 Rhino 绘制事件边界；退订后再抛出。
            self.error = error

    def collect(self, index, settings):
        self.append(0.0)
        self.clock.Start()
        Rhino.Display.DisplayPipeline.DrawForeground += self.handler
        try:
            if settings["mode"] == "ConstantTime":
                success = self.doc.NamedViews.RestoreAnimatedConstantTime(
                    index, self.viewport, settings["frames"], settings["delay_ms"])
            else:
                success = self.doc.NamedViews.RestoreAnimatedConstantSpeed(
                    index, self.viewport, settings["units_per_frame"], settings["delay_ms"])
        finally:
            Rhino.Display.DisplayPipeline.DrawForeground -= self.handler
            self.clock.Stop()
        cancelled()
        if self.error is not None:
            raise self.error
        if not success:
            raise RuntimeError("Rhino 未能完成原生视图过渡。")
        if self.view.RealtimeDisplayMode is not None:
            raise RuntimeError("Named View 启用了渐进式实时渲染，当前不支持该模式。")
        elapsed = self.clock.Elapsed.TotalSeconds
        self.append(elapsed)
        end_time = max(elapsed, self.samples[-1][0])
        moving = len(self.samples) > 1
        if moving and (self.raw_draw_count < 2 or len(self.samples) < 3):
            raise RuntimeError("只取得起终点，未取得原生中间帧，已停止导出。")
        if (moving and settings["mode"] == "ConstantTime"
                and self.raw_draw_count < settings["frames"] - 2):
            raise RuntimeError("请求 {} 帧过渡，但只收到 {} 次绘制事件，无法确认采样完整。"
                               .format(settings["frames"], self.raw_draw_count))
        timestamps = [item[0] for item in self.samples]
        if settings["timing"] == "Measured":
            gaps = [b - a for a, b in zip(timestamps, timestamps[1:])]
            tail = settings["delay_ms"] / 1000.0
            if tail <= 0:
                tail = sorted(gaps)[len(gaps) // 2] if gaps else 1.0 / 30.0
            durations = frame_durations(timestamps, end_time,
                                        max(0.001, tail), settings["hold"])
        else:
            step = 1.0 / settings["fps"]
            durations = [step] * len(self.samples)
            durations[-1] += settings["hold"]
        return durations

    def dispose(self):
        for _, state in self.samples:
            state.dispose()


def choose_views(doc):
    names = [doc.NamedViews[i].Name for i in range(doc.NamedViews.Count)]
    selected = list(doc.NamedViews.Selection or [])
    chosen = rs.MultiListBox(names, "选择至少两个 Named Views（面板所选作为默认）",
                             TITLE, selected)
    if not chosen:
        raise ExportCancelled("未选择视图。")
    chosen = list(chosen)
    if len(chosen) < 2:
        raise ValueError("请至少选择两个 Named Views。")
    ordered = rs.EditBox("\n".join(chosen),
                         "每行一个视图：可调整行顺序，第一行是动画起点。", TITLE)
    if ordered is None:
        raise ExportCancelled("取消排序。")
    ordered = ordered.replace("\r", "").split("\n")
    if len(ordered) != len(chosen) or set(ordered) != set(chosen):
        raise ValueError("排序时请保留所选视图名称，每个名称占一行且只出现一次。")
    return ordered


def choose_settings():
    defaults = sc.sticky.get(STICKY_KEY, {})
    modes = ["恒定时间（Constant time）", "恒定速度（Constant speed）"]
    mode = rs.ListBox(modes, "请选择与 Named Views > 动画设置相同的模式。",
                      TITLE, modes[1 if defaults.get("mode") == "ConstantSpeed" else 0])
    if mode is None:
        raise ExportCancelled("取消设置。")
    constant_time = mode == modes[0]
    timing_modes = ["保留原生预览实测节奏（推荐）", "每帧等时：指定固定帧率"]
    timing = rs.ListBox(timing_modes, "实测节奏包含 Rhino 重绘时间；固定帧率会改变节奏。",
                        TITLE, timing_modes[0])
    if timing is None:
        raise ExportCancelled("取消设置。")
    labels = ["每段过渡帧数（与 Rhino 相同）" if constant_time else "每帧距离/模型单位（与 Rhino 相同）",
              "帧间延迟/毫秒（与 Rhino 相同）", "每段终点额外停留/秒（0=不停留）"]
    values = [str(defaults.get("frames", 100) if constant_time else
                  defaults.get("units_per_frame", 1.0)),
              str(defaults.get("delay_ms", 10)), str(defaults.get("hold", 0.0))]
    if timing == timing_modes[1]:
        labels.append("MP4 帧率/秒")
        values.append(str(defaults.get("fps", 30.0)))
    result = rs.PropertyListBox(labels, values, "参数不会自动读取，请与 Rhino 动画设置一致。", TITLE)
    if result is None:
        raise ExportCancelled("取消设置。")
    # PropertyListBox 直接返回 System.String[]，先转换才可使用切片。
    result = list(result)
    primary, delay, hold = [float(v) for v in result[:3]]
    fps = float(result[3]) if len(result) > 3 else 30.0
    if not all(math.isfinite(v) for v in (primary, delay, hold, fps)):
        raise ValueError("请输入有限数字。")
    if not (0 <= delay <= 10000 and delay == int(delay) and 0 <= hold <= 3600 and 1 <= fps <= 240):
        raise ValueError("延迟须为 0~10000 的整数，停留须为 0~3600 秒，帧率须为 1~240。")
    if constant_time and not (4 <= primary <= 10000 and primary == int(primary)):
        raise ValueError("过渡帧数须为 4~10000 的整数。")
    if not constant_time and primary <= 0:
        raise ValueError("每帧距离必须大于 0。")
    quality_modes = ["高质量 H.264（通用播放器）", "无损 RGB（文件较大，播放器兼容性有限）"]
    quality = rs.ListBox(quality_modes, "PNG 始终无损保存。请选择 MP4 编码方式。", TITLE, quality_modes[0])
    if quality is None:
        raise ExportCancelled("取消编码设置。")
    settings = {
        "mode": "ConstantTime" if constant_time else "ConstantSpeed",
        "frames": int(primary) if constant_time else 100,
        "units_per_frame": primary if not constant_time else 1.0,
        "delay_ms": int(delay), "hold": hold, "fps": fps,
        "timing": "Measured" if timing == timing_modes[0] else "Uniform",
        "lossless": quality == quality_modes[1],
    }
    sc.sticky[STICKY_KEY] = settings
    return settings


def check_size(view, size):
    if (view.ClientRectangle.Width, view.ClientRectangle.Height) != size:
        raise RuntimeError("视口尺寸改变；为保留原构图，请保持窗口大小后重新运行。")


def preview(doc, view, records, clipping_ids, size):
    clock = System.Diagnostics.Stopwatch.StartNew()
    target = 0.0
    for record in records:
        cancelled()
        check_size(view, size)
        record["state"].apply(doc, view.MainViewport, clipping_ids)
        view.Redraw()
        target += record["duration"]
        while clock.Elapsed.TotalSeconds < target:
            Rhino.RhinoApp.Wait()
            cancelled()
            System.Threading.Thread.Sleep(1)


def capture_frames(doc, view, records, clipping_ids, size, directory, report):
    frames_directory = os.path.join(directory, "frames")
    os.mkdir(frames_directory)
    capture = Rhino.Display.ViewCapture()
    capture.Width, capture.Height = size
    capture.ScaleScreenItems = False
    capture.TransparentBackground = False
    for index, record in enumerate(records):
        cancelled()
        check_size(view, size)
        state = record["state"]
        state.apply(doc, view.MainViewport, clipping_ids)
        capture.DrawGrid = state.grid
        capture.DrawAxes = state.world_axes
        capture.DrawGridAxes = state.grid_axes
        view.Redraw()
        bitmap = capture.CaptureToBitmap(view)
        if bitmap is None:
            raise RuntimeError("第 {} 帧截图失败。".format(index + 1))
        try:
            if bitmap.Width != size[0] or bitmap.Height != size[1]:
                raise RuntimeError("截图尺寸与采样视口尺寸不符。")
            bitmap.Save(os.path.join(frames_directory, "frame_{:06d}.png".format(index)),
                        System.Drawing.Imaging.ImageFormat.Png)
        finally:
            bitmap.Dispose()
        report["captured_frames"] = index + 1
        if index % 10 == 0 or index == len(records) - 1:
            print("截图：{}/{}".format(index + 1, len(records)))
        Rhino.RhinoApp.Wait()


def encode(executable, directory, durations, lossless):
    with io.open(os.path.join(directory, "frames.ffconcat"), "w", encoding="utf-8", newline="\n") as stream:
        stream.write(concat_text(durations))
    command = ffmpeg_command(executable, directory, sum(durations), lossless)
    log_path = os.path.join(directory, "ffmpeg.log")
    with open(log_path, "wb") as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            while process.poll() is None:
                Rhino.RhinoApp.Wait()
                cancelled()
                time.sleep(0.05)
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
    if process.returncode != 0:
        raise RuntimeError("MP4 合成失败，PNG 已保留。请查看 {}".format(log_path))
    partial = os.path.join(directory, "animation.partial.mp4")
    if not os.path.isfile(partial) or os.path.getsize(partial) == 0:
        raise RuntimeError("FFmpeg 未生成有效的 MP4 文件。")
    output = os.path.join(directory, "animation.mp4")
    os.rename(partial, output)
    return output


def write_report(directory, report, records):
    report["frames"] = [dict(record["state"].data,
                             duration=record["duration"], segment=record["segment"])
                        for record in records]
    with io.open(os.path.join(directory, "capture.json"), "w", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)


def main():
    global Rhino, System, rs, sc
    import Rhino
    import System
    import rhinoscriptsyntax as rs
    import scriptcontext as sc

    directory = None
    original = None
    samplers = []
    records = []
    report = {"status": "starting", "captured_frames": 0, "segments": []}
    try:
        doc = sc.doc
        view = doc.Views.ActiveView
        if view is None or isinstance(view, Rhino.Display.RhinoPageView):
            raise ValueError("请激活模型视口（非 Layout 页面）。")
        if view.MainViewport.LockedProjection:
            raise ValueError("当前视口已锁定，请先解锁相机。")
        if view.RealtimeDisplayMode is not None:
            raise ValueError("第一版暂不支持 Raytraced 等渐进式实时渲染，请使用着色、渲染或技术等普通显示模式。")
        if Rhino.ApplicationSettings.ViewSettings.LinkedViewports:
            raise ValueError("请先关闭 Linked viewports，避免其他视口干扰镜头采样。")
        if not Rhino.Display.RhinoView.EnableDrawing:
            raise ValueError("Rhino 视口重绘已禁用，请先启用重绘。")
        if doc.NamedViews.Count < 2:
            raise ValueError("模型中需要至少两个 Named Views。")
        names = choose_views(doc)
        settings = choose_settings()
        executable = find_ffmpeg()
        if not executable:
            executable = rs.OpenFileName("选择 ffmpeg.exe（仅需首次定位）", "FFmpeg|ffmpeg.exe||")
            if not executable:
                raise ExportCancelled("未选择 FFmpeg。")
        folder = rs.BrowseForFolder(message="选择输出位置（将在其中创建全新文件夹）")
        if not folder:
            raise ExportCancelled("未选择输出位置。")
        size = (view.ClientRectangle.Width, view.ClientRectangle.Height)
        if min(size) < 2:
            raise ValueError("当前视口尺寸无效。")
        clipping_ids = [obj.Id for obj in doc.Objects.GetObjectList(Rhino.DocObjects.ObjectType.ClipPlane)]
        original = ViewState(doc, view.MainViewport, clipping_ids)
        directory = tempfile.mkdtemp(prefix="NamedViews_", dir=folder)
        report.update({"rhino_version": str(Rhino.RhinoApp.Version),
                       "settings": settings, "views": names, "size": size,
                       "method": "native_camera_sampling_then_view_capture",
                       "limitations": "镜头状态来自原生过渡；截图为重绘，非屏幕像素录制。实测节奏包含采样开销，MP4 时间精度为毫秒。"})
        print("输出位置：{}".format(directory))
        first_index = doc.NamedViews.FindByName(names[0])
        if not doc.NamedViews.Restore(first_index, view.MainViewport):
            raise RuntimeError("无法恢复动画起点。")
        view.Redraw()
        Rhino.RhinoApp.Wait()
        for segment, name in enumerate(names[1:], 1):
            cancelled()
            check_size(view, size)
            if view.RealtimeDisplayMode is not None:
                raise RuntimeError("Named View 启用了渐进式实时渲染，当前不支持该模式。")
            print("原生采样：{} -> {}".format(names[segment - 1], name))
            sampler = NativeSampler(doc, view, clipping_ids, size)
            samplers.append(sampler)
            index = doc.NamedViews.FindByName(name)
            if index < 0:
                raise RuntimeError("Named View 已不存在：{}".format(name))
            durations = sampler.collect(index, settings)
            for (_, state), duration in zip(sampler.samples, durations):
                records.append({"state": state, "duration": duration, "segment": segment})
            report["segments"].append({"from": names[segment - 1], "to": name,
                                        "draw_events": sampler.raw_draw_count,
                                        "states": len(sampler.samples),
                                        "seconds": sum(durations)})
        report["status"] = "sampled"
        report["total_seconds"] = sum(record["duration"] for record in records)
        write_report(directory, report, records)
        print("取得 {} 个镜头状态，播放时长约 {:.3f} 秒。".format(len(records), report["total_seconds"]))
        while True:
            action = rs.GetString("采样完成：Export 导出 / Preview 重放镜头 / Cancel 取消",
                                  "Export", ["Export", "Preview", "Cancel"])
            if action is None or action == "Cancel":
                raise ExportCancelled("已取消导出，采样报告已保留。")
            if action == "Preview":
                preview(doc, view, records, clipping_ids, size)
            elif action == "Export":
                break
        report["status"] = "capturing"
        capture_frames(doc, view, records, clipping_ids, size, directory, report)
        report["status"] = "encoding"
        write_report(directory, report, records)
        print("正在合成 MP4…")
        output = encode(executable, directory, [r["duration"] for r in records], settings["lossless"])
        report["status"] = "complete"
        report["output"] = output
        print("完成：{}".format(output))
        rs.MessageBox("已导出 MP4，原始 PNG 帧一并保留。\n{}".format(output), 0, TITLE)
    except ExportCancelled as error:
        report.update(status="cancelled", error=str(error))
        print(str(error))
    except Exception as error:
        error_trace = traceback.format_exc()
        report.update(status="failed", error=str(error), traceback=error_trace)
        print("导出失败：{}".format(error))
        print(error_trace)
        rs.MessageBox("导出失败：{}\n{}".format(error, "已保存内容保留在：" + directory if directory else ""), 0, TITLE)
    finally:
        if original is not None:
            try:
                original.apply(doc, view.MainViewport, clipping_ids)
                view.Redraw()
                report["original_view_restored"] = True
            except Exception as error:
                report["original_view_restored"] = False
                report["restore_error"] = str(error)
                print("警告：恢复原视图失败：{}".format(error))
        if directory:
            try:
                write_report(directory, report, records)
            except Exception as error:
                print("写入报告失败：{}".format(error))
        for sampler in samplers:
            sampler.dispose()
        if original is not None:
            original.dispose()


if __name__ == "__main__":
    main()
