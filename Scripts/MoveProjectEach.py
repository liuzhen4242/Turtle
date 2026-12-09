# -*- coding: utf-8 -*-
# DropToSurface.py  —— 将物件沿 -Z 方向落到曲面/多重曲面/网格上
import Rhino
import Rhino.Geometry as rg
import Rhino.Geometry.Intersect as rgi
import rhinoscriptsyntax as rs
import scriptcontext as sc
TOL = sc.doc.ModelAbsoluteTolerance
DOWN = rg.Vector3d(0, 0, -1)
UP = rg.Vector3d(0, 0, 1)
def to_meshes(obj_id):
    """把任意物件转成网格列表"""
    geo = rs.coercegeometry(obj_id)
    if isinstance(geo, rg.Mesh):
        return [geo]
    if isinstance(geo, rg.Extrusion):
        geo = geo.ToBrep()
    elif isinstance(geo, rg.Surface):
        geo = rg.Brep.CreateFromSurface(geo)
    elif isinstance(geo, rg.SubD):
        m = rg.Mesh.CreateFromSubD(geo, 3)
        return [m] if m else []
    if isinstance(geo, rg.Brep):
        mp = rg.MeshingParameters.QualityRenderMesh
        parts = rg.Mesh.CreateFromBrep(geo, mp)
        return list(parts) if parts else []
    return []
def collect(ids):
    meshes = []
    for i in ids:
        meshes.extend(to_meshes(i))
    return meshes
def all_vertices(meshes):
    pts = []
    for m in meshes:
        for v in m.Vertices:
            pts.append(rg.Point3d(v.X, v.Y, v.Z))
    return pts
def min_gap(points, meshes, direction, sign):
    """
    points 沿 direction 投影到 meshes。
    sign=+1: 向下(点在上, 命中在下)  gap = p.Z - hit.Z
    sign=-1: 向上(点在下, 命中在上)  gap = hit.Z - p.Z
    只取 gap >= 0 的命中。返回 (gap, 点, 命中点) 或 None
    """
    if not points:
        return None
    result = rgi.Intersection.ProjectPointsToMeshesEx(meshes, points, direction, TOL)
    hits, idx = result[0], result[1]
    best = None
    for hit, i in zip(hits, idx):
        p = points[i]
        gap = (p.Z - hit.Z) * sign
        if gap < -TOL:
            continue
        gap = max(gap, 0.0)
        if best is None or gap < best[0]:
            best = (gap, p, hit)
    return best
def main():
    obj_ids = rs.GetObjects("选择要落下的物件", preselect=True)
    if not obj_ids:
        return
    flt = 8 + 16 + 32 + 262144 + 1073741824  # 曲面/多重曲面/网格/SubD/Extrusion
    tgt_ids = rs.GetObjects("选择目标表面（落在其上）", filter=flt)
    if not tgt_ids:
        return
    obj_ids = [i for i in obj_ids if i not in tgt_ids]
    obj_meshes = collect(obj_ids)
    tgt_meshes = collect(tgt_ids)
    if not obj_meshes or not tgt_meshes:
        print("无法把选中物件转成网格。")
        return
    # 物件包围盒（XY），用来过滤目标面顶点，加快运算
    bbox = rg.BoundingBox.Empty
    for m in obj_meshes:
        bbox.Union(m.GetBoundingBox(True))
    obj_pts = all_vertices(obj_meshes)
    tgt_pts = [p for p in all_vertices(tgt_meshes)
               if bbox.Min.X - TOL <= p.X <= bbox.Max.X + TOL
               and bbox.Min.Y - TOL <= p.Y <= bbox.Max.Y + TOL]
    candidates = []
    # 1) 物件顶点 -> 向下打到目标面
    r1 = min_gap(obj_pts, tgt_meshes, DOWN, +1)
    if r1:
        gap, p, hit = r1
        candidates.append((gap, hit, "物件顶点先接触"))
    # 2) 目标面顶点 -> 向上打到物件
    r2 = min_gap(tgt_pts, obj_meshes, UP, -1)
    if r2:
        gap, p, hit = r2
        candidates.append((gap, p, "目标面凸起先接触"))
    if not candidates:
        print("物件正下方没有目标表面，无法落下。")
        return
    gap, contact, kind = min(candidates, key=lambda c: c[0])
    rs.EnableRedraw(False)
    rs.MoveObjects(obj_ids, (0, 0, -gap))
    pt = rs.AddPoint(contact)          # 接触点标记
    rs.SelectObject(pt)
    rs.EnableRedraw(True)
    print("下落距离: {:.4f}  | {}".format(gap, kind))
if __name__ == "__main__":
    main()