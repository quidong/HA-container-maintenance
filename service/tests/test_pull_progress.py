"""Umrechnung der Docker-Pull-Meldungen in Prozent."""
import unittest

from systempflege.portainer import split_ref
from systempflege.updater import PullProgress


class PullProgressTest(unittest.TestCase):
    def test_bytes_and_extract(self):
        m = PullProgress()
        self.assertEqual(m.feed({"status": "Pulling from library/nginx", "id": "alpine"}), 0)
        m.feed({"status": "Already exists", "id": "a"})
        m.feed({"status": "Downloading", "id": "b", "progressDetail": {"current": 50, "total": 100}})
        self.assertAlmostEqual(m.best, 0.35)            # 70 % von halb geladen
        m.feed({"status": "Download complete", "id": "b"})
        self.assertAlmostEqual(m.best, 0.7)
        m.feed({"status": "Extracting", "id": "b", "progressDetail": {"current": 50, "total": 100}})
        self.assertAlmostEqual(m.best, 0.85)
        m.feed({"status": "Pull complete", "id": "b"})
        self.assertAlmostEqual(m.best, 1.0)

    def test_never_goes_back(self):
        m = PullProgress()
        m.feed({"status": "Downloading", "id": "b", "progressDetail": {"current": 100, "total": 100}})
        before = m.best
        m.feed({"status": "Downloading", "id": "c", "progressDetail": {"current": 0, "total": 900}})
        self.assertEqual(m.best, before)

    def test_split_ref(self):
        self.assertEqual(split_ref("nginx:alpine"), ("nginx", "alpine"))
        self.assertEqual(split_ref("nginx"), ("nginx", "latest"))
        self.assertEqual(split_ref("registry.lan:5000/app"), ("registry.lan:5000/app", "latest"))
        self.assertEqual(split_ref("ghcr.io/a/b:1.2@sha256:abc"), ("ghcr.io/a/b", "1.2"))


if __name__ == "__main__":
    unittest.main()
