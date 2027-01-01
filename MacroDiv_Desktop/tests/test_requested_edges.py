import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from macrodiv.browser import BrowserService
from macrodiv.cookies import normalize_cookies, playwright_cookies
from macrodiv.desktop import DesktopAPI
from macrodiv.groups import GroupManager
from macrodiv.queue import QueueManager
from macrodiv.presets import parse_message_bundle, unique_id
from macrodiv.storage import AppPaths, LocalRepository
from macrodiv.urls import MARKETPLACE_URL, group_search_url


class FakePage:
    def __init__(self, url='about:blank', fail_first=False):
        self.url = url
        self.fail_first = fail_first
        self.calls = []
        self.closed = False

    def is_closed(self):
        return self.closed

    def title(self):
        return 'Not Found' if '/not-found' in self.url else 'Facebook'

    def goto(self, url, **kwargs):
        self.calls.append(url)
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError('navigation failed')
        self.url = url
        return SimpleNamespace(status=200)


class FakeContext:
    def __init__(self, page):
        self.page = page
        self.pages = []

    def new_page(self):
        self.pages.append(self.page)
        return self.page


class SuccessfulPublisher:
    def __init__(self):
        self.calls = []

    def publish(self, browser, item, cancel_event=None):
        self.calls.append(item['submission_id'])
        return {
            'status': 'sucesso', 'attempted': True, 'click_attempted': True, 'click_known': True,
            'baseline': {'complete': True}, 'evidence': {'kind': 'own_post'},
        }


class RequestedEdgeTests(unittest.TestCase):
    def test_cookie_raw_aliases_domain_and_metadata(self):
        raw = [{
            'name': 'a', 'value': 'b', 'domain': 'sub.example.com', 'path': '/',
            'sameSite': 'no-restriction', 'session': True, 'expirationDate': 'not-a-date',
            'firstPartyDomain': '.example.com', 'sourceScheme': 'Secure',
        }]
        cookies = normalize_cookies(raw)
        self.assertEqual(cookies[0]['domain'], 'sub.example.com')
        self.assertEqual(cookies[0]['sameSite'], 'None')
        self.assertEqual(cookies[0]['firstPartyDomain'], '.example.com')
        self.assertTrue(cookies[0]['session'])
        injected = playwright_cookies(cookies)[0]
        self.assertNotIn('firstPartyDomain', injected)
        self.assertNotIn('sourceScheme', injected)
        self.assertNotIn('expires', injected)

    def test_legacy_video_reference_infers_kind_and_rejects_nonfinite_expiry(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            saved = api.save_media('data:video/mp4;base64,' + base64.b64encode(b'video').decode(), 'video.mp4')
            self.assertTrue(saved['ok'], saved)
            portable = api.media.portable_media({'id': saved['media']['id'], 'type': 'video/mp4'})
            self.assertEqual(portable['kind'], 'video')
            self.assertTrue(portable['dataUrl'].startswith('data:video/mp4;base64,'))
            with self.assertRaises(ValueError):
                normalize_cookies([{'domain': 'facebook.com', 'name': 'a', 'value': 'b', 'expires': 'NaN'}])
            api.close()

    def test_legacy_variation_message_is_accepted_by_enqueue(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            from macrodiv.licensing import LicenseManager
            api.license = LicenseManager(
                Path(directory) / "license", validator=lambda *_a, **_k: None
            )
            self.assertTrue(api.activate_license("MCR-M1-TESTE-CHAVE-LOCAL").get("valid"))
            result = api.enqueue({
                'group_urls': ['https://www.facebook.com/groups/123/'],
                'variations': [{'message': 'Mensagem legada'}],
            })
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['queue']['items'][0]['message'], 'Mensagem legada')
            api.close()

    def test_group_url_preserves_encoded_delimiters(self):
        url = group_search_url('a&b/c?d#e')
        self.assertIn('q=a%26b%2Fc%3Fd%23e', url)
        self.assertNotIn('q=a&b', url)

    def test_navigation_fallback_does_not_return_stale_page(self):
        page = FakePage(fail_first=True)
        service = BrowserService.__new__(BrowserService)
        service._context = FakeContext(page)
        service._tool_pages = {}
        first = 'https://www.facebook.com/search/groups/?q=a%26b'
        second = 'https://www.facebook.com/search/groups?q=a%26b'
        result = service.tool_page('search', first, fallback_urls=[second])
        self.assertIs(result, page)
        self.assertEqual(page.calls, [first, second])
        self.assertEqual(page.url, second)
        self.assertTrue(BrowserService._navigation_matches(first + '&ref=facebook', first))
        self.assertFalse(BrowserService._navigation_matches(first.replace('a%26b', 'other'), first))
        self.assertFalse(BrowserService._navigation_matches(first.replace('https://', 'https://user@'), first))

    def test_marketplace_full_url_opens_controlled_destination(self):
        page = FakePage()
        service = BrowserService.__new__(BrowserService)
        service._context = FakeContext(page)
        service._controlled = {}
        result = service.page_for_destination(MARKETPLACE_URL, key='market')
        self.assertIs(result, page)
        self.assertEqual(page.url, MARKETPLACE_URL)
        self.assertEqual(page.calls, [MARKETPLACE_URL])

    def test_marketplace_does_not_reuse_generic_or_error_tab(self):
        generic = FakePage('https://www.facebook.com/marketplace/')
        service = BrowserService.__new__(BrowserService)
        service._context = FakeContext(generic)
        service._context.pages = [generic]
        service._controlled = {'key': generic}
        self.assertIsNone(service.page_for_destination(MARKETPLACE_URL, create=False, key='key'))
        self.assertEqual(generic.calls, [])

        error = FakePage(MARKETPLACE_URL)
        error.title = lambda: 'Not Found'
        service = BrowserService.__new__(BrowserService)
        service._context = FakeContext(error)
        service._context.pages = [error]
        service._controlled = {'key': error}
        self.assertIsNone(service.page_for_destination(MARKETPLACE_URL, create=False, key='key'))
        self.assertEqual(error.calls, [])

    def test_requeue_only_known_no_click_failure_and_continue(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = LocalRepository(AppPaths(directory))
            state = repository.get('queue.json')
            state['items'] = [
                {'id': 'safe', 'submission_id': 'old-safe', 'status': 'falha', 'click_attempted': False, 'result': {'click_attempted': False}},
                {'id': 'clicked', 'submission_id': 'old-clicked', 'status': 'falha', 'click_attempted': True, 'result': {'click_attempted': True}},
                {'id': 'unknown', 'submission_id': 'old-unknown', 'status': 'incerto', 'click_attempted': None},
            ]
            state['history'] = ['old-safe', 'old-clicked', 'old-unknown']
            repository.set('queue.json', state)
            publisher = SuccessfulPublisher()
            manager = QueueManager(repository, publisher, browser=object(), random_uniform=lambda a, b: 0)
            result = manager.requeue_failed(confirm=True)
            self.assertEqual(result['requeued'], 1)
            safe = next(item for item in result['items'] if item['id'] == 'safe')
            self.assertEqual(safe['status'], 'queued')
            self.assertNotEqual(safe['submission_id'], 'old-safe')
            self.assertEqual(next(item for item in result['items'] if item['id'] == 'clicked')['status'], 'falha')
            self.assertEqual(next(item for item in result['items'] if item['id'] == 'unknown')['status'], 'incerto')
            manager.start(); manager.join(3)
            self.assertEqual(publisher.calls, [safe['submission_id']])
            self.assertEqual(manager.get_state()['counts']['sucesso'], 1)

    def test_recovery_keeps_queued_but_marks_running_uncertain(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = LocalRepository(AppPaths(directory))
            state = repository.get('queue.json')
            state['running'] = True
            state['items'] = [
                {'id': 'running', 'submission_id': 'running-id', 'status': 'running'},
                {'id': 'queued', 'submission_id': 'queued-id', 'status': 'queued'},
            ]
            state['history'] = ['running-id']
            repository.set('queue.json', state)
            publisher = SuccessfulPublisher()
            manager = QueueManager(repository, publisher, browser=object(), random_uniform=lambda a, b: 0)
            manager.start(); manager.join(3)
            statuses = {item['id']: item['status'] for item in manager.get_state()['items']}
            self.assertEqual(statuses['running'], 'incerto')
            self.assertEqual(statuses['queued'], 'sucesso')
            self.assertEqual(publisher.calls, ['queued-id'])

    def test_requeue_does_not_invent_no_click_for_legacy_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = LocalRepository(AppPaths(directory))
            state = repository.get('queue.json')
            state['items'] = [
                {'id': 'missing', 'submission_id': 'old-missing', 'status': 'falha'},
                {'id': 'unknown', 'submission_id': 'old-unknown', 'status': 'falha', 'click_attempted': None, 'result': {}},
                {'id': 'explicit', 'submission_id': 'old-explicit', 'status': 'falha', 'click_attempted': False, 'result': {}},
            ]
            repository.set('queue.json', state)
            manager = QueueManager(repository, SuccessfulPublisher(), browser=object())
            with self.assertRaises(ValueError):
                manager.requeue_failed(confirm='false')
            result = manager.requeue_failed(confirm=True)
            self.assertEqual(result['requeued'], 1)
            statuses = {item['id']: item['status'] for item in result['items']}
            self.assertEqual(statuses['missing'], 'falha')
            self.assertEqual(statuses['unknown'], 'falha')
            self.assertEqual(statuses['explicit'], 'queued')

    def test_live_worker_recovery_does_not_mark_active_item_uncertain(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = LocalRepository(AppPaths(directory))
            state = repository.get('queue.json')
            state['running'] = True
            state['items'] = [{'id': 'active', 'submission_id': 'active-id', 'status': 'running'}]
            repository.set('queue.json', state)
            manager = QueueManager(repository, SuccessfulPublisher(), browser=object(), recover=False)
            manager._thread = SimpleNamespace(is_alive=lambda: True)
            manager.recover_interrupted()
            self.assertEqual(manager.get_state(recover=False)['items'][0]['status'], 'running')

    def test_type_inspection_updates_discovery_without_moving_it_to_mine(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = LocalRepository(AppPaths(directory))
            url = 'https://www.facebook.com/groups/123/'
            discovery = repository.get('discovery.json')
            discovery['items'] = [{'url': url, 'name': 'Busca'}]
            repository.set('discovery.json', discovery)

            class Page:
                def evaluate(self, script, argument=None):
                    if script.startswith('url =>'):
                        return {'type': 'sale', 'reason': 'visible sale control', 'members': 42,
                                'memberLabel': '42 membros', 'postableNow': True, 'privacy': 'public', 'checkedAt': 1}
                    return True

            page = Page()
            service = SimpleNamespace(tool_page=lambda *args, **kwargs: page)
            manager = GroupManager(repository, browser=None)
            manager._inspect_types(service, [url])
            self.assertEqual(repository.get('groups.json')['items'], [])
            item = repository.get('discovery.json')['items'][0]
            self.assertEqual(item['type'], 'sale')
            self.assertEqual(item['members'], 42)

    def test_type_inspection_stops_when_facebook_requests_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = LocalRepository(AppPaths(directory))
            urls = ['https://www.facebook.com/groups/1/', 'https://www.facebook.com/groups/2/']
            stored = repository.get('groups.json')
            stored['items'] = [{'url': url, 'name': f'Grupo {index}'} for index, url in enumerate(urls)]
            repository.set('groups.json', stored)
            visited = []

            class Page:
                def evaluate(self, script, argument=None):
                    if script.startswith('url =>'):
                        return {'type': 'unknown', 'reason': 'login exigido', 'stop': True, 'checkedAt': 1}
                    return True

            def tool_page(key, url, **kwargs):
                visited.append(url)
                return Page()

            manager = GroupManager(repository, browser=None)
            result = manager._inspect_types(SimpleNamespace(tool_page=tool_page), urls)
            self.assertEqual(visited, [urls[0]])
            self.assertIn('interrompida', result['message'])
            self.assertNotIn('type', repository.get('groups.json')['items'][1])

    def test_deferred_boot_does_not_recover_until_finish_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            state = api.repository.get('queue.json')
            state['running'] = True
            state['items'] = [{'id': 'active', 'submission_id': 'active-id', 'status': 'running'}]
            api.repository.set('queue.json', state)
            self.assertEqual(api.get_state()['queue']['items'][0]['status'], 'running')
            finished = api.finish_startup()
            self.assertTrue(finished['ok'], finished)
            self.assertEqual(finished['state']['queue']['items'][0]['status'], 'incerto')
            api.close()

    def test_invalid_attachment_is_rejected_even_without_media_import(self):
        payload = {
            'schema': 1, 'app': 'Macro Divulgações', 'messages': [
                {'id': 'bad', 'text': 'Texto', 'photos': [{'dataUrl': 'data:image/png;base64,%%%'}]},
            ],
        }
        with self.assertRaises(ValueError):
            parse_message_bundle(payload, include_attachments=False)

    def test_schema_one_legacy_preset_is_accepted_but_export_uses_macrodiv(self):
        legacy = {
            'schema': 1, 'app': 'Macro Divulgações', 'version': 1,
            'messages': [{'id': 'legacy-message', 'text': 'Texto preservado', 'photos': []}],
        }
        parsed = parse_message_bundle(legacy, include_attachments=False)
        self.assertEqual(parsed['messages'][0]['text'], 'Texto preservado')
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            imported = api.import_messages(legacy)
            self.assertTrue(imported['ok'], imported)
            exported = api.export_messages()
            self.assertTrue(exported['ok'], exported)
            self.assertEqual(exported['preset']['app'], 'MACRODIV')
            self.assertEqual(exported['preset']['messages'][0]['text'], 'Texto preservado')
            api.close()

    def test_long_duplicate_ids_are_unique_and_bounded(self):
        used = {'x' * 100}
        first = unique_id('x' * 100, 'fallback', used)
        second = unique_id('x' * 100, 'fallback', used)
        self.assertEqual(len(first), 100)
        self.assertEqual(len(second), 100)
        self.assertNotEqual(first, second)
        self.assertEqual(len(used), 3)

    def test_reference_preset_roundtrip_and_invalid_bundle_is_atomic(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            saved = api.save_media('data:image/png;base64,' + base64.b64encode(b'png').decode(), 'foto.png')
            api.save_draft({'variations': [{'id': 'draft', 'text': 'Original', 'photos': [saved['media']]}]})
            exported = api.export_messages()
            self.assertTrue(exported['ok'], exported)
            preset = exported['preset']
            self.assertEqual(preset['schema'], 1)
            self.assertEqual(preset['app'], 'MACRODIV')
            self.assertIn('dataUrl', preset['messages'][0]['photos'][0])
            api.save_draft({'variations': [{'id': 'draft', 'text': 'Original'}]})
            imported = api.import_messages(preset)
            self.assertTrue(imported['ok'], imported)
            self.assertEqual(imported['draft']['message'], 'Original')
            self.assertEqual(imported['draft']['variations'][0]['id'], 'draft')
            before = api.repository.get('draft.json')
            invalid = {
                'schema': 1, 'app': 'Macro Divulgações', 'messages': [
                    {'id': 'a', 'text': 'Válida', 'photos': [{'dataUrl': 'data:image/png;base64,' + base64.b64encode(b'ok').decode()}]},
                    {'id': 'b', 'text': 'Inválida', 'photos': [{'dataUrl': 'data:image/png;base64,%%%'}]},
                ],
            }
            failed = api.import_messages(invalid)
            self.assertFalse(failed['ok'])
            self.assertEqual(api.repository.get('draft.json'), before)
            api.close()

    def test_combined_draft_limit_is_checked_before_media_write(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            variations = [{'id': f'v{index}', 'text': f'Mensagem {index}'} for index in range(6)]
            saved = api.save_draft({'variations': variations})
            self.assertTrue(saved['ok'], saved)
            before = api.repository.get('draft.json')
            payload = {
                'schema': 1, 'app': 'Macro Divulgações', 'messages': [{
                    'id': 'new', 'text': 'Nova mensagem',
                    'photos': [{'dataUrl': 'data:image/png;base64,' + base64.b64encode(b'png').decode()}],
                }],
            }
            result = api.import_messages(payload, replace=False)
            self.assertFalse(result['ok'])
            self.assertEqual(api.repository.get('draft.json'), before)
            media_dir = api.paths.media_dir
            self.assertFalse(media_dir.exists() and any(media_dir.iterdir()))
            api.close()

    def test_reset_preserves_connection_cookies_preferences_and_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            settings = api.repository.get('settings.json')
            settings.update({'cdp_url': 'http://127.0.0.1:9999', 'cdp_port': 9999, 'profile_dir': 'C:\\perfil', 'chrome_path': 'C:\\chrome.exe', 'delay_min': 10, 'delay_max': 20})
            api.repository.set('settings.json', settings)
            api.save_cookies('[{"domain":"facebook.com","name":"a","value":"b","sameSite":"unspecified"}]')
            api.save_draft({
                'mode': 'common', 'message': 'Rascunho preservado',
                'variations': [{'id': 'draft', 'text': 'Rascunho preservado'}],
                'selected_group_urls': ['https://www.facebook.com/groups/1/'], 'listing': {},
            })
            api.logs.record('sub', 'teste', url='https://www.facebook.com/groups/1/')
            log_path = api.logs.jsonl_path
            result = api.reset_data(confirm=True)
            self.assertTrue(result['ok'], result)
            self.assertEqual(api.repository.get('settings.json'), settings)
            self.assertEqual(len(api.repository.get('cookies.json')['cookies']), 1)
            self.assertEqual(result['draft']['message'], 'Rascunho preservado')
            self.assertEqual(api.repository.get('draft.json')['message'], 'Rascunho preservado')
            self.assertEqual(api.repository.get('draft.json')['selected_group_urls'], [])
            self.assertTrue(log_path.exists())
            api.close()


    def test_finish_startup_clears_stale_queue_and_saved_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            api.save_draft({
                'mode': 'common', 'message': 'Mensagem mantida',
                'variations': [{'id': 'draft', 'text': 'Mensagem mantida'}],
                'selected_group_urls': ['https://www.facebook.com/groups/1/'], 'listing': {},
            })
            api.save_marketplace_draft({
                'mode': 'sale', 'quantity': 1, 'rotation': 'sequential',
                'interval_min': 45, 'interval_max': 105,
                'items': [{'titulo': 'Item', 'preco': '10', 'condicao': 'good', 'categoria': 'C',
                           'descricao': 'D', 'disponibilidade': 'Anunciar como item único',
                           'localizacao': 'S', 'fotos': []}],
                'group_urls': ['https://www.facebook.com/groups/1/'],
            })
            queue = api.repository.get('queue.json')
            queue['items'] = [
                {'id': 'q1', 'submission_id': 'q1', 'status': 'queued', 'group_url': 'https://www.facebook.com/groups/1/'},
                {'id': 'q2', 'submission_id': 'q2', 'status': 'sucesso', 'group_url': 'https://www.facebook.com/groups/2/'},
                {'id': 'q3', 'submission_id': 'q3', 'status': 'falha', 'group_url': 'https://www.facebook.com/groups/3/'},
                {'id': 'q4', 'submission_id': 'q4', 'status': 'incerto', 'group_url': 'https://www.facebook.com/groups/4/'},
                {'id': 'q5', 'submission_id': 'q5', 'status': 'running', 'group_url': 'https://www.facebook.com/groups/5/'},
            ]
            queue['next_at'] = 123
            api.repository.set('queue.json', queue)
            finished = api.finish_startup()
            self.assertTrue(finished['ok'], finished)
            state = finished['state']
            self.assertEqual([item['status'] for item in state['queue']['items']], ['incerto', 'incerto'])
            self.assertIsNone(state['queue']['next_at'])
            self.assertTrue({'q1', 'q2', 'q3', 'q4', 'q5'} <= set(state['queue']['history']))
            self.assertEqual(state['draft']['message'], 'Mensagem mantida')
            self.assertEqual(state['draft']['selected_group_urls'], [])
            self.assertEqual(state['marketplace_draft']['group_urls'], [])
            self.assertEqual(len(state['marketplace_draft']['items']), 1)
            api.close()

    def test_queue_startup_cleanup_is_idempotent_and_keeps_uncertain(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            queue = api.repository.get('queue.json')
            queue['items'] = [
                {'id': 'only', 'submission_id': 'only', 'status': 'incerto', 'group_url': 'https://www.facebook.com/groups/1/'},
            ]
            api.repository.set('queue.json', queue)
            first = api.queue.clear_for_startup()
            second = api.queue.clear_for_startup()
            self.assertEqual(first['cleared'], 0)
            self.assertEqual(second['cleared'], 0)
            self.assertEqual(second['preserved'], 1)
            self.assertEqual(api.repository.get('queue.json')['items'][0]['id'], 'only')
            api.close()


if __name__ == '__main__':
    unittest.main()
