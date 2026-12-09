# -*- coding: utf-8 -*-
"""检查关卡里 z < -250000 的舞台对象（渲染器残留）。"""
import unreal

actors = []
for a in unreal.EditorLevelLibrary.get_all_level_actors():
    try:
        z = a.get_actor_location().z
    except Exception:
        continue
    if z < -250000:
        actors.append((a.get_actor_label(), z))

print("STAGE_ACTORS %d" % len(actors))
for label, z in actors:
    print("  - %s z=%.0f" % (label, z))
