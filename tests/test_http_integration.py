import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from conaar.host import Host
from conaar.httpserver import AddonHttpRequestHandler


REPO = os.environ.get('CONAAR_ADDON_REPOSITORY', os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', 'archivczsk-doplnky')))


class Upstream(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/master'):
            data = (b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720\n'
                    b'low.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080\nhigh.m3u8\n')
        elif self.path.startswith('/manifest'):
            data = (b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">'
                    b'<Period><AdaptationSet id="video" contentType="video" mimeType="video/mp4">'
                    b'<Representation id="low" bandwidth="1000000" height="720">'
                    b'<BaseURL>video.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>')
        else:
            data = b'#EXTM3U\n#EXTINF:5,\nsegment.ts\n#EXT-X-ENDLIST\n'
        self.send_response(200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class HTTPIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proxy_env = patch.dict(os.environ, {'NO_PROXY': '127.0.0.1,localhost',
                                                'no_proxy': '127.0.0.1,localhost'})
        cls.proxy_env.start()
        cls.upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        cls.thread = threading.Thread(target=cls.upstream.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:{}'.format(cls.upstream.server_port)

    @classmethod
    def tearDownClass(cls):
        cls.upstream.shutdown()
        cls.upstream.server_close()
        cls.thread.join()
        cls.proxy_env.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hosts = []

    def tearDown(self):
        for host in self.hosts:
            host.close()
            self.assertFalse(host.server.thread.is_alive())
        self.temp.cleanup()

    def host(self, addon):
        host = Host(REPO, addon, self.temp.name, self.temp.name, language='en')
        self.hosts.append(host)
        return host

    def test_post_streaming_and_errors(self):
        host = self.host('plugin_video_tvlux')

        class Handler(AddonHttpRequestHandler):
            METHODS = ['GET', 'POST']

            def P_POST_echo(self, request, path):
                request.send_response(200)
                request.send_header('Content-Type', 'text/plain')
                request.write(request.get_header('X-Test').encode('ascii'))
                request.write(request.read())

            def P_failure(self, request, path):
                raise RuntimeError('fixture failure')

        host.server.register(Handler(host.addon))
        endpoint = host.server.endpoint(host.addon.id)
        request = Request(endpoint + '/echo', data=b'-body', headers={'X-Test': 'header'})
        with urlopen(request, timeout=5) as response:
            self.assertEqual(response.headers['Transfer-Encoding'], 'chunked')
            self.assertEqual(response.read(), b'header-body')
        for path, code in (('/missing', 404), ('/failure', 500)):
            with self.assertRaises(HTTPError) as error:
                urlopen(endpoint + path, timeout=5)
            self.assertEqual(error.exception.code, code)
            error.exception.close()

    def test_tvlux_hls_proxy(self):
        host = self.host('plugin_video_tvlux')
        bridge = host.load()
        result = bridge.run(None, bridge.action(bridge.provider.resolve_streams,
                                               video_title='Live', url=self.base + '/master'))
        self.assertEqual(result[0]['kind'], 'playlist')
        with urlopen(result[0]['items'][0]['url'], timeout=5) as response:
            self.assertEqual(response.headers['Content-Type'], 'application/vnd.apple.mpegurl')
            manifest = response.read().decode('utf-8')
        self.assertIn('BANDWIDTH=2000000', manifest)
        self.assertNotIn('BANDWIDTH=1000000', manifest)
        self.assertIn(self.base + '/high.m3u8', manifest)

    def test_ivysilani_hls_and_dash_proxy(self):
        host = self.host('plugin_video_ivysilani')
        bridge = host.load()
        hls = bridge.run(None, bridge.action(bridge.provider.resolve_streams,
                                            manifest_url=self.base + '/master?streamType=hls',
                                            title='HLS'))
        with urlopen(hls[0]['items'][0]['url'], timeout=5) as response:
            self.assertIn(b'#EXTM3U', response.read())
        dash = bridge.run(None, bridge.action(bridge.provider.resolve_streams,
                                             manifest_url=self.base + '/manifest', title='DASH'))
        with urlopen(dash[0]['url'], timeout=5) as response:
            self.assertEqual(response.headers['Content-Type'], 'application/dash+xml')
            self.assertIn(b'<MPD', response.read())


if __name__ == '__main__':
    unittest.main()
