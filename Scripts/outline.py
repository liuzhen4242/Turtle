# -*- coding: utf-8 -*-
"""
CreateOutline

在当前活动视图中调用 Rhino 原生 MeshOutline 命令生成轮廓线，并统一：
    - 放入 outline 图层
    - 使用黑色、Continuous3 线型和 0.2 mm 打印线宽
    - 颜色、线型、打印线宽全部随图层
    - 对多条闭合轮廓执行一次曲线布尔并集，移除内部重叠分割线
    - 将生成的轮廓线置于最前方，保证轮廓始终清晰可见

如果文档中没有 Continuous3，则保留图层当前线型并给出提示，
避免脚本静默失败或创建一个形态不明的同名线型。
"""

import System.Drawing
import Rhino
import rhinoscriptsyntax as rs
import scriptcontext as sc


# ============================================================
# 用户设置
# ============================================================
TARGET_LAYER = "outline"
LAYER_COLOR = System.Drawing.Color.Black
LINETYPE_NAME = "Continuous3"
PLOT_WEIGHT_MM = 0.2
# 保持 True，让生成轮廓始终显示在模型前方。
FORCE_DRAW_ON_TOP = True
# 等价于 CurveBoolean + DeleteInput=All，用于清理总体轮廓内部的分割线。
MERGE_OUTLINE_REGIONS = True


def _find_linetype_index(name):
    """查找未删除的线型；找不到时返回 -1。"""
    try:
        return sc.doc.Linetypes.Find(name, True)
    except Exception:
        return -1


def _ensure_target_layer():
    """创建或更新目标图层，返回 (图层索引, 是否找到指定线型)。"""
    layer_index = sc.doc.Layers.FindByFullPath(TARGET_LAYER, -1)

    if layer_index < 0:
        layer = Rhino.DocObjects.Layer()
        layer.Name = TARGET_LAYER
        layer.Color = LAYER_COLOR
        layer_index = sc.doc.Layers.Add(layer)
        if layer_index < 0:
            raise RuntimeError("无法创建图层：{}".format(TARGET_LAYER))

    layer_settings = sc.doc.Layers[layer_index]
    if layer_settings is None:
        raise RuntimeError("无法读取图层：{}".format(TARGET_LAYER))

    layer_settings.Color = LAYER_COLOR
    layer_settings.PlotWeight = PLOT_WEIGHT_MM

    linetype_index = _find_linetype_index(LINETYPE_NAME)
    has_linetype = linetype_index >= 0
    if has_linetype:
        layer_settings.LinetypeIndex = linetype_index

    # Rhino 8 已弃用 Layer.CommitChanges()。而且当属性原本相同时，
    # CommitChanges() 会返回 False，不能据此判断更新失败。
    # 使用 LayerTable.Modify() 后重新读取并核对实际值。
    sc.doc.Layers.Modify(layer_settings, layer_index, True)
    actual_layer = sc.doc.Layers[layer_index]

    color_ok = actual_layer.Color.ToArgb() == LAYER_COLOR.ToArgb()
    weight_ok = abs(actual_layer.PlotWeight - PLOT_WEIGHT_MM) < 1e-9
    linetype_ok = (
        not has_linetype or actual_layer.LinetypeIndex == linetype_index)

    if not (color_ok and weight_ok and linetype_ok):
        raise RuntimeError("无法更新图层属性：{}".format(TARGET_LAYER))

    return layer_index, has_linetype


def _run_mesh_outline(object_ids):
    """用真实预选运行 MeshOutline，并收集本次新建的曲线。"""
    created_ids = []

    def on_add_object(sender, event_args):
        try:
            created_ids.append(event_args.ObjectId)
        except Exception:
            pass

    previous_selection = list(rs.SelectedObjects() or [])

    first_serial = int(Rhino.DocObjects.RhinoObject.NextRuntimeSerialNumber)

    Rhino.RhinoDoc.AddRhinoObject += on_add_object
    try:
        rs.UnselectAllObjects()
        selected_count = rs.SelectObjects(object_ids)
        if not selected_count:
            return []

        # Rhino 8 对“命令运行中再执行 SelID”并不总是稳定。
        # 先建立真正的预选集，再直接运行 MeshOutline。
        command_ok = rs.Command("_MeshOutline", echo=False)
    finally:
        Rhino.RhinoDoc.AddRhinoObject -= on_add_object

    # 运行时序列号不依赖选择状态、命令返回值或事件回调，可捕获命令期间
    # 创建的全部对象。事件结果和 LastCreatedObjects 作为额外兼容来源。
    last_serial = int(Rhino.DocObjects.RhinoObject.NextRuntimeSerialNumber)
    for serial_number in range(first_serial, last_serial):
        try:
            rhino_object = Rhino.DocObjects.RhinoObject.FromRuntimeSerialNumber(
                serial_number)
            if rhino_object is not None:
                created_ids.append(rhino_object.Id)
        except Exception:
            pass

    created_ids.extend(rs.LastCreatedObjects(select=False) or [])

    # 事件可能包含命令内部生成后又删除的临时对象，只保留当前仍存在的曲线。
    outline_ids = []
    seen_ids = set()
    for object_id in created_ids:
        if object_id in seen_ids:
            continue
        seen_ids.add(object_id)
        rhino_object = sc.doc.Objects.FindId(object_id)
        if rhino_object is not None and isinstance(
                rhino_object.Geometry, Rhino.Geometry.Curve):
            outline_ids.append(object_id)

    if not outline_ids:
        rs.UnselectAllObjects()
        if previous_selection:
            rs.SelectObjects(previous_selection)
        if not command_ok:
            print("MeshOutline 命令未成功完成。")
        return []

    return outline_ids


def _apply_layer_properties(object_ids, layer_index):
    """让生成曲线的显示与打印属性全部随目标图层。"""
    valid_ids = []

    for object_id in object_ids:
        rhino_object = sc.doc.Objects.FindId(object_id)
        if rhino_object is None:
            continue

        attributes = rhino_object.Attributes.Duplicate()
        attributes.LayerIndex = layer_index
        attributes.ColorSource = Rhino.DocObjects.ObjectColorSource.ColorFromLayer
        attributes.LinetypeSource = (
            Rhino.DocObjects.ObjectLinetypeSource.LinetypeFromLayer)
        attributes.PlotWeightSource = (
            Rhino.DocObjects.ObjectPlotWeightSource.PlotWeightFromLayer)

        if sc.doc.Objects.ModifyAttributes(object_id, attributes, True):
            valid_ids.append(object_id)

    return valid_ids


def _boolean_union_outlines(object_ids):
    """合并闭合平面轮廓；失败时保留原始结果。"""
    if not MERGE_OUTLINE_REGIONS or len(object_ids) < 2:
        return object_ids, False

    closed_ids = []
    other_ids = []
    tolerance = sc.doc.ModelAbsoluteTolerance

    for object_id in object_ids:
        rhino_object = sc.doc.Objects.FindId(object_id)
        curve = rhino_object.Geometry if rhino_object is not None else None
        if (isinstance(curve, Rhino.Geometry.Curve)
                and curve.IsClosed
                and curve.IsPlanar(tolerance)):
            closed_ids.append(object_id)
        else:
            other_ids.append(object_id)

    if len(closed_ids) < 2:
        return object_ids, False

    try:
        # RhinoCommon/rhinoscriptsyntax 的布尔并集等价于：
        # CurveBoolean -> AllRegions -> DeleteInput=All。
        union_ids = list(rs.CurveBooleanUnion(closed_ids, tolerance) or [])
    except Exception as error:
        print("轮廓曲线布尔合并失败，已保留原始轮廓：{}".format(error))
        return object_ids, False

    if not union_ids:
        print("轮廓曲线布尔合并没有得到结果，已保留原始轮廓。")
        return object_ids, False

    # 只有在并集成功后才删除输入，等价于 DeleteInput=All，避免失败时丢线。
    rs.DeleteObjects(closed_ids)
    return other_ids + union_ids, True


def _bring_to_front(object_ids):
    """将全部结果一次性置顶；失败不影响轮廓线本身。"""
    if not object_ids:
        return False

    try:
        rs.UnselectAllObjects()
        rs.SelectObjects(object_ids)
        return bool(rs.Command("_BringToFront", echo=False))
    except Exception as error:
        print("轮廓线已创建，但置顶失败：{}".format(error))
        return False


def create_outline():
    object_ids = rs.GetObjects(
        "选择要创建视图轮廓线的对象",
        preselect=True,
        select=True
    )
    if not object_ids:
        return

    rs.EnableRedraw(False)
    try:
        layer_index, has_linetype = _ensure_target_layer()
        outline_ids = _run_mesh_outline(object_ids)
        if not outline_ids:
            print("未生成轮廓线。请确认所选对象在当前视图中可见且可用于 MeshOutline。")
            return

        outline_ids, merged = _boolean_union_outlines(outline_ids)

        outline_ids = _apply_layer_properties(outline_ids, layer_index)
        if not outline_ids:
            print("MeshOutline 已运行，但无法设置生成曲线的属性。")
            return

        if FORCE_DRAW_ON_TOP:
            _bring_to_front(outline_ids)

        # 最终只选中新轮廓，便于用户立即移动、检查或删除。
        rs.UnselectAllObjects()
        rs.SelectObjects(outline_ids)

        if not has_linetype:
            print("提示：文档中没有线型 '{}'，outline 图层保留原有线型。".format(
                LINETYPE_NAME))

        merge_text = "，已执行曲线布尔并集" if merged else ""
        print("完成：已生成 {} 条轮廓曲线{}，图层 '{}'，打印线宽 {} mm。".format(
            len(outline_ids), merge_text, TARGET_LAYER, PLOT_WEIGHT_MM))
    except Exception as error:
        print("创建轮廓线失败：{}".format(error))
    finally:
        rs.EnableRedraw(True)
        sc.doc.Views.Redraw()


if __name__ == "__main__":
    create_outline()
