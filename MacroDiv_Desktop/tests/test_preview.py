import base64
import tempfile
import unittest
from email.message import Message
from unittest.mock import patch

from macrodiv.desktop import DesktopAPI
from macrodiv.preview import link_thumbnail


PNG_BYTES = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
)


class FakeResponse:
    def __init__(self, body, content_type, url):
        self.body = body
        self.url = url
        self.headers = Message()
        self.headers['Content-Type'] = content_type

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit=-1):
        return self.body if limit < 0 else self.body[:limit]

    def geturl(self):
        return self.url


class PreviewTests(unittest.TestCase):
    def test_attachment_preview_is_self_contained_and_has_no_path(self):
        payload = 'data:image/png;base64,' + base64.b64encode(PNG_BYTES).decode('ascii')
        with tempfile.TemporaryDirectory() as directory:
            api = DesktopAPI(data_dir=directory, defer_startup=True)
            saved = api.save_media(payload, 'foto.png')
            result = api.get_preview_media(saved['media'])
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['preview']['src'], payload)
            self.assertNotIn('path', result['preview'])
            self.assertNotIn(directory, str(result))
            missing = api.get_preview_media({'id': 'missing', 'kind': 'image'})
            self.assertFalse(missing['ok'])
            self.assertNotIn(directory, str(missing))
            api.close()

    def test_link_thumbnail_resolves_relative_open_graph_image(self):
        page_url = 'https://example.com/post'
        image_url = 'https://example.com/thumb.png'
        responses = {
            page_url: FakeResponse(b'<meta property="og:image" content="/thumb.png">', 'text/html; charset=utf-8', page_url),
            image_url: FakeResponse(PNG_BYTES, 'image/png', image_url),
        }

        def open_url(request, timeout):
            self.assertEqual(timeout, 6)
            return responses[request.full_url]

        with patch('macrodiv.preview.urlopen', side_effect=open_url):
            result = link_thumbnail(page_url)
        self.assertIsNotNone(result)
        self.assertEqual(result['kind'], 'image')
        self.assertTrue(result['src'].startswith('data:image/png;base64,'))

    def test_link_thumbnail_failure_is_a_clean_none(self):
        with patch('macrodiv.preview.urlopen', side_effect=OSError('offline')):
            self.assertIsNone(link_thumbnail('https://example.com/post'))
        self.assertIsNone(link_thumbnail('file:///tmp/not-a-link'))


if __name__ == '__main__':
    unittest.main()
