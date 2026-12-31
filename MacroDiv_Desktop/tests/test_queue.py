import tempfile
import threading
import time
import unittest

from macrodiv.queue import QueueManager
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


if __name__ == '__main__':
    unittest.main()
