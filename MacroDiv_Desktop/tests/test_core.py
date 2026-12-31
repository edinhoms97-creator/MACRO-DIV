import base64
import json
import tempfile
import unittest
from pathlib import Path

from macrodiv.cookies import normalize_cookies, playwright_cookies
from macrodiv.logs import LogManager
from macrodiv.media import MediaManager
from macrodiv.storage import AppPaths, LocalRepository
from macrodiv.urls import MARKETPLACE_URL, exact_text, group_url, parse_price, price_field_value, price_matches, same_destination, same_group, variation_index
from macrodiv.variations import validate_variations


class CoreTests(unittest.TestCase):
    def test_group_urls_are_strict_and_canonical(self):
        self.assertEqual(group_url('https://m.facebook.com/groups/12345/?ref=book'), 'https://www.facebook.com/groups/12345/')
        self.assertEqual(group_url('https://www.facebook.com/groups/12345/posts/1'), '')
        self.assertEqual(group_url('http://www.facebook.com/groups/12345/'), '')
        self.assertEqual(group_url('https://example.com/groups/12345/'), '')
        self.assertEqual(group_url('https://www.facebook.com:bad/groups/12345/'), '')
        self.assertTrue(same_group('https://www.facebook.com/groups/12345/discussions/99', 'https://facebook.com/groups/12345/'))
        self.assertFalse(same_group('https://www.facebook.com/groups/99999/', 'https://www.facebook.com/groups/12345/'))
        self.assertTrue(same_destination('https://www.facebook.com/marketplace/item/123/', MARKETPLACE_URL))
        self.assertFalse(same_destination('https://www.facebook.com/groups/12345/', MARKETPLACE_URL))
        self.assertFalse(same_destination('https://example.com/marketplace/item/123/', MARKETPLACE_URL))

    def test_message_and_price_validation_preserve_content(self):
        self.assertEqual(exact_text('a\r\nb\rc'), 'a\nb\nc')
        self.assertEqual(parse_price('R$ 1.234,56'), '1234.56')
        self.assertEqual(parse_price('0'), '0.00')
        self.assertIsNone(parse_price('-2'))
        # Never multiply or divide decimals on an already formatted value.
        self.assertEqual(parse_price('32'), '32.00')
        self.assertEqual(parse_price('32.5'), '32.50')
        self.assertEqual(parse_price('32,5'), '32.50')
        self.assertEqual(parse_price('2.300'), '2300.00')
        self.assertEqual(parse_price('R$ 2.300'), '2300.00')
        self.assertIsNone(parse_price('3,2000'))
        self.assertIsNone(parse_price('1.2.3'))
        self.assertEqual(price_field_value('32'), '32')
        self.assertEqual(price_field_value('32,5'), '32,50')
        self.assertEqual(price_field_value('1.234,56'), '1234,56')
        self.assertEqual(price_field_value('R$ 2.300'), '2300')
        self.assertTrue(price_matches('32', '32'))
        self.assertTrue(price_matches('1.234,56', '1234.56'))
        self.assertFalse(price_matches('3,2000', '32'))
        self.assertNotEqual(variation_index(3, 1, 0.0), 1)

    def test_cookie_aliases_and_playwright_schema(self):
        cookies = normalize_cookies([{
            'domain': '.Facebook.com', 'expirationDate': 1893456000,
            'hostOnly': False, 'httpOnly': True, 'name': 'c_user', 'path': '/',
            'sameSite': 'no_restriction', 'secure': True, 'session': False,
            'storeId': '0', 'value': 'abc',
        }])
        self.assertEqual(cookies[0]['domain'], '.facebook.com')
        self.assertEqual(cookies[0]['sameSite'], 'None')
        self.assertEqual(cookies[0]['expires'], 1893456000)
        playwright = playwright_cookies(cookies)[0]
        self.assertNotIn('hostOnly', playwright)
        self.assertNotIn('storeId', playwright)
        self.assertNotIn('session', playwright)
        session = normalize_cookies([{'domain': 'facebook.com', 'name': 'xs', 'value': '', 'session': True, 'sameSite': 'Lax'}])[0]
        selfNot = session.get('expires')
        self.assertIsNone(selfNot)
        self.assertTrue(session['session'])

    def test_cookie_rejects_duplicates_and_bad_samesite(self):
        raw = {'domain': 'facebook.com', 'name': 'a', 'value': 'b', 'sameSite': 'Lax'}
        with self.assertRaises(ValueError): normalize_cookies([raw, raw])
        with self.assertRaises(ValueError): normalize_cookies([{**raw, 'sameSite': 'invalid'}])

    def test_variations_reject_duplicate_text_and_keep_media_metadata(self):
        with self.assertRaises(ValueError):
            validate_variations([{'id': 'a', 'text': 'Olá'}, {'id': 'b', 'text': ' ola '}])
        values = validate_variations([{'id': 'a', 'text': 'Olá', 'photos': [{'id': 'abc123', 'kind': 'image', 'size': 10, 'name': 'foto.png'}]}])
        self.assertEqual(values[0]['photos'][0]['name'], 'foto.png')

    def test_logs_are_incremental_and_automatically_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            logs = LogManager(directory)
            logs.record('sub-1', 'inicio', url='https://www.facebook.com/groups/1/', reason='preparando', modal={'open': True, 'count': 1})
            logs.record('sub-1', 'resultado', status='incerto', reason='click_unknown', click_attempted=True)
            entries = logs.read_jsonl()
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[1]['submission_id'], 'sub-1')
            text = logs.txt_path.read_text(encoding='utf-8')
            self.assertIn('click_unknown', text)
            self.assertIn('modal_open=True', text)
            self.assertIn('modal_count=1', text)
            self.assertEqual(logs.jsonl_path.read_text(encoding='utf-8').count('\n'), 2)

    def test_repository_and_media_persist_locally(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = AppPaths(directory)
            repository = LocalRepository(paths)
            repository.set('settings.json', {**repository.get('settings.json'), 'delay_min': 10})
            self.assertEqual(LocalRepository(paths).get('settings.json')['delay_min'], 10)
            media = MediaManager(paths)
            payload = base64.b64encode(b'fake png bytes').decode()
            reference = media.add_data_url('data:image/png;base64,' + payload, 'foto.png')
            self.assertEqual(media.resolve(reference).read_bytes(), b'fake png bytes')
            media.remove(reference['id'])
            with self.assertRaises(FileNotFoundError): media.resolve(reference)


if __name__ == '__main__':
    unittest.main()
