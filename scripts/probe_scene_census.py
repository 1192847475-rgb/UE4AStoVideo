# -*- coding: utf-8 -*-
"""关卡对象普查：看有没有用户自己的模型会被误当成"第二个模型"。"""
import unreal

rows = []
for a in unreal.EditorLevelLibrary.get_all_level_actors():
    cls = a.get_class().get_name()
    if cls not in ("SkeletalMeshActor", "StaticMeshActor", "SceneCapture2D"):
        continue
    try:
        loc = a.get_actor_location()
    except Exception:
        loc = None
    rows.append((cls, a.get_actor_label(),
                 None if loc is None else (round(loc.x), round(loc.y), round(loc.z))))

print("CENSUS %d" % len(rows))
for cls, label, loc in rows:
    print("  %-20s %-28s %s" % (cls, label, loc))
