import unittest
from types import SimpleNamespace

from macrodiv.automation import Publisher, PublishError, same_geometry


class FakeMedia:
    pass


class FakeButton:
    def __init__(self, token='token', fail=False):
        self.token = token
        self.fail = fail
        self.clicks = 0

    def bounding_box(self):
        return {'x': 10, 'y': 20, 'width': 100, 'height': 40}

    def evaluate(self, expression, argument=None):
        if '__macroDivPublishToken' in expression and 'value' in expression:
            self.token = argument
            return True
        return self.token

    def click(self, **kwargs):
        self.clicks += 1
        if self.fail:
            raise RuntimeError('response lost')


class ObservationPage:
    def __init__(self, url, monitored, modal=None):
        self.url = url
        self.monitored = monitored
        self.modal = modal or {'open': False, 'closed': True, 'count': 0}

    def evaluate(self, expression, argument=None):
        if 'dialogState' in expression:
            return self.modal
        if '.context()' in expression:
            return {'schema': 1}
        if '.wait(' in expression:
            return self.monitored
        raise AssertionError(expression)


class AutomationSafetyTests(unittest.TestCase):
    def test_observation_requires_destination_and_complete_baseline(self):
        publisher = Publisher()
        destination = 'https://www.facebook.com/groups/1/'
        monitored = {
            'status': 'sucesso', 'reason': 'confirmed',
            'evidence': {'kind': 'own_post', 'text': 'confirmed'},
        }
        state = {'click_attempted': True, 'click_known': True}
        item = {'submission_id': 's', 'group_url': destination}
        page = ObservationPage(destination, monitored)
        result = publisher._observe(page, item, state, {'complete': True}, {'kind': 'none'}, destination, 1)
        self.assertEqual(result['status'], 'sucesso')
        wrong_page = ObservationPage('https://www.facebook.com/groups/2/', monitored)
        result = publisher._observe(wrong_page, item, state, {'complete': True}, {'kind': 'none'}, destination, 1)
        self.assertEqual(result['status'], 'incerto')
        result = publisher._observe(page, item, state, {'complete': False}, {'kind': 'none'}, destination, 1)
        self.assertEqual(result['status'], 'incerto')

    def test_click_failure_requires_independent_facebook_evidence(self):
        publisher = Publisher()
        destination = 'https://www.facebook.com/groups/1/'
        item = {'submission_id': 's', 'group_url': destination}
        state = {'click_attempted': True, 'click_known': True}
        generic = {
            'status': 'falha', 'reason': 'observation',
            'evidence': {'kind': 'observation', 'stage': 'resultado'},
        }
        result = publisher._observe(ObservationPage(destination, generic), item, state, {'complete': True}, {'kind': 'none'}, destination, 1)
        self.assertEqual(result['status'], 'incerto')
        explicit = {
            'status': 'falha', 'reason': 'facebook_error',
            'evidence': {'kind': 'facebook_message', 'stage': 'resultado', 'text': 'Falha ao publicar'},
        }
        result = publisher._observe(ObservationPage(destination, explicit), item, state, {'complete': True}, {'kind': 'none'}, destination, 1)
        self.assertEqual(result['status'], 'falha')

    def test_media_none_has_no_preview_gate(self):
        publisher = Publisher(media_manager=FakeMedia())
        result = publisher._attach_media(None, {'photos': [], 'video': None}, object())
        self.assertEqual(result['kind'], 'none')
        self.assertFalse(result['preview_required'])

    def test_click_exception_is_uncertain_and_never_retried(self):
        publisher = Publisher()
        button = FakeButton(fail=True)
        context = (object(), object(), button)
        publisher._stabilize = lambda *args, **kwargs: (context, button.bounding_box(), 'token')
        state = {}
        with self.assertRaises(PublishError) as caught:
            publisher._click_and_observe(SimpleNamespace(url='https://www.facebook.com/groups/1/'), {'submission_id': 's'}, state, lambda: context, {'complete': True}, {'kind': 'none'}, 'https://www.facebook.com/groups/1/')
        self.assertEqual(caught.exception.status, 'incerto')
        self.assertEqual(button.clicks, 1)
        self.assertTrue(state['click_attempted'])
        self.assertFalse(state['click_known'])

    def test_changed_target_before_click_has_no_input(self):
        publisher = Publisher()
        button = FakeButton(token='different')
        context = (object(), object(), button)
        publisher._stabilize = lambda *args, **kwargs: (context, button.bounding_box(), 'token')
        with self.assertRaises(PublishError) as caught:
            publisher._click_and_observe(SimpleNamespace(url='https://www.facebook.com/groups/1/'), {'submission_id': 's'}, {}, lambda: context, {'complete': True}, {'kind': 'none'}, 'https://www.facebook.com/groups/1/')
        self.assertEqual(caught.exception.reason, 'target_changed')
        self.assertEqual(button.clicks, 0)

    def test_geometry_comparison_requires_all_fields(self):
        box = {'x': 1, 'y': 2, 'width': 3, 'height': 4}
        self.assertTrue(same_geometry(box, dict(box)))
        self.assertFalse(same_geometry(box, {**box, 'x': 2}))
        self.assertFalse(same_geometry(box, None))


if __name__ == '__main__':
    unittest.main()
