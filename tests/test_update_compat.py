"""Release compatibility with pre-rename Windows updaters."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / part) for part in ("app", "src/core", "scripts")]
import desktop_tk
import publish_release as publish
import updater


class UpdateCompatibility(unittest.TestCase):
    def test_web_fallback(self):
        names = publish.asset_names("v5.1", "v5.1")
        self.assertEqual(names, ("UE4toVideo_v5.1_win64.zip", "UE4AStoVideo_V5.1_win64.zip"))
        asset = desktop_tk.App._pick_asset(None, {"tag": "v5.1", "assets": []})
        urls = [url.rsplit("/", 1)[1] for url in asset["urls"]]
        self.assertEqual(urls[0], names[0])
        self.assertIn(names[1], urls)

    def test_api_prefers_new_name(self):
        names = publish.asset_names("v5.1", "v5.1")
        assets = [dict(name=n, url="https://example.org/"+n) for n in reversed(names)]
        picked = desktop_tk.App._pick_asset(None, {"assets": assets})
        self.assertEqual(picked["name"], names[0])

    def test_pack_and_apply(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "UE4toVideo"
            src.mkdir()
            files = ["UE4toVideo.exe", "UE4AStoVideo.exe"]
            (src/"manifest.json").write_text(json.dumps({"version":"v5.1", "files":files}))
            (src/files[0]).write_bytes(b"new")
            with self.assertRaises(SystemExit):
                publish.make_zip(str(src), "v5.1", folder)
            (src/files[1]).write_bytes(b"redirect")
            path, _ = publish.make_zip(str(src), "v5.1", folder)
            self.assertEqual(updater.zip_version(path), "v5.1")
            with zipfile.ZipFile(path, "a") as z:
                z.writestr("UE4toVideo/config/settings.local.json", b"ignore")
            dst = root/"old app"
            (dst/"config").mkdir(parents=True)
            local = dst/"config/settings.local.json"
            local.write_bytes(b"preserve")
            (dst/files[1]).write_bytes(b"old")
            with patch.object(updater, "wait_pid", return_value=True), patch.object(
                    updater.subprocess, "Popen") as run:
                self.assertEqual(updater.apply_update(path, str(dst), 1), 0)
            self.assertEqual(run.call_args.args[0], [str(dst/files[0])])
            self.assertEqual((dst/files[1]).read_bytes(), b"redirect")
            self.assertEqual(local.read_bytes(), b"preserve")

    def test_partial_download_keeps_existing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/"update.zip"
            target.write_bytes(b"complete")
            stream = io.BytesIO(b"part")
            stream.headers = {"Content-Length":"1234"}
            with patch.object(updater.urllib.request, "urlopen", return_value=stream):
                with self.assertRaises(IOError):
                    updater.download("https://example.org/update.zip", str(target))
            self.assertEqual(target.read_bytes(), b"complete")
            self.assertFalse(Path(str(target)+".part").exists())
