# -*- coding: utf-8 -*-
"""CYEK-UTV 1.0 联动清单（.utv.json）回归：字段、事件过滤与原子写入。"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/core"))
import clip_layout
import cyek_sidecar


def media(folder, frames, fps=60, name="Shield.mp4"):
    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        fh.write(b"fake-mp4-payload")
    return path, {"fps": "%d/1" % fps, "frames": str(frames)}


def source(name="Shield", fps=60, frames=140, start=0.25, sounds=()):
    return {"version": 1, "as_name": name, "start_sec": start, "fps": fps,
            "frames": frames, "duration_sec": frames / float(fps),
            "video_sec": frames / float(fps), "sounds": list(sounds)}


class ManifestTest(unittest.TestCase):
    def test_repeat_layout_and_offsets(self):
        with tempfile.TemporaryDirectory() as folder:
            target, info = media(folder, 450)
            plan = clip_layout.clip_plan(2.33, 60, 3)
            self.assertEqual((plan["anim_frames"], plan["pad_frames"], plan["total_frames"]), (140, 10, 450))
            src = source(sounds=[
                {"time": 0.95, "event": "Impact", "event3p": "Impact3P", "bank": "Monster", "is_3d": True},
                {"time": 0.2, "event": "TooEarly"},                 # 相对时间 < 0：丢弃
                {"time": 2.70, "event": "TooLate"},                 # 相对时间 >= 140/60：丢弃
                {"time": 1.0, "bank": "OnlyBank"},                  # 没有 event/event3p/action：丢弃
                {"time": 1.1, "action": "Stop", "is_3d": False},
            ])
            data = cyek_sidecar.make_manifest(target, info, plan, src, "v5.2")
            self.assertEqual(data["protocol"], "CYEK-UTV")
            self.assertEqual(data["protocol_version"], "1.0")
            self.assertEqual(data["app_version"], "v5.2")
            self.assertEqual(data["animation"], "Shield")
            self.assertEqual(data["video"], "Shield.mp4")
            self.assertEqual(data["fps"], 60)
            self.assertEqual((data["animation_frames"], data["padding_frames"], data["repeat"]), (140, 10, 3))
            self.assertEqual(data["total_frames"], 450)
            self.assertTrue(data["notifications_available"])
            self.assertEqual(data["video_sha256"], hashlib.sha256(b"fake-mp4-payload").hexdigest())
            self.assertEqual(len(data["events"]), 2)
            first, second = data["events"]
            self.assertEqual(first, {"event": "Impact", "event3p": "Impact3P", "bank": "Monster",
                                     "is_3d": True, "time_seconds": 0.7})
            self.assertAlmostEqual(second["time_seconds"], 0.85)
            self.assertEqual(second["action"], "Stop")
            self.assertFalse(second["is_3d"])

    def test_no_notifications_and_other_rates(self):
        for fps, duration, repeat, frames in ((24, 1.0, 1, 24), (30, 1.5, 2, 45), (60, 2.67, 1, 160)):
            with tempfile.TemporaryDirectory() as folder:
                plan = clip_layout.clip_plan(duration, fps, repeat)
                target, info = media(folder, plan["total_frames"], fps)
                data = cyek_sidecar.make_manifest(target, info, plan, None, "v5.2")
                self.assertEqual(data["fps"], fps)
                self.assertEqual(data["animation_frames"], plan["anim_frames"])
                self.assertEqual(data["repeat"], repeat)
                self.assertFalse(data["notifications_available"])
                self.assertEqual(data["events"], [])
                self.assertEqual(data["total_frames"], plan["total_frames"])

    def test_rejects_mismatched_layout(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = clip_layout.clip_plan(2.33, 60, 3)
            target, info = media(folder, 449)                    # 成片帧数不符
            with self.assertRaises(ValueError):
                cyek_sidecar.make_manifest(target, info, plan, None, "v5.2")
            _, info2 = media(folder, 450, name="Other.mp4")
            with self.assertRaises(ValueError):
                cyek_sidecar.make_manifest(target, {"fps": "30/1", "frames": "450"}, plan, None, "v5.2")
            _, info3 = media(folder, 450, name="Third.mp4")
            for bad in (
                source(fps=30),                                  # 帧率不一致
                source(frames=139),                              # 动画帧数不一致
                source(name="Other"),                            # 名称不一致
                dict(source(), version=2),                       # 版本不支持
                dict(source(), sounds="oops"),                   # 事件表结构不对
                source(sounds=[{"time": "nan", "event": "X"}]),  # 非有限时间
            ):
                with self.assertRaises(ValueError):
                    cyek_sidecar.make_manifest(target, info3, plan, bad, "v5.2")

    def test_publish_atomic_and_keeps_foreign_file(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = clip_layout.clip_plan(2.33, 60, 1)
            target, info = media(folder, plan["total_frames"], name="Shield.mp4")
            src = source(sounds=[{"time": 0.7, "event": "Impact"}])
            dest = cyek_sidecar.publish(target, info, plan, src, "v5.2")
            self.assertEqual(dest, os.path.join(folder, "Shield.utv.json"))
            with open(dest, encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["events"], [{"event": "Impact", "time_seconds": 0.45}])
            # 再次发布：同协议同名成片可以原子替换，且目录里不留临时文件
            src2 = source(sounds=[{"time": 0.8, "event": "Impact"}])
            cyek_sidecar.publish(target, info, plan, src2, "v5.2")
            with open(dest, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["events"][0]["time_seconds"], 0.55)
            self.assertEqual(sorted(os.listdir(folder)), ["Shield.mp4", "Shield.utv.json"])
            # 同名但不是本协议：保留原文件并报错，不覆盖用户文件
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write('{"mine": true}')
            with self.assertRaises(ValueError):
                cyek_sidecar.publish(target, info, plan, src, "v5.2")
            with open(dest, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), '{"mine": true}')
            # 同名别的成片（video 字段不同）也不能覆盖
            other, info_o = media(folder, plan["total_frames"], name="Other.mp4")
            cyek_sidecar.publish(other, info_o, plan, source(name="Other"), "v5.2")
            with open(os.path.join(folder, "Other.utv.json"), "w", encoding="utf-8") as fh:
                json.dump({"protocol": "CYEK-UTV", "protocol_version": "1.0", "video": "Different.mp4"}, fh)
            with self.assertRaises(ValueError):
                cyek_sidecar.publish(other, info_o, plan, source(name="Other"), "v5.2")


if __name__ == "__main__":
    unittest.main()
