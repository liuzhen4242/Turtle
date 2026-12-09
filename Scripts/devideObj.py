# -*- coding: utf-8 -*-
import System
import System.Drawing as sd
import Rhino
import Rhino.Geometry as rg
import Rhino.Input as ri
import Rhino.Input.Custom as ric
import scriptcontext as sc

STICKY_KEY = "ArrayBetweenPoints_Count"


def array_between_points():
    # 1. 选择物件
    go = ric.GetObject()
    go.SetCommandPrompt("选择要阵列的物件")
    go.EnablePreSelect(True, True)
    go.GetMultiple(1, 0)
    if go.CommandResult() != Rhino.Commands.Result.Success:
        return
    obj_refs = list(go.Objects())
    rh_objs = [r.Object() for r in obj_refs]

    # 取消选中，避免预览和原物件都以高亮显示
    sc.doc.Objects.UnselectAll()
    sc.doc.Views.Redraw()

    # 2. 起点
    gp0 = ric.GetPoint()
    gp0.SetCommandPrompt("指定起点（基准点）")
    if gp0.Get() != ri.GetResult.Point:
        return
    start = gp0.Point()

    # 3. 终点（实时预览，可直接键入数字修改数量）
    state = {"count": sc.sticky.get(STICKY_KEY, 5)}
    text_color = sd.Color.FromArgb(255, 255, 255, 255)

    def on_dynamic_draw(sender, e):
        n = state["count"]
        vec = e.CurrentPoint - start
        if n < 2 or vec.Length < 1e-9:
            return
        step = vec / (n - 1)
        for i in range(1, n):
            xf = rg.Transform.Translation(step * i)
            for ro in rh_objs:
                e.Display.DrawObject(ro, xf)
        label = "{} 个 / 间距 {:.3f}".format(n, step.Length)
        e.Display.Draw2dText(label, text_color, start + vec * 0.5, True, 14)

    end = None
    while True:
        gp = ric.GetPoint()
        gp.SetCommandPrompt(
            "指定终点（当前数量 {}，直接输入数字可修改，数量含起点原物件）".format(state["count"]))
        gp.SetBasePoint(start, True)
        gp.DrawLineFromPoint(start, True)
        gp.AcceptNumber(True, False)
        gp.DynamicDraw += on_dynamic_draw

        res = gp.Get()
        if res == ri.GetResult.Point:
            end = gp.Point()
            break
        elif res == ri.GetResult.Number:
            n = int(round(gp.Number()))
            if n >= 2:
                state["count"] = n
            else:
                Rhino.RhinoApp.WriteLine("数量必须 >= 2")
            continue
        else:
            return  # 取消

    n = state["count"]
    sc.sticky[STICKY_KEY] = n
    vec = end - start
    if vec.Length < 1e-9 or n < 2:
        return
    step = vec / (n - 1)

    # 4. 生成副本（原物件保留在起点，最后一个副本落在终点）
    undo = sc.doc.BeginUndoRecord("两点间阵列")
    new_ids = []
    try:
        for i in range(1, n):
            xf = rg.Transform.Translation(step * i)
            for r in obj_refs:
                gid = sc.doc.Objects.Transform(r.ObjectId, xf, False)
                if gid != System.Guid.Empty:
                    new_ids.append(gid)
    finally:
        sc.doc.EndUndoRecord(undo)

    for gid in new_ids:
        sc.doc.Objects.Select(gid)
    sc.doc.Views.Redraw()
    Rhino.RhinoApp.WriteLine("已生成 {} 个副本".format(len(new_ids)))


if __name__ == "__main__":
    array_between_points()