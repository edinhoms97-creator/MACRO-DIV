import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from macrodiv.cookies import normalize_cookies, playwright_cookies
from macrodiv.desktop import DesktopAPI
from macrodiv.groups import filter_groups
from macrodiv.queue import QueueManager
from macrodiv.storage import DEFAULT_CHROME_PATH, DEFAULT_PROFILE_DIR
from macrodiv.urls import group_search_fallback_urls, group_search_url


class RequestedRegressionTests(unittest.TestCase):
    def test_default_chrome_path_is_explicit(self):
        self.assertEqual(DEFAULT_CHROME_PATH, r"C:\playwright-browsers\chromium-1260\chrome-win64\chrome.exe")

    def test_default_profile_path_is_explicit_and_fills_empty_settings(self):
        self.assertEqual(DEFAULT_PROFILE_DIR, r"C:\Users\PC Dell\Downloads\DIV")
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            self.assertEqual(str(api.license.path), str(Path(directory) / "license" / "license.dat"))
            self.assertEqual(api.get_license_status()['reason'], 'license_file_missing')
            api.repository.set('settings.json', {**api.repository.get('settings.json'), 'profile_dir': ''})
            self.assertEqual(api.get_boot_state()['settings']['profile_dir'], DEFAULT_PROFILE_DIR)
            api.close()

    def test_raw_chrome_cookie_export_is_accepted(self):
        raw = [{
            "name": "session", "value": "abc", "domain": ".facebook.com",
            "path": "/", "expirationDate": 123456789, "session": True,
            "httpOnly": 1, "secure": True, "sameSite": "unspecified",
            "hostOnly": False, "storeId": "0", "extraMetadata": {"source": "Chrome"},
        }, {
            "name": "persistent", "value": "xyz", "domain": "facebook.com",
            "path": "/", "expires": "2030-01-01T00:00:00Z", "sameSite": "no_restriction",
        }]
        cookies = normalize_cookies({"cookies": raw}, allow_duplicates=True)
        self.assertEqual(len(cookies), 2)
        self.assertIsNone(cookies[0].get("expires"))
        self.assertNotIn("sameSite", cookies[0])
        injected = playwright_cookies(cookies)
        self.assertNotIn("hostOnly", injected[0])
        self.assertNotIn("storeId", injected[0])
        self.assertNotIn("session", injected[0])
        self.assertNotIn("extraMetadata", injected[0])
        self.assertIn("expires", injected[1])

    def test_group_search_encodes_complete_query_and_has_fallback(self):
        url = group_search_url("mãe & filho? #casa")
        self.assertTrue(url.endswith("q=mae%20%26%20filho%3F%20%23casa".replace("mae", "m%C3%A3e")))
        self.assertNotIn("&filho", url)
        self.assertEqual(len(group_search_fallback_urls("casa")), 2)

    def test_group_filters_include_privacy_and_unknown(self):
        items = [
            {"name": "Vendas locais", "members": 100, "type": "sale", "postableNow": True, "privacy": "public"},
            {"name": "Comunidade", "members": 20, "type": "normal", "postableNow": False, "privacy": "private"},
            {"name": "Não informado", "members": 0, "type": "unknown", "postableNow": None},
        ]
        self.assertEqual(len(filter_groups(items, privacy_filter="public")), 1)
        self.assertEqual(len(filter_groups(items, privacy_filter="private")), 1)
        self.assertEqual(len(filter_groups(items, privacy_filter="unknown")), 1)
        self.assertEqual(len(filter_groups(items, min_members=10, postable_only=True)), 1)
        with self.assertRaises(ValueError):
            filter_groups(items, privacy_filter="not-a-privacy")
        with self.assertRaises(ValueError):
            filter_groups(items, match="invalid")

    def test_pause_resume_stop_and_selective_clear(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            from macrodiv.licensing import LicenseManager
            api.license = LicenseManager(
                Path(directory) / "license", validator=lambda *_a, **_k: None
            )
            self.assertTrue(api.activate_license("MCR-M1-TESTE-CHAVE-LOCAL").get("valid"))
            api.browser = None
            entry = {"group_url": "https://www.facebook.com/groups/1/", "message": "Teste"}
            self.assertTrue(api.enqueue({"entries": [entry], "delay_min": 5, "delay_max": 5})["ok"])
            self.assertTrue(api.pause_queue()["ok"])
            state = api.get_queue()["queue"]
            self.assertTrue(state["paused"])
            api.browser = Mock()
            api.browser.status.return_value = {"connected": True}
            api.queue.browser = object()
            api.queue.publisher = Mock()
            api.queue.publisher.publish.return_value = {
                "status": "sucesso", "attempted": True, "click_attempted": True,
                "click_known": True, "baseline": {"complete": True},
                "evidence": {"kind": "own_post"},
            }
            self.assertTrue(api.resume_queue()["ok"])
            self.assertFalse(api.get_queue()["queue"]["paused"])
            self.assertTrue(api.stop_queue()["ok"])
            self.assertTrue(api.get_queue()["queue"]["stop_requested"])
            settings = api.repository.get("settings.json")
            cookies = api.repository.get("cookies.json")
            logs = api.logs.jsonl_path
            api.clear_failed_queue()
            self.assertEqual(api.repository.get("settings.json"), settings)
            self.assertEqual(api.repository.get("cookies.json"), cookies)
            self.assertEqual(api.logs.jsonl_path, logs)
            api.close()

    def test_uncertain_results_require_explicit_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            state = api.repository.get("queue.json")
            state["items"] = [{"id": "x", "submission_id": "sub-x", "status": "incerto"}]
            state["history"] = ["sub-x"]
            api.repository.set("queue.json", state)
            result = api.clear_queue()
            self.assertFalse(result["ok"])
            self.assertEqual(len(api.repository.get("queue.json")["items"]), 1)
            result = api.clear_queue(include_uncertain="false", confirm_uncertain="false")
            self.assertFalse(result["ok"])
            self.assertEqual(len(api.repository.get("queue.json")["items"]), 1)
            result = api.clear_queue(include_uncertain=True, confirm_uncertain=True)
            self.assertTrue(result["ok"], result)
            self.assertEqual(api.repository.get("queue.json")["items"], [])
            api.close()

    def test_message_bundle_roundtrip_preserves_local_media(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            saved = api.save_media("data:image/png;base64,ZmFrZQ==", "foto.png")
            api.save_draft({"variations": [{"text": "Mensagem", "mode": "common", "media": [saved["media"]]}]})
            exported = api.export_messages()
            self.assertTrue(exported["ok"], exported)
            self.assertTrue(exported["preset"]["messages"][0]["photos"][0]["dataUrl"].startswith("data:image/png;base64,"))
            api.save_draft({"variations": []})
            imported = api.import_messages(exported["preset"])
            self.assertTrue(imported["ok"], imported)
            self.assertEqual(imported["draft"]["variations"][0]["text"], "Mensagem")
            self.assertEqual(len(imported["draft"]["variations"][0]["photos"]), 1)
            api.close()

    def test_boot_state_does_not_start_browser(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            state = api.get_boot_state()
            self.assertTrue(state["ok"])
            self.assertIsNone(api.browser)
            self.assertFalse(api.queue._thread)
            api.close()


if __name__ == "__main__":
    unittest.main()
