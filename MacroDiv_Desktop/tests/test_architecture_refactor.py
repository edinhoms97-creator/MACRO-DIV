import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from macrodiv.automation import Publisher, PublishError
from macrodiv.desktop import DesktopAPI
from macrodiv.groups import GroupManager, filter_groups, normalize_group_criteria
from macrodiv.logs import LogManager
from macrodiv.publisher_text import EditorWriter, prepare_message, same_editor_text
from macrodiv.queue import QueueManager, build_queue_entries
from macrodiv.storage import AppPaths, LocalRepository


class FakeEditor:
    def __init__(self, value='', text_field=False):
        self.value = value
        self.text_field = text_field
        self.writes = []
        self.fills = []

    def evaluate(self, expression, argument=None):
        if 'isActiveComposerEditor' in expression:
            return True
        if 'matches' in expression:
            return self.text_field
        if 'editorValue' in expression:
            return self.value
        if 'textContent' in expression:
            self.writes.append(argument)
            self.value = argument
            return True
        raise AssertionError(expression)

    def fill(self, value, timeout=0):
        self.fills.append((value, timeout))
        self.value = value


class FakeScanPage:
    def __init__(self, result):
        self.result = result
        self.options = None

    def evaluate(self, expression, argument=None):
        if 'collectGroupsStep' in expression:
            self.options = argument['options']
            return self.result
        return False

    def add_script_tag(self, content):
        return None


class ArchitectureRefactorTests(unittest.TestCase):
    def repository(self, directory):
        return LocalRepository(AppPaths(directory))

    def test_message_preserves_paragraphs_and_url_while_normalizing_crlf(self):
        message = 'Primeiro parágrafo\r\n\r\nSegundo https://example.com/a?x=1&y=2\r Último'
        prepared = prepare_message(message)
        self.assertEqual(
            prepared,
            'Primeiro parágrafo\n\nSegundo https://example.com/a?x=1&y=2\n Último',
        )
        self.assertIn('https://example.com/a?x=1&y=2', prepared)
        self.assertTrue(same_editor_text(prepared, prepared.replace('\n', '\r\n')))

    def test_editor_writer_writes_exact_text_and_requires_reread(self):
        writer = EditorWriter()
        editor = FakeEditor(text_field=False)
        message = 'Uma\n\nDois https://example.com/x'
        self.assertEqual(writer.write(editor, message), message)
        self.assertEqual(editor.writes, [message])
        self.assertTrue(writer.confirmed(editor, message))
        editor.value = message.replace('\n\n', ' ')
        self.assertFalse(writer.confirmed(editor, message))

    def test_editor_writer_uses_playwright_fill_for_text_fields(self):
        writer = EditorWriter()
        editor = FakeEditor(text_field=True)
        writer.write(editor, 'a\nb', timeout=123)
        self.assertEqual(editor.fills, [('a\nb', 123)])
        self.assertTrue(writer.confirmed(editor, 'a\nb'))

    def test_publisher_rereads_paragraphs_and_link_before_authorizing_send(self):
        publisher = Publisher()
        editor = FakeEditor(text_field=False)
        root = SimpleNamespace(evaluate=lambda *args: True)
        publisher._wait_composer = lambda *args: (root, editor)
        publisher._composer = lambda *args: (root, editor)
        message = 'Primeiro\n\nSegundo https://example.com/a?x=1&y=2'
        publisher._write_common_message(object(), message)
        self.assertEqual(editor.value, message)

        stuck = FakeEditor(text_field=False)
        publisher._wait_composer = lambda *args: (root, stuck)
        publisher._composer = lambda *args: (root, stuck)
        # The first read is empty; Facebook flattens the content after write.
        stuck.value = ''
        publisher._write_editor = lambda *args: setattr(
            stuck, 'value', 'Primeiro Segundo https://example.com/a?x=1&y=2'
        )
        with patch('macrodiv.automation.time.monotonic', side_effect=[0, 6]):
            with self.assertRaises(PublishError) as caught:
                publisher._write_common_message(object(), message)
        self.assertEqual(caught.exception.reason, 'message_not_confirmed')

    def test_scan_receives_filters_and_python_consolidates_strict_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.repository(directory)
            manager = GroupManager(repository, browser=None)
            previous = [{
                'url': 'https://www.facebook.com/groups/old/', 'name': 'Vendas antigas',
                'members': 500, 'postableNow': True, 'type': 'sale', 'privacy': 'public',
            }]
            raw = previous + [
                {
                    'url': 'https://www.facebook.com/groups/match/', 'name': 'Vendas novas',
                    'members': 500, 'postableNow': True, 'type': 'sale', 'privacy': 'public',
                },
                {
                    'url': 'https://www.facebook.com/groups/wrong/', 'name': 'Vendas pequenas',
                    'members': 2, 'postableNow': True, 'type': 'sale', 'privacy': 'public',
                },
                {
                    'url': 'https://www.facebook.com/groups/pending/', 'name': 'Vendas pendentes',
                    'members': None, 'postableNow': None, 'type': None, 'privacy': None,
                },
            ]
            page = FakeScanPage({
                'groups': [raw[0], raw[1]], 'libraryItems': raw,
                'added': 2, 'limitReached': True, 'stopped': False,
            })
            service = SimpleNamespace(tool_page=lambda *args, **kwargs: page)
            manager._inject = lambda *args: None
            criteria = normalize_group_criteria({
                'keyword': 'vendas', 'min_members': 100,
                'postable_only': True, 'type_filter': 'sale', 'privacy_filter': 'public',
            })
            result = manager._collect(service, 'mine', '', 0, previous, 'groups.json', criteria)
            self.assertEqual(page.options['filters']['min_members'], 100)
            self.assertEqual([item['url'] for item in result['items']], [previous[0]['url'], raw[1]['url']])
            self.assertEqual(len(result['library_items']), 4)
            self.assertEqual(len(repository.get('groups.json')['items']), 4)
            # The pending row is raw evidence, not a false positive in the UI.
            self.assertNotIn(raw[2]['url'], [item['url'] for item in result['items']])
            self.assertNotIn(raw[3]['url'], [item['url'] for item in result['items']])

    def test_inspection_recomputes_filtered_state_without_rewriting_raw_history(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.repository(directory)
            url = 'https://www.facebook.com/groups/123/'
            repository.set('groups.json', {'items': [{
                'url': url, 'name': 'Grupo', 'members': 10,
                'postableNow': True, 'type': 'normal', 'privacy': 'public',
            }], 'updated_at': None})
            manager = GroupManager(repository, browser=None)
            manager._active_criteria = normalize_group_criteria({'type_filter': 'sale'})

            class Page:
                def evaluate(self, expression, argument=None):
                    if 'inspectGroupType' in expression:
                        return {'type': 'sale', 'members': 500, 'postableNow': True,
                                'privacy': 'public', 'checkedAt': 1}
                    return False

                def add_script_tag(self, content):
                    return None

            manager._inject = lambda *args: None
            result = manager._inspect_types(SimpleNamespace(tool_page=lambda *args, **kwargs: Page()), [url])
            self.assertEqual([item['url'] for item in result['items']], [url])
            self.assertEqual(manager.get_state()['items'][0]['members'], 500)
            raw = repository.get('groups.json')['items'][0]
            self.assertEqual(raw['type'], 'sale')
            # Changing only the view does not delete the raw row.
            manager.set_filters({'type_filter': 'normal'})
            self.assertEqual(manager.get_state()['items'], [])
            self.assertEqual(len(repository.get('groups.json')['items']), 1)

    def test_queue_filtered_view_is_reactive_and_does_not_persist_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.repository(directory)
            manager = QueueManager(repository, publisher=object(), browser=object(), recover=False)
            state = repository.get('queue.json')
            state['items'] = [
                {'id': 'a', 'status': 'sucesso', 'group_url': 'https://www.facebook.com/groups/a/'},
                {'id': 'b', 'status': 'falha', 'group_url': 'https://www.facebook.com/groups/b/'},
                {'id': 'c', 'status': 'incerto', 'group_url': 'https://www.facebook.com/groups/c/'},
            ]
            repository.set('queue.json', state)
            filtered = manager.get_state(filters={'status': 'attention'})
            self.assertEqual([item['id'] for item in filtered['items']], ['b', 'c'])
            self.assertEqual(filtered['counts']['total'], 3)
            self.assertEqual(filtered['visible_counts']['total'], 2)
            self.assertEqual(len(filtered['all_items']), 3)
            self.assertEqual(len(repository.get('queue.json')['items']), 3)
            # Use an atomic repository update to model a real polling change.
            current = repository.get('queue.json')
            current['items'][0]['status'] = 'falha'
            repository.set('queue.json', current)
            refreshed = manager.get_state(filters={'status': 'attention'})
            self.assertEqual([item['id'] for item in refreshed['items']], ['a', 'b', 'c'])

    def test_log_filter_separates_attention_from_success(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            logs.record('a', 'resultado', status='sucesso', url='https://www.facebook.com/groups/a/')
            logs.record('b', 'resultado', status='falha', reason='button_disabled')
            logs.record('c', 'resultado', status='incerto', reason='click_unknown')
            attention = logs.read_jsonl(filters={'status': 'attention'})
            self.assertEqual([entry['status'] for entry in attention], ['falha', 'incerto'])
            only_clicks = logs.read_jsonl(filters={'status': 'incerto', 'query': 'click_unknown'})
            self.assertEqual(len(only_clicks), 1)
            self.assertEqual(only_clicks[0]['status'], 'incerto')

    def test_discovery_collection_keeps_its_own_library(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.repository(directory)
            my_group = {'url': 'https://www.facebook.com/groups/mine/', 'name': 'Meus'}
            found = {'url': 'https://www.facebook.com/groups/found/', 'name': 'Achado'}
            repository.set('groups.json', {'items': [my_group], 'updated_at': None})
            repository.set('discovery.json', {'items': [found], 'updated_at': None})
            captured = []

            class Page(FakeScanPage):
                def evaluate(self, expression, argument=None):
                    if 'collectGroupsStep' in expression:
                        captured.extend(argument['previous'])
                        return {'groups': argument['previous'], 'libraryItems': argument['previous'],
                                'added': 0, 'limitReached': True, 'stopped': False}
                    return False

            page = Page({})
            manager = GroupManager(self.repository(directory), browser=None)
            manager._inject = lambda *args: None
            result = manager._collect(
                SimpleNamespace(tool_page=lambda *args, **kwargs: page),
                'discovery', 'achado', 0, [found], 'discovery.json', {},
            )
            self.assertEqual(captured, [found])
            self.assertEqual(result['library_items'], [found])
            self.assertEqual(repository.get('groups.json')['items'], [my_group])

    def test_inspection_of_new_discovery_url_does_not_move_it_to_my_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.repository(directory)
            repository.set('groups.json', {'items': [], 'updated_at': None})
            repository.set('discovery.json', {'items': [], 'updated_at': None})
            manager = GroupManager(repository, browser=None)
            manager._state['target'] = 'discovery'
            manager._inject = lambda *args: None

            class Page:
                def evaluate(self, expression, argument=None):
                    return {'type': 'sale', 'members': 20, 'postableNow': True,
                            'privacy': 'public', 'checkedAt': 1}
                def add_script_tag(self, content):
                    return None

            url = 'https://www.facebook.com/groups/new-discovery/'
            manager._inspect_types(SimpleNamespace(tool_page=lambda *args, **kwargs: Page()), [url], {})
            self.assertEqual(repository.get('groups.json')['items'], [])
            self.assertEqual(repository.get('discovery.json')['items'][0]['url'], url)

    def test_set_filters_reloads_library_before_projecting(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = self.repository(directory)
            item = {'url': 'https://www.facebook.com/groups/123/', 'name': 'Grupo',
                    'type': 'normal', 'members': 10, 'postableNow': True, 'privacy': 'public'}
            repository.set('groups.json', {'items': [item], 'updated_at': None})
            manager = GroupManager(repository, browser=None)
            manager._state['target'] = 'mine'
            self.assertEqual(manager.set_filters({'type_filter': 'sale'})['items'], [])
            current = repository.get('groups.json')
            current['items'][0]['type'] = 'sale'
            repository.set('groups.json', current)
            self.assertEqual(len(manager.set_filters({'type_filter': 'sale'})['items']), 1)

    def test_log_filter_does_not_infer_legacy_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            logs.record('legacy', 'progress', reason='waiting')
            self.assertEqual(logs.read_jsonl(filters={'status': 'falha'}), [])
            self.assertEqual(len(logs.read_jsonl(filters={'status': 'all'})), 1)

    def test_queue_entry_rules_stay_in_python_domain(self):
        photo = {'id': 'photo', 'kind': 'image', 'path': 'photo.jpg'}
        entries = build_queue_entries({
            'mode': 'marketplace', 'group_urls': ['https://www.facebook.com/groups/ignored/'],
            'variations': [{'text': 'Primeiro\n\nSegundo', 'photos': [photo]}],
            'include_media': True,
        })
        self.assertEqual(entries[0]['group_url'], 'https://www.facebook.com/marketplace/create/item/')
        self.assertEqual(entries[0]['message'], 'Primeiro\n\nSegundo')
        without_media = build_queue_entries({
            'mode': 'common', 'group_urls': ['https://www.facebook.com/groups/123/'],
            'variations': [{'text': 'Texto', 'photos': [photo]}], 'include_media': False,
        })
        self.assertEqual(without_media[0]['photos'], [])
        self.assertIsNone(without_media[0]['video'])
        with self.assertRaises(ValueError):
            build_queue_entries({
                'mode': 'marketplace', 'variations': [{'text': 'Texto', 'photos': [photo]}],
                'include_media': False,
            })
        current = build_queue_entries(
            {'group_urls': ['https://www.facebook.com/groups/123/'], 'variations': [], 'message': 'Novo'},
            default_urls=[], default_variations=[{'text': 'Antigo'}],
        )
        self.assertEqual(current[0]['message'], 'Novo')
        self.assertEqual(build_queue_entries(
            {'group_urls': [], 'variations': []},
            default_urls=['https://www.facebook.com/groups/old/'],
            default_variations=[{'text': 'Antigo'}],
        ), [])

    def test_desktop_group_filter_accepts_pywebview_criteria_object(self):
        api = SimpleNamespace(_error=lambda exc: {'ok': False, 'error': str(exc)})
        result = DesktopAPI.filter_groups(api, [
            {'name': 'Vendas', 'url': 'https://www.facebook.com/groups/1/'},
            {'name': 'Outros', 'url': 'https://www.facebook.com/groups/2/'},
        ], {'keyword': 'vendas'})
        self.assertTrue(result['ok'])
        self.assertEqual(len(result['items']), 1)

    def test_filter_relevance_is_stable_collection_order(self):
        items = [
            {'name': 'Z', 'members': 1}, {'name': 'A', 'members': 999},
        ]
        self.assertEqual([item['name'] for item in filter_groups(items, sort='relevance')], ['Z', 'A'])
        self.assertEqual([item['name'] for item in filter_groups(items, sort='members')], ['A', 'Z'])


if __name__ == '__main__':
    unittest.main()
