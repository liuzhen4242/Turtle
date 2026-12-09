# -*- coding: utf-8 -*-
"""Create a batch of aligned Named Views from matching model-space points."""

import Rhino
import rhinoscriptsyntax as rs


VIEW_PREFIX = "cameraAlign"


def _next_batch_number():
    """Return the first unused Named View batch number."""
    existing_views = rs.NamedViews() or []
    batch_number = 1

    while True:
        batch_prefix = "{0}{1:02d}_".format(VIEW_PREFIX, batch_number)
        if not any(name.startswith(batch_prefix) for name in existing_views):
            return batch_number
        batch_number += 1


def _view_name(batch_number, view_index, is_base=False):
    name = "{0}{1:02d}_{2:02d}".format(
        VIEW_PREFIX, batch_number, view_index
    )
    if is_base:
        name += " (Base)"
    return name


def camera_move_by_points():
    """Save one base view, then save aligned views until the user presses Esc."""
    view_name = rs.CurrentView()
    if not view_name:
        print("错误：没有找到当前活动视口。")
        return

    source_point = rs.GetPoint("拾取第 1 张图的参照点（将保存基准视图）")
    if source_point is None:
        return

    # Use the viewport in which the reference point was actually picked.
    view_name = rs.CurrentView()
    rhino_view = Rhino.RhinoDoc.ActiveDoc.Views.ActiveView
    if rhino_view is None:
        print("错误：无法读取当前活动视口。")
        return

    viewport = rhino_view.ActiveViewport
    base_viewport_info = Rhino.DocObjects.ViewportInfo(viewport)

    camera = rs.ViewCamera(view_name)
    target = rs.ViewTarget(view_name)
    if camera is None or target is None:
        print("错误：无法读取当前视口相机。")
        return

    batch_number = _next_batch_number()
    base_view_name = _view_name(batch_number, 0, True)
    if rs.AddNamedView(base_view_name, view_name) is None:
        print("错误：无法保存基准 Named View。")
        return

    print("已保存基准视图：{0}".format(base_view_name))

    view_index = 1
    while True:
        destination_point = rs.GetPoint(
            "拾取第 {0} 张图的对应点；按 Esc 完成".format(
                view_index + 1
            )
        )
        if destination_point is None:
            break

        offset = destination_point - source_point
        if offset.IsTiny():
            print("目标点与参照点重合，未保存重复视图。")
            continue

        # Always calculate from the original camera. This avoids cumulative
        # floating-point error when many target points are picked.
        new_camera = camera + offset
        new_target = target + offset

        # The user may zoom or pan while locating this point. Restore the full
        # source projection first so the saved view keeps the original zoom,
        # lens, projection type, camera-up direction, and frustum.
        viewport.SetViewProjection(base_viewport_info, True)

        if rs.ViewCameraTarget(view_name, new_camera, new_target) is None:
            print("错误：无法移动当前视口相机，已结束。")
            break

        rhino_view.Redraw()

        target_view_name = _view_name(
            batch_number, view_index, False
        )
        if rs.AddNamedView(target_view_name, view_name) is None:
            print("错误：无法保存 {0}，已结束。".format(target_view_name))
            break

        print(
            "已保存 {0}：dX={1:.6g}, dY={2:.6g}, dZ={3:.6g}".format(
                target_view_name, offset.X, offset.Y, offset.Z
            )
        )
        view_index += 1

    print(
        "完成：本批次共保存 {0} 个 Named Views（批次 {1:02d}）。".format(
            view_index, batch_number
        )
    )


if __name__ == "__main__":
    camera_move_by_points()
