import tempfile
import unittest
from pathlib import Path

from macrodiv.marketplace_flows import ItemAnuncio, MarketplaceFlowRunner
from macrodiv.urls import MARKETPLACE_URL


class FakeButton:
    def __init__(self, callback):
        self.callback = callback
        self.clicks = 0

    def wait_for(self, **_kwargs):
        return None

    def is_visible(self):
        return True

    def is_enabled(self):
        return True

    def click(self, **_kwargs):
        self.clicks += 1
        self.callback()


class FakeDialog:
    pass


class ExecutionPage:
    def __init__(self):
        self.url = ""
        self.stage = "group"
        self.goto_calls = []
        self.next_button = FakeButton(self._advance)
        self.post_button = FakeButton(self._post)
        self.opener = FakeButton(self._open)
        self.sale_type = FakeButton(self._select_type)
        self.advance = FakeButton(self._advance_group)
        self.final = FakeButton(self._final_group)
        self.dialog = FakeDialog()

    def goto(self, url, **_kwargs):
        self.url = url
        self.stage = "form" if url == MARKETPLACE_URL else "group"
        self.goto_calls.append(url)

    def inner_text(self, _selector):
        if self.stage == "audience":
            return "Anunciar nos seus grupos"
        return "Grupo de vendas carregado"

    def _advance(self):
        self.stage = "audience"
        self.url = MARKETPLACE_URL + "?step=audience"

    def _post(self):
        self.stage = "done"
        self.url = "https://www.facebook.com/marketplace/you/selling/"

    def _open(self):
        self.stage = "chooser"

    def _select_type(self):
        self.stage = "form"

    def _advance_group(self):
        self.stage = "review"

    def _final_group(self):
        self.stage = "done"
        group = self.url.split("/groups/", 1)[1].split("/", 1)[0]
        self.url = f"https://www.facebook.com/groups/{group}/posts/123/"


class ExecutionRunner(MarketplaceFlowRunner):
    def _wait_and_reload_if_needed(self, *args, **kwargs):
        return True

    def _fill_item_fields(self, _page, _scope, _item, **_kwargs):
        return {name: True for name in (
            "fotos_ok", "titulo_ok", "preco_ok", "cat_ok", "cond_ok", "desc_ok",
            "disp_ok", "loc_ok", "public_ok", "pickup_ok", "delivery_ok",
        )}

    def _first_visible(self, _scope, selectors):
        joined = " ".join(selectors)
        page = self.page
        marketplace = "/marketplace/" in page.url
        if "Avançar" in joined and ((marketplace and page.stage in {"form", "audience"}) or (not marketplace and page.stage == "form")):
            return page.next_button if marketplace else page.advance
        if any(label in joined for label in ("Postar", "Publicar")) and ((marketplace and page.stage == "audience") or (not marketplace and page.stage == "review")):
            return page.post_button if marketplace else page.final
        if "Vender algo" in joined and page.stage == "group":
            return page.opener
        if "Item para venda" in joined and page.stage == "chooser":
            return page.sale_type
        return None

    def _visible_dialog(self, page, contains=None):
        return page.dialog if page.stage not in {"group", "done"} else None

    def _page_text(self, page):
        return page.inner_text("body")

    def _dismiss_boost_popup_if_present(self, _page):
        return False


class MarketplaceExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.runner = ExecutionRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        self.page = ExecutionPage()
        self.runner.page = self.page
        self.item = ItemAnuncio(
            titulo="Item", preco="10,00", condicao="Novo", categoria="Diversos",
            descricao="Detalhes", localizacao="São Paulo, SP", fotos=["1.PNG"],
        )

    def test_marketplace_batch_reaches_audience_and_posts_once(self):
        results = self.runner.publicar_marketplace_item_lote(self.page, [self.item], quantidade=1)
        self.assertEqual(results[0]["status"], "sucesso")
        self.assertEqual(results[0]["reason"], "posted_marketplace_item")
        self.assertEqual(self.page.next_button.clicks, 1)
        self.assertEqual(self.page.post_button.clicks, 1)
        self.assertEqual(self.page.goto_calls, [MARKETPLACE_URL])
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        for step in ("upload_ok", "campos_ok", "local_ok", "avancar_ok", "publicado_ok"):
            self.assertIn(f'"reason": "{step}"', log)

    def test_batch_interval_is_applied_between_ads(self):
        slept = []
        runner = ExecutionRunner(
            log_dir=self.temporary.name,
            sleep=lambda seconds: slept.append(seconds),
        )
        runner.page = self.page
        results = runner.publicar_marketplace_item_lote(
            self.page, [self.item, self.item], quantidade=2,
            interval_min=7, interval_max=7,
        )
        self.assertEqual([result["status"] for result in results], ["sucesso", "sucesso"])
        self.assertGreaterEqual(slept.count(7.0), 1)

    def test_closed_form_tab_is_replaced_before_location_selection(self):
        class Context:
            def __init__(self, closed, live):
                self.pages = [closed, live]

        live = ExecutionPage()
        live.goto(MARKETPLACE_URL)
        live.stage = "form"
        live.url = MARKETPLACE_URL
        closed = ExecutionPage()
        closed.goto(MARKETPLACE_URL)
        closed.stage = "form"
        closed.url = MARKETPLACE_URL
        closed.is_closed = lambda: True
        context = Context(closed, live)
        base_first_visible = ExecutionRunner._first_visible

        def argument_aware(self, scope, selectors):
            page = scope if isinstance(scope, ExecutionPage) else None
            if page is None:
                return base_first_visible(self, scope, selectors)
            joined = " ".join(selectors)
            marketplace = "/marketplace/" in page.url
            if "Avançar" in joined and marketplace and page.stage in {"form", "audience"}:
                return page.next_button
            if any(label in joined for label in ("Postar", "Publicar")) and marketplace and page.stage == "audience":
                return page.post_button
            if "Avançar" in joined and not marketplace and page.stage == "form":
                return page.advance
            if any(label in joined for label in ("Postar", "Publicar")) and not marketplace and page.stage == "review":
                return page.final
            if "Vender algo" in joined and page.stage == "group":
                return page.opener
            if "Item para venda" in joined and page.stage == "chooser":
                return page.sale_type
            return None

        runner = ExecutionRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner.page = closed
        runner._first_visible = argument_aware.__get__(runner, ExecutionRunner)
        results = runner.publicar_marketplace_item_lote(
            closed, [self.item], quantidade=1, context=context,
            interval_min=0, interval_max=0,
        )
        self.assertEqual(results[0]["status"], "sucesso")
        # The runner continues on the live tab and never closes the form tab.
        self.assertEqual(live.post_button.clicks, 1)
        self.assertEqual(closed.post_button.clicks, 0)
        messages = [call for call in closed.goto_calls]
        self.assertTrue(messages)
        log = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        for step in ("upload_ok", "campos_ok", "local_ok", "avancar_ok", "publicado_ok"):
            self.assertIn(f'"reason": "{step}"', log)

    def test_group_sale_selects_item_and_confirms_exact_group_post(self):
        url = "https://www.facebook.com/groups/123/"
        results = self.runner.publicar_grupo_venda_item(self.page, [url], [self.item])
        self.assertEqual(results[0]["status"], "sucesso")
        self.assertEqual(results[0]["reason"], "posted_group_sale_item")
        self.assertEqual(self.page.opener.clicks, 1)
        self.assertEqual(self.page.sale_type.clicks, 1)
        self.assertEqual(self.page.advance.clicks, 1)
        self.assertEqual(self.page.final.clicks, 1)
        self.assertEqual(self.page.url, "https://www.facebook.com/groups/123/posts/123/")

    def test_location_failure_is_logged_and_next_item_continues(self):
        class LocationFailureRunner(ExecutionRunner):
            def _fill_item_fields(self, page, scope, item, **kwargs):
                checks = super()._fill_item_fields(page, scope, item, **kwargs)
                if item.titulo == "Falha":
                    checks["loc_ok"] = False
                    self._location_error = "dropdown de localização atrasado"
                return checks

        runner = LocationFailureRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner.page = self.page
        first = ItemAnuncio(**{**self.item.__dict__, "titulo": "Falha"})
        results = runner.publicar_marketplace_item_lote(self.page, [first, self.item], quantidade=2)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["status"], "falha")
        self.assertEqual(results[0]["reason"], "location_autocomplete_failed")
        self.assertIn("dropdown de localização atrasado", results[0]["error"])
        self.assertEqual(results[1]["status"], "sucesso")
        self.assertEqual(self.page.goto_calls, [MARKETPLACE_URL, MARKETPLACE_URL])
        txt = (Path(self.temporary.name) / "envios.txt").read_text(encoding="utf-8")
        jsonl = (Path(self.temporary.name) / "envios.jsonl").read_text(encoding="utf-8")
        self.assertIn("location_autocomplete_failed", txt)
        self.assertIn("dropdown de localização atrasado", jsonl)

    def test_disabled_final_marketplace_button_is_not_clicked(self):
        self.page.post_button.is_enabled = lambda: False
        results = self.runner.publicar_marketplace_item_lote(self.page, [self.item], quantidade=1)
        self.assertEqual(results[0]["status"], "falha")
        self.assertEqual(results[0]["reason"], "button_disabled")
        self.assertEqual(self.page.post_button.clicks, 0)
        self.assertFalse(results[0]["click_attempted"])

    def test_unconfirmed_final_marketplace_click_is_not_retried(self):
        self.page._post = lambda: None
        # Replace the callback while retaining the click counter.
        self.page.post_button.callback = lambda: None
        self.runner._wait_marketplace_confirmation = lambda *args, **kwargs: False
        results = self.runner.publicar_marketplace_item_lote(self.page, [self.item, self.item], quantidade=2)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "incerto")
        self.assertEqual(self.page.post_button.clicks, 1)
        self.assertEqual(len(self.page.goto_calls), 1)


    def test_advance_waits_until_button_is_enabled_before_clicking(self):
        results = []
        original_enabled = self.runner._is_final_button_enabled

        def enabled_after_three_reads(locator):
            if locator is self.page.next_button:
                results.append(len(results))
                return len(results) >= 3
            return original_enabled(locator)

        self.runner._is_final_button_enabled = staticmethod(enabled_after_three_reads)
        out = self.runner.publicar_marketplace_item_lote(self.page, [self.item], quantidade=1)
        self.assertEqual(out[0]["status"], "sucesso")
        # The grey button was polled before the single successful click.
        self.assertGreaterEqual(len(results), 3)
        self.assertEqual(self.page.next_button.clicks, 1)

    def test_blank_tab_is_replaced_before_filling_marketplace_form(self):
        class Context:
            def __init__(self, blank, live):
                self.pages = [blank, live]
                self.new_pages = 0

            def new_page(self):
                self.new_pages += 1
                return live

        blank = ExecutionPage()
        blank.url = "about:blank"
        blank.stage = "form"
        live = ExecutionPage()
        live.goto(MARKETPLACE_URL)
        live.stage = "form"
        live.url = MARKETPLACE_URL
        live.goto_calls.clear()
        context = Context(blank, live)

        class ScopeAwareRunner(ExecutionRunner):
            def _first_visible(self, scope, selectors):
                # The fake follows the page actually passed by the runner.
                self.page = scope if isinstance(scope, ExecutionPage) else self.page
                return super()._first_visible(scope, selectors)

            def _page_text(self, page):
                return page.inner_text("body")

        runner = ScopeAwareRunner(log_dir=self.temporary.name, sleep=lambda _seconds: None)
        runner.page = blank
        results = runner.publicar_marketplace_item_lote(
            blank, [self.item], quantidade=1, context=context,
            interval_min=0, interval_max=0,
        )
        self.assertEqual(results[0]["status"], "sucesso")
        self.assertEqual(live.post_button.clicks, 1)
        self.assertEqual(blank.post_button.clicks, 0)
        self.assertEqual(live.goto_calls, [MARKETPLACE_URL])

    def test_about_blank_tab_is_not_treated_as_live(self):
        blank = ExecutionPage()
        blank.url = "about:blank"
        self.assertTrue(self.runner._page_blocked(blank))
        self.runner.page = blank
        self.runner._fill_item_fields = lambda page, scope, item, **_kwargs: {
            name: True for name in (
                "fotos_ok", "titulo_ok", "preco_ok", "cat_ok", "cond_ok", "desc_ok",
                "disp_ok", "loc_ok", "public_ok", "pickup_ok", "delivery_ok",
            )
        }
        results = self.runner.publicar_marketplace_item_lote(blank, [self.item], quantidade=1)
        self.assertEqual(results[0]["status"], "sucesso")
        self.assertEqual(blank.next_button.clicks, 1)


if __name__ == "__main__":
    unittest.main()
