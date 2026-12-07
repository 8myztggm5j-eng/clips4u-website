import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import highlights
from review import review_ranges

TEST_KEY = "stained-shirt-local-test-key"


class ReviewTests(unittest.TestCase):
    def test_cut_plan_preserves_opening_and_verdict(self):
        parts = [("First bite.", 2), ("Texture is crispy.", 18), ("Worth buying.", 43)]
        words = [{"text": s, "start": t, "end": t + 1} for s, t in parts]
        result = review_ranges(words, 50)
        self.assertEqual(len(result), 3)
        self.assertLessEqual(result[0][0], 2)
        self.assertGreaterEqual(result[-1][1], 44)
        self.assertLess(sum(b-a for a,b in result), 12)
        self.assertEqual(review_ranges([], 90), [(0, 60)])

    def test_capture_to_download_and_existing_clip_mode(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "my-food.mov"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=c=sienna:s=160x284:r=24:d=16",
                            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=16",
                            "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(source)], check=True)
            words = []
            for text, offset in [("This is our first real bite", 1.0), ("The texture is super crispy", 6.0),
                                 ("Would I buy again definitely yes", 12.0)]:
                for i, word in enumerate(text.split()):
                    t = offset + i * 0.24
                    words.append({"text": word, "start": t, "end": t + 0.20})
            real_run = subprocess.run
            def run(args, *a, **kw):
                if len(args) > 1 and str(args[1]).endswith("transcribe_worker.py"):
                    Path(args[3]).write_text(json.dumps({"language": "en", "words": words}))
                    return subprocess.CompletedProcess(args, 0)
                return real_run(args, *a, **kw)
            headers = {"X-Clips4U-Key": TEST_KEY}
            client = TestClient(app)
            with patch.dict(os.environ, {"CLIPS4U_IMPORT_KEY": TEST_KEY}), patch.object(
                highlights.subprocess, "run", side_effect=run
            ):
                def upload(data, auth=None):
                    return client.post("/api/highlights", headers=auth, data=data,
                                       files={"file": (source.name, source.read_bytes(), "video/quicktime")})
                self.assertEqual(upload({"edit_mode":"review"}).status_code, 401)
                self.assertEqual(upload({"edit_mode":"review"}, headers).status_code, 400)
                modes = [({"edit_mode":"review"}, "stained-shirt-review.mp4", (1080,1920)),
                         ({"clip_count":"1","clip_length":"15"}, "clips4u-highlight-1.mp4", (540,960))]
                try:
                    for mode, filename, resolution in modes:
                        accepted = upload({"rights_confirmed":"true", **mode}, headers)
                        self.assertEqual(accepted.status_code, 202, accepted.text)
                        path = "/api/highlights/" + accepted.json()["job_id"]
                        self.assertEqual(client.get(path).status_code, 401)
                        result = client.get(path, headers=headers).json()
                        self.assertEqual(result["status"], "complete", result)
                        clip = result["result"]["clips"][0]
                        self.assertTrue(clip["captions"])
                        response = client.get(path + "/clip/1", headers=headers)
                        self.assertEqual(response.status_code, 200)
                        self.assertIn(filename, response.headers["Content-Disposition"])
                        out = Path(d) / filename
                        out.write_bytes(response.content)
                        media = json.loads(real_run(["ffprobe", "-v", "error", "-show_streams",
                                                     "-show_format", "-of", "json", str(out)],
                                                    capture_output=True, check=True).stdout)
                        v, a = media["streams"][:2]
                        self.assertEqual((v["width"], v["height"]), resolution)
                        self.assertEqual((v["codec_name"], a["codec_name"]), ("h264","aac"))
                        if mode.get("edit_mode") == "review":
                            self.assertLess(float(media["format"]["duration"]), 11)
                finally:
                    for job in highlights.JOBS.values():
                        if job.get("output_dir"):
                            import shutil
                            shutil.rmtree(job["output_dir"], ignore_errors=True)
                    highlights.JOBS.clear()


if __name__ == "__main__":
    unittest.main()
