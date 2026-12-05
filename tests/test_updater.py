"""Offline GitHub manual-update tests."""
import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins"))
from BSGWConnect import updater


def release(version, *, draft=False, asset=True):
    return {"tag_name": "v" + version, "draft": draft, "prerelease": "-" in version,
            "assets": [{"name": "BSGWConnect-" + version + ".zip", "state": "uploaded", "size": 20}] if asset else []}


class ManualUpdateTests(unittest.TestCase):
    def test_select_latest_including_alpha_and_skip_unpublished(self):
        data = [release("0.1.1-alpha.9"), release("0.1.1-alpha.14"),
                release("0.1.1-alpha.15", asset=False), release("9.0.0", draft=True),
                release("bad")]
        self.assertEqual(updater.latest_version(json.dumps(data).encode()), "0.1.1-alpha.14")
        self.assertIsNone(updater.latest_version(b"[]"))

    def test_compare_without_download_or_install(self):
        for version, state in (("0.1.1-alpha.15", "available"),
                               ("0.1.1-alpha.14", "current"),
                               ("0.1.1-alpha.9", "ahead")):
            calls = []
            def fetch():
                calls.append(True)
                return json.dumps([release(version)]).encode()
            checker = updater.ManualUpdateChecker("0.1.1-alpha.14", fetch=fetch)
            self.assertTrue(checker.check())
            checker.thread.join(3)
            self.assertEqual(checker.snapshot(), (state, version))
            self.assertEqual(calls, [True])
            self.assertFalse(hasattr(checker, "download"))
            self.assertFalse(hasattr(checker, "apply"))

    def test_no_release_and_invalid_response(self):
        for raw, state in ((b"[]", "no_release"), (b"{}", "release_info"),
                           (b"bad json", "network_or_io")):
            checker = updater.ManualUpdateChecker("0.1.1-alpha.14", fetch=lambda: raw)
            checker.check()
            checker.thread.join(3)
            self.assertEqual(checker.snapshot(), (state, None))

    def test_version_validation_and_order(self):
        self.assertLess(updater.version_key("0.1.1-alpha.9"), updater.version_key("0.1.1-alpha.14"))
        self.assertLess(updater.version_key("0.1.1-rc.2"), updater.version_key("0.1.1"))
        for bad in ("v1.2.3", "0.01.1", "1.2.3/../", True):
            with self.assertRaises(updater.UpdateError):
                updater.version_key(bad)


if __name__ == "__main__":
    unittest.main()
