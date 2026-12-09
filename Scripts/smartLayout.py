# -*- coding: utf-8 -*-
"""Arrange groups, block instances, and ordinary Rhino objects in a 2-D grid.

The command keeps the automatically detected lower-left unit fixed by default,
preserves the contents and Z position of every unit, and moves units only in
World XY. Rows are detected from the existing layout unless a fixed column
count is supplied. An optional point can replace the automatic anchor.
"""

import math
import Rhino
import rhinoscriptsyntax as rs
import scriptcontext as sc
from System.Drawing import Color


STICKY_PREFIX = "smart_layout_"


class LayoutUnit(object):
    def __init__(self, object_ids):
        self.object_ids = list(object_ids)
        self.bbox = None
        self.min_u = 0.0
        self.max_u = 0.0
        self.min_v = 0.0
        self.max_v = 0.0
        self.center_u = 0.0
        self.center_v = 0.0
        self.width = 0.0
        self.height = 0.0
        self.row = 0
        self.column = 0


def _group_indices(rhino_object):
    indices = rhino_object.Attributes.GetGroupList()
    if indices is None:
        return []
    return list(indices)


def _make_layout_units(selected_ids):
    """Use outermost selected groups while preserving every Rhino group intact."""
    units = []
    group_indices = []
    standalone_ids = []

    for object_id in selected_ids:
        rhino_object = sc.doc.Objects.FindId(object_id)
        if rhino_object is None:
            continue
        indices = _group_indices(rhino_object)
        if indices:
            for group_index in indices:
                if group_index not in group_indices:
                    group_indices.append(group_index)
        else:
            standalone_ids.append(object_id)

    # Rhino represents nested groups by assigning objects to several groups.
    # Collapse duplicate memberships and discard groups wholly contained in
    # another selected group, leaving only the outermost layout units.
    candidate_sets = []
    for group_index in group_indices:
        members = sc.doc.Groups.GroupMembers(group_index)
        member_set = set(member.Id for member in members) if members else set()
        if member_set and member_set not in candidate_sets:
            candidate_sets.append(member_set)

    outer_sets = []
    for member_set in candidate_sets:
        is_nested = any(
            member_set < other_set for other_set in candidate_sets
        )
        if not is_nested:
            outer_sets.append(set(member_set))

    # Partially intersecting groups cannot move independently.  Treat each
    # connected overlap as one unit without changing any group membership.
    merged_sets = []
    for member_set in outer_sets:
        touching = [
            index
            for index, existing in enumerate(merged_sets)
            if existing.intersection(member_set)
        ]
        if not touching:
            merged_sets.append(set(member_set))
            continue

        combined = set(member_set)
        for index in reversed(touching):
            combined.update(merged_sets.pop(index))

        # The new union may bridge a component processed earlier.
        changed = True
        while changed:
            changed = False
            for index in range(len(merged_sets) - 1, -1, -1):
                if merged_sets[index].intersection(combined):
                    combined.update(merged_sets.pop(index))
                    changed = True
        merged_sets.append(combined)

    if len(merged_sets) < len(outer_sets):
        print(
            "检测到部分交叉 Group；共享物件的 Group 将作为一个"
            "排版单元移动，原 Group 关系保持不变。"
        )

    used_ids = set()
    for member_set in merged_sets:
        units.append(LayoutUnit(member_set))
        used_ids.update(member_set)

    for object_id in standalone_ids:
        if object_id not in used_ids:
            units.append(LayoutUnit([object_id]))

    return units


def _is_layout_geometry(geometry):
    """Use surfaces and meshes for layout bounds; exclude curves."""
    return isinstance(
        geometry,
        (
            Rhino.Geometry.Brep,
            Rhino.Geometry.Surface,
            Rhino.Geometry.Extrusion,
            Rhino.Geometry.Mesh,
            Rhino.Geometry.SubD,
        ),
    )


def _layout_bbox_from_object(rhino_object, parent_transform=None, definition_stack=None):
    """Get a curve-free bbox, recursively expanding nested block instances."""
    bbox = Rhino.Geometry.BoundingBox.Empty
    if rhino_object is None:
        return bbox

    if definition_stack is None:
        definition_stack = set()

    if isinstance(rhino_object, Rhino.DocObjects.InstanceObject):
        instance_definition = rhino_object.InstanceDefinition
        if instance_definition is None or instance_definition.Id in definition_stack:
            return bbox

        instance_transform = rhino_object.InstanceXform
        if parent_transform is None:
            combined_transform = instance_transform
        else:
            combined_transform = parent_transform * instance_transform

        definition_stack.add(instance_definition.Id)
        try:
            for member in instance_definition.GetObjects():
                member_bbox = _layout_bbox_from_object(
                    member, combined_transform, definition_stack
                )
                if member_bbox.IsValid:
                    bbox.Union(member_bbox)
        finally:
            definition_stack.remove(instance_definition.Id)
        return bbox

    geometry = rhino_object.Geometry
    if geometry is None or not _is_layout_geometry(geometry):
        return bbox

    if parent_transform is None:
        geometry_bbox = geometry.GetBoundingBox(True)
    else:
        geometry_bbox = geometry.GetBoundingBox(parent_transform)
    if geometry_bbox.IsValid:
        bbox.Union(geometry_bbox)
    return bbox


def _world_bounding_box(object_ids):
    """Build bounds from Breps/Surfaces/Meshes; all curves are ignored."""
    bbox = Rhino.Geometry.BoundingBox.Empty
    for object_id in object_ids:
        rhino_object = sc.doc.Objects.FindId(object_id)
        object_bbox = _layout_bbox_from_object(rhino_object)
        if object_bbox.IsValid:
            bbox.Union(object_bbox)
    return bbox


def _dot_xy(point, axis):
    return point.X * axis.X + point.Y * axis.Y


def _measure_units(units, row_axis, column_axis):
    valid_units = []
    skipped_count = 0
    for unit in units:
        unit.bbox = _world_bounding_box(unit.object_ids)
        if not unit.bbox.IsValid:
            skipped_count += 1
            continue

        corners = unit.bbox.GetCorners()
        u_values = [_dot_xy(point, row_axis) for point in corners]
        v_values = [_dot_xy(point, column_axis) for point in corners]
        unit.min_u = min(u_values)
        unit.max_u = max(u_values)
        unit.min_v = min(v_values)
        unit.max_v = max(v_values)
        unit.center_u = 0.5 * (unit.min_u + unit.max_u)
        unit.center_v = 0.5 * (unit.min_v + unit.max_v)
        unit.width = unit.max_u - unit.min_u
        unit.height = unit.max_v - unit.min_v
        valid_units.append(unit)

    if skipped_count:
        print(
            "已跳过 {} 个不含 Surface/Brep/Mesh/SubD 的纯曲线或辅助单元；"
            "它们不参与排版 Bounding Box 计算。".format(skipped_count)
        )
    units[:] = valid_units
    return bool(units)


def _median(values):
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return 0.5 * (ordered[middle - 1] + ordered[middle])


def _cluster_rows(units, tolerance):
    """Detect existing rows by their projected vertical overlap/proximity."""
    rows = []
    median_height = _median([unit.height for unit in units])
    extra_tolerance = max(tolerance, median_height * 0.25)

    for unit in sorted(units, key=lambda item: (item.center_v, item.center_u)):
        best_row = None
        best_distance = None

        for row in rows:
            row_center = _median([item.center_v for item in row])
            row_height = _median([item.height for item in row])
            allowed = 0.5 * (unit.height + row_height) + extra_tolerance
            distance = abs(unit.center_v - row_center)
            if distance <= allowed and (best_distance is None or distance < best_distance):
                best_row = row
                best_distance = distance

        if best_row is None:
            rows.append([unit])
        else:
            best_row.append(unit)

    rows.sort(key=lambda row: _median([item.center_v for item in row]))
    for row in rows:
        row.sort(key=lambda item: item.center_u)
    return rows


def _rows_from_column_count(units, column_count):
    """Create compact rows while retaining bottom-to-top spatial order."""
    ordered = sorted(units, key=lambda item: (item.center_v, item.center_u))
    rows = []
    for start in range(0, len(ordered), column_count):
        row = ordered[start:start + column_count]
        row.sort(key=lambda item: item.center_u)
        rows.append(row)
    return rows


def _assign_grid_indices(rows):
    for row_index, row in enumerate(rows):
        for column_index, unit in enumerate(row):
            unit.row = row_index
            unit.column = column_index


def _grid_centers(sizes, anchor_index, anchor_value, gap):
    centers = [0.0] * len(sizes)
    centers[anchor_index] = anchor_value

    for index in range(anchor_index + 1, len(sizes)):
        centers[index] = (
            centers[index - 1]
            + 0.5 * sizes[index - 1]
            + gap
            + 0.5 * sizes[index]
        )

    for index in range(anchor_index - 1, -1, -1):
        centers[index] = (
            centers[index + 1]
            - 0.5 * sizes[index + 1]
            - gap
            - 0.5 * sizes[index]
        )

    return centers


def _calculate_moves(
    units,
    anchor_unit,
    gap_u,
    gap_v,
    rows,
    row_axis,
    column_axis,
    base_point=None,
):
    _assign_grid_indices(rows)
    column_count = max(len(row) for row in rows)
    row_count = len(rows)

    column_widths = [0.0] * column_count
    row_heights = [0.0] * row_count
    for unit in units:
        column_widths[unit.column] = max(column_widths[unit.column], unit.width)
        row_heights[unit.row] = max(row_heights[unit.row], unit.height)

    anchor_column = anchor_unit.column
    anchor_row = anchor_unit.row
    if base_point is None:
        anchor_u = anchor_unit.center_u
        anchor_v = anchor_unit.center_v
    else:
        # A specified point represents the lower-left corner of the anchor
        # unit's filtered layout bounding box in the active layout axes.
        anchor_u = _dot_xy(base_point, row_axis) + 0.5 * anchor_unit.width
        anchor_v = _dot_xy(base_point, column_axis) + 0.5 * anchor_unit.height
    column_centers = _grid_centers(
        column_widths, anchor_column, anchor_u, gap_u
    )
    row_centers = _grid_centers(
        row_heights, anchor_row, anchor_v, gap_v
    )

    moves = {}
    for unit in units:
        moves[unit] = (
            column_centers[unit.column] - unit.center_u,
            row_centers[unit.row] - unit.center_v,
        )
    return moves


def _validate_units(units):
    for unit in units:
        for object_id in unit.object_ids:
            rhino_object = sc.doc.Objects.FindId(object_id)
            if rhino_object is None:
                print("有物件已不存在，命令已取消。")
                return False
            if rhino_object.IsLocked:
                print("选择中包含锁定物件，请解锁后重试。")
                return False
            if rhino_object.IsReference:
                print("选择中包含外部引用物件，无法移动。")
                return False
    return True


def _select_objects():
    getter = Rhino.Input.Custom.GetObject()
    getter.SetCommandPrompt("选择需要排版的 Group、Block 或普通物件")
    getter.GeometryFilter = Rhino.DocObjects.ObjectType.AnyObject
    getter.GroupSelect = True
    getter.EnablePreSelect(True, True)
    getter.GetMultiple(2, 0)
    if getter.CommandResult() != Rhino.Commands.Result.Success:
        return None
    return [getter.Object(index).ObjectId for index in range(getter.ObjectCount)]


def _get_positive_real(prompt, default_value):
    value = rs.GetReal(prompt, default_value, 0.0)
    if value is None:
        return None
    return float(value)


def _get_positive_integer(prompt, default_value):
    value = rs.GetInteger(prompt, default_value, 1)
    if value is None:
        return None
    return int(value)


def _get_settings(unit_count):
    default_gap = float(sc.sticky.get(STICKY_PREFIX + "gap", 1000.0))
    gap_u = default_gap
    gap_v = default_gap
    use_custom_direction = False
    use_base_point = False
    column_count = 0

    while True:
        getter = Rhino.Input.Custom.GetNumber()
        mode_text = "指定方向" if use_custom_direction else "World XY 自动"
        base_text = "指定点" if use_base_point else "左下单元不动"
        column_text = "自动" if column_count == 0 else str(column_count)
        getter.SetCommandPrompt(
            "输入 Bounding Box 净间距 "
            "(方向: {}，基准: {}，列数: {})".format(
                mode_text, base_text, column_text
            )
        )
        getter.SetDefaultNumber(default_gap)
        getter.SetLowerLimit(0.0, False)
        getter.AcceptNothing(True)
        option_separate = getter.AddOption("分别间距")
        option_direction = getter.AddOption(
            "自动方向" if use_custom_direction else "指定方向"
        )
        option_base = getter.AddOption(
            "自动基准" if use_base_point else "指定基准点"
        )
        option_columns = getter.AddOption("指定列数")
        getter.Get()

        if getter.CommandResult() != Rhino.Commands.Result.Success:
            return None

        if getter.Result() == Rhino.Input.GetResult.Option:
            if getter.OptionIndex() == option_separate:
                new_gap_u = _get_positive_real("X/行方向净间距", gap_u)
                if new_gap_u is None:
                    return None
                new_gap_v = _get_positive_real("Y/列方向净间距", gap_v)
                if new_gap_v is None:
                    return None
                gap_u = new_gap_u
                gap_v = new_gap_v
                default_gap = gap_u
                break
            if getter.OptionIndex() == option_direction:
                use_custom_direction = not use_custom_direction
                continue
            if getter.OptionIndex() == option_base:
                use_base_point = not use_base_point
                continue
            if getter.OptionIndex() == option_columns:
                new_count = _get_positive_integer(
                    "每行的列数（1-{}）".format(unit_count),
                    min(3, unit_count),
                )
                if new_count is None:
                    return None
                column_count = min(new_count, unit_count)
                continue

        if getter.Result() == Rhino.Input.GetResult.Number:
            gap_u = float(getter.Number())
            gap_v = gap_u
        elif getter.Result() == Rhino.Input.GetResult.Nothing:
            gap_u = default_gap
            gap_v = default_gap
        else:
            return None
        break

    sc.sticky[STICKY_PREFIX + "gap"] = gap_u
    return gap_u, gap_v, use_custom_direction, use_base_point, column_count


def _project_to_z(point, z_value):
    return Rhino.Geometry.Point3d(point.X, point.Y, z_value)


def _pick_custom_axes(anchor_unit, base_point=None):
    bbox = anchor_unit.bbox
    if base_point is None:
        origin = Rhino.Geometry.Point3d(bbox.Min.X, bbox.Min.Y, bbox.Min.Z)
    else:
        origin = Rhino.Geometry.Point3d(base_point.X, base_point.Y, base_point.Z)

    first_point = rs.GetPoint(
        "指定行方向（红线，仅使用 World XY 分量）", origin
    )
    if first_point is None:
        return None
    first_point = _project_to_z(first_point, origin.Z)

    row_axis = Rhino.Geometry.Vector3d(
        first_point.X - origin.X, first_point.Y - origin.Y, 0.0
    )
    if not row_axis.Unitize():
        print("行方向长度为 0，命令已取消。")
        return None

    perpendicular = Rhino.Geometry.Vector3d(-row_axis.Y, row_axis.X, 0.0)
    row_line = Rhino.Geometry.Line(origin, first_point)

    getter = Rhino.Input.Custom.GetPoint()
    getter.SetCommandPrompt("点选列方向所在一侧（绿线自动垂直于行方向）")
    getter.SetBasePoint(origin, True)

    def dynamic_draw(sender, event_args):
        current = _project_to_z(event_args.CurrentPoint, origin.Z)
        delta = current - origin
        sign = 1.0 if delta * perpendicular >= 0.0 else -1.0
        length = max(delta.Length, row_line.Length * 0.5)
        column_end = origin + perpendicular * (sign * length)
        event_args.Display.DrawLine(row_line, Color.Red, 3)
        event_args.Display.DrawLine(
            Rhino.Geometry.Line(origin, column_end), Color.LimeGreen, 3
        )

    getter.DynamicDraw += dynamic_draw
    try:
        getter.Get()
    finally:
        getter.DynamicDraw -= dynamic_draw

    if getter.CommandResult() != Rhino.Commands.Result.Success:
        return None

    side_point = _project_to_z(getter.Point(), origin.Z)
    side_vector = side_point - origin
    if side_vector.Length <= sc.doc.ModelAbsoluteTolerance:
        print("列方向长度为 0，命令已取消。")
        return None
    if side_vector * perpendicular < 0.0:
        perpendicular.Reverse()

    return row_axis, perpendicular


def _apply_moves(moves, row_axis, column_axis):
    undo_record = sc.doc.BeginUndoRecord("Smart Layout")
    moved_units = 0
    rs.EnableRedraw(False)
    try:
        for unit, (move_u, move_v) in moves.items():
            vector = Rhino.Geometry.Vector3d(
                row_axis.X * move_u + column_axis.X * move_v,
                row_axis.Y * move_u + column_axis.Y * move_v,
                0.0,
            )
            if vector.Length <= sc.doc.ModelAbsoluteTolerance:
                continue
            result = rs.MoveObjects(unit.object_ids, vector)
            if not result:
                raise RuntimeError("有物件移动失败")
            moved_units += 1
    except Exception as error:
        print("排版未完成：{}".format(error))
        return False, moved_units
    finally:
        rs.EnableRedraw(True)
        if undo_record:
            sc.doc.EndUndoRecord(undo_record)
        sc.doc.Views.Redraw()
    return True, moved_units


def smart_layout():
    selected_ids = _select_objects()
    if not selected_ids:
        return

    units = _make_layout_units(selected_ids)
    if units is None:
        return
    if len(units) < 2:
        print("至少需要两个独立的排版单元。")
        return
    if not _validate_units(units):
        return

    world_x = Rhino.Geometry.Vector3d.XAxis
    world_y = Rhino.Geometry.Vector3d.YAxis
    if not _measure_units(units, world_x, world_y):
        print("选中范围内没有可用的 Surface/Brep/Mesh/SubD。")
        return
    if len(units) < 2:
        print("排除纯曲线单元后，至少需要两个可排版单元。")
        return

    settings = _get_settings(len(units))
    if settings is None:
        return
    gap_u, gap_v, use_custom_direction, use_base_point, column_count = settings

    base_point = None
    if use_base_point:
        base_point = rs.GetPoint("指定阵列左下角基准点（仅使用 World XY）")
        if base_point is None:
            return

    row_axis = world_x
    column_axis = world_y
    if use_custom_direction:
        provisional_anchor = min(
            units, key=lambda unit: (unit.center_v, unit.center_u)
        )
        axes = _pick_custom_axes(provisional_anchor, base_point)
        if axes is None:
            return
        row_axis, column_axis = axes
        if not _measure_units(units, row_axis, column_axis):
            print("无法按指定方向计算 Bounding Box。")
            return

    if column_count > 0:
        rows = _rows_from_column_count(units, column_count)
    else:
        rows = _cluster_rows(units, sc.doc.ModelAbsoluteTolerance)

    # The first unit in the lowest detected row is the automatic anchor.
    anchor_unit = rows[0][0]
    moves = _calculate_moves(
        units,
        anchor_unit,
        gap_u,
        gap_v,
        rows,
        row_axis,
        column_axis,
        base_point,
    )
    success, moved_count = _apply_moves(moves, row_axis, column_axis)
    if not success:
        print("可使用 Undo 撤销本次已完成的部分移动。")
        return

    all_ids = []
    for unit in units:
        all_ids.extend(unit.object_ids)
    rs.SelectObjects(all_ids)
    print(
        "完成：{} 个排版单元，{} 行，移动 {} 个单元，"
        "行间距 {:.3f}，列间距 {:.3f}。".format(
            len(units), len(rows), moved_count, gap_u, gap_v
        )
    )


if __name__ == "__main__":
    smart_layout()
