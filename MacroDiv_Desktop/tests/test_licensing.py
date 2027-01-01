import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from macrodiv.licensing import (
    LicenseManager, detect_plan, key_hash, normalize_key,
)


class LicensingTests(unittest.TestCase):
    def manager(self, directory, now=None, validator=None):
        return LicenseManager(directory, now=now or (lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)), validator=validator or (lambda h, p: None))

    def test_mcr_key_is_normalized_hashed_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            api_dir = Path(directory) / "MACRODIV"
            manager = self.manager(api_dir)
            self.assertEqual(normalize_key(" mcr-t7-abcd-efgh "), "MCR-T7-ABCD-EFGH")
            self.assertEqual(detect_plan("MCR-T7-ABCD"), ("macrodiv", "T7"))
            self.assertEqual(detect_plan("MCR-M12-ABCD"), ("macrodiv", "M12"))
            self.assertEqual(detect_plan("WAS-ABCD-1234"), ("was", ""))
            result = manager.activate("mcr-t7-abcd-efgh-1234")
            self.assertTrue(result["valid"], result)
            self.assertEqual(result["plan_code"], "T7")
            self.assertEqual(result["status"], "ativa")
            record = json.loads((api_dir / "license.dat").read_text(encoding="utf-8"))
            self.assertEqual(record["produto"], "macrodiv")
            self.assertEqual(record["key_hash"], key_hash("MCR-T7-ABCD-EFGH-1234"))
            self.assertNotIn("mcr-t7", json.dumps(record).lower())
            # Re-reading the local file at startup keeps the license valid.
            fresh = self.manager(api_dir).status()
            self.assertTrue(fresh["valid"], fresh)
            self.assertEqual(fresh["plan_code"], "T7")

    def test_was_keys_are_rejected_with_product_scope_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(Path(directory) / "MACRODIV")
            for key in ("WAS-AAAA-BBBB-CCCC", "was-abcd-1234-efgh"):
                result = manager.activate(key)
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], "product_scope_mismatch")
            self.assertFalse((Path(directory) / "MACRODIV" / "license.dat").exists())

    def test_garbage_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(Path(directory) / "MACRODIV")
            self.assertEqual(manager.activate("")["reason"], "key_missing")
            self.assertEqual(manager.activate("MCR-M2-XXXX")["reason"], "invalid_key_format")
            self.assertEqual(manager.activate("ABC-123")["reason"], "invalid_key_format")

    def test_expired_local_license_is_rejected_and_modal_reason_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            api_dir = Path(directory) / "MACRODIV"
            now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
            manager = self.manager(api_dir, now=lambda: now[0])
            self.assertTrue(manager.activate("MCR-T7-AAAA-BBBB-CCCC")["valid"])
            now[0] = now[0] + timedelta(days=8)
            expired = self.manager(api_dir, now=lambda: now[0]).status()
            self.assertFalse(expired["valid"])
            self.assertEqual(expired["reason"], "license_expired")
            # Deleting license.dat allows testing another key (fresh activation).
            (api_dir / "license.dat").unlink()
            self.assertEqual(self.manager(api_dir).status()["reason"], "license_file_missing")
            self.assertTrue(self.manager(api_dir).activate("MCR-M1-AAAA-BBBB-CCCC")["valid"])

    def test_online_revoked_key_is_rejected_and_online_valid_dates_are_used(self):
        with tempfile.TemporaryDirectory() as directory:
            api_dir = Path(directory) / "MACRODIV"
            revoked = self.manager(api_dir, validator=lambda h, p: {"valid": False, "status": "revoked"})
            self.assertEqual(revoked.activate("MCR-M1-AAAA-BBBB-CCCC")["reason"], "license_revoked")
            valid = self.manager(api_dir, validator=lambda h, p: {
                "valid": True, "status": "active", "plan_code": p,
                "issued_at": "2026-01-01T00:00:00Z",
                "expires_at": "2027-01-01T00:00:00Z",
            })
            result = valid.activate("MCR-M12-ZZZZ-YYYY-XXXX")
            self.assertTrue(result["valid"], result)
            self.assertTrue(result["expires_at"].startswith("2027-01-01"))

    def test_desktop_api_reads_local_license_and_never_embeds_admin_tokens(self):
        from macrodiv.desktop import DesktopAPI
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            api.license = LicenseManager(
                Path(directory) / "MACRODIV", validator=lambda *_a, **_k: None
            )
            boot = api.get_boot_state()
            self.assertFalse(boot["license"]["valid"])
            blocked = api.enqueue({"group_urls": ["https://www.facebook.com/groups/123/"], "message": "Oi"})
            self.assertFalse(blocked["ok"])
            self.assertIn("licença MCR-", blocked["error"])
            activated = api.activate_license("MCR-M1-TESTE-LOCAL-0001")
            self.assertTrue(activated["valid"], activated)
            self.assertIn("license.dat", activated["path"])
            allowed = api.enqueue({"group_urls": ["https://www.facebook.com/groups/123/"], "message": "Oi"})
            self.assertTrue(allowed["ok"], allowed)
            cleared = api.license.delete_local()
            self.assertTrue(cleared)
            self.assertEqual(api.get_license_status()["reason"], "license_file_missing")
            api.close()

    def test_source_has_no_payment_inside_the_app(self):
        root = Path(__file__).resolve().parents[1]
        for relative in ("ui/index.html", "ui/screens/settings.js", "ui/core.js", "ui/app.js"):
            text = (root / relative).read_text(encoding="utf-8")
            lowered = text.lower()
            for forbidden in ("mercadopago", "link.mercadopago", "chave pix", "pix-11913028882", "btn-copy-pix"):
                self.assertNotIn(forbidden, lowered, f"{forbidden} in {relative}")
        licensing = (root / "macrodiv" / "licensing.py").read_text(encoding="utf-8")
        desktop = (root / "macrodiv" / "desktop.py").read_text(encoding="utf-8")
        for secret in ("LICENSE_ADMIN_TOKEN", "service_role", "sb_secret_"):
            self.assertNotIn(secret, licensing)
            self.assertNotIn(secret, desktop)


if __name__ == "__main__":
    unittest.main()
