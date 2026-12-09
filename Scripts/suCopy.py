# -*- coding: utf-8 -*-
import os
import time
from itertools import chain
import rhinoscriptsyntax as rs
import scriptcontext as sc
import Rhino

DIR  = os.path.join(os.path.expanduser("~"), "su_rhino_bridge")
path = os.path.join(DIR, "clip.skp")
meta = os.path.join(DIR, "clip.txt")
TRIMMED_FACE_LIMIT = 1000  # 按 Rhino 网格面数估算，包含块定义内的几何。

def fmt_age(sec):
    if sec < 60:
        return "{} 秒前".format(int(sec))
    if sec < 3600:
        return "{} 分钟前".format(int(sec // 60))
    return "{} 小时前".format(int(sec // 3600))

def mesh_face_count(skp_path):
    # 在临时文档中检查，不会把预读网格加入当前模型。
    probe = Rhino.RhinoDoc.CreateHeadless(None)
    try:
        options = Rhino.FileIO.FileSkpReadOptions()
        options.ImportFacesAsMeshes = True
        options.JoinFaces = False
        options.EmbedTexturesInModel = True
        options.UseSketchUpTextureWriter = False
        if not Rhino.FileIO.FileSkp.Read(skp_path, probe, options):
            return None

        definitions = probe.InstanceDefinitions.GetList(True)
        nested = chain.from_iterable(definition.GetObjects() for definition in definitions)
        counted = set()
        count = 0
        for obj in chain(probe.Objects, nested):
            geometry = obj.Geometry
            if isinstance(geometry, Rhino.Geometry.Mesh) and obj.Id not in counted:
                counted.add(obj.Id)
                count += geometry.Faces.Count
                if count > TRIMMED_FACE_LIMIT:
                    break
        return count
    finally:
        probe.Dispose()

def main():
    if not os.path.exists(path):
        print("没有找到文件：" + path)
        return
    if not os.path.exists(meta):
        print("没有找到基点信息，请重启 SU 并重新复制（需要更新后的插件）")
        return

    source = os.stat(path)
    print("剪贴板内容复制于 " + fmt_age(time.time() - source.st_mtime))
    with open(meta) as metadata:
        ox, oy, oz, su_diag = [float(v) for v in metadata.read().split()]

    face_count = mesh_face_count(path)
    current = os.stat(path) if os.path.isfile(path) else None
    if current is None or (current.st_mtime, current.st_size) != (source.st_mtime, source.st_size):
        print("SU 剪贴板已更新，请重新粘贴。")
        return
    if face_count is None:
        print("无法读取 SketchUp 文件，请在 SU 中重新复制。")
        return

    use_mesh = face_count > TRIMMED_FACE_LIMIT
    if use_mesh:
        print("网格面数超过 {}，本次以 Mesh 粘贴。".format(TRIMMED_FACE_LIMIT))
    else:
        print("导入模式：Trimmed planes（修剪平面）")

    options = Rhino.FileIO.FileSkpReadOptions()
    options.ImportFacesAsMeshes = use_mesh
    options.JoinFaces = False
    before = set(rs.AllObjects() or [])
    redraw = rs.EnableRedraw(False)
    try:
        imported = Rhino.FileIO.FileSkp.Read(path, sc.doc, options)
        new_objs = [o for o in (rs.AllObjects() or []) if o not in before]
    finally:
        rs.EnableRedraw(redraw)

    if not new_objs:
        print("没有导入新物件。" if imported else "SketchUp 文件导入失败。")
        return

    # 量出导入物件的实际包围盒，反推 SU 基点现在在哪
    box = rs.BoundingBox(new_objs)
    p_min, p_max = box[0], box[6]
    rh_diag = rs.Distance(p_min, p_max)
    if su_diag > 1e-9 and rh_diag > 1e-9:
        s = rh_diag / su_diag          # SU 英寸 -> Rhino 当前单位
    else:
        s = Rhino.RhinoMath.UnitScale(Rhino.UnitSystem.Inches, sc.doc.ModelUnitSystem)

    base = Rhino.Geometry.Point3d(p_min[0] - ox * s,
                                  p_min[1] - oy * s,
                                  p_min[2] - oz * s)

    # 动态预览：物件跟着光标走，不画任何连线
    objs = [sc.doc.Objects.FindId(g) for g in new_objs]
    gp = Rhino.Input.Custom.GetPoint()
    gp.SetCommandPrompt("指定粘贴点（基点对齐到这里）")
    gp.SetBasePoint(base, False)
    # 不调用 DrawLineFromPoint，所以没有橡皮筋连线

    def dyn(sender, e):
        xf = Rhino.Geometry.Transform.Translation(e.CurrentPoint - base)
        for o in objs:
            e.Display.DrawObject(o, xf)
    gp.DynamicDraw += dyn

    rs.UnselectAllObjects()
    rs.SelectObjects(new_objs)
    result = gp.Get()
    if result != Rhino.Input.GetResult.Point:
        rs.DeleteObjects(new_objs)
        print("已取消粘贴")
        return

    pt = gp.Point()
    rs.MoveObjects(new_objs, pt - base)
    sc.doc.Views.Redraw()
    print("已粘贴 {} 个物件".format(len(new_objs)))

if __name__ == "__main__":
    main()
