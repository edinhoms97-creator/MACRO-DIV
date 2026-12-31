import unittest
from unittest.mock import Mock

from macrodiv.automation import Publisher, PublishError


class Element:
    def __init__(self, kind='root', in_dialog=False, value='mensagem'):
        self.kind = kind
        self.in_dialog = in_dialog
        self.value = value

    def evaluate(self, expression, argument=None):
        if 'isActiveComposerRoot' in expression or 'isActiveComposerEditor' in expression or 'isActiveComposerControl' in expression:
            return self.in_dialog
        if 'isConnected' in expression:
            return True
        if 'aria-disabled' in expression:
            return False
        if 'closest' in expression:
            return self.in_dialog
        if 'editorValue' in expression:
            return self.value
        if 'busy' in expression:
            return False
        raise AssertionError(expression)

    def is_visible(self):
        return True

    def is_enabled(self):
        return True

    def get_attribute(self, name):
        return None


class Page:
    url = 'https://www.facebook.com/groups/123/'

    def __init__(self, dialogs, scoped=None):
        self.dialogs = dialogs
        self.scoped = scoped

    def evaluate(self, expression, argument=None):
        if 'preflight' in expression:
            return {'blocked': False}
        if 'dialogState' in expression:
            return self.scoped or {'count': self.dialogs}
        raise AssertionError(expression)


class ModalBarrierTests(unittest.TestCase):
    def publisher(self, dialogs, in_dialog=False, scoped=None):
        publisher = Publisher()
        root = Element('root', in_dialog=in_dialog)
        editor = Element('editor', in_dialog=in_dialog)
        button = Element('button', in_dialog=in_dialog)
        publisher._composer = lambda page: (root, editor)
        publisher._identity = lambda root: {'authorUrl': 'https://www.facebook.com/perfil'}
        publisher._same_identity = lambda *args: True
        publisher._element = lambda *args: button
        return publisher, Page(dialogs, scoped=scoped)

    def validate(self, dialogs, in_dialog, scoped=None):
        publisher, page = self.publisher(dialogs, in_dialog, scoped=scoped)
        return publisher._validate_common(
            page, {}, 'mensagem', page.url, {'authorUrl': 'https://www.facebook.com/perfil'},
            {'preview_required': False}, allow_next=False,
        )

    def test_inline_composer_is_rejected_without_a_dialog(self):
        with self.assertRaises(PublishError) as caught:
            self.validate(0, False)
        self.assertEqual(caught.exception.reason, 'modal_missing')

    def test_inline_composer_rejects_an_unrelated_dialog(self):
        with self.assertRaises(PublishError) as caught:
            self.validate(1, False)
        self.assertEqual(caught.exception.reason, 'modal_missing')

    def test_inline_composer_rejects_an_inert_dialog_with_scoped_metadata(self):
        scoped = {
            'count': 1, 'open': True, 'activeComposer': False,
            'composerCount': 0, 'blockingComposerCount': 0,
        }
        with self.assertRaises(PublishError) as caught:
            self.validate(1, False, scoped=scoped)
        self.assertEqual(caught.exception.reason, 'modal_missing')

    def test_one_dialog_is_allowed_but_zero_or_multiple_are_not(self):
        scoped = {
            'count': 1, 'open': True, 'activeComposer': True,
            'composerCount': 1, 'blockingComposerCount': 1,
        }
        self.assertEqual(self.validate(1, True, scoped=scoped)[-1].kind, 'button')
        with self.assertRaises(PublishError):
            self.validate(0, True)
        with self.assertRaises(PublishError):
            self.validate(2, True)

    def test_missing_scoped_metadata_fails_closed(self):
        with self.assertRaises(PublishError) as caught:
            self.validate(1, True)
        self.assertEqual(caught.exception.reason, 'modal_missing')

    def test_inert_second_dialog_does_not_block_the_active_composer(self):
        scoped = {
            'count': 2, 'activeComposer': True, 'composerCount': 1,
            'blockingComposerCount': 1,
        }
        self.assertEqual(self.validate(2, True, scoped=scoped)[-1].kind, 'button')

    def test_two_postable_composers_remain_a_safety_barrier(self):
        scoped = {
            'count': 2, 'activeComposer': True, 'composerCount': 2,
            'blockingComposerCount': 2,
        }
        with self.assertRaises(PublishError) as caught:
            self.validate(2, True, scoped=scoped)
        self.assertEqual(caught.exception.reason, 'secondary_dialog')

    def test_closed_dialog_stops_write_before_editor_access(self):
        publisher = Publisher()
        root, editor = Mock(), Mock()
        root.evaluate.return_value = False
        editor.evaluate.return_value = True
        publisher._wait_composer = Mock(return_value=(root, editor))
        publisher._write_editor = Mock()
        with self.assertRaises(PublishError) as caught:
            publisher._write_common_message(object(), 'mensagem')
        self.assertEqual(caught.exception.reason, 'modal_missing')
        publisher._write_editor.assert_not_called()

    def test_final_click_gate_rejects_a_button_outside_the_dialog(self):
        publisher = Publisher()
        root, editor, button = Mock(), Mock(), Mock()
        root.evaluate.return_value = True
        editor.evaluate.return_value = True
        button.evaluate.return_value = False
        with self.assertRaises(PublishError) as caught:
            publisher._require_common_click_target((root, editor, button))
        self.assertEqual(caught.exception.reason, 'modal_changed')


if __name__ == '__main__':
    unittest.main()
