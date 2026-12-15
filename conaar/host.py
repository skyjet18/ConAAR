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


class Addon:
    def __init__(self, host, path, metadata, data_dir, language):
        self.host = host
        self.path = path
        self.id = metadata.attrib['id']
        if not re.fullmatch(r'[A-Za-z0-9._-]+', self.id) or self.id in ('.', '..'):
            raise ValueError('Invalid addon ID: ' + self.id)
        self.name = metadata.attrib['name']
        self.version = metadata.attrib['version']
        self.data_dir = os.path.join(data_dir, self.id)
        os.makedirs(self.data_dir, exist_ok=True)
        self.settings = Settings(os.path.join(path, 'resources', 'settings.xml'),
                                 os.path.join(self.data_dir, 'settings.json'))
        self.bgservice = BackgroundService()
        self.language = language
        self.translations = read_translations(os.path.join(path, 'resources', 'language', language + '.po'))

    def get_info(self, name):
        info = {'path': self.path, 'data_path': self.data_dir, 'id': self.id,
                'name': self.name, 'version': self.version}
        if name not in info:
            raise KeyError('Unknown addon information: ' + name)
        return info[name]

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
        self.tmp_dir = os.path.abspath(tmp_dir)
        self.addon = Addon(self, self.path, metadata, os.path.abspath(data_dir),
                           language or (locale.getlocale()[0] or 'en')[:2])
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

    def load(self):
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
        return provider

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
            self.server.close()
