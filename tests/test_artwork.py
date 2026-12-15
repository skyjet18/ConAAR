import io
import logging
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests
from PIL import Image, UnidentifiedImageError

from conaar.artwork import ArtworkLoader, MAX_BYTES, convert_image, load_image


def image_bytes(fmt):
    buffer = io.BytesIO()
    Image.new('RGB', (40, 20), (220, 30, 20)).save(buffer, format=fmt)
    return buffer.getvalue()


class ArtworkTest(unittest.TestCase):
    def test_load_local_png_and_jpeg_and_fit_cells(self):
        with tempfile.TemporaryDirectory() as directory:
            for fmt, name in (('PNG', 'cover.png'), ('JPEG', 'cover.jpg')):
                with open(os.path.join(directory, name), 'wb') as stream:
                    stream.write(image_bytes(fmt))
                image = load_image(name, directory, True)
                self.assertEqual(image.size, (40, 20))
                converted, palette = convert_image(image, 10, 4, 8)
                self.assertEqual(converted.size, (10, 5))
                self.assertEqual(len(palette), 8)
                self.assertGreater(palette[converted.getpixel((0, 0))][0], 200)

    def test_transparent_image_uses_panel_background(self):
        image = Image.new('RGBA', (2, 2), (255, 0, 0, 0))
        converted, palette = convert_image(image, 2, 2, 8)
        self.assertEqual(palette[converted.getpixel((0, 0))], (0, 0, 128))

    def test_remote_image_and_error_handling(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/missing':
                    self.send_error(404)
                    return
                data = image_bytes('PNG') if self.path == '/image' else b'invalid'
                self.send_response(200)
                self.send_header('Content-Length', str(MAX_BYTES + 1 if self.path == '/large' else len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        with patch.dict(os.environ, {'NO_PROXY': '127.0.0.1,localhost', 'no_proxy': '127.0.0.1,localhost'}):
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = 'http://127.0.0.1:{}'.format(server.server_port)
                self.assertEqual(load_image(url + '/image', '.', True).size, (40, 20))
                with self.assertRaises(ValueError):
                    load_image(url + '/large', '.', True)
                with self.assertRaises(UnidentifiedImageError):
                    load_image(url + '/invalid', '.', True)
                with self.assertRaises(requests.HTTPError):
                    load_image(url + '/missing', '.', True)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_background_loader_discards_stale_results_and_reuses_cache(self):
        started = threading.Event()
        release = threading.Event()
        first, second = object(), object()

        def load(source, path, verify):
            if source == 'first':
                started.set()
                release.wait(5)
                return first
            return second

        loader = ArtworkLoader('.', lambda: True)
        try:
            with patch('conaar.artwork.load_image', side_effect=load) as mocked:
                self.assertEqual(loader.select(1, 'first')[0], 'loading')
                self.assertTrue(started.wait(5))
                self.assertEqual(loader.select(2, 'second')[0], 'loading')
                release.set()
                deadline = time.monotonic() + 5
                state = loader.select(2, 'second')
                while state[0] == 'loading' and time.monotonic() < deadline:
                    time.sleep(0.01)
                    state = loader.select(2, 'second')
                self.assertEqual(state, ('ready', second))
                self.assertEqual(loader.select(3, None), ('empty', None))
                self.assertEqual(loader.select(2, 'second'), ('ready', second))
                self.assertEqual(mocked.call_count, 2)
                self.assertEqual(loader.select(4, 'second', False)[0], 'loading')
                deadline = time.monotonic() + 5
                state = loader.select(4, 'second', False)
                while state[0] == 'loading' and time.monotonic() < deadline:
                    time.sleep(0.01)
                    state = loader.select(4, 'second', False)
                self.assertEqual(state, ('ready', second))
                self.assertEqual(mocked.call_count, 3)
        finally:
            release.set()
            loader.close()
            if loader.thread:
                loader.thread.join(timeout=5)

    def test_failed_image_is_reported(self):
        loader = ArtworkLoader('.', lambda: True)
        previous_disable = logging.root.manager.disable
        logging.disable(logging.NOTSET)
        try:
            with patch('conaar.artwork.load_image', side_effect=OSError('bad image')):
                with self.assertLogs('conaar.artwork', level='WARNING'):
                    loader.select(1, 'bad.png')
                    deadline = time.monotonic() + 5
                    state = loader.select(1, 'bad.png')
                    while state[0] == 'loading' and time.monotonic() < deadline:
                        time.sleep(0.01)
                        state = loader.select(1, 'bad.png')
                    self.assertEqual(state, ('error', None))
        finally:
            logging.disable(previous_disable)
            loader.close()
            if loader.thread:
                loader.thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
