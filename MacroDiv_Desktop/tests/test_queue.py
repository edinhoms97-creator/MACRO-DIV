import tempfile
import threading
import time
import unittest

from macrodiv.queue import QueueManager, build_queue_entries
from macrodiv.storage import AppPaths, LocalRepository


class FakePublisher:
    def __init__(self, status='sucesso'):
        self.status = status
        self.calls = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def publish(self, browser, item, cancel_event=None):
        with self.lock:
            self.calls.append(item['submission_id'])
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(.03)
        with self.lock:
            self.active -= 1
        return {
            'status': self.status, 'ok': self.status == 'sucesso',
            'motivo': 'fake result', 'attempted': True, 'click_attempted': True,
            'click_known': True, 'baseline': {'complete': True, 'links': []},
            'evidence': {'kind': 'modal_confirmation', 'text': 'confirmed'},
            'modal': {'open': False, 'closed': True, 'count': 0},
        }


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.paths = AppPaths(self.temp.name)
        self.repository = LocalRepository(self.paths)

    def tearDown(self):
        self.temp.cleanup()

    def manager(self, publisher):
        return QueueManager(self.repository, publisher, browser=object(), random_uniform=lambda a, b: 0)

    def entries(self, count=2):
        return [{'group_url': f'https://www.facebook.com/groups/{index}/', 'message': f'mensagem {index}', 'mode': 'common'} for index in range(1, count + 1)]

    def test_queue_is_serial_and_runs_each_submission_once(self):
        publisher = FakePublisher()
        manager = self.manager(publisher)
        manager.enqueue(self.entries(3), 5, 5)
        manager.start(); manager.join(3)
        state = manager.get_state()
        self.assertEqual(len(publisher.calls), 3)
        self.assertEqual(publisher.max_active, 1)
        self.assertEqual(state['counts']['sucesso'], 3)
        self.assertEqual(len(state['history']), 3)
        self.assertFalse(state['running'])

    def test_duplicate_submission_id_is_not_executed(self):
        publisher = FakePublisher()
        manager = self.manager(publisher)
        manager.enqueue(self.entries(1), 5, 5)
        state = manager.get_state()
        duplicate = dict(state['items'][0])
        duplicate['id'] = 'another-item'
        duplicate['status'] = 'queued'
        state['items'].append(duplicate)
        self.repository.set('queue.json', state)
        manager.start(); manager.join(3)
        self.assertEqual(len(publisher.calls), 1)
        statuses = [item['status'] for item in manager.get_state()['items']]
        self.assertIn('falha', statuses)

    def test_uncertain_item_is_not_retried_after_restart(self):
        publisher = FakePublisher(status='incerto')
        manager = self.manager(publisher)
        manager.enqueue(self.entries(1), 5, 5)
        manager.start(); manager.join(3)
        self.assertEqual(manager.get_state()['counts']['incerto'], 1)
        restarted = self.manager(FakePublisher(status='sucesso'))
        restarted.start(); restarted.join(1)
        self.assertEqual(len(restarted.publisher.calls), 0)

    def test_replace_cannot_discard_an_uncertain_result(self):
        manager = self.manager(FakePublisher(status='incerto'))
        manager.enqueue(self.entries(1), 5, 5)
        manager.start(); manager.join(3)
        with self.assertRaisesRegex(RuntimeError, 'incerto'):
            manager.enqueue(self.entries(1), 5, 5, replace=True)
        self.assertEqual(manager.get_state()['counts']['incerto'], 1)

    def test_supplied_duplicate_submission_id_is_rejected(self):
        manager = self.manager(FakePublisher())
        entry = self.entries(1)[0]
        entry['submission_id'] = 'abc123'
        manager.enqueue([entry], 5, 5)
        with self.assertRaisesRegex(RuntimeError, 'duplicado'):
            manager.enqueue([entry], 5, 5)

    def test_running_item_becomes_uncertain_on_recovery(self):
        state = self.repository.get('queue.json')
        state['running'] = True
        state['items'] = [{'id': 'x', 'submission_id': 'sub-x', 'status': 'running'}]
        state['history'] = ['sub-x']
        self.repository.set('queue.json', state)
        manager = self.manager(FakePublisher())
        recovered = manager.get_state()['items'][0]
        self.assertEqual(recovered['status'], 'incerto')
        self.assertIsNone(recovered['click_attempted'])

    def test_success_without_baseline_is_downgraded(self):
        result = {'status': 'sucesso', 'attempted': True, 'click_attempted': True, 'evidence': {}}
        validated = QueueManager._validate_result({}, result)
        self.assertEqual(validated['status'], 'incerto')

    def test_success_with_incomplete_baseline_is_downgraded(self):
        result = {
            'status': 'sucesso', 'attempted': True, 'click_attempted': True, 'click_known': True,
            'baseline': {'complete': False}, 'evidence': {'kind': 'own_post'},
        }
        validated = QueueManager._validate_result({}, result)
        self.assertEqual(validated['status'], 'incerto')

    def test_success_with_unknown_click_is_downgraded(self):
        result = {
            'status': 'sucesso', 'attempted': True, 'click_attempted': True, 'click_known': False,
            'baseline': {'complete': True}, 'evidence': {'kind': 'own_post'},
        }
        validated = QueueManager._validate_result({}, result)
        self.assertEqual(validated['status'], 'incerto')

    def test_rotation_modes_are_explicit_and_deterministic(self):
        payload = {
            'group_urls': ['https://www.facebook.com/groups/1/', 'https://www.facebook.com/groups/2/'],
            'variations': [{'text': 'um'}, {'text': 'dois'}], 'rotation': 'sequential',
        }
        self.assertEqual([item['message'] for item in build_queue_entries(payload)], ['um', 'dois'])
        payload['rotation'] = 'off'
        self.assertEqual([item['message'] for item in build_queue_entries(payload)], ['um', 'um'])
        payload['rotation'] = 'invalid'
        with self.assertRaises(ValueError):
            build_queue_entries(payload)

    def test_selective_cleanup_preserves_unknown_and_legacy_results(self):
        manager = self.manager(FakePublisher())
        confirmed = {
            'id': 'confirmed', 'submission_id': 'confirmed', 'status': 'sucesso', 'attempted': True,
            'click_attempted': True, 'click_known': True, 'baseline': {'complete': True},
            'evidence': {'kind': 'own_post'},
        }
        state = self.repository.get('queue.json')
        state['items'] = [
            confirmed,
            {'id': 'known-failure', 'submission_id': 'known-failure', 'status': 'falha', 'click_attempted': False, 'click_known': False},
            {'id': 'unknown-failure', 'submission_id': 'unknown-failure', 'status': 'falha', 'click_attempted': None, 'click_known': False},
            {'id': 'clicked-failure', 'submission_id': 'clicked-failure', 'status': 'falha', 'click_attempted': True, 'click_known': True,
             'evidence': {'kind': 'observation'}, 'result': {'click_attempted': True, 'click_known': True, 'evidence': {'kind': 'observation'}}},
            {'id': 'clicked-explicit', 'submission_id': 'clicked-explicit', 'status': 'falha', 'click_attempted': True, 'click_known': True,
             'evidence': {'kind': 'facebook_message', 'stage': 'resultado'},
             'result': {'status': 'falha', 'click_attempted': True, 'click_known': True,
                        'evidence': {'kind': 'facebook_message', 'stage': 'resultado'}}},
            {'id': 'uncertain', 'submission_id': 'uncertain', 'status': 'incerto'},
            {'id': 'legacy-success', 'submission_id': 'legacy-success', 'status': 'sucesso'},
        ]
        state['history'] = [item['submission_id'] for item in state['items']]
        self.repository.set('queue.json', state)
        manager.clear_failed()
        remaining = self.repository.get('queue.json')['items']
        self.assertNotIn('known-failure', {item['id'] for item in remaining})
        self.assertIn('unknown-failure', {item['id'] for item in remaining})
        self.assertIn('clicked-failure', {item['id'] for item in remaining})
        self.assertNotIn('clicked-explicit', {item['id'] for item in remaining})
        manager.clear_completed()
        remaining = self.repository.get('queue.json')
        self.assertNotIn('confirmed', {item['id'] for item in remaining['items']})
        self.assertIn('legacy-success', {item['id'] for item in remaining['items']})
        self.assertIn('uncertain', {item['id'] for item in remaining['items']})
        self.assertEqual(remaining['history'], state['history'])

    def test_drop_stale_queued_removes_only_previous_selection_rows(self):
        manager = self.manager(FakePublisher())
        entries = [
            {'group_url': f'https://www.facebook.com/groups/{index}/', 'message': 'm', 'mode': 'common'}
            for index in (1, 2, 3)
        ]
        manager.enqueue(entries, 5, 5)
        state = manager.get_state()
        state['items'].append({
            'id': 'old-success', 'submission_id': 'old-success', 'status': 'sucesso',
            'group_url': 'https://www.facebook.com/groups/9/', 'mode': 'common',
        })
        state['items'].append({
            'id': 'old-uncertain', 'submission_id': 'old-uncertain', 'status': 'incerto',
            'group_url': 'https://www.facebook.com/groups/8/', 'mode': 'common',
        })
        state['items'].append({
            'id': 'sale-row', 'submission_id': 'sale-row', 'status': 'queued',
            'group_url': 'https://www.facebook.com/groups/7/', 'mode': 'sale',
        })
        self.repository.set('queue.json', state)
        result = manager.drop_stale_queued(['https://www.facebook.com/groups/1/'])
        self.assertEqual(result['removed'], 2)
        remaining = {item['id'] for item in self.repository.get('queue.json')['items']}
        urls = {item['group_url'] for item in self.repository.get('queue.json')['items']}
        self.assertNotIn('https://www.facebook.com/groups/2/', urls)
        self.assertNotIn('https://www.facebook.com/groups/3/', urls)
        self.assertIn('https://www.facebook.com/groups/1/', urls)
        # History rows and sale modality rows are never discarded here.
        self.assertIn('old-success', remaining)
        self.assertIn('old-uncertain', remaining)
        self.assertIn('sale-row', remaining)
        self.assertIn('https://www.facebook.com/groups/7/', urls)

    def test_drop_stale_queued_is_blocked_while_the_queue_runs(self):
        manager = self.manager(FakePublisher())
        manager.enqueue(self.entries(1), 5, 5)
        state = self.repository.get('queue.json')
        state['running'] = True
        self.repository.set('queue.json', state)
        with self.assertRaisesRegex(RuntimeError, 'Aguarde a fila terminar'):
            manager.drop_stale_queued(['https://www.facebook.com/groups/1/'])


if __name__ == '__main__':
    unittest.main()
