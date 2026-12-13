import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rgagent.web import serve


class FakeServer:
    def __init__(self, address, handler):
        self.handler = handler
    def serve_forever(self): pass
    def server_close(self): pass


class WebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = None
        def factory(address, handler):
            self.server = FakeServer(address, handler)
            return self.server
        with patch('rgagent.web.ThreadingHTTPServer', side_effect=factory):
            serve(Path(self.tmp.name), 8765)

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, method, path, body=None, token=None, host='127.0.0.1:8765'):
        h = object.__new__(self.server.handler)
        raw = json.dumps(body or {}).encode()
        h.path = path
        h.headers = {'Host':host, 'Content-Length':str(len(raw))}
        if token: h.headers['X-Agent-Token'] = token
        h.rfile = io.BytesIO(raw)
        h.wfile = io.BytesIO()
        h.send_response = lambda s: setattr(h, 'status', s)
        h.send_header = lambda *a: None
        h.end_headers = lambda: None
        getattr(h, 'do_'+method)()
        return h.status, h.wfile.getvalue()

    def token(self):
        status, page = self.call('GET','/')
        self.assertEqual(status,200)
        return re.search(rb"const token='([^']+)'",page)[1].decode()

    def test_html_and_host_guard(self):
        self.assertTrue(self.token())
        self.assertEqual(self.call('GET','/',host='evil.example')[0],403)

    def test_post_token_required(self):
        self.assertEqual(self.call('POST','/ask',{'question':'bugün ilanlar','scope':'various'})[0],403)

    def test_ask_and_download(self):
        status, raw=self.call('POST','/ask',{'question':'son 10 günde mimarlık kadrosu','scope':'various'},self.token())
        self.assertEqual(status,200)
        result=json.loads(raw)
        self.assertEqual(result['incomplete'],10)
        self.assertIn("'ilan yok' denemez", result['answer'])
        status, md=self.call('GET','/report?name='+result['report'])
        self.assertEqual(status,200)
        self.assertIn('Gün gün'.encode(),md)

    def test_path_traversal_rejected(self):
        self.assertEqual(self.call('GET','/report?name=../../README.md')[0],400)

    def test_invalid_question(self):
        self.assertEqual(self.call('POST','/ask',{'question':'son 0 gün mimarlık','scope':'various'},self.token())[0],400)

    def test_keyword_search_starts_refresh_and_returns_cache(self):
        with patch('rgagent.web.threading.Thread') as thread:
            status, raw = self.call('POST','/search',{'keyword':'mimar','days':3},self.token())
        self.assertEqual(status,200)
        result=json.loads(raw)
        self.assertTrue(result['refreshing'])
        self.assertEqual(result['result']['query']['terms'],['mimar'])
        self.assertFalse(result['result']['query']['job'])
        self.assertEqual(result['result']['incomplete'],3)
        thread.return_value.start.assert_called_once()

    def test_recent_archive_search_skips_network(self):
        from rgagent.core import Store, today
        store=Store(self.tmp.name)
        store.scan(today(),'4','ok',1,1)
        store.close()
        with patch('rgagent.web.threading.Thread') as thread:
            status, raw=self.call('POST','/search',{'keyword':'mimar','days':1},self.token())
        self.assertEqual(status,200)
        self.assertFalse(json.loads(raw)['refreshing'])
        thread.assert_not_called()

    def test_keyword_invalid_range(self):
        self.assertEqual(self.call('POST','/search',{'keyword':'mimar','days':10},self.token())[0],400)


if __name__=='__main__': unittest.main()
