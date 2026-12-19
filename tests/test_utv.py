"""Regression cases for the Windows process reader and the camera teaching model."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "src/core"), str(ROOT / "scripts")]
import camera_demo
import detect_env
import gui_server
import updater
import version
from camera_diagram import Shot, basis, dot, project_lens


class ProcessTest(unittest.TestCase):
    row = dict(Name="UE4Editor.exe", ProcessId=47, CommandLine=None, ExecutablePath=None)

    def test_restricted_editor_is_not_discarded(self):
        for title in ("Demo - 虚幻编辑器", "Demo - Unreal Editor", ""):
            with patch.object(detect_env, "_process_rows", return_value=[dict(self.row, Title=title)]):
                item, = detect_env.list_editors()
                self.assertEqual(item["pid"], 47)
                self.assertEqual(item["project_name"], "Demo" if title else "")
                self.assertFalse(item["project"])

    def test_match_requires_valid_paths_and_same_project(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            project = path / "My Project.uproject"
            project.touch()
            exe = path / self.row["Name"]
            exe.touch()
            saved = dict(engine_root=folder, editor_exe=str(exe), project_file=str(project))
            editor = dict(project_name="MY PROJECT", name=exe.name)
            match = detect_env.resolve_editor(editor, saved)
            self.assertEqual(match["project"], str(project))
            self.assertEqual(match["editor_exe"], str(exe))
            self.assertNotIn("project", editor)
            other = dict(editor, project_name="Other")
            self.assertFalse(detect_env.resolve_editor(other, saved)["reused"])
            project.unlink()
            self.assertNotIn("project", detect_env.resolve_editor(editor, saved))

    def test_empty_and_query_error_are_distinct(self):
        with patch.object(detect_env, "_run_ps", return_value="[]"):
            self.assertEqual(detect_env.list_editors(), [])
        with patch.object(detect_env, "_run_ps", side_effect=RuntimeError("unavailable")):
            self.assertRaises(RuntimeError, detect_env.list_editors)

    def test_project_switch_and_quotes(self):
        arg = r'"C:\Program Files\UE4Editor.exe" -project="E:\项目 A\Demo.uproject" -log'
        self.assertEqual(detect_env.project_from_cmdline(arg), r"E:\项目 A\Demo.uproject")

    def test_process_start_error_resets_running(self):
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder) / "test.json"
            job.write_text(json.dumps({"tasks": [dict(status="ready", mesh="M")]}))
            with patch.object(gui_server, "load_cfg", return_value={}), \
                    patch.object(gui_server, "save_user_cfg"), patch.object(gui_server, "clear_stop"), \
                    patch.object(gui_server, "out_dir_error", return_value=""), \
                    patch.dict(gui_server.STATE, running=False), \
                    patch.object(gui_server.procutil, "popen", side_effect=OSError("unavailable")):
                ok, msg = gui_server.start_render(dict(job=str(job), out_dir=folder, width=960, height=540, fps=30))
                self.assertFalse(ok)
                self.assertFalse(gui_server.STATE["running"])
                self.assertIn("unavailable", msg)


class GeometryTest(unittest.TestCase):
    def test_axes(self):
        for yaw in (0, 45, 90, -180, 720):
            for pitch in (-89, 0, 30, 90):
                n, r, u = basis(yaw, pitch)
                for axis in (n, r, u):
                    self.assertAlmostEqual(dot(axis, axis), 1)
                for a, b in ((n, r), (r, u), (u, n)):
                    self.assertAlmostEqual(dot(a, b), 0)
                lens = project_lens(Shot(az=yaw, el=pitch))
                self.assertAlmostEqual(math.hypot(*lens((0, 0, 1))), 0)

    def test_motion_modes(self):
        def sample(i):
            return camera_demo.lesson("mode:%i" % i, .74, Shot(), ())
        raw, fixed, follow = map(sample, range(3))
        self.assertEqual(fixed.subject, 0)
        self.assertEqual(raw.subject, follow.subject)
        self.assertNotEqual(raw.subject, 0)
        self.assertEqual(raw.track, 0)
        self.assertEqual(follow.track, follow.subject)
        self.assertAlmostEqual(project_lens(follow)((follow.subject, 0, 1))[0], 0)

    def test_invalid_parameters(self):
        for values in [("",0,90,1), (0,"nan",90,1), (0,0,180,1), (0,0,0,1), (0,0,90,-1), (0,0,90,"inf")]:
            with self.assertRaises(ValueError):
                Shot.parse(values)

    def test_topics_and_presets(self):
        presets = json.loads((ROOT/"config/camera_presets.json").read_text(encoding="utf8"))["presets"]
        for preset in presets:
            target = tuple(preset[k] for k in ("az","el","fov","margin"))
            end = camera_demo.lesson("preset:"+preset["id"], 1, Shot(), target)
            for actual, expected in zip((end.az, end.el, end.fov, end.margin), target):
                self.assertAlmostEqual(actual, expected)
        for key in camera_demo.TOPICS:
            for t in range(101):
                frame = camera_demo.lesson(key, t/100, Shot(), ())
                self.assertTrue(all(math.isfinite(v) for v in frame.camera()[0]))

    def test_identity(self):
        self.assertEqual(version.APP_NAME, "UE4toVideo")
        self.assertEqual(updater.EXE_NAME, version.APP_NAME+".exe")
        self.assertEqual(version.APP_VERSION, "v5.1")
        self.assertTrue((ROOT / "assets/utv.jpeg").is_file())
