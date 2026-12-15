"""Load and convert addon artwork without blocking terminal navigation."""
import io
import logging
import os
import threading
from collections import OrderedDict
from urllib.parse import unquote, urlsplit

import requests
from PIL import Image, ImageOps


log = logging.getLogger('conaar.artwork')
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 20 * 1000 * 1000
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/106.0.0.0 Safari/537.36')


def load_image(source, addon_path, verify_ssl):
    parts = urlsplit(source)
    if parts.scheme in ('http', 'https'):
        with requests.get(source, headers={'User-Agent': USER_AGENT}, verify=verify_ssl,
                          timeout=(5, 10), stream=True) as response:
            response.raise_for_status()
            content_length = response.headers.get('Content-Length')
            if content_length and int(content_length) > MAX_BYTES:
                raise ValueError('Image exceeds the download size limit')
            data = bytearray()
            for chunk in response.iter_content(64 * 1024):
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise ValueError('Image exceeds the download size limit')
        image_file = io.BytesIO(data)
    elif parts.scheme == 'file' and parts.netloc in ('', 'localhost'):
        image_file = unquote(parts.path)
    elif not parts.scheme:
        image_file = source if os.path.isabs(source) else os.path.join(addon_path, source)
    else:
        raise ValueError('Unsupported image source')

    if isinstance(image_file, str) and os.path.getsize(image_file) > MAX_BYTES:
        raise ValueError('Image exceeds the file size limit')
    with Image.open(image_file) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError('Image exceeds the pixel limit')
        image = ImageOps.exif_transpose(image)
        image.thumbnail((800, 800), Image.Resampling.LANCZOS)
        return image.convert('RGBA')


def convert_image(image, width, height, colors):
    """Fit artwork in terminal cells and quantize it for half-block rendering."""
    image = image.convert('RGBA')
    image.thumbnail((width, height * 2), Image.Resampling.LANCZOS)
    background = Image.new('RGBA', image.size, (0, 0, 128, 255))
    background.alpha_composite(image)
    image = background.convert('RGB').quantize(colors=colors, method=Image.Quantize.MEDIANCUT)
    palette = image.getpalette()
    palette += [0] * max(0, colors * 3 - len(palette))
    rgb = [tuple(palette[index * 3:index * 3 + 3]) for index in range(colors)]
    return image, rgb


class ArtworkLoader:
    def __init__(self, addon_path, verify_ssl):
        self.addon_path = addon_path
        self.verify_ssl = verify_ssl
        self.condition = threading.Condition()
        self.cache = OrderedDict()
        self.selection = None
        self.generation = 0
        self.pending = None
        self.state = ('empty', None)
        self.thread = None
        self.closed = False

    def select(self, selection, source, use_cache=True):
        with self.condition:
            key = (selection, source)
            if key != self.selection:
                self.selection = key
                self.generation += 1
                self.pending = None
                if not source:
                    self.state = ('empty', None)
                elif use_cache and source in self.cache:
                    self.cache.move_to_end(source)
                    self.state = ('ready', self.cache[source])
                else:
                    self.state = ('loading', None)
                    self.pending = (self.generation, source, use_cache)
                    if self.thread is None:
                        self.thread = threading.Thread(target=self._worker, daemon=True)
                        self.thread.start()
                    self.condition.notify()
            return self.state

    def _worker(self):
        while True:
            with self.condition:
                while self.pending is None and not self.closed:
                    self.condition.wait()
                if self.closed:
                    return
                generation, source, use_cache = self.pending
                self.pending = None
            try:
                image = load_image(source, self.addon_path, self.verify_ssl())
            except (OSError, ValueError, requests.RequestException, Image.DecompressionBombError):
                log.warning('Could not load artwork', exc_info=True)
                state = ('error', None)
            else:
                state = ('ready', image)
            with self.condition:
                if generation == self.generation and not self.closed:
                    self.state = state
                    if state[0] == 'ready' and (use_cache or source in self.cache):
                        self.cache[source] = image
                        self.cache.move_to_end(source)
                        while len(self.cache) > 16:
                            self.cache.popitem(last=False)

    def close(self):
        with self.condition:
            self.closed = True
            self.pending = None
            self.condition.notify_all()
