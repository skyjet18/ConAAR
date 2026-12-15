"""Addon HTTP routing compatible with the ArchivCZSK request interface."""
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


log = logging.getLogger(__name__)


class AddonHttpRequestHandler:
    @staticmethod
    def addonIdToEndpoint(addon_id):
        for prefix in ('plugin.video.', 'script.module.', 'tools.'):
            if addon_id.startswith(prefix):
                addon_id = addon_id[len(prefix):]
                break
        return addon_id.replace('.', '-').replace('_', '-')

    def __init__(self, addon):
        self.addon = addon
        self.name = self.addonIdToEndpoint(addon.id)
        self.prefix_len = len(self.name) + 2

    def get_relative_path(self, request):
        return request.path[self.prefix_len:]

    def get_endpoint(self, request, relative=False):
        endpoint = '/' + self.name
        return endpoint if relative else 'http://{}{}'.format(
            request.headers.get('Host', '127.0.0.1:{}'.format(request.server.server_port)), endpoint)

    def reply_error404(self, request):
        request.send_response(404)
        request.send_header('Content-Type', 'text/plain; charset=utf-8')
        return b'Addon endpoint not found'

    def reply_error500(self, request):
        request.send_response(500)
        request.send_header('Content-Type', 'text/plain; charset=utf-8')
        return b'Addon request failed'

    def reply_redirect(self, request, redirect_url):
        request.send_response(302)
        request.send_header('Location', redirect_url)
        request.send_header('Content-Type', 'text/plain')

    def reply_ok(self, request, data, content_type=None, raw=False):
        request.send_response(200)
        if content_type:
            request.send_header('Content-Type', content_type)
        return data if raw or not isinstance(data, str) else data.encode('utf-8')

    def default_handler(self, request, path):
        return self.reply_error404(request)

    def render(self, request):
        path_full = self.get_relative_path(request)
        path = path_full.split('/')[0]
        method = '' if request.command == 'GET' else request.command + '_'
        handler = getattr(self, 'P_{}{}'.format(method, path), None)
        data = handler(request, path_full[len(path) + 1:]) if callable(handler) else self.default_handler(request, path_full)
        return data.encode('utf-8') if isinstance(data, str) else data

    def run_in_reactor(self, fn, *args, **kwargs):
        return fn(*args, **kwargs)


class Request(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 12

    def setup(self):
        super().setup()
        self.streaming = False

    def dispatch(self):
        self.streaming = False
        endpoint = self.path.split('/')[1]
        handler = self.server.handlers.get(endpoint)
        if handler is None or self.command not in getattr(handler, 'METHODS', ['GET']):
            self.send_error(404)
            return
        try:
            body = handler.render(self)
            if self.streaming:
                self.write(body)
                self.wfile.write(b'0\r\n\r\n')
            else:
                body = body or b''
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            log.debug('HTTP client disconnected')
        except Exception:
            log.exception('Addon HTTP request failed: %s', self.path)
            if not self.streaming:
                self._headers_buffer = []
                self.send_error(500)
            else:
                self.close_connection = True

    do_GET = dispatch
    do_POST = dispatch

    def read(self, size=None):
        if size is None:
            length = self.headers.get('Content-Length')
            if length is None:
                raise ValueError('No body content length received')
            size = int(length)
        return self.rfile.read(size)

    def write(self, data):
        if not self.streaming:
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            self.streaming = True
        if data:
            self.wfile.write(('{:X}\r\n'.format(len(data))).encode('ascii'))
            self.wfile.write(data)
            self.wfile.write(b'\r\n')
            self.wfile.flush()

    def get_header(self, name, default_value=None):
        return self.headers.get(name, default_value)

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)


class AddonServer:
    def __init__(self, port=0):
        self.server = ThreadingHTTPServer(('127.0.0.1', port), Request)
        self.server.daemon_threads = True
        self.server.handlers = {}
        self.thread = threading.Thread(target=self.server.serve_forever, name='conaar-http', daemon=True)
        self.thread.start()

    def endpoint(self, addon_id, relative=False):
        path = '/' + AddonHttpRequestHandler.addonIdToEndpoint(addon_id)
        return path if relative else 'http://127.0.0.1:{}{}'.format(self.server.server_port, path)

    def register(self, handler):
        if handler.name in self.server.handlers:
            raise ValueError('Duplicate addon HTTP endpoint: ' + handler.name)
        self.server.handlers[handler.name] = handler

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
