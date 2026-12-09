# -*- coding: utf-8 -*-
import Rhino
import scriptcontext as sc
import System

STICKY_KEY = "ClipPlaneToggle_Saved"

def get_all_clip_planes():
    """获取所有截平面对象，包含隐藏、锁定、关闭图层上的"""
    settings = Rhino.DocObjects.ObjectEnumeratorSettings()
    settings.ObjectTypeFilter = Rhino.DocObjects.ObjectType.ClipPlane
    settings.NormalObjects = True
    settings.LockedObjects = True
    settings.HiddenObjects = True
    settings.VisibleFilter = False        # 不按可见性过滤
    settings.IncludeLights = False
    settings.ReferenceObjects = True
    return list(sc.doc.Objects.FindByFilter(settings))

def get_all_viewport_ids():
    ids = []
    for view in sc.doc.Views.GetViewList(True, True):   # 模型视图 + 图纸视图
        ids.append(view.MainViewport.Id)
        # 图纸空间中的 Detail 视口
        try:
            for detail in view.GetDetailViews():
                ids.append(detail.Viewport.Id)
        except:
            pass
    return list(set(ids))

def toggle_clipping_planes():
    planes = get_all_clip_planes()
    if not planes:
        print("未找到截平面对象")
        return

    all_vp = get_all_viewport_ids()

    # 判断当前状态：只要有任何一个截平面还在剖切某个视口，就视为"开启"
    any_active = any(len(list(p.ClippingPlaneGeometry.ViewportIds())) > 0 for p in planes)

    saved = sc.sticky.get(STICKY_KEY, {})

    if any_active:
        # ---- 关闭：先记录每个截平面原来作用的视口，再全部移除 ----
        saved = {}
        for p in planes:
            geo = p.ClippingPlaneGeometry
            vp_list = list(geo.ViewportIds())
            saved[p.Id] = vp_list
            for vp_id in vp_list:
                geo.RemoveClipViewportId(vp_id)
            p.CommitChanges()
        sc.sticky[STICKY_KEY] = saved
        print("已关闭 {} 个截平面".format(len(planes)))
    else:
        # ---- 开启：恢复之前记录的视口；没有记录则作用于全部视口 ----
        for p in planes:
            geo = p.ClippingPlaneGeometry
            targets = saved.get(p.Id) or all_vp
            for vp_id in targets:
                if vp_id in all_vp:                 # 跳过已不存在的视口
                    geo.AddClipViewportId(vp_id)
            p.CommitChanges()
        print("已开启 {} 个截平面".format(len(planes)))

    sc.doc.Views.Redraw()

toggle_clipping_planes()