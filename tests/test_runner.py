import json
import io
import importlib
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from types import ModuleType, SimpleNamespace

from conaar.host import Host, Settings
from conaar.httpserver import AddonHttpRequestHandler, Request as ServerRequest
from conaar.ui import ConsoleUI


REPO = os.environ.get('CONAAR_ADDON_REPOSITORY', os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', '..', 'archivczsk-doplnky')))
logging.disable(logging.CRITICAL)


class FixtureResponse:
    def __init__(self, url):
        self.url = url
        self.status_code = 200
        self.cookies = {}
        self.headers = {}
        if '/master' in url:
            self.content = (b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720\n'
                            b'low.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080\nhigh.m3u8\n')
        elif '/manifest' in url:
            self.content = (b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">'
                            b'<Period><AdaptationSet id="video" contentType="video" mimeType="video/mp4">'
                            b'<Representation id="low" bandwidth="1000000" height="720">'
                            b'<BaseURL>video.mp4</BaseURL></Representation></AdaptationSet></Period></MPD>')
        else:
            self.content = b'#EXTM3U\n#EXTINF:5,\nsegment.ts\n#EXT-X-ENDLIST\n'
        self.text = self.content.decode()

    def raise_for_status(self):
        pass


class FixtureRequest:
    def __init__(self, path, command='GET', headers=None, body=b''):
        self.path, self.command, self.headers, self.body = path, command, headers or {}, body
        self.status, self.response_headers, self.chunks = None, {}, []

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.response_headers[name] = value

    def get_header(self, name, default_value=None):
        return self.headers.get(name, default_value)

    def read(self, size=None):
        return self.body

    def write(self, data):
        self.chunks.append(data)


class HostTest(unittest.TestCase):
    base = 'http://fixture.invalid'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.hosts = []

    def tearDown(self):
        for host in self.hosts:
            host.close()
        self.temp.cleanup()

    def host(self, addon):
        host = Host(REPO, addon, self.temp.name, self.temp.name, language='en')
        self.hosts.append(host)
        return host

    def test_ivysilani_root_search_and_settings(self):
        host = self.host('plugin.video.ivysilani')
        bridge = host.load()
        items = bridge.run(None, {})
        self.assertIn('Search', [item['title'] for item in items])
        self.assertTrue(bridge.provider.resources_dir.endswith('plugin_video_ivysilani/resources'))
        self.assertEqual(host.addon.get_setting('subtitles'), 'embedded')
        host.addon.set_setting('subtitles', 'disabled')
        other = self.host('plugin_video_ivysilani')
        self.assertEqual(other.addon.get_setting('subtitles'), 'disabled')
        bridge.provider.search = lambda keyword, search_id: bridge.provider.add_dir(
            keyword, cmd=lambda: None)
        host.text = lambda *args: 'test search'
        search = next(item for item in items if item['title'] == 'Search')
        result = bridge.run(None, search['action'])
        self.assertEqual(result[0]['title'], 'test search')

    def test_tvlux_hls_resolution_and_real_proxy(self):
        host = self.host('plugin_video_tvlux')
        bridge = host.load()
        root = bridge.run(None, {})
        self.assertIn('TV Lux live', [item['title'] for item in root])
        with patch('requests.sessions.Session.request', side_effect=lambda session, method, url, **kwargs: FixtureResponse(url)):
            items = bridge.run(None, bridge.action(bridge.provider.resolve_streams,
                                                   video_title='Live', url=self.base + '/master'))
        self.assertEqual(items[0]['kind'], 'playlist')
        self.assertEqual(len(items[0]['items']), 2)
        url = items[0]['items'][0]['url']
        request = FixtureRequest(urlsplit(url).path)
        with patch.object(bridge.http_handler.req_session, 'get', side_effect=lambda url, **kwargs: FixtureResponse(url)):
            body = bridge.http_handler.render(request).decode()
        self.assertEqual(request.status, 200)
        self.assertIn('#EXTM3U', body)
        self.assertIn('BANDWIDTH=2000000', body)
        self.assertNotIn('BANDWIDTH=1000000', body)

    def test_ivysilani_hls_and_dash(self):
        host = self.host('plugin_video_ivysilani')
        bridge = host.load()
        with patch('requests.sessions.Session.request', side_effect=lambda session, method, url, **kwargs: FixtureResponse(url)):
            hls = bridge.run(None, bridge.action(bridge.provider.resolve_streams,
                                                  manifest_url=self.base + '/master?streamType=hls',
                                                  title='HLS'))
        self.assertEqual(hls[0]['kind'], 'playlist')
        request = FixtureRequest(urlsplit(hls[0]['items'][0]['url']).path)
        with patch.object(bridge.http_handler.req_session, 'get', side_effect=lambda url, **kwargs: FixtureResponse(url)):
            self.assertIn(b'#EXTM3U', bridge.http_handler.render(request))
        with patch('requests.sessions.Session.request', side_effect=lambda session, method, url, **kwargs: FixtureResponse(url)):
            dash = bridge.run(None, bridge.action(bridge.provider.resolve_streams,
                                                   manifest_url=self.base + '/manifest', title='DASH'))
        self.assertEqual(dash[0]['kind'], 'play')
        request = FixtureRequest(urlsplit(dash[0]['url']).path)
        with patch.object(bridge.http_handler.req_session, 'get', side_effect=lambda url, **kwargs: FixtureResponse(url)):
            self.assertIn(b'<MPD', bridge.http_handler.render(request))

    def test_http_request_contract(self):
        host = self.host('plugin_video_tvlux')

        class Handler(AddonHttpRequestHandler):
            METHODS = ['GET', 'POST']

            def P_POST_echo(self, request, path):
                request.send_response(200)
                request.send_header('Content-Type', 'text/plain')
                request.write(request.get_header('X-Test').encode())
                request.write(request.read())

        host.server.register(Handler(host.addon))
        url = host.server.endpoint(host.addon.id)
        handler = host.server.server.handlers['tvlux']
        request = FixtureRequest(urlsplit(url).path + '/echo', 'POST', {'X-Test': 'header'}, b'-body')
        handler.render(request)
        self.assertEqual(request.status, 200)
        self.assertEqual(b''.join(request.chunks), b'header-body')
        request = FixtureRequest(urlsplit(url).path + '/missing')
        handler.render(request)
        self.assertEqual(request.status, 404)

    def test_legacy_addon_reports_unsupported(self):
        with self.assertRaisesRegex(ValueError, 'tools.xbmc'):
            self.host('plugin_video_aktualne')

    def test_repository_symlink(self):
        repository = os.path.join(self.temp.name, 'addons')
        os.symlink(REPO, repository)
        host = Host(repository, 'plugin_video_tvlux', self.temp.name, self.temp.name)
        self.hosts.append(host)
        self.assertEqual(host.addon.id, 'plugin.video.tvlux')

    def test_archivczsk_addon_lookup_and_data_paths(self):
        host = self.host('plugin_video_tvlux')
        host.load()
        from conaar.host import ArchivCZSK as ConsoleArchivCZSK
        from tools_archivczsk import ArchivCZSK
        self.assertIs(ArchivCZSK, ConsoleArchivCZSK)
        self.assertIs(ArchivCZSK.get_addon('plugin.video.tvlux'), host.addon)
        tools = ArchivCZSK.get_addon('tools.cenc')
        self.assertIs(tools, ArchivCZSK.get_addon('tools.cenc'))
        self.assertEqual(tools.get_info('id'), 'tools.cenc')
        self.assertEqual(tools.get_info('name'), 'Content encryption support')
        self.assertEqual(tools.get_info('path'), os.path.join(REPO, 'tools_cenc'))
        self.assertEqual(tools.get_info('data_path'), os.path.join(self.temp.name, 'tools.cenc'))
        self.assertEqual(tools.get_info('tmp_path'), self.temp.name)
        self.assertEqual(tools.get_info('type'), 'tools')
        self.assertIsNone(tools.get_info('not-a-field'))
        self.assertTrue(os.path.isdir(tools.get_info('data_path')))
        self.assertEqual(ArchivCZSK.get_addon('plugin.video.stream-cinema').get_info('id'),
                         'plugin.video.stream-cinema')
        with self.assertRaises(KeyError):
            ArchivCZSK.get_addon('tools.missing')
        with self.assertRaises(KeyError):
            ArchivCZSK.get_addon('../invalid')

        other_data = os.path.join(self.temp.name, 'other')
        other = Host(REPO, 'plugin_video_tvlux', other_data, self.temp.name, language='en')
        self.hosts.append(other)
        with patch('conaar.host.importlib.import_module', side_effect=ImportError('fixture')):
            with self.assertRaises(ImportError):
                other.load()
        self.assertIs(ArchivCZSK.get_addon('tools.cenc'), tools)
        other.load()
        self.assertEqual(ArchivCZSK.get_addon('tools.cenc').get_info('data_path'),
                         os.path.join(other_data, 'tools.cenc'))
        other.close()
        self.hosts.remove(other)
        self.assertIs(ArchivCZSK.get_addon('tools.cenc'), tools)

    def test_addon_lookup_is_active_while_addon_imports(self):
        host = self.host('plugin_video_tvlux')
        expected = os.path.join(self.temp.name, 'tools.cenc')

        def import_addon(name, package):
            from tools_archivczsk import ArchivCZSK
            self.assertEqual(ArchivCZSK.get_addon('tools.cenc').get_info('data_path'), expected)
            return SimpleNamespace(main=lambda addon: SimpleNamespace(
                run=lambda *args: [], shutdown=lambda: None))

        with patch('conaar.host.importlib.import_module', side_effect=import_addon):
            host.load()

    def test_cenc_modules_use_conaar_addon_data_path(self):
        host = self.host('plugin_video_tvlux')
        host.load()
        names = {
            'tools_cenc.pr.cdm': None,
            'tools_cenc.pr.cdm.cdm': ('Cdm',),
            'tools_cenc.pr.cdm.device': ('Device',),
            'tools_cenc.pr.cdm.system': None,
            'tools_cenc.pr.cdm.system.pssh': ('PSSH',),
            'tools_cenc.pr.cdm.system.util': ('Util',),
            'tools_cenc.wvl3.cdm': ('cdm', 'deviceconfig'),
        }
        modules = {}
        for name, attributes in names.items():
            module = ModuleType(name)
            module.__path__ = []
            for attribute in attributes or ():
                setattr(module, attribute, object())
            modules[name] = module
        with patch.dict(sys.modules, modules):
            for name in ('tools_cenc.pr.prdecryptcustom', 'tools_cenc.wvl3.wvdecryptcustom'):
                sys.modules.pop(name, None)
                module = importlib.import_module(name)
                self.assertEqual(module.DATA_PATH, os.path.join(self.temp.name, 'tools.cenc'))

    def test_setting_types_and_notifiers(self):
        path = os.path.join(self.temp.name, 'settings.xml')
        with open(path, 'w', encoding='utf-8') as stream:
            stream.write('<settings><setting id="flag" type="bool" default="false"/>'
                         '<setting id="num" type="number" default="12"/></settings>')
        destination = os.path.join(self.temp.name, 'config.json')
        settings = Settings(path, destination)
        changes = []
        settings.add_change_notifier(['flag'], lambda *args: changes.append(args))
        settings.set_setting('flag', True)
        self.assertEqual(changes, [('flag', True)])
        self.assertEqual(Settings(path, destination).get_setting('num'), 12)
        with open(destination, encoding='utf-8') as stream:
            self.assertTrue(json.load(stream)['flag'])
        with self.assertRaises(ValueError):
            settings.set_setting('flag', 'not-a-boolean')

    def test_dependency_versions_are_checked(self):
        repository = os.path.join(self.temp.name, 'repo')
        addon_dir = os.path.join(repository, 'plugin_video_fixture')
        dependency_dir = os.path.join(repository, 'tools_fixture')
        os.makedirs(addon_dir)
        os.makedirs(dependency_dir)
        with open(os.path.join(addon_dir, 'addon.xml'), 'w', encoding='utf-8') as stream:
            stream.write('<addon id="plugin.video.fixture" name="Fixture" version="1">'
                         '<requires><import addon="tools.fixture" version="2.1"/></requires>'
                         '<extension point="archivczsk.addon.video"/></addon>')
        with open(os.path.join(dependency_dir, 'addon.xml'), 'w', encoding='utf-8') as stream:
            stream.write('<addon id="tools.fixture" version="2.0"/>')
        with self.assertRaisesRegex(ValueError, 'requires version 2.1'):
            Host(repository, 'plugin_video_fixture', self.temp.name, self.temp.name)

    def test_injection_login_actions_and_cancellation(self):
        host = self.host('plugin_video_tvlux')
        host.load()
        from tools_archivczsk.contentprovider.conaar_provider import ConaarContentProvider
        from tools_archivczsk.contentprovider.exception import AddonSilentExitException
        from tools_archivczsk.contentprovider.provider import CommonContentProvider

        class FakeProvider(CommonContentProvider):
            def __init__(self):
                self.injected = (self.data_dir, self.get_addon_id())
                CommonContentProvider.__init__(self)
                self.login_settings_names = ('loading_timeout',)
                self.add_initialised_callback(self.initialise)
                self.initialised_count = 0

            def initialise(self):
                self.initialised_count += 1

            def root(self):
                self.add_dir('Folder', cmd=self.streams)

            def streams(self):
                self.add_play('one', 'https://example.invalid/one', settings={'headers': {'X-Test': 'v'}})
                self.add_play('two', 'https://example.invalid/two')

        bridge = ConaarContentProvider(FakeProvider, host.addon)
        self.assertNotIn('__new__', FakeProvider.__dict__)
        self.assertEqual(bridge.provider.injected, (host.addon.data_dir, host.addon.id))
        self.assertEqual(bridge.provider.initialised_count, 1)
        folder = bridge.run(None, {})[0]
        playlist = bridge.run(None, folder['action'])[0]
        self.assertEqual(playlist['kind'], 'playlist')
        self.assertEqual(playlist['items'][0]['settings']['headers']['X-Test'], 'v')
        host.addon.set_setting('loading_timeout', 20)
        self.assertFalse(bridge.logged_in)
        bridge.run(None, {})
        self.assertEqual(bridge.provider.initialised_count, 1)
        self.assertIsNone(bridge.run(None, bridge.action(lambda: (_ for _ in ()).throw(AddonSilentExitException()))))

    def test_autogenerated_playlist_variant_titles(self):
        host = self.host('plugin_video_tvlux')
        host.load()
        from tools_archivczsk.contentprovider.conaar_provider import ConaarContentProvider
        from tools_archivczsk.contentprovider.provider import CommonContentProvider

        lazy_info = lambda: {'plot': 'lazy'}

        class FakeProvider(CommonContentProvider):
            def root(self):
                self.add_play('Stream', 'https://example.invalid/one', info_labels={
                    'quality': '1080p', 'bandwidth': 2500000, 'vcodec': 'h264',
                    'acodec': 'aac', 'lang': 'cs'})
                self.add_play('Stream', 'https://example.invalid/two', info_labels={
                    'bandwidth': 100, 'lang': 'sk', 'title': 'Original'})
                self.add_play('Lazy', 'https://example.invalid/three', info_labels=lazy_info)
                self.add_play('Low', 'https://example.invalid/four', info_labels={'bandwidth': '101'})

            def single(self):
                self.add_play('Single', 'https://example.invalid/single', info_labels={'quality': '720p'})

            def explicit(self):
                self.add_play('Direct', 'https://example.invalid/direct', playlist_autogen=False)
                self.add_playlist('Manual').add_play('Manual item', 'https://example.invalid/manual')

        bridge = ConaarContentProvider(FakeProvider, host.addon)
        playlist = bridge.run(None, {})[0]
        self.assertEqual(playlist['title'], 'Stream')
        self.assertEqual([item['title'] for item in playlist['items']], [
            '[1] [1080p] [2.5 MBit/s] [h264] [aac] [cs] Stream',
            '[2] [sk] Stream', '[3] Lazy', '[4] [0.0 MBit/s] Low'])
        self.assertEqual(playlist['items'][0]['info']['title'], 'Stream')
        self.assertEqual(playlist['items'][1]['info']['title'], 'Original')
        self.assertIs(playlist['items'][2]['info'], lazy_info)

        single = bridge.run(None, bridge.action(bridge.provider.single))[0]
        self.assertEqual(single['title'], 'Single')
        self.assertNotIn('title', single['info'])
        direct, manual = bridge.run(None, bridge.action(bridge.provider.explicit))
        self.assertEqual(direct['title'], 'Direct')
        self.assertEqual(manual['items'][0]['title'], 'Manual item')

    def test_request_dispatch_encodes_streamed_body(self):
        host = self.host('plugin_video_tvlux')

        class Handler(AddonHttpRequestHandler):
            def P_stream(self, request, path):
                request.send_response(200)
                request.write(b'abc')
                return b'de'

        handler = Handler(host.addon)
        request = object.__new__(ServerRequest)
        request.path = '/tvlux/stream'
        request.command = 'GET'
        request.server = SimpleNamespace(handlers={'tvlux': handler})
        request.wfile = io.BytesIO()
        headers = []
        request.send_response = lambda status: headers.append(('status', status))
        request.send_header = lambda name, value: headers.append((name, value))
        request.end_headers = lambda: None
        request.dispatch()
        self.assertEqual(request.wfile.getvalue(), b'3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n')
        self.assertIn(('Transfer-Encoding', 'chunked'), headers)

    def test_archivczsk_selector_delegates_to_existing_provider(self):
        code = '''
import sys, types
sys.path.insert(0, sys.argv[1])
for name in ("Plugins", "Plugins.Extensions", "Plugins.Extensions.archivCZSK",
             "Plugins.Extensions.archivCZSK.engine"):
    module = types.ModuleType(name)
    module.__path__ = []
    sys.modules[name] = module
core_client = object()
sys.modules["Plugins.Extensions.archivCZSK.engine"].client = core_client
core = types.ModuleType("Plugins.Extensions.archivCZSK.archivczsk")
core.ArchivCZSK = object()
sys.modules[core.__name__] = core
httpserver = types.ModuleType("Plugins.Extensions.archivCZSK.engine.httpserver")
httpserver.AddonHttpRequestHandler = object
sys.modules[httpserver.__name__] = httpserver
installer = types.ModuleType("tools_archivczsk.player.installer")
installer.run_exteplayer3_check_service = lambda: None
sys.modules[installer.__name__] = installer
module = types.ModuleType("tools_archivczsk.contentprovider.archivczsk_provider")
module.ArchivCZSKContentProvider = lambda *args, **kwargs: (args, kwargs)
sys.modules[module.__name__] = module
from tools_archivczsk import ArchivCZSK, ArchivCZSKContentProvider, client
assert client is core_client
assert ArchivCZSK is core.ArchivCZSK
assert ArchivCZSKContentProvider("provider", "addon", x=1) == (("provider", "addon"), {"x": 1})
'''
        subprocess.run([sys.executable, '-c', code, REPO], check=True)

    def test_console_client_is_shared_with_cenc(self):
        host = self.host('plugin_video_ivysilani')
        host.load()
        from conaar.host import client as console_client
        from tools_archivczsk import client
        from tools_cenc import prdecrypt, wvdecrypt
        self.assertIs(client, console_client)
        self.assertIs(prdecrypt.client, client)
        self.assertIs(wvdecrypt.client, client)

    def test_core_client_when_cenc_is_imported_first(self):
        code = '''
import logging, sys, types
logging.disable(logging.CRITICAL)
sys.path.insert(0, sys.argv[1])
for name in ("Plugins", "Plugins.Extensions", "Plugins.Extensions.archivCZSK",
             "Plugins.Extensions.archivCZSK.engine"):
    module = types.ModuleType(name)
    module.__path__ = []
    sys.modules[name] = module
core_client = types.SimpleNamespace(log=logging.getLogger("core"))
sys.modules["Plugins.Extensions.archivCZSK.engine"].client = core_client
core = types.ModuleType("Plugins.Extensions.archivCZSK.archivczsk")
core.ArchivCZSK = object()
sys.modules[core.__name__] = core
httpserver = types.ModuleType("Plugins.Extensions.archivCZSK.engine.httpserver")
httpserver.AddonHttpRequestHandler = object
sys.modules[httpserver.__name__] = httpserver
version = types.ModuleType("Plugins.Extensions.archivCZSK.version")
version.version = "4.0.0"
sys.modules[version.__name__] = version
installer = types.ModuleType("tools_archivczsk.player.installer")
installer.run_exteplayer3_check_service = lambda: None
sys.modules[installer.__name__] = installer
from tools_cenc import prdecrypt, wvdecrypt
from tools_archivczsk import ArchivCZSK, client
assert client is core_client
assert ArchivCZSK is core.ArchivCZSK
assert prdecrypt.client is core_client
assert wvdecrypt.client is core_client
'''
        subprocess.run([sys.executable, '-c', code, REPO], check=True)

    def test_archivczsk_package_still_starts_player_service(self):
        code = '''
import importlib, sys, types
for name in ("Plugins", "Plugins.Extensions", "Plugins.Extensions.archivCZSK",
             "Plugins.Extensions.archivCZSK.engine",
             "tools_archivczsk.player"):
    module = types.ModuleType(name)
    module.__path__ = []
    sys.modules[name] = module
sys.modules["Plugins.Extensions.archivCZSK.engine"].client = object()
core = types.ModuleType("Plugins.Extensions.archivCZSK.archivczsk")
core.ArchivCZSK = object()
sys.modules[core.__name__] = core
httpserver = types.ModuleType("Plugins.Extensions.archivCZSK.engine.httpserver")
httpserver.AddonHttpRequestHandler = object
sys.modules[httpserver.__name__] = httpserver
version = types.ModuleType("Plugins.Extensions.archivCZSK.version")
version.version = "4.0"
sys.modules[version.__name__] = version
installer = types.ModuleType("tools_archivczsk.player.installer")
calls = []
installer.run_exteplayer3_check_service = lambda: calls.append(True)
sys.modules[installer.__name__] = installer
sys.path.insert(0, sys.argv[1])
import tools_archivczsk
assert calls == [True]
'''
        subprocess.run([sys.executable, '-c', code, REPO], check=True)

    def test_core_installer_can_import_host_interfaces_during_package_initialization(self):
        code = '''
import importlib, logging, sys, types
for name in ("Plugins", "Plugins.Extensions", "Plugins.Extensions.archivCZSK",
             "Plugins.Extensions.archivCZSK.engine"):
    module = types.ModuleType(name)
    module.__path__ = []
    sys.modules[name] = module
calls = []
addon = types.SimpleNamespace(
    bgservice=types.SimpleNamespace(run_in_loop=lambda *args: calls.append(args[0])),
    add_global_change_notifier=lambda *args, **kwargs: None)
core = types.ModuleType("Plugins.Extensions.archivCZSK.archivczsk")
core.ArchivCZSK = types.SimpleNamespace(get_addon=lambda name: addon)
sys.modules[core.__name__] = core
httpserver = types.ModuleType("Plugins.Extensions.archivCZSK.engine.httpserver")
httpserver.AddonHttpRequestHandler = object
sys.modules[httpserver.__name__] = httpserver
client = types.ModuleType("Plugins.Extensions.archivCZSK.engine.client")
client.log = logging.getLogger("core")
client.config = types.SimpleNamespace(plugins=types.SimpleNamespace(
    archivCZSK=types.SimpleNamespace(videoPlayer=types.SimpleNamespace(
        replace_exteplayer3=types.SimpleNamespace(value=False)))))
sys.modules[client.__name__] = client
sys.modules["Plugins.Extensions.archivCZSK.engine"].client = client
version = types.ModuleType("Plugins.Extensions.archivCZSK.version")
version.version = "4.0"
sys.modules[version.__name__] = version
sys.path.insert(0, sys.argv[1])
import tools_archivczsk
from tools_archivczsk import ArchivCZSK, client as selected_client
assert ArchivCZSK is core.ArchivCZSK
assert selected_client is client
assert calls == ["exteplayer3 check"]
'''
        subprocess.run([sys.executable, '-c', code, REPO], check=True)

    def test_small_screen_draw_and_navigation(self):
        host = self.host('plugin_video_tvlux')
        bridge = host.load()

        class Screen:
            def keypad(self, value): pass
            def getmaxyx(self): return (8, 24)
            def erase(self): pass
            def addnstr(self, *args): pass
            def refresh(self): pass

        with patch('conaar.ui.curses.curs_set'):
            ui = ConsoleUI(Screen(), host)
            ui.stack = [{'title': 'TV Lux', 'items': bridge.run(None, {}), 'params': {}}]
            ui.draw()
            ui.index = len(ui.stack[0]['items']) - 1
            ui.draw()
            self.assertGreater(ui.offset, -1)


if __name__ == '__main__':
    unittest.main()
