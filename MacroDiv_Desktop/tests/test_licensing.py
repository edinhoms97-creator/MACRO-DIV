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


class LicenseOnlineProtocolTests(unittest.TestCase):
    """Audited online contract for MACRODIV (project knwyyngxbjeuxauzibcg).

    - RPC validate_license_macrodiv (specific, filters product_code='macrodiv')
    - JSON {"p_key_hash": <sha256>, "p_plan_code": <T7|M1|M3|M6|M12>}
    - hash of the WHOLE key (MCR + plan), hyphens/spaces removed, uppercase
    - publishable key in the apikey header (never a service_role/secret key)
    """

    KEY = "MCR-M1-TESTE-HASH-CONV-0001"
    # Digest emitted by public.issue_license_for_product for KEY (no hyphens).
    KEY_HASH = "1858b1fa15487a8dc4dc363f389d29c89b76b50d64273a74d585d10457efaf53"
    # Production T7 license already stored in public.online_licenses
    # (product_code='macrodiv', plan_code='T7', status='issued').
    PRODUCTION_T7_HASH = "4eac10dbe9f697f4fd85c0bcdfd4bbe4fc986a9c9c9f037edc536500d42d5f34"

    def manager(self):
        from macrodiv.licensing import LicenseManager
        directory = tempfile.mkdtemp()
        return LicenseManager(directory, now=lambda: datetime(2027, 1, 1, tzinfo=timezone.utc))

    def test_hash_removes_hyphens_keeps_mcr_and_plan_and_is_lowercase_hex(self):
        from macrodiv.licensing import hash_material, key_hash
        from hashlib import sha256
        self.assertEqual(hash_material(" mcr-t7-abcd-efgh "), "MCRT7ABCDEFGH")
        self.assertEqual(hash_material("MCR-M1-TESTE-HASH-CONV-0001"), "MCRM1TESTEHASHCONV0001")
        # Prefix MCR and plan T7 stay in the material.
        self.assertTrue(hash_material("MCR-T7-AAAA").startswith("MCRT7"))
        self.assertEqual(key_hash("MCR-M1-TESTE-HASH-CONV-0001"), self.KEY_HASH)
        self.assertEqual(key_hash("mcr-m1-teste-hash-conv-0001"), self.KEY_HASH)
        digest = key_hash("MCR-T7-ABCD-EFGH")
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(digest, sha256(b"MCRT7ABCDEFGH").hexdigest())
        # Every stored hash (test key + production T7) has the same shape.
        for value in (self.KEY_HASH, self.PRODUCTION_T7_HASH):
            self.assertRegex(value, r"^[0-9a-f]{64}$")

    def test_request_uses_specific_macrodiv_rpc_params_and_publishable_key(self):
        import json
        from unittest.mock import patch
        captured = {}

        class Response:
            def read(self): return json.dumps({"valid": False, "status": "not_found"}).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return Response()

        with patch("urllib.request.urlopen", fake_urlopen):
            result = self.manager().activate(self.KEY)
        self.assertEqual(
            captured["url"],
            "https://knwyyngxbjeuxauzibcg.supabase.co/rest/v1/rpc/validate_license_macrodiv",
        )
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["body"], {"p_key_hash": self.KEY_HASH, "p_plan_code": "M1"})
        # Only the public publishable key travels; never a raw key or admin token.
        self.assertEqual(captured["headers"]["apikey"], "sb_publishable_epxzVoI29mId9Z4REcqVnA_foPzhKKi")
        self.assertNotIn("service_role", json.dumps(captured["headers"]).lower())
        self.assertNotIn("sb_secret_", json.dumps(captured["headers"]))
        self.assertNotIn(self.KEY.lower(), captured["body"].get("p_key_hash", ""))
        self.assertNotIn(self.KEY, json.dumps(captured))
        # Server said not_found -> explicit key_not_found, never masked as success.
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "key_not_found")

    def test_generic_validate_license_is_never_used(self):
        from macrodiv import licensing
        source = Path(licensing.__file__).read_text(encoding="utf-8")
        self.assertEqual(licensing.VALIDATE_RPC, "validate_license_macrodiv")
        self.assertNotIn('rpc/validate_license"', source)
        self.assertNotIn("p_product_code", source)

    def test_issued_license_returns_valid_and_activates_with_server_dates(self):
        import json
        from unittest.mock import patch

        class Response:
            def read(self):
                return json.dumps({
                    "valid": True, "status": "active", "plan_code": "M1",
                    "issued_at": "2027-01-01T20:00:00+00:00",
                    "activated_at": "2027-01-01T20:00:00+00:00",
                    "expires_at": "2027-02-01T20:00:00+00:00",
                    "server_now": "2027-01-01T20:00:00+00:00",
                }).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False

        with patch("urllib.request.urlopen", lambda request, timeout=None: Response()):
            result = self.manager().activate(self.KEY)
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["plan_code"], "M1")
        self.assertTrue(result["expires_at"].startswith("2027-02-01"))
        self.assertTrue(result["issued_at"].startswith("2027-01-01"))
        self.assertTrue(result["activated_at"].startswith("2027-01-01"))

    def test_response_without_product_code_is_accepted_and_foreign_product_rejected(self):
        import json
        from unittest.mock import patch

        def responder(payload):
            class Response:
                def read(self): return json.dumps(payload).encode()
                def __enter__(self): return self
                def __exit__(self, *args): return False
            return lambda request, timeout=None: Response()

        # Current validate_license_macrodiv RPC has no product_code field.
        payload = {"valid": True, "status": "active", "plan_code": "M1",
                   "issued_at": "2027-01-01T20:00:00Z", "activated_at": "2027-01-01T20:00:00Z",
                   "expires_at": "2027-02-01T20:00:00Z", "server_now": "2027-01-01T20:00:00Z"}
        self.assertNotIn("product_code", payload)
        with patch("urllib.request.urlopen", responder(payload)):
            self.assertTrue(self.manager().activate(self.KEY)["valid"])
        # A contradictory product_code (e.g. a WAS row) is refused.
        foreign = dict(payload, product_code="was")
        with patch("urllib.request.urlopen", responder(foreign)):
            result = self.manager().activate(self.KEY)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "product_scope_mismatch")

    def test_not_found_is_only_reported_when_status_is_not_found(self):
        import json
        from unittest.mock import patch

        def responder(payload):
            class Response:
                def read(self): return json.dumps(payload).encode()
                def __enter__(self): return self
                def __exit__(self, *args): return False
            return lambda request, timeout=None: Response()

        for status, reason in (("revoked", "license_revoked"), ("expired", "license_expired"),
                               ("invalid", "invalid_key")):
            with patch("urllib.request.urlopen", responder({"valid": False, "status": status})):
                result = self.manager().activate(self.KEY)
            self.assertFalse(result["valid"])
            self.assertEqual(result["reason"], reason)
            self.assertNotEqual(result["reason"], "key_not_found")
        with patch("urllib.request.urlopen", responder({"valid": False, "status": "weird"})):
            result = self.manager().activate(self.KEY)
        self.assertEqual(result["reason"], "online_invalid")

    def test_http_network_json_and_shape_errors_are_distinguished(self):
        import json
        from urllib.error import HTTPError, URLError
        from unittest.mock import patch

        def http_error(code):
            def raise_error(request, timeout=None):
                raise HTTPError(request.full_url, code, "err", {}, None)
            return raise_error

        for code in (400, 404):
            # Client/route errors: the key cannot be confirmed, but the failure
            # is recorded as the HTTP code and never as key_not_found.
            with patch("urllib.request.urlopen", http_error(code)):
                result = self.manager().activate(self.KEY)
            self.assertEqual(result["online_error"], f"http_{code}")
            self.assertNotEqual(result.get("reason"), "key_not_found")
        for code in (401, 403):
            # Credential errors must not silently activate the license.
            with patch("urllib.request.urlopen", http_error(code)):
                result = self.manager().activate(self.KEY)
            self.assertFalse(result["valid"])
            self.assertEqual(result["reason"], "server_auth_error")
            self.assertEqual(result["online_error"], f"http_{code}")

        with patch("urllib.request.urlopen", lambda request, timeout=None: (_ for _ in ()).throw(URLError("offline"))):
            offline = self.manager().activate(self.KEY)
        self.assertEqual(offline["online_error"], "network_error")
        # Offline fallback still activates the well-formed MCR- key locally.
        self.assertTrue(offline["valid"])

        class BadJson:
            def read(self): return b"<html>gateway</html>"
            def __enter__(self): return self
            def __exit__(self, *args): return False
        with patch("urllib.request.urlopen", lambda request, timeout=None: BadJson()):
            bad = self.manager().activate(self.KEY)
        self.assertEqual(bad["online_error"], "invalid_json")
        self.assertTrue(bad["valid"])  # falls back offline, but records why

        class ListJson:
            def read(self): return json.dumps([{"valid": True}]).encode()
            def __enter__(self): return self
            def __exit__(self, *args): return False
        with patch("urllib.request.urlopen", lambda request, timeout=None: ListJson()):
            shape = self.manager().activate(self.KEY)
        self.assertEqual(shape["online_error"], "invalid_response")

    def test_auth_failure_is_not_treated_as_missing_key(self):
        from urllib.error import HTTPError
        from unittest.mock import patch

        def raise_403(request, timeout=None):
            raise HTTPError(request.full_url, 403, "forbidden", {}, None)

        with patch("urllib.request.urlopen", raise_403):
            result = self.manager().activate(self.KEY)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "server_auth_error")
        self.assertEqual(result["online_error"], "http_403")

    def test_local_license_file_keeps_offline_marker_and_online_error(self):
        import json
        from urllib.error import URLError
        from unittest.mock import patch
        manager = self.manager()
        with patch("urllib.request.urlopen", lambda request, timeout=None: (_ for _ in ()).throw(URLError("offline"))):
            manager.activate(self.KEY)
        record = json.loads((Path(manager.directory) / "license.dat").read_text(encoding="utf-8"))
        self.assertEqual(record["produto"], "macrodiv")
        self.assertEqual(record["key_hash"], self.KEY_HASH)
        self.assertTrue(record["validated_offline"])
        self.assertEqual(record["online_error"], "network_error")
        self.assertNotIn("mcr-m1-teste", json.dumps(record).lower())


if __name__ == "__main__":
    unittest.main()
