# -*- coding: utf-8 -*-
"""
Rhino 脚本：根据 Named Views 批量截图到指定文件夹

用法：
  1. 在 Rhino 8 中运行 ScriptEditor，打开并运行本脚本
  2. 选择要导出的 Named Views
  3. 选择输出文件夹和是否使用透明背景
  4. 脚本会按 Named View 名称导出 PNG，并在完成后恢复原相机

说明：
  - 截图尺寸等于当前活动视图的客户区尺寸。
  - 显示模式沿用当前活动视图。
  - 同名 PNG 将被覆盖。
"""

import os
import re

import Rhino
import System
import rhinoscriptsyntax as rs
import scriptcontext as sc


ILLEGAL_CHARS_PATTERN = re.compile(r'[\\/:*?"<>|]')


def sanitize_filename(name):
    """把 Windows 文件名中的非法字符替换成下划线。"""
    return ILLEGAL_CHARS_PATTERN.sub("_", name).strip().rstrip(".")


def capture_view_to_file(view, filepath, transparent_bg):
    """截取指定 RhinoView 并保存为 PNG。"""
    rect = view.ClientRectangle
    width = max(rect.Width, 1)
    height = max(rect.Height, 1)

    capture = Rhino.Display.ViewCapture()
    capture.Width = width
    capture.Height = height
    capture.ScaleScreenItems = False
    capture.DrawAxes = False
    capture.DrawGrid = False
    capture.TransparentBackground = transparent_bg

    bitmap = capture.CaptureToBitmap(view)
    if bitmap is None:
        return False

    try:
        bitmap.Save(filepath, System.Drawing.Imaging.ImageFormat.Png)
    finally:
        bitmap.Dispose()

    return True


def batch_capture_by_named_views():
    doc = sc.doc
    view = doc.Views.ActiveView
    if view is None:
        print("找不到活动视图，脚本结束。")
        return

    named_view_count = doc.NamedViews.Count
    if named_view_count == 0:
        print("场景中没有已保存的 Named View，脚本结束。")
        return

    names = []
    indices_by_name = {}
    for index in range(named_view_count):
        name = doc.NamedViews[index].Name
        names.append(name)
        indices_by_name[name] = index

    selected_names = rs.MultiListBox(
        names,
        "选择要批量截图的 Named View（默认全选）",
        "Named Views",
        names,
    )
    if not selected_names:
        print("未选择任何 Named View，脚本结束。")
        return

    folder = rs.BrowseForFolder(message="选择保存截图的文件夹")
    if not folder:
        print("未选择文件夹，脚本结束。")
        return

    result = rs.MessageBox("是否使用透明背景截图？", 4, "透明背景")
    transparent_bg = result == 6  # 6 = Yes, 7 = No

    viewport = view.ActiveViewport
    original_projection = Rhino.DocObjects.ViewportInfo(viewport)
    original_name = viewport.Name
    success_count = 0
    fail_list = []

    try:
        for sequence, name in enumerate(selected_names, 1):
            index = indices_by_name.get(name)
            if index is None or not doc.NamedViews.Restore(index, viewport):
                print("恢复 Named View '{}'失败，跳过。".format(name))
                fail_list.append(name)
                continue

            view.Redraw()

            safe_name = sanitize_filename(name)
            if not safe_name:
                safe_name = "NamedView_{}".format(sequence)

            filepath = os.path.join(folder, safe_name + ".png")

            try:
                captured = capture_view_to_file(view, filepath, transparent_bg)
            except Exception as error:
                print("截图失败 '{}': {}".format(name, error))
                fail_list.append(name)
                continue

            if captured:
                success_count += 1
                print("已保存: {}".format(filepath))
            else:
                print("截图失败: {}".format(name))
                fail_list.append(name)
    finally:
        restored = viewport.SetViewProjection(original_projection, False)
        viewport.Name = original_name
        view.Redraw()
        if not restored:
            print("警告：未能自动恢复运行脚本前的相机。")

    print("完成：共成功导出 {} 张截图，保存在 {}".format(success_count, folder))
    if fail_list:
        print("以下 Named View 处理失败：")
        for name in fail_list:
            print("  - {}".format(name))
    print("活动视图的原相机已恢复。")


if __name__ == "__main__":
    batch_capture_by_named_views()
