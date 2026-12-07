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
from review import plan_review

TEST_KEY = "stained-shirt-local-test-key"


class ReviewTests(unittest.TestCase):
    def test_strong_beats_and_exact_spoken_rating_finish_the_edit(self):
        parts = [("First bite is crispy.", 2), ("I give it an eight out of ten.", 18),
                 ("Tastes sweet and spicy, the sauce is worth it.", 43)]
        words = [{"text": s, "start": t, "end": t + 2} for s, t in parts]
        result, rated = plan_review(words, 65)
        self.assertTrue(rated)
        self.assertLessEqual(result[-1][0], 18)
        self.assertGreaterEqual(result[-1][1], 20)
        self.assertGreater(result[-2][0], result[-1][0])
        self.assertTrue(30 <= sum(b-a for a,b in result) <= 60)
        self.assertEqual(plan_review([], 90), ([(0, 59)], False))

    def test_missing_rating_and_short_source(self):
        for text in ("I spent eight dollars", "It has ten pieces", "I would buy it again"):
            _, rated = plan_review([{"text": text, "start": 1, "end": 2}], 40)
            self.assertFalse(rated, text)
        with self.assertRaisesRegex(ValueError, "at least 30 seconds"):
            plan_review([], 25)

    def test_rating_formats_and_overall_priority(self):
        for phrase in ("7.5/10", "I’d rate it a seven point five", "I’m giving it a nine",
                       "Overall eight and a half out of ten"):
            with self.subTest(phrase=phrase):
                result, rated = plan_review([{"text": phrase, "start": 1, "end": 3},
                                             {"text": "The price is worth it", "start": 32, "end": 34}], 40)
                self.assertTrue(rated)
                self.assertTrue(30 <= sum(b-a for a,b in result) <= 60)
                self.assertLess(result[-1][0], 1)
        result, rated = plan_review([{"text": "Overall eight out of ten", "start": 20, "end": 23},
                                     {"text": "Texture is six out of ten", "start": 30, "end": 33}], 44)
        self.assertTrue(rated)
        self.assertLess(result[-1][0], 20)
        self.assertLess(result[-1][1], 25)

    def test_capture_to_download_and_existing_clip_mode(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "my-food.mov"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=c=sienna:s=160x284:r=24:d=39",
                            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=39",
                            "-c:v", "libx264", "-threads", "1", "-c:a", "aac", str(source)], check=True)
            words = []
            for text, offset in [("This is our first real bite", 1.0), ("The texture is super crispy", 6.0),
                                 ("I give it an eight out of ten", 13.0),
                                 ("The spicy sauce tastes really good", 32.0)]:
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
                            self.assertTrue(result["result"]["rating_found"])
                            self.assertTrue(30 <= float(media["format"]["duration"]) <= 60)
                finally:
                    for job in highlights.JOBS.values():
                        if job.get("output_dir"):
                            import shutil
                            shutil.rmtree(job["output_dir"], ignore_errors=True)
                    highlights.JOBS.clear()


if __name__ == "__main__":
    unittest.main()
