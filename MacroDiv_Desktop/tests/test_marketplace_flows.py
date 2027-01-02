import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macrodiv.desktop import DesktopAPI
from macrodiv.marketplace_flows import (
    GROUP_SALE_PHOTO_SEQUENCE,
    MARKETPLACE_PHOTO_SEQUENCE,
    ItemAnuncio,
    MarketplaceFlowRunner,
    item_from_payload,
)


ROOT = Path(__file__).resolve().parents[1]


class EmptyLocator:
    @property
    def first(self):
        return self

    def count(self):
        return 0

    def nth(self, _index):
        return self

    def is_visible(self):
        return False


class UnsupportedGroupPage:
    def __init__(self):
        self.url = ""
        self.calls = []

    def goto(self, url, **_kwargs):
        self.url = url
        self.calls.append(url)

    def locator(self, _selector):
        return EmptyLocator()

    def inner_text(self, _selector):
        return "Página do grupo carregada com conteúdo suficiente para inspection."


class MarketplaceFlowTests(unittest.TestCase):
    @staticmethod
    def _activate_test_license(api, directory):
        from pathlib import Path as _Path
        from macrodiv.licensing import LicenseManager
        # Offline validator: CI runners have internet, so the real Supabase
        # lookup would answer key_not_found for the local test key.
        api.license = LicenseManager(
            _Path(directory) / "license", validator=lambda *_a, **_k: None
        )
        result = api.activate_license("MCR-M1-TESTE-CHAVE-LOCAL")
        assert result.get("valid"), result

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)

    @staticmethod
    def item(title="Item", photos=None):
        return ItemAnuncio(
            titulo=title, preco="10,00", condicao="Novo", categoria="Diversos",
            descricao="Descrição", localizacao="São Paulo, SP",
            fotos=list(MARKETPLACE_PHOTO_SEQUENCE if photos is None else photos),
        )

    def test_photo_sequences_and_condition_labels_are_preserved(self):
        self.assertEqual(MARKETPLACE_PHOTO_SEQUENCE, ("1.PNG", "2.PNG", "3.PNG", "4.jpg", "5.jpg", "6.PNG"))
        self.assertEqual(GROUP_SALE_PHOTO_SEQUENCE, ("g1.jpg", "g2.jpg", "g3.PNG", "g6.jpg"))
        item = item_from_payload({
            "titulo": "Bicicleta", "preco": "850,00", "condicao": "Usado - estado de novo",
            "categoria": "Esportes", "localizacao": "São Paulo, SP",
            "fotos": list(GROUP_SALE_PHOTO_SEQUENCE),
        }, "sale")
        self.assertEqual(item.condicao, "Usado - estado de novo")
        self.assertEqual(item.fotos, list(GROUP_SALE_PHOTO_SEQUENCE))

    def test_navigation_retry_budget_is_bounded(self):
        class Clock:
            def __init__(self):
                self.value = 0.0

            def monotonic(self):
                return self.value

            def sleep(self, seconds):
                self.value += seconds

        class ReloadPage:
            def __init__(self):
                self.reloads = 0

            def reload(self, **_kwargs):
                self.reloads += 1

        clock = Clock()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=clock.sleep, clock=clock.monotonic)
        page = ReloadPage()
        ready = runner._wait_and_reload_if_needed(
            page, lambda: False, clock.monotonic() + 120, 12.0, 8.0, 2,
        )
        self.assertFalse(ready)
        self.assertEqual(page.reloads, 2)
        self.assertAlmostEqual(clock.value, 28.0)

    def test_field_fill_uses_ordered_files_and_requested_preferences(self):
        class FileInput:
            def __init__(self):
                self.paths = None

            @property
            def first(self):
                return self

            def count(self):
                return 1

            def set_input_files(self, paths):
                self.paths = list(paths)

        class Scope:
            def __init__(self):
                self.files = FileInput()

            def locator(self, selector):
                return self.files if selector == 'input[type="file"]' else EmptyLocator()

        scope = Scope()
        calls = []
        self.runner._fill_scope_text = lambda _scope, labels, value: calls.append(("text", labels, value)) or True
        self.runner._select_combobox_option = lambda _page, _scope, labels, value: calls.append(("select", labels, value)) or True
        self.runner._fill_location_autocomplete = lambda _page, _scope, value, *_rest: calls.append(("location", value)) or True
        self.runner._set_checkbox_by_text = lambda _scope, labels, desired: calls.append(("checkbox", labels, desired)) or True
        item = item_from_payload({
            "titulo": "Item", "preco": "10,00", "condicao": "new", "categoria": "Diversos",
            "descricao": "Detalhes", "disponibilidade": "Anunciar como item único",
            "localizacao": "São Paulo, SP", "fotos": list(reversed(MARKETPLACE_PHOTO_SEQUENCE)),
        }, "marketplace")
        checks = self.runner._fill_item_fields(object(), scope, item)
        self.assertTrue(all(checks.values()), checks)
        self.assertEqual(scope.files.paths, list(MARKETPLACE_PHOTO_SEQUENCE))
        checkboxes = [call for call in calls if call[0] == "checkbox"]
        self.assertEqual(len(checkboxes), 3)
        # Meeting preferences start unchecked by default.
        self.assertTrue(all(call[2] is False for call in checkboxes))

    def test_location_autocomplete_waits_and_selects_first_visible_option(self):
        sleeps = []
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=sleeps.append)

        class Option:
            def __init__(self, text):
                self.text = text
                self.clicks = 0

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def wait_for(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                self.clicks += 1

            def inner_text(self):
                return self.text

        class Input:
            def count(self):
                return 1

            def nth(self, _index):
                return self

            def is_visible(self):
                return True

            def click(self, **_kwargs):
                return None

            def fill(self, value):
                self.value = value

            def type(self, value, delay=0):
                self.value = value

        class Scope:
            def __init__(self):
                self.input = Input()

            def get_by_label(self, *_args, **_kwargs):
                return self.input

            def locator(self, _selector):
                return EmptyLocator()

        class Options:
            def __init__(self, items):
                self.items = items

            def count(self):
                return len(self.items)

            def nth(self, index):
                return self.items[index]

        class Keyboard:
            def press(self, _key):
                raise AssertionError("Escape must not close the page or dialog")

        first, second = Option("Primeira opção"), Option("Segunda opção")
        page = type("Page", (), {})()
        page.options = Options([first, second])
        page.keyboard = Keyboard()
        page.locator = lambda _selector: page.options
        scope = Scope()

        self.assertTrue(runner._fill_location_autocomplete(page, scope, "São Paulo, SP"))
        self.assertEqual(first.clicks, 1)
        self.assertEqual(second.clicks, 0)
        # Reactive polling exits early instead of a blind 3 s sleep, and never
        # sleeps the whole budget when the first option is already visible.
        self.assertNotIn(3.0, sleeps)
        self.assertLess(sum(sleeps), 3.0)

        page.options.items = []
        self.assertFalse(runner._fill_location_autocomplete(page, scope, "São Paulo, SP"))
        self.assertIn("3 segundos", runner._location_error)

    def test_conventional_photo_names_are_uploaded_in_requested_order(self):
        base = {
            "titulo": "Item", "preco": "10,00", "condicao": "new",
            "categoria": "Diversos", "localizacao": "São Paulo, SP",
        }
        marketplace = item_from_payload({
            **base, "fotos": list(reversed(MARKETPLACE_PHOTO_SEQUENCE)),
        }, "marketplace")
        self.assertEqual(marketplace.fotos, list(MARKETPLACE_PHOTO_SEQUENCE))
        group = item_from_payload({
            **base, "fotos": list(reversed(GROUP_SALE_PHOTO_SEQUENCE)),
        }, "sale")
        self.assertEqual(group.fotos, list(GROUP_SALE_PHOTO_SEQUENCE))
        custom = item_from_payload({**base, "fotos": ["custom.png", "1.PNG"]}, "marketplace")
        self.assertEqual(custom.fotos, ["custom.png", "1.PNG"])

    def test_batch_can_repeat_or_rotate_slots(self):
        first, second = self.item("Primeiro"), self.item("Segundo")
        selected = self.runner._select_items([first, second], 5, "sequential")
        self.assertEqual([item.titulo for item in selected], ["Primeiro", "Segundo", "Primeiro", "Segundo", "Primeiro"])
        repeated = self.runner._select_items([first, second], 3, "off")
        self.assertEqual([item.titulo for item in repeated], ["Primeiro"] * 3)
        with self.assertRaises(ValueError):
            self.runner._select_items([first, second], 7, "sequential")

    def test_missing_photos_are_logged_for_each_requested_slot(self):
        results = self.runner.publicar_marketplace_item_lote(object(), [self.item(photos=[])], quantidade=2)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(result["reason"] == "upload_missing" for result in results))
        jsonl = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        txt = (Path(self.temporary.name) / "envios.txt").read_text(encoding="utf-8")
        self.assertEqual(len([line for line in jsonl.splitlines() if '"event": "resultado"' in line]), 2)
        self.assertIn("upload_missing", txt)

    def test_unsupported_group_is_explicit_and_next_group_still_runs(self):
        self.runner._wait_and_reload_if_needed = lambda *args, **kwargs: True
        page = UnsupportedGroupPage()
        urls = ["https://www.facebook.com/groups/111/", "https://www.facebook.com/groups/222/"]
        results = self.runner.publicar_grupo_venda_item(page, urls, [self.item(photos=list(GROUP_SALE_PHOTO_SEQUENCE))])
        self.assertEqual(page.calls, urls)
        self.assertEqual([result["reason"] for result in results], ["group_sale_unsupported"] * 2)
        self.assertTrue(all(result["click_attempted"] is False for result in results))
        txt = (Path(self.temporary.name) / "envios.txt").read_text(encoding="utf-8")
        self.assertEqual(txt.count("group_sale_unsupported"), 2)

    def test_desktop_execution_uses_runner_signature_and_closes_controlled_page(self):
        class FakePage:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        class FakeContext:
            def __init__(self):
                self.page = FakePage()

            def new_page(self):
                return self.page

        class FakeService:
            def __init__(self):
                self.context = FakeContext()

            def _require_context(self):
                return self.context

        class FakeRunner:
            def __init__(self, **_kwargs):
                pass

            def publicar_marketplace_item_lote(self, page, items, quantity, rotation):
                self.page = page
                return [{"status": "sucesso", "quantity": quantity, "rotation": rotation}]

        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            try:
                service = FakeService()
                with patch("macrodiv.desktop.MarketplaceFlowRunner", FakeRunner):
                    result = api._execute_marketplace_flow(service, {
                        "mode": "marketplace", "items": [], "quantity": 2, "rotation": "sequential",
                    }, threading.Event())
                self.assertEqual(result[0]["quantity"], 2)
                self.assertTrue(service.context.page.closed)
                self.assertIsNone(api._marketplace_runner)
            finally:
                api.close()

    def test_common_queue_and_draft_reject_sale_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            self._activate_test_license(api, directory)
            try:
                before = api.repository.get("draft.json")
                draft = api.save_draft({"mode": "marketplace", "message": "Não misto"})
                self.assertFalse(draft["ok"])
                self.assertEqual(api.repository.get("draft.json"), before)
                queued = api.enqueue({"mode": "sale", "group_urls": ["https://www.facebook.com/groups/123/"]})
                self.assertFalse(queued["ok"])
                self.assertIn("Marketplace", queued["error"])
                explicit = api.enqueue({"entries": [{"mode": "marketplace"}]})
                self.assertFalse(explicit["ok"])
                api.queue.enqueue([{
                    "mode": "sale", "group_url": "https://www.facebook.com/groups/123/", "message": "Legado",
                }], 5, 5)
                blocked = api.start_queue()
                self.assertFalse(blocked["ok"])
                self.assertIn("vendas legadas", blocked["error"])
            finally:
                api.close()

    def test_common_group_queue_ignores_residual_sale_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            self._activate_test_license(api, directory)
            try:
                draft = api.repository.get("draft.json")
                draft.update({
                    "mode": "sale",
                    "variations": [{"id": "draft", "text": "Mensagem de grupo"}],
                    "selected_group_urls": ["https://www.facebook.com/groups/123/"],
                })
                api.repository.set("draft.json", draft)
                queued = api.enqueue({
                    "mode": "common", "group_urls": ["https://www.facebook.com/groups/123/"],
                    "variations": [{"text": "Mensagem de grupo"}],
                })
                self.assertTrue(queued["ok"], queued)
                self.assertEqual(queued["queue"]["items"][0]["mode"], "common")

                api.browser = Mock()
                api.browser.status.return_value = {"connected": True}
                api._apply_saved_cookies = Mock()
                api.queue.start = Mock(return_value={"running": True, "items": queued["queue"]["items"]})
                started = api.start_queue()
                self.assertTrue(started["ok"], started)
                api.queue.start.assert_called_once_with()
            finally:
                if api.browser is not None:
                    api.browser.close()
                    api.browser = None
                api.close()

    def test_attachment_removal_preserves_library_unless_explicitly_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            try:
                saved = api.save_media("data:image/png;base64,ZmFrZQ==", "foto.png")
                reference = saved["media"]
                draft = api.save_draft({
                    "mode": "common", "message": "Texto",
                    "variations": [{"id": "draft", "text": "Texto", "photos": [reference]}],
                })
                self.assertTrue(draft["ok"], draft)
                removed = api.remove_draft_media(reference["id"])
                self.assertTrue(removed["ok"], removed)
                self.assertEqual(removed["draft"]["variations"][0]["photos"], [])
                self.assertTrue(api.media.resolve(reference["id"]).is_file())

                # The explicit permanent-deletion path remains available and
                # does not confuse MediaManager.remove's None return with error.
                draft = api.save_draft({
                    "mode": "common", "message": "Texto",
                    "variations": [{"id": "draft", "text": "Texto", "photos": [reference]}],
                })
                self.assertTrue(draft["ok"], draft)
                media_path = api.media.resolve(reference["id"])
                deleted = api.remove_draft_media(reference["id"], remove_library_file=True)
                self.assertTrue(deleted["ok"], deleted)
                self.assertTrue(deleted["media_deleted"])
                self.assertFalse(media_path.exists())
            finally:
                api.close()

    def test_group_post_confirmation_must_belong_to_selected_group(self):
        valid = "https://www.facebook.com/groups/123/posts/456/"
        other = "https://www.facebook.com/groups/999/posts/456/"
        self.assertTrue(MarketplaceFlowRunner._valid_group_post_url(valid, "https://www.facebook.com/groups/123/"))
        self.assertFalse(MarketplaceFlowRunner._valid_group_post_url(other, "https://www.facebook.com/groups/123/"))
        self.assertFalse(MarketplaceFlowRunner._valid_group_post_url("https://www.facebook.com/groups/1230/posts/456/", "https://www.facebook.com/groups/123/"))

        class ConfirmationPage:
            def __init__(self, url):
                self.url = url

            def inner_text(self, _selector):
                return "Post publicado: Item"

            def locator(self, _selector):
                return EmptyLocator()

        page = ConfirmationPage(other)
        self.assertFalse(self.runner._group_confirmation(page, "https://www.facebook.com/groups/123/", self.item()))
        page.url = "https://www.facebook.com/groups/123/"
        self.assertTrue(self.runner._group_confirmation(page, "https://www.facebook.com/groups/123/", self.item()))

    def test_marketplace_json_roundtrip_is_separate_from_common_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            try:
                saved = api.save_media("data:image/png;base64,ZmFrZQ==", "1.PNG")
                self.assertTrue(saved["ok"], saved)
                draft = api.save_marketplace_draft({
                    "mode": "marketplace", "quantity": 2, "rotation": "random",
                    "interval_min": 7, "interval_max": 15,
                    "items": [{
                        "titulo": "Item", "preco": "10,00", "condicao": "novo",
                        "categoria": "Diversos", "descricao": "Detalhes",
                        "disponibilidade": "Anunciar como item único",
                        "localizacao": "São Paulo, SP", "fotos": [saved["media"]],
                    }],
                })
                self.assertTrue(draft["ok"], draft)
                self.assertEqual(draft["draft"]["interval_min"], 7.0)
                self.assertEqual(draft["draft"]["interval_max"], 15.0)
                self.assertEqual(draft["draft"]["items"][0]["encontro_publico"], False)
                exported = api.export_marketplace_messages()
                self.assertTrue(exported["ok"], exported)
                self.assertEqual(exported["preset"]["format"], "macrodiv-marketplace")
                self.assertEqual(exported["preset"]["interval_min"], 7.0)
                self.assertEqual(exported["preset"]["items"][0]["fotos"][0]["kind"], "image")
                imported = api.import_marketplace_messages(exported["preset"])
                self.assertTrue(imported["ok"], imported)
                self.assertEqual(imported["imported"], 1)
                self.assertEqual(imported["draft"]["quantity"], 2)
                self.assertEqual(imported["draft"]["interval_min"], 7.0)
                self.assertEqual(imported["draft"]["items"][0]["fotos"][0]["name"], "1.PNG")
                prepared = api._prepare_marketplace_operation({
                    "mode": "marketplace", "items": imported["draft"]["items"], "quantity": 2,
                })
                self.assertEqual(prepared["interval_min"], 7.0)
                self.assertEqual(prepared["items"][0].encontro_publico, False)
                common = {
                    "schema": 1, "app": "MACRODIV", "format": "macrodiv-messages",
                    "version": 1, "messages": [{"id": "a", "text": "Mensagem comum"}],
                }
                rejected = api.import_marketplace_messages(common)
                self.assertFalse(rejected["ok"])
                before = api.repository.get("draft.json")
                self.assertEqual(api.repository.get("draft.json"), before)
            finally:
                api.close()

    def test_marketplace_intervals_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            try:
                result = api.save_marketplace_draft({
                    "mode": "marketplace", "items": [], "interval_min": 30, "interval_max": 10,
                })
                self.assertFalse(result["ok"])
                self.assertIn("intervalo mínimo", result["error"])
                negative = api.save_marketplace_draft({"mode": "marketplace", "items": [], "interval_min": -1})
                self.assertFalse(negative["ok"])
                self.assertIn("intervalos", negative["error"])
            finally:
                api.close()

    def test_desktop_separates_marketplace_and_selected_group_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            try:
                saved = api.save_media("data:image/png;base64,ZmFrZQ==", "1.PNG")
                self.assertTrue(saved["ok"], saved)
                raw_item = {
                    "titulo": "Item", "preco": "10,00", "condicao": "new",
                    "categoria": "Diversos", "descricao": "Detalhes",
                    "localizacao": "São Paulo, SP", "fotos": [saved["media"]],
                    "grupos_extra": ["https://www.facebook.com/groups/ignored/"],
                }
                prepared = api._prepare_marketplace_operation({
                    "mode": "marketplace", "items": [raw_item], "quantity": 2,
                    # A Marketplace payload must not inherit even a malformed group.
                    "group_urls": ["not-a-group"],
                })
                self.assertEqual(prepared["group_urls"], [])
                self.assertEqual(prepared["items"][0].grupos_extra, [])
                self.assertEqual(prepared["quantity"], 2)
                self.assertTrue(Path(prepared["items"][0].fotos[0]).is_file())
                with self.assertRaises(ValueError):
                    api._prepare_marketplace_operation({"mode": "sale", "items": [raw_item], "group_urls": []})
                sale = api._prepare_marketplace_operation({
                    "mode": "sale", "items": [raw_item],
                    "group_urls": ["https://www.facebook.com/groups/123/"],
                })
                self.assertEqual(sale["group_urls"], ["https://www.facebook.com/groups/123/"])
                common_before = api.repository.get("draft.json")
                draft = api.save_marketplace_draft({"mode": "marketplace", "items": [raw_item], "quantity": 1})
                self.assertTrue(draft["ok"], draft)
                self.assertNotIn("path", draft["draft"]["items"][0]["fotos"][0])
                self.assertEqual(api.repository.get("draft.json"), common_before)
            finally:
                api.close()


    def test_group_sale_accepts_buy_sell_discussion_subpage(self):
        destination = "https://www.facebook.com/groups/123/"
        self.assertTrue(MarketplaceFlowRunner._is_direct_group_page("https://www.facebook.com/groups/123/", destination))
        self.assertTrue(MarketplaceFlowRunner._is_direct_group_page("https://www.facebook.com/groups/123/buy_sell_discussion", destination))
        self.assertFalse(MarketplaceFlowRunner._is_direct_group_page("https://www.facebook.com/groups/123/other", destination))
        self.assertFalse(MarketplaceFlowRunner._is_direct_group_page("https://www.facebook.com/groups/999/", destination))


    def test_worker_failure_marks_only_unstarted_items_as_pending_retry(self):
        class FakeService:
            class _Context:
                def __init__(self):
                    self.page = type("P", (), {"close": lambda self: None})()

                def new_page(self):
                    return self.page

            def __init__(self):
                self.context = self._Context()

            def _require_context(self):
                return self.context

        class ExplodingRunner:
            def __init__(self, **kwargs):
                self.on_event = kwargs.get("on_event")

            def publicar_marketplace_item_lote(self, page, items, quantity, rotation):
                self.on_event({
                    "event": "resultado", "submission_id": "sub-1", "status": "sucesso",
                    "reason": "posted_marketplace_item", "click_attempted": True, "item": 1,
                })
                raise RuntimeError("runner crashed on item 2")

        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, asset_dir=ROOT, defer_startup=True)
            try:
                prepared = api._prepare_marketplace_operation({
                    "mode": "marketplace", "quantity": 3, "rotation": "sequential",
                    "items": [
                        {"titulo": "A", "preco": "1", "condicao": "good", "categoria": "C",
                         "descricao": "D", "disponibilidade": "Anunciar como item único",
                         "localizacao": "São Paulo, SP", "fotos": []},
                        {"titulo": "B", "preco": "2", "condicao": "good", "categoria": "C",
                         "descricao": "D", "disponibilidade": "Anunciar como item único",
                         "localizacao": "São Paulo, SP", "fotos": []},
                        {"titulo": "C", "preco": "3", "condicao": "good", "categoria": "C",
                         "descricao": "D", "disponibilidade": "Anunciar como item único",
                         "localizacao": "São Paulo, SP", "fotos": []},
                    ],
                })
                api._marketplace_operation = {
                    "running": True, "message": "", "error": None, "results": [],
                    "mode": "marketplace", "operation_id": prepared["operation_id"],
                }
                api._marketplace_done_items = set()

                class FakeBrowser:
                    def call(self, callback):
                        return callback(service)

                service = FakeService()
                with patch("macrodiv.desktop.MarketplaceFlowRunner", ExplodingRunner), \
                        patch.object(api, "_ensure_browser", return_value=FakeBrowser()):
                    api._marketplace_worker(prepared, threading.Event())
                results = api._marketplace_operation["results"]
                self.assertEqual(results[0]["reason"], "posted_marketplace_item")
                pending = [row for row in results if row["reason"] == "item_pending_retry"]
                self.assertEqual(len(pending), 2)
                self.assertTrue(all(row["status"] == "retentativa_pendente" for row in pending))
                self.assertTrue(all(row["click_attempted"] is False for row in pending))
                log = Path(api.logs.jsonl_path).read_text(encoding="utf-8")
                self.assertIn('"reason": "runner_exception"', log)
                self.assertIn('"reason": "item_pending_retry"', log)
                self.assertIn('"status": "incerto"', log)
            finally:
                api.close()


    def test_price_field_is_filled_without_remasking_and_confirmed(self):
        class PriceInput:
            def __init__(self, value=""):
                self.value = value

            def count(self):
                return 1

            def nth(self, _index):
                return self

            @property
            def first(self):
                return self

            def is_visible(self):
                return True

            def click(self, **_kwargs):
                return None

            def fill(self, value):
                self.value = value

            def type(self, value, delay=0):
                self.value = value

            def input_value(self):
                return self.value

            def inner_text(self):
                return self.value

        class Scope:
            def __init__(self, field):
                self.field = field

            def get_by_label(self, label, **_kwargs):
                return self.field if label == "Preço" else EmptyLocator()

            def locator(self, _selector):
                return EmptyLocator()

        field = PriceInput()
        scope = Scope(field)
        self.assertTrue(self.runner._fill_price(scope, "32"))
        self.assertEqual(field.value, "32")
        self.assertTrue(self.runner._fill_price(scope, "1.234,56"))
        self.assertEqual(field.value, "1234,56")
        # A distorted value never passes the read-back validation.
        self.assertFalse(self.runner._fill_price(scope, "3,2000"))
        # A field that changes the number is rejected instead of advancing.
        field.value = "3,2000"
        self.assertFalse(self.runner._verify_price(scope, "32") is True)

    def test_combobox_matches_accented_and_dashed_labels_and_checks_trigger(self):
        class Option:
            def __init__(self, text):
                self.text = text
                self.clicks = 0

            def count(self):
                return 1

            def nth(self, _index):
                return self

            @property
            def first(self):
                return self

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def wait_for(self, **_kwargs):
                return None

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                self.clicks += 1
                trigger.text = self.text

        class Trigger:
            def __init__(self):
                self.text = "Condição"
                self.clicks = 0

            def count(self):
                return 1

            def nth(self, _index):
                return self

            @property
            def first(self):
                return self

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def wait_for(self, **_kwargs):
                return None

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                self.clicks += 1

        class Options:
            def __init__(self, items):
                self.items = items

            def count(self):
                return len(self.items)

            def nth(self, index):
                return self.items[index]

        trigger = Trigger()
        options = [Option("Usado — estado de novo"), Option("Novo")]
        page = type("Page", (), {})()
        page.locator = lambda _selector: Options(options)
        page.mouse = type("Mouse", (), {"click": lambda self, *_a: None})()

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

            def get_by_label(self, *_args, **_kwargs):
                return EmptyLocator()

        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._select_combobox_option(page, Scope(), ("Condição",), "Usado - estado de novo"))
        self.assertEqual(trigger.text, "Usado — estado de novo")

    def test_location_expands_details_when_field_is_hidden(self):
        class Field:
            def __init__(self):
                self.visible = False
                self.typed = []
                self.value = ""

            def count(self):
                return 1

            def nth(self, _index):
                return self

            @property
            def first(self):
                return self

            def is_visible(self):
                return self.visible

            def click(self, **_kwargs):
                return None

            def fill(self, value):
                self.value = value

            def type(self, value, delay=0):
                self.typed.append(value)
                self.value = value

            def input_value(self):
                return self.value

        class Option:
            def __init__(self):
                self.clicks = 0

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def wait_for(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                self.clicks += 1

        field = Field()
        option = Option()
        page = type("Page", (), {})()
        page.locator = lambda _selector: type("Opts", (), {"count": lambda self: 1, "nth": lambda self, _i: option})()
        page.keyboard = type("Keyboard", (), {"press": lambda self, _k: (_ for _ in ()).throw(AssertionError("Escape"))})()

        class Scope:
            def __init__(self, field):
                self.field = field
                self.expanded = 0

            def get_by_label(self, *_args, **_kwargs):
                return self.field

            def locator(self, selector):
                if "Mais detalhes" in str(selector):
                    return type("Btn", (), {
                        "count": lambda self: 1, "nth": lambda self, _i: self, "first": self,
                        "is_visible": lambda self: True, "is_enabled": lambda self: True,
                        "wait_for": lambda self, **_k: None,
                        "click": lambda self, **_k: setattr(self.scope, "expanded", self.scope.expanded + 1) or setattr(self.scope.field, "visible", True),
                    })()
                return EmptyLocator()

        scope = Scope(field)
        scope_locator = scope.locator
        def locator(selector):
            result = scope_locator(selector)
            try:
                result.scope = scope
            except Exception:
                pass
            return result
        scope.locator = locator
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        self.assertTrue(runner._fill_location_autocomplete(page, scope, "São Paulo, SP"))
        self.assertEqual(scope.expanded, 1)
        self.assertEqual(option.clicks, 1)


    def test_category_and_condition_fill_in_dom_order_before_location(self):
        class Trigger:
            def __init__(self, label, y):
                self.label = label
                self.y = y
                self.text = label

            def count(self):
                return 1

            def nth(self, _index):
                return self

            @property
            def first(self):
                return self

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def wait_for(self, **_kwargs):
                return None

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                return None

            def bounding_box(self):
                return {"x": 0, "y": self.y, "width": 100, "height": 20}

        class Scope:
            def __init__(self, triggers):
                self.triggers = triggers

            def locator(self, selector):
                for label, trigger in self.triggers.items():
                    if label in str(selector):
                        return trigger
                return EmptyLocator()

            def get_by_label(self, *_args, **_kwargs):
                return EmptyLocator()

        condition = Trigger("Condição", 300)
        category = Trigger("Categoria", 200)
        scope = Scope({"Categoria": category, "Condição": condition})
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        order = runner._order_choice_fields(scope, [
            ("cat", ("Categoria", "Category"), "Diversos"),
            ("cond", ("Condição", "Estado", "Condition"), "Novo"),
        ])
        self.assertEqual([entry[0] for entry in order], ["cat", "cond"])
        # With the condition above the category, that order is respected.
        condition.y, category.y = 150, 300
        order = runner._order_choice_fields(scope, [
            ("cat", ("Categoria", "Category"), "Diversos"),
            ("cond", ("Condição", "Estado", "Condition"), "Novo"),
        ])
        self.assertEqual([entry[0] for entry in order], ["cond", "cat"])


    def test_reactive_polling_exits_early_and_respects_the_cap(self):
        class Clock:
            def __init__(self):
                self.value = 0.0

            def monotonic(self):
                return self.value

            def sleep(self, seconds):
                self.value += seconds

        clock = Clock()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=clock.sleep, clock=clock.monotonic)
        calls = []

        def ready_on_third():
            calls.append(clock.value)
            return "ok" if len(calls) >= 3 else None

        self.assertEqual(runner._poll_until(ready_on_third, 3.0, 0.3), "ok")
        self.assertLess(clock.value, 3.0)
        # A condition that never becomes true stops at the 3 s cap.
        clock.value = 0.0
        self.assertIsNone(runner._poll_until(lambda: None, 3.0, 0.3))
        self.assertAlmostEqual(clock.value, 3.0, delta=0.4)

    def test_strategy_is_promoted_and_saved_after_success(self):
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        self.assertEqual(runner.load_default_strategy(), "combobox_direct")
        runner._promote_strategy("scroll_retry")
        self.assertEqual(runner.load_default_strategy(), "scroll_retry")
        saved = (Path(self.temporary.name) / "marketplace_strategy.json").read_text(encoding="utf-8")
        self.assertIn('"default": "scroll_retry"', saved)
        runner.reset_default_strategy()
        self.assertEqual(runner.load_default_strategy(), "combobox_direct")

    def test_group_stall_diagnosis_reports_the_exact_reason(self):
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)

        class BlankPage:
            url = "https://www.facebook.com/groups/123/"

            def is_closed(self):
                return False

            def locator(self, _selector):
                return EmptyLocator()

            def inner_text(self, _selector):
                return ""

        page = BlankPage()
        # Page blocked (about:blank) or no active item dialog -> scope mismatch.
        blank = type("Blank", (), {"url": "about:blank", "is_closed": lambda self: False})()
        self.assertEqual(runner._diagnose_group_stall(blank, BlankPage(), {}, self.item()), "dialog_scope_mismatch")
        self.assertEqual(runner._diagnose_group_stall(page, BlankPage(), {}, self.item()), "dialog_scope_mismatch")

    def test_direct_trigger_click_uses_native_then_forced_only_on_failure(self):
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        calls = []

        class Page:
            def __init__(self):
                self.front = 0

            def bring_to_front(self):
                self.front += 1

        class Trigger:
            def __init__(self, fail_native):
                self.fail_native = fail_native
                self.scrolled = 0
                self.clicks = []

            def scroll_into_view_if_needed(self, **_kwargs):
                self.scrolled += 1

            def click(self, **kwargs):
                self.clicks.append(bool(kwargs.get("force")))
                calls.append(kwargs)
                if self.fail_native and not kwargs.get("force"):
                    raise RuntimeError("covered by overlay")

        page = Page()
        native = Trigger(fail_native=False)
        self.assertTrue(runner._direct_click_trigger(page, native))
        self.assertEqual(native.scrolled, 1)
        self.assertEqual(native.clicks, [False])
        self.assertEqual(page.front, 1)

        # Overlay covering the trigger: native click fails, forced click lands.
        forced = Trigger(fail_native=True)
        self.assertTrue(runner._direct_click_trigger(page, forced))
        self.assertEqual(forced.clicks, [False, True])

    def test_marketplace_choice_clicks_the_trigger_and_confirms_the_value(self):
        class Clock:
            def __init__(self):
                self.value = 0.0

            def monotonic(self):
                return self.value

            def sleep(self, seconds):
                self.value += seconds

        class Trigger:
            def __init__(self):
                self.text = "Categoria"
                self.clicks = 0

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                self.clicks += 1

            def inner_text(self):
                return self.text

        class Option:
            def __init__(self, text, trigger):
                self.text = text
                self.trigger = trigger
                self.clicks = 0

            def is_visible(self):
                return True

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                self.clicks += 1
                self.trigger.text = self.text

        class Options:
            def __init__(self, items):
                self.items = items

            def count(self):
                return len(self.items)

            def nth(self, index):
                return self.items[index]

        trigger = Trigger()
        option = Option("Diversos", trigger)
        page = type("Page", (), {})()
        page.locator = lambda _selector: Options([option])
        page.mouse = type("Mouse", (), {"click": lambda self, *_a: None})()
        page.bring_to_front = lambda: None

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        clock = Clock()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=clock.sleep, clock=clock.monotonic)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._marketplace_select_choice(page, Scope(), ("Categoria",), "Diversos"))
        self.assertEqual(trigger.clicks, 1)
        self.assertEqual(option.clicks, 1)
        self.assertEqual(trigger.text, "Diversos")
        # Early exit: the reactive polling does not burn the whole 3 s cap.
        self.assertLess(clock.value, 3.0)


    def test_keyboard_fallback_confirms_condition_and_logs_the_variant(self):
        class Clock:
            def __init__(self):
                self.value = 0.0

            def monotonic(self):
                return self.value

            def sleep(self, seconds):
                self.value += seconds

        class Trigger:
            def __init__(self):
                self.text = "Condição"
                self.clicks = 0

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                self.clicks += 1

            def inner_text(self):
                return self.text

        class Keyboard:
            def __init__(self, trigger):
                self.trigger = trigger
                self.pressed = []

            def press(self, key):
                self.pressed.append(key)
                if key == "Enter":
                    self.trigger.text = "Usado - boas condicoes"

        trigger = Trigger()
        keyboard = Keyboard(trigger)
        page = type("Page", (), {})()
        # No role=option anywhere: the listbox never renders ARIA options.
        page.locator = lambda _selector: type("Empty", (), {
            "count": lambda self: 0, "nth": lambda self, _i: self,
            "first": property(lambda self: self), "is_visible": lambda self: False,
        })()
        page.keyboard = keyboard
        page.bring_to_front = lambda: None
        page.mouse = type("Mouse", (), {"click": lambda self, *_a: None})()

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        clock = Clock()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=clock.sleep, clock=clock.monotonic)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._marketplace_select_choice(
            page, Scope(), ("Condição",), "Usado — boas condições",
        ))
        self.assertIn("ArrowDown", keyboard.pressed)
        self.assertIn("Enter", keyboard.pressed)
        self.assertNotIn("Escape", keyboard.pressed)
        self.assertEqual(trigger.text, "Usado - boas condicoes")
        # The reactive polling stops at the 3 s cap before the fallback runs.
        self.assertGreaterEqual(clock.value, 3.0)
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        self.assertIn('"event": "campo"', log)
        self.assertIn('"reason": "condicao_keyboard_fallback"', log)
        self.assertIn('"variante": "keyboard_fallback"', log)
        self.assertIn('"campo": "condicao"', log)
        txt = (Path(self.temporary.name) / "envios.txt").read_text(encoding="utf-8")
        self.assertIn("reason=condicao_keyboard_fallback", txt)

    def test_role_option_confirmation_is_logged_for_categoria(self):
        class Trigger:
            def __init__(self):
                self.text = "Categoria"

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                return None

            def inner_text(self):
                return self.text

        class Option:
            def __init__(self, text, trigger):
                self.text = text
                self.trigger = trigger

            def is_visible(self):
                return True

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                self.trigger.text = self.text

        class Options:
            def __init__(self, items):
                self.items = items

            def count(self):
                return len(self.items)

            def nth(self, index):
                return self.items[index]

        trigger = Trigger()
        option = Option("Diversos", trigger)
        page = type("Page", (), {})()
        page.locator = lambda _selector: Options([option])
        page.bring_to_front = lambda: None
        page.mouse = type("Mouse", (), {"click": lambda self, *_a: None})()

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._marketplace_select_choice(page, Scope(), ("Categoria",), "Diversos"))
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        self.assertIn('"reason": "categoria_role_option"', log)
        self.assertIn('"variante": "role_option"', log)
        self.assertIn('"campo": "categoria"', log)

    def test_label_triggers_are_accepted_alternatives_for_categoria_and_condicao(self):
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        selectors = runner._choice_trigger_selectors(("Categoria",))
        self.assertIn('label:has-text("Categoria")', selectors)
        self.assertIn('label[aria-label*="Categoria" i]', selectors)
        self.assertNotIn("Escape", " ".join(selectors))
        selectors = runner._choice_trigger_selectors(("Condição", "Estado", "Condition"))
        self.assertIn('label:has-text("Condição")', selectors)
        self.assertIn('label[aria-label*="Condição" i]', selectors)

    def test_condition_positional_map_matches_the_facebook_order(self):
        from macrodiv.marketplace_flows import _condition_position
        self.assertEqual(_condition_position("Novo"), 1)
        self.assertEqual(_condition_position("Usado - estado de novo"), 2)
        self.assertEqual(_condition_position("Usado - em boas condições"), 3)
        self.assertEqual(_condition_position("Usado - em condições razoáveis"), 4)
        # Codes and Unicode dashes resolve to the same positions.
        self.assertEqual(_condition_position("new"), 1)
        self.assertEqual(_condition_position("good"), 3)
        self.assertEqual(_condition_position("Usado — em condições razoáveis"), 4)

    def test_category_scrolls_the_listbox_until_the_name_is_found(self):
        class Clock:
            def __init__(self):
                self.value = 0.0

            def monotonic(self):
                return self.value

            def sleep(self, seconds):
                self.value += seconds

        class Trigger:
            def __init__(self):
                self.text = "Categoria"

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                return None

            def inner_text(self):
                return self.text

        class Window:
            """Virtualised listbox: scroll reveals Diversos after two steps."""

            def __init__(self, trigger):
                self.trigger = trigger
                self.steps = 0
                self.clicks = []

            def options(self):
                if self.steps >= 2:
                    return ["Roupas", "Diversos"]
                return ["Ferramentas", "Imóveis"]

            def click_option(self, text):
                self.clicks.append(text)
                self.trigger.text = text

        trigger = Trigger()
        window = Window(trigger)

        class Option:
            def __init__(self, text, window):
                self.text = text
                self.window = window

            def is_visible(self):
                return True

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                self.window.click_option(self.text)

        class Options:
            def __init__(self, window):
                self.window = window

            def count(self):
                return len(self.window.options())

            def nth(self, index):
                return Option(self.window.options()[index], self.window)

        class Page:
            def __init__(self, window):
                self.window = window
                self.mouse = type("Mouse", (), {"click": lambda self, *_a: None})()

            def locator(self, _selector):
                return Options(self.window)

            def evaluate(self, script, arg=None):
                # Only the listbox scroll script reaches this fake.
                if "scrollTop" in str(script):
                    self.window.steps += 1
                    return True
                return None

            def bring_to_front(self):
                return None

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        page = Page(window)
        clock = Clock()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=clock.sleep, clock=clock.monotonic)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._marketplace_select_choice(page, Scope(), ("Categoria",), "Diversos"))
        self.assertGreaterEqual(window.steps, 2)
        self.assertEqual(trigger.text, "Diversos")
        self.assertEqual(window.clicks[-1], "Diversos")
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        self.assertIn('"reason": "categoria_role_option"', log)

    def test_condition_uses_the_positional_fallback_when_the_list_is_virtualised(self):
        class Trigger:
            def __init__(self):
                self.text = "Condição"

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

            def click(self, **_kwargs):
                return None

            def inner_text(self):
                return self.text

        class Option:
            def __init__(self, text, trigger):
                self.text = text
                self.trigger = trigger
                self.clicks = 0

            def is_visible(self):
                return True

            def inner_text(self):
                return self.text

            def click(self, **_kwargs):
                self.clicks += 1
                self.trigger.text = self.text

        class Options:
            def __init__(self, items):
                self.items = items

            def count(self):
                return len(self.items)

            def nth(self, index):
                return self.items[index]

        trigger = Trigger()
        # Virtualised window: only options 3 and 4 are mounted, without their
        # labels matching the wanted text, so the positional map decides.
        options = [Option("opcao-3", trigger), Option("opcao-4", trigger)]
        page = type("Page", (), {})()
        page.locator = lambda _selector: Options(options)
        page.evaluate = lambda *_args, **_kwargs: None
        page.bring_to_front = lambda: None
        page.mouse = type("Mouse", (), {"click": lambda self, *_a: None})()

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._first_visible = lambda _scope, _selectors: trigger
        # "Usado - em boas condições" is position 3: with two mounted options
        # the positional map picks the proportional slot instead of guessing.
        self.assertTrue(runner._marketplace_select_choice(
            page, Scope(), ("Condição",), "Usado - em boas condições",
        ))
        self.assertEqual(options[1].clicks, 1)
        self.assertEqual(trigger.text, "opcao-4")

    def test_description_is_optional_and_never_blocks_the_form(self):
        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

            def inner_text(self, _selector):
                return ""

        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._photo_upload_target = lambda _scope, _page=None: type("File", (), {
            "count": lambda self: 1,
            "set_input_files": lambda self, paths: None,
        })()
        runner._wait_until = lambda *_args, **_kwargs: True
        runner._fill_scope_text = lambda _scope, labels, value: str(value or "").strip() != "" and ("Descrição" not in labels)
        runner._fill_price = lambda _scope, value: True
        runner._select_combobox_option = lambda _page, _scope, _labels, _value: True
        runner._fill_location_autocomplete = lambda *_args: True
        item = ItemAnuncio(
            titulo="Item", preco="32", condicao="Novo", categoria="Diversos",
            descricao="", disponibilidade="Anunciar como item único",
            localizacao="São Paulo, SP", fotos=["1.PNG"],
        )
        checks = runner._fill_item_fields(object(), Scope(), item)
        self.assertTrue(checks["desc_ok"])
        self.assertEqual(runner._missing_fields(checks, item, "marketplace"), [])
        self.assertEqual(runner._missing_fields(checks, item, "sale"), [])
        # And the description is not even attempted when empty.
        self.assertNotIn("descricao", runner._completed())

    def test_photos_are_validated_in_the_dom_before_typing(self):
        class FileInput:
            def __init__(self):
                self.paths = None
                self.calls = 0

            def count(self):
                return 1

            @property
            def first(self):
                return self

            def set_input_files(self, paths):
                self.paths = list(paths)
                self.calls += 1

        class Scope:
            def __init__(self, counter):
                self.counter = counter

            def locator(self, _selector):
                return EmptyLocator()

            def inner_text(self, _selector):
                return f"Fotos · {self.counter}/42"

        class Page:
            url = "https://www.facebook.com/marketplace/create/item/"

            def locator(self, _selector):
                return EmptyLocator()

        file_input = FileInput()

        class Runner(MarketplaceFlowRunner):
            def _photo_upload_target(self, scope, page=None):
                return file_input

            def _photo_counter_value(self, scope):
                return 0 if file_input.calls == 0 else 1

            def _first_visible(self, scope, selectors):
                return None

        runner = Runner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        item = ItemAnuncio(titulo="Item", preco="32", condicao="Novo", categoria="Diversos",
                           localizacao="SP", fotos=["1.PNG"])
        uploaded, counter_ok, reason = runner._upload_photos(Page(), Scope(0), item)
        self.assertTrue(uploaded)
        self.assertTrue(counter_ok)
        self.assertIsNone(reason)
        self.assertEqual(file_input.calls, 1)

        # A stalled counter is reported with the exact reason instead of
        # advancing with 0/N.
        class Stalled(Runner):
            def _photo_counter_value(self, scope):
                return 0

        stalled = Stalled(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        uploaded, counter_ok, reason = stalled._upload_photos(Page(), Scope(0), item)
        self.assertTrue(uploaded)
        self.assertFalse(counter_ok)
        self.assertEqual(reason, "photo_counter_stalled")

    def test_category_uses_the_validated_mouse_click_strategy(self):
        """Evidence path: label[role=combobox] + left column scroll + mouse click."""

        class Mouse:
            def __init__(self, trigger):
                self.trigger = trigger
                self.moves = []
                self.clicks = []

            def move(self, x, y):
                self.moves.append((x, y))

            def click(self, x, y):
                self.clicks.append((x, y))

            def wheel(self, x, y):
                return None

        class Trigger:
            text = "Categoria"

            # The trigger only changes when the real mouse click lands on the
            # option coordinates (as the evidence showed).
            def __init__(self, mouse):
                self.mouse = mouse

            def inner_text(self):
                return self.text

            def is_visible(self):
                return True

            def click(self, **_kwargs):
                return None

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

        class Page:
            def __init__(self, trigger):
                self.trigger = trigger
                self.mouse = Mouse(trigger)
                self.opened = 0
                self.scrolled = 0

            def evaluate(self, script, arg=None):
                text = str(script)
                if "const [aliases, scrollStep]" in text:
                    if not self.opened:
                        return {"found": False, "atEnd": True}
                    return {"found": True, "text": "Diversos", "x": 150, "y": 260}
                if "const [labels, offset]" in text:
                    if isinstance(arg, list) and arg and arg[1] == 160:
                        self.opened += 1
                        self.scrolled += 1
                    return {"ok": True, "text": self.trigger.text, "x": 100, "y": 200,
                            "left": 90, "top": 190, "width": 20, "height": 20}
                return None

            def bring_to_front(self):
                return None

        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        # A real mouse click at the option coordinates applies "Categoria\nDiversos".
        trigger = Trigger(None)
        page = Page(trigger)
        trigger.mouse = page.mouse

        original_click = page.mouse.click

        def mouse_click(x, y):
            original_click(x, y)
            if (x, y) == (150.0, 260.0):
                trigger.text = "Categoria\nDiversos"

        page.mouse.click = mouse_click

        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._marketplace_select_choice(page, Scope(), ("Categoria",), "Diversos"))
        self.assertEqual(trigger.text, "Categoria\nDiversos")
        self.assertIn((150.0, 260.0), page.mouse.clicks)
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        self.assertIn('"reason": "categoria_click_mouse_click"', log)
        self.assertIn('"variante": "click_mouse_click"', log)

    def test_category_is_skipped_in_the_group_modal_when_it_fails(self):
        """Group Item: Categoria is optional; a failure never blocks the form."""
        class Scope:
            def locator(self, _selector):
                return EmptyLocator()

        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._photo_upload_target = lambda _scope, _page=None: type("File", (), {
            "count": lambda self: 1,
            "set_input_files": lambda self, paths: None,
        })()
        runner._wait_until = lambda *_args, **_kwargs: True
        runner._validated_category_select = lambda *_args, **_kwargs: False
        runner._fill_scope_text = lambda _scope, labels, value: "Título" in labels or "Title" in labels
        runner._fill_price = lambda _scope, value: True
        runner._select_combobox_option = lambda _page, _scope, labels, value: "Condição" in labels
        runner._fill_location_autocomplete = lambda *_args: True
        item = ItemAnuncio(
            titulo="Item", preco="32", condicao="Novo", categoria="Diversos",
            descricao="", disponibilidade="", localizacao="São Paulo, SP", fotos=["1.PNG"],
        )
        checks = runner._fill_item_fields(object(), Scope(), item, options={"category_required": False})
        # Categoria is unavailable in this modal: it is reported as not
        # applicable (True) and the remaining required fields still pass.
        self.assertTrue(checks["cat_ok"])
        self.assertTrue(checks["titulo_ok"] and checks["preco_ok"] and checks["cond_ok"] and checks["fotos_ok"])
        self.assertEqual(runner._missing_fields(checks, item, "sale"), [])
        log_path = Path(self.temporary.name) / "envios.jsonl"
        if log_path.exists():
            self.assertIn('"reason": "categoria_optional_skipped"', log_path.read_text(encoding="utf-8"))

    def test_category_saves_the_winning_strategy_and_skips_clipped_rows(self):
        class Mouse:
            def __init__(self):
                self.events = []

            def move(self, x, y):
                self.events.append(("move", round(x), round(y)))

            def click(self, x, y):
                self.events.append(("click", round(x), round(y)))

            def wheel(self, x, y):
                self.events.append(("wheel", x, y))

        class Trigger:
            def __init__(self):
                self.text = "Categoria\nFerramentas"

            def inner_text(self):
                return self.text

            def is_visible(self):
                return True

            def click(self, **_kwargs):
                return None

            def scroll_into_view_if_needed(self, **_kwargs):
                return None

        trigger = Trigger()

        class Page:
            def __init__(self):
                self.mouse = Mouse()
                self.opened = 0
                self.probes = 0

            def evaluate(self, script, arg=None):
                text = str(script)
                if "const [aliases, scrollStep] = args;" in text:
                    step = arg[1] if isinstance(arg, list) else 0
                    if step == 0:
                        self.probes += 1
                        # Residual listbox open on the first probe.
                        return {"found": False, "menu": {"x": 260, "y": 240}}
                    if not self.opened:
                        return {"found": False, "menu": None}
                    # A clipped row at the popover edge was ignored by the JS;
                    # only the fully visible row reports found.
                    return {"found": True, "text": "Diversos", "x": 260, "y": 536}
                if "const [labels, offset]" in text:
                    if isinstance(arg, list) and arg and arg[1] == 160:
                        self.opened += 1
                    return {"ok": True, "text": trigger.text, "x": 180, "y": 317.2}
                return None

            def bring_to_front(self):
                return None

        class Scope:
            def locator(self, selector):
                return EmptyLocator()

        page = Page()
        original_click = page.mouse.click

        def click(x, y):
            original_click(x, y)
            if (x, y) == (260.0, 536.0):
                trigger.text = "Categoria\nDiversos"

        page.mouse.click = click
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._first_visible = lambda _scope, _selectors: trigger
        self.assertTrue(runner._validated_category_select(page, Scope(), ("Categoria",), "Diversos"))
        saved = (Path(self.temporary.name) / "marketplace_strategy.json").read_text(encoding="utf-8")
        self.assertIn('"categoria": "real_container_scroll"', saved)
        self.assertEqual(runner.load_default_category_strategy(), "real_container_scroll")
        # The winning strategy is saved, so the next run starts with it.
        runner2 = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        self.assertEqual(runner2.load_default_category_strategy(), "real_container_scroll")
        # A residual listbox is closed with a neutral click before reopening.
        self.assertEqual(page.mouse.events[0], ("click", 5, 5))
        self.assertIn(("click", 260, 536), page.mouse.events)

    def test_group_sale_closes_each_group_tab_before_the_next_group(self):
        class CloseableGroupPage(UnsupportedGroupPage):
            def __init__(self):
                super().__init__()
                self.closed = False

            def is_closed(self):
                return self.closed

            def close(self):
                self.closed = True

        closed_during_flow = []

        class TrackingContext:
            def __init__(self):
                self.pages = []

        page = CloseableGroupPage()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        original_close = page.close

        def close_and_observe():
            closed_during_flow.append(len(page.calls))
            original_close()

        page.close = close_and_observe
        runner._wait_and_reload_if_needed = lambda *args, **kwargs: True
        urls = ["https://www.facebook.com/groups/111/", "https://www.facebook.com/groups/222/"]
        results = runner.publicar_grupo_venda_item(
            page, urls, [self.item(photos=list(GROUP_SALE_PHOTO_SEQUENCE))], context=TrackingContext(),
        )
        self.assertEqual([result["reason"] for result in results], ["group_sale_unsupported"] * 2)
        # The tab of group 1 is closed right after its result, before group 2
        # starts navigating/opening its own composer.
        self.assertEqual(closed_during_flow, [1])
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        self.assertIn('"reason": "group_tab_closed"', log)

    def test_group_sale_waits_for_the_stable_dom_before_the_chooser(self):
        class WaitPage(UnsupportedGroupPage):
            def wait_for_function(self, *_args, **_kwargs):
                return True

        page = WaitPage()
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner._wait_and_reload_if_needed = lambda *args, **kwargs: True
        modes = []

        def fake_ready(target, mode="group", **kwargs):
            modes.append(mode)
            return target

        with patch("macrodiv.marketplace_flows.wait_for_page_ready", fake_ready):
            runner.publicar_grupo_venda_item(
                page, ["https://www.facebook.com/groups/111/"],
                [self.item(photos=list(GROUP_SALE_PHOTO_SEQUENCE))],
            )
        # Page barrier ("group") runs before the opener look-up, and the sale
        # barrier ("sale") runs in every opener retry round.
        self.assertEqual(modes[0], "group")
        self.assertTrue(all(mode == "sale" for mode in modes[1:]))
        self.assertGreaterEqual(len(modes), 2)
        # Fakes without wait_for_function cannot run the barrier: no crash.
        fake = UnsupportedGroupPage()
        self.assertFalse(callable(getattr(fake, "wait_for_function", None)))
        self.assertTrue(callable(runner._wait_group_surface))

    def test_category_uses_the_persisted_strategy_first(self):
        runner = MarketplaceFlowRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        self.assertEqual(runner.CATEGORY_STRATEGIES[0], "real_container_scroll")
        runner.save_default_category_strategy("forced_coord_click")
        self.assertEqual(runner.load_default_category_strategy(), "forced_coord_click")
        # The other default strategy file content stays untouched.
        saved = (Path(self.temporary.name) / "marketplace_strategy.json").read_text(encoding="utf-8")
        self.assertIn('"categoria": "forced_coord_click"', saved)


if __name__ == "__main__":
    unittest.main()
