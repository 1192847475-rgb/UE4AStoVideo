# -*- coding: utf-8 -*-
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src/core"), str(ROOT / "scripts")]
import clip_layout
import detect_env
import gui_server
import ue_remote
import update_check
import version


class DesktopTest(unittest.TestCase):
    def test_versions(self):
        self.assertTrue(update_check.is_newer(version.APP_VERSION, "V0.5.0"))
        self.assertIn(version.APP_VERSION, version.RELEASE_NOTES)
        self.assertIn("实验", detect_env.version_label("4.24.3"))
        self.assertIn("已配置", detect_env.version_label("4.26.2-custom"))
        self.assertIn("未适配", detect_env.version_label("5.1"))

    def test_target(self):
        nodes = [dict(project_name="Other", node_id="a"), dict(project_name="Demo", node_id="b")]
        self.assertEqual(ue_remote.choose_target(nodes, None, "demo"), nodes[1])
        self.assertRaises(ValueError, ue_remote.choose_target, nodes, None, "Missing")
        self.assertRaises(ValueError, ue_remote.choose_target, nodes, "x", "Demo")
        self.assertRaises(ValueError, ue_remote.choose_target, nodes * 2, None, "Demo")

    def test_stale_selection(self):
        with patch.object(gui_server, "missing_paths", return_value=[]), \
                patch.object(gui_server.procutil, "run") as run:
            run.return_value.stdout = "成功: True".encode()
            run.return_value.returncode = 0
            payload, error = gui_server.collect_selection()
            self.assertIsNone(payload)
            self.assertIn("新清单", error)

    def test_json_compatibility_is_local(self):
        original = json.loads
        self.assertEqual(ue_remote._PluginJson.loads("[]", encoding="utf-8"), [])
        self.assertIs(json.loads, original)

    def test_clip_and_sound(self):
        for fps in (24, 30, 60):
            layout = clip_layout.clip_plan(2.33, fps, 3)
            self.assertEqual(layout["total_frames"], fps * 7.5)
            plan = clip_layout.expand_sfx_plan({"duration_sec": 2.33, "sounds": [{"time": 1}]}, layout)
            self.assertEqual([s["time"] for s in plan["sounds"]], [1, 3.5, 6])
