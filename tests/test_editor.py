# -*- coding: utf-8 -*-
"""在 UE 自带的 Python 2.7 / 3.7 或外部 Python 中运行，无需打开工程。"""
from __future__ import unicode_literals
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest

ADAPTER = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src/adapters/ue426"))


class Stub(object):
    def __init__(self, **fields):
        self.__dict__.update(fields)


def read(path):
    with io.open(path, encoding="utf-8") as fh:
        return json.load(fh)


class EditorTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.folder = os.path.join(self.root, "src", "adapters", "ue426")
        os.makedirs(self.folder)
        os.makedirs(os.path.join(self.root, "runtime", "ipc"))
        for name in ("cbx.py", "render_jobs.py", "local_bridge.py"):
            shutil.copyfile(os.path.join(ADAPTER, name), os.path.join(self.folder, name))
        self.ue = ue = types.ModuleType(str("unreal"))
        self.previous = sys.modules.get("unreal")
        sys.modules["unreal"] = ue
        ue.log = ue.log_warning = lambda msg: None
        ue.Paths = Stub(get_project_file_path=lambda: "/Demo/Demo.uproject")
        ue.EditorUtilityLibrary = Stub(get_selected_assets=lambda: [])
        ue.Vector = lambda *xyz: xyz
        ue.register_slate_post_tick_callback = lambda callback: callback
        ue.unregister_slate_post_tick_callback = lambda callback: None

    def tearDown(self):
        if self.previous is None:
            sys.modules.pop("unreal", None)
        else:
            sys.modules["unreal"] = self.previous

    def run_file(self, name):
        path = os.path.join(self.folder, name)
        scope = {"__file__": path, "__name__": "__main__"}
        with io.open(path, "rb") as fh:
            eval(compile(fh.read(), path, "exec", 0, True), scope)
        return scope

    def test_selection(self):
        ue = self.ue
        skull = Stub(get_path_name=lambda: "/Game/S.S")
        def anim(name, kind):
            return Stub(get_class=lambda: Stub(get_name=lambda: kind),
                        get_path_name=lambda: "/Game/" + name, get_name=lambda: name,
                        get_editor_property=lambda key: {"skeleton": skull}[key],
                        get_play_length=lambda: 2.33)
        assets = [anim("走路", "AnimSequence"), anim("Attack", "AnimMontage")]
        ue.EditorUtilityLibrary = Stub(get_selected_asset_data=lambda: [
            Stub(get_asset=lambda a=a: a) for a in assets])
        calls = []
        ad = Stub(asset_class="SkeletalMesh", object_path="/Game/SK.SK", package_name="/Game/SK")
        registry = Stub(get_referencers=lambda pkg: calls.append(pkg) or ["/Game/SK"],
                        get_assets_by_package_name=lambda name: [ad])
        ue.AssetRegistryHelpers = Stub(get_asset_registry=lambda: registry)
        ue.load_asset = lambda name: None
        env = self.run_file("cbx.py")
        payload = read(os.path.join(env["JOBS_DIR"], "latest.json"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(payload["tasks"][0]["as_name"], "走路")
        self.assertEqual(payload["tasks"][1]["status"], "ready")
        self.assertEqual(payload["tasks"][1]["frames_at_60"], 140)
        env["main"]()
        self.assertEqual(len(calls), 2)

    def test_render_io_and_cleanup(self):
        env = self.run_file("render_jobs.py")
        self.assertRaises(RuntimeError, env["check_render_api"])
        montage = Stub(get_class=lambda: Stub(get_name=lambda: "AnimMontage"))
        self.assertEqual(env["collect_sound_notifies"](montage), [])
        path = env["STATUS_FILE"]
        for value in ("运行", "结束"):
            self.assertTrue(env["write_json"](path, {"phase": value}))
            self.assertEqual(read(path)["phase"], value)
        destroyed = []
        def actor(label):
            return Stub(get_actor_label=lambda: label, get_actor_location=lambda: Stub(z=-400000),
                        destroy_actor=lambda: destroyed.append(label))
        self.ue.EditorLevelLibrary = Stub(get_all_level_actors=lambda: [
            actor("World"), actor("ASBX_STAGE_SkeletalMeshActor")])
        renderer = env["Renderer"]({})
        renderer.purge_stale()
        self.assertEqual(destroyed, ["ASBX_STAGE_SkeletalMeshActor"])
        def particle(name):
            return Stub(get_path_name=lambda: name, destroy_component=lambda ws: destroyed.append(name))
        renderer._original_particles = {"existing"}
        renderer._world_particles = lambda: [(None, particle(n)) for n in ("existing", "preview")]
        self.assertEqual(renderer._purge_world_particles(), 1)
        self.assertEqual(destroyed[-1], "preview")

    def test_local_bridge(self):
        self.run_file("local_bridge.py")
        bridge = self.ue._asbx_bridge
        bridge.tick(0)
        self.assertEqual(read(bridge.session_file)["project"], "Demo")
        for entry, allowed in (("cbx.py", True), ("../other.py", False)):
            base = os.path.join(bridge.ipc, "b" * 32)
            with io.open(base + ".request", "w", encoding="utf-8") as fh:
                fh.write("%s" % json.dumps(dict(session=bridge.session, time=time.time(), entry=entry)))
            bridge.last_check = 0
            bridge.tick(0)
            self.assertEqual(read(base + ".reply")["success"], allowed)
            os.remove(base + ".reply")
        self.run_file("local_bridge.py")
        self.assertIsNone(self.ue._asbx_bridge)
        self.assertFalse(os.path.exists(bridge.session_file))


if __name__ == "__main__":
    unittest.main()
