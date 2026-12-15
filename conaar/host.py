"""Console host services and addon metadata."""
import ast
import importlib
import json
import locale
import logging
import os
import re
import sys
import threading
import xml.etree.ElementTree as ET
from itertools import zip_longest

from .httpserver import AddonServer


log = logging.getLogger('conaar')


class client:
    log = log


class ArchivCZSK:
    _hosts = []

    @classmethod
    def get_addon(cls, addon_id):
        if not cls._hosts:
            raise RuntimeError('No conaar host is active')
        return cls._hosts[-1].get_addon(addon_id)

    @classmethod
    def activate(cls, host):
        if host in cls._hosts:
            cls._hosts.remove(host)
        cls._hosts.append(host)

    @classmethod
    def deactivate(cls, host):
        if host in cls._hosts:
            cls._hosts.remove(host)


def icon(name):
    tools_path = os.path.dirname(sys.modules['tools_archivczsk'].__file__)
    return os.path.join(tools_path, 'resources', 'picture', name)


def get_player_dir():
    return None


def delete_colors(text):
    text = re.sub(r'\[/?(?:B|I|COLOR(?: [^]]+)?)\]', '', text, flags=re.IGNORECASE)
    return text.replace('[CR]', '\n')


def version_older(installed, required):
    def parts(value):
        return [int(part) for part in value.split('~', 1)[0].split('.')]
    return next((left < right for left, right in zip_longest(
        parts(installed), parts(required), fillvalue=0) if left != right), False)


class BackgroundService:
    def run_task(self, name, finish_cbk, fn, *args, **kwargs):
        def execute():
            try:
                result = fn(*args, **kwargs)
            except Exception:
                log.exception('Background task %s failed', name)
                if finish_cbk:
                    finish_cbk(False, None)
            else:
                if finish_cbk:
                    finish_cbk(True, result)
        thread = threading.Thread(target=execute, name=name, daemon=True)
        thread.start()
        return thread

    def run_in_loop(self, *args, **kwargs):
        raise NotImplementedError('Recurring background services are not supported by conaar')

    def run_delayed(self, *args, **kwargs):
        raise NotImplementedError('Delayed background services are not supported by conaar')


class Settings:
    def __init__(self, path, destination):
        self.path = destination
        self.entries = {
            'loading_timeout': {'id': 'loading_timeout', 'label': 'Timeout', 'type': 'number', 'default': '10'},
            'verify_ssl': {'id': 'verify_ssl', 'label': 'Verify SSL certificates', 'type': 'bool', 'default': 'false'},
        }
        if os.path.isfile(path):
            root = ET.parse(path).getroot()
            for element in root.iter('setting'):
                entry = dict(element.attrib)
                if entry.get('id'):
                    self.entries[entry['id']] = entry
        self.values = {name: self.convert(entry, entry.get('default', 'false' if entry.get('type') == 'bool' else ''))
                       for name, entry in self.entries.items()}
        self.notifiers = []
        if os.path.isfile(destination):
            with open(destination, encoding='utf-8') as stream:
                saved = json.load(stream)
            if not isinstance(saved, dict):
                raise ValueError('Addon settings must contain an object: ' + destination)
            for name, value in saved.items():
                if name in self.entries:
                    self.values[name] = self.convert(self.entries[name], value)

    @staticmethod
    def convert(entry, value):
        kind = entry.get('type', 'text')
        if kind == 'bool':
            if isinstance(value, bool):
                return value
            if str(value).lower() not in ('true', 'false'):
                raise ValueError('Invalid boolean setting {}: {}'.format(entry.get('id'), value))
            return str(value).lower() == 'true'
        if kind == 'number':
            return int(value or 0)
        return str(value)

    def get_setting(self, name):
        return self.values.get(name)

    def set_setting(self, name, value):
        if name not in self.entries:
            raise KeyError('Unknown addon setting: ' + name)
        value = self.convert(self.entries[name], value)
        old = self.values[name]
        self.values[name] = value
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temporary = self.path + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as stream:
            json.dump(self.values, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, self.path)
        if old != value:
            for names, callback in self.notifiers:
                if name in names:
                    callback(name, value)

    def add_change_notifier(self, names, callback):
        self.notifiers.append(((names,) if isinstance(names, str) else tuple(names), callback))


def read_translations(path):
    if not os.path.isfile(path):
        return {}
    translations = {}
    msgid = None
    msgstr = None
    active = None
    with open(path, encoding='utf-8') as stream:
        for line in list(stream) + ['\n']:
            line = line.strip()
            if not line:
                if msgid and msgstr:
                    translations[msgid] = msgstr
                msgid = msgstr = active = None
            elif line.startswith('msgid '):
                msgid, active = ast.literal_eval(line[6:]), 'id'
            elif line.startswith('msgstr '):
                msgstr, active = ast.literal_eval(line[7:]), 'str'
            elif line.startswith('"') and active:
                if active == 'id':
                    msgid += ast.literal_eval(line)
                else:
                    msgstr += ast.literal_eval(line)
    return translations


class AddonReference:
    def __init__(self, host, path, metadata, data_dir, language):
        self.path = path
        self.id = metadata.attrib['id']
        if not re.fullmatch(r'[A-Za-z0-9._-]+', self.id) or self.id in ('.', '..'):
            raise ValueError('Invalid addon ID: ' + self.id)
        self.name = metadata.attrib['name']
        self.version = metadata.attrib['version']
        self.data_dir = os.path.join(data_dir, self.id)
        os.makedirs(self.data_dir, exist_ok=True)
        extensions = metadata.findall('extension')
        addon_type, import_name, entry_point, preload, deprecated = 'unknown', None, None, False, False
        descriptions, broken, seekers, shortcuts = {}, None, [], []
        for extension in extensions:
            point = extension.get('point')
            if point == 'archivczsk.addon.video':
                addon_type = 'video'
                import_name = extension.get('import-name', 'addon')
                entry_point = extension.get('entry-point', 'main')
                preload = extension.get('preload', 'no').lower() in ('yes', 'true')
            elif point == 'archivczsk.addon.tools':
                addon_type = 'tools'
            elif point in ('xbmc.python.pluginsource', 'xbmc.addon.tools'):
                addon_type = 'video' if point == 'xbmc.python.pluginsource' else 'tools'
                deprecated = True
            elif point in ('archivczsk.addon.repository', 'xbmc.addon.repository'):
                addon_type = 'repository'
            elif point in ('archivczsk.addon.metadata', 'xbmc.addon.metadata'):
                broken = extension.findtext('broken')
                for description in extension.findall('description'):
                    descriptions[description.get('lang', 'en')] = description.text
            elif point == 'archivczsk.addon.seeker':
                seekers.append((extension.get('name', self.name), extension.get('id')))
            elif point == 'archivczsk.addon.shortcut':
                shortcuts.append(extension.get('name'))
        description = descriptions.get(language)
        if description is None and language in ('cs', 'sk'):
            description = descriptions.get('sk' if language == 'cs' else 'cs')
        changelog = next((os.path.join(path, name) for name in ('changelog.txt', 'Changelog.txt')
                          if os.path.isfile(os.path.join(path, name))), None)
        self.info = {
            'path': self.path, 'data_path': self.data_dir, 'tmp_path': host.tmp_dir,
            'id': self.id, 'name': self.name, 'version': self.version,
            'image': os.path.join(path, 'icon.png'), 'type': addon_type,
            'description': description if description is not None else descriptions.get('en', ''),
            'broken': broken, 'deprecated': deprecated, 'import_name': import_name,
            'import_entry_point': entry_point, 'import_preload': preload,
            'seekers': seekers, 'shortcuts': shortcuts, 'changelog_path': changelog,
            'requires': [{'addon': entry.get('addon'), 'version': entry.get('version'),
                          'optional': entry.get('optional')} for entry in metadata.findall('./requires/import')],
        }

    def get_info(self, name):
        if name not in self.info:
            log.error('Cannot retrieve addon information %s for %s', name, self.id)
            return None
        return self.info[name]


class Addon(AddonReference):
    def __init__(self, host, path, metadata, data_dir, language):
        super().__init__(host, path, metadata, data_dir, language)
        self.host = host
        self.settings = Settings(os.path.join(path, 'resources', 'settings.xml'),
                                 os.path.join(self.data_dir, 'settings.json'))
        self.bgservice = BackgroundService()
        self.language = language
        self.translations = read_translations(os.path.join(path, 'resources', 'language', language + '.po'))

    def get_setting(self, name):
        return self.settings.get_setting(name)

    def set_setting(self, name, value):
        return self.settings.set_setting(name, value)

    def add_setting_change_notifier(self, names, callback):
        self.settings.add_change_notifier(names, callback)

    def get_localized_string(self, text):
        return self.translations.get(text, text)

    def get_lang_code(self):
        return self.language

    def is_virtual(self):
        return False


class Host:
    def __init__(self, repo, addon_name, data_dir, tmp_dir, port=0, language=None):
        self.repo = os.path.realpath(repo)
        self.log = log
        self.ui = None
        self.refresh_requested = False
        self.parent_refresh = False
        if not os.path.isdir(self.repo):
            raise ValueError('Addon repository does not exist: ' + self.repo)
        self.path = self.find_addon(addon_name)
        metadata = ET.parse(os.path.join(self.path, 'addon.xml')).getroot()
        extension = metadata.find("./extension[@point='archivczsk.addon.video']")
        if extension is None:
            raise ValueError('Addon is not a supported ArchivCZSK video addon')
        requires = [entry.get('addon') for entry in metadata.findall('./requires/import')]
        if 'tools.xbmc' in requires:
            raise ValueError('Legacy tools.xbmc addons are not supported')
        self.check_dependencies(metadata, set())
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        self.data_dir = os.path.abspath(data_dir)
        self.tmp_dir = os.path.abspath(tmp_dir)
        self.addon = Addon(self, self.path, metadata, self.data_dir,
                           language or (locale.getlocale()[0] or 'en')[:2])
        self.addons = {self.addon.id: self.addon}
        self.module_name = extension.get('import-name', 'addon')
        self.entry_point = extension.get('entry-point', 'main')
        self.provider = None
        self.server = AddonServer(port)

    def check_dependencies(self, metadata, checked):
        for entry in metadata.findall('./requires/import'):
            dependency = entry.get('addon')
            if not dependency:
                raise ValueError('Addon dependency has no ID')
            if dependency == 'enigma2.archivczsk':
                continue
            optional = entry.get('optional', '').lower() in ('true', 'yes', '1')
            manifest = os.path.join(self.repo, dependency.replace('.', '_'), 'addon.xml')
            if not os.path.isfile(manifest):
                if optional:
                    continue
                raise ValueError('Missing addon dependency: ' + dependency)
            info = ET.parse(manifest).getroot()
            if info.get('id') != dependency:
                raise ValueError('Dependency ID does not match manifest: ' + dependency)
            required, installed = entry.get('version'), info.get('version')
            if required and (not installed or version_older(installed, required)):
                if optional:
                    log.warning('Skipping optional dependency %s: requires %s, found %s',
                                dependency, required, installed or 'unknown')
                    continue
                raise ValueError('Dependency {} requires version {}, found {}'.format(
                    dependency, required, installed or 'unknown'))
            if dependency in checked:
                continue
            checked.add(dependency)
            self.check_dependencies(info, checked)

    def find_addon(self, name):
        candidates = [os.path.join(self.repo, name)]
        if name.startswith('plugin.video.'):
            candidates.append(os.path.join(self.repo, name.replace('.', '_')))
        for path in candidates:
            if os.path.isfile(os.path.join(path, 'addon.xml')):
                if os.path.commonpath((self.repo, os.path.realpath(path))) != os.path.realpath(self.repo):
                    raise ValueError('Addon must be inside the repository')
                return path
        raise ValueError('Addon not found: ' + name)

    def get_addon(self, addon_id):
        if addon_id in self.addons:
            return self.addons[addon_id]
        if not isinstance(addon_id, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', addon_id):
            raise KeyError(addon_id)
        with os.scandir(self.repo) as entries:
            for entry in entries:
                if not entry.is_dir():
                    continue
                path = os.path.realpath(entry.path)
                if os.path.commonpath((self.repo, path)) != self.repo:
                    continue
                manifest = os.path.join(path, 'addon.xml')
                if not os.path.isfile(manifest):
                    continue
                try:
                    metadata = ET.parse(manifest).getroot()
                except (OSError, ET.ParseError):
                    log.warning('Could not read addon manifest %s', manifest, exc_info=True)
                    continue
                if metadata.get('id') == addon_id:
                    addon = AddonReference(self, path, metadata, self.data_dir, self.addon.language)
                    self.addons[addon_id] = addon
                    return addon
        raise KeyError(addon_id)

    def load(self):
        ArchivCZSK.activate(self)
        loaded = False
        try:
            if self.repo not in sys.path:
                sys.path.insert(0, self.repo)
            package = os.path.basename(self.path)
            source = os.path.join(self.path, self.module_name)
            if os.path.isfile(source + '.pye') and not any(
                    os.path.isfile(source + suffix) for suffix in ('.py', '.pyc')):
                raise ValueError('Encrypted addon modules are not supported by conaar')
            module = importlib.import_module('.' + self.module_name, package)
            provider = getattr(module, self.entry_point)(self.addon)
            if not hasattr(provider, 'run'):
                raise ValueError('Addon returned an unsupported provider')
            self.provider = provider
            loaded = True
            return provider
        finally:
            if not loaded:
                ArchivCZSK.deactivate(self)

    def message(self, message):
        if self.ui is None:
            raise RuntimeError(str(message))
        return self.ui.message(str(message))

    def yes_no(self, message):
        return self.ui.yes_no(message)

    def select(self, values, title, selection=0):
        return self.ui.select(values, title, selection)

    def text(self, title, text='', input_type='text'):
        return self.ui.text(title, text, input_type)

    def refresh(self, parent=False):
        self.refresh_requested = True
        self.parent_refresh = parent

    def close(self):
        try:
            if self.provider:
                self.provider.shutdown()
        finally:
            try:
                self.server.close()
            finally:
                ArchivCZSK.deactivate(self)
