"""Curses interface for browsing addon content."""
import curses
import json
import logging
import textwrap

from .host import delete_colors


log = logging.getLogger('conaar.ui')


class ConsoleUI:
    def __init__(self, screen, host):
        self.screen = screen
        self.host = host
        self.stack = []
        self.index = 0
        self.offset = 0
        self.status = ''
        self.quit = False
        host.ui = self
        screen.keypad(True)
        curses.curs_set(0)

    def put(self, y, x, text, width, attr=0):
        height, columns = self.screen.getmaxyx()
        if y < 0 or y >= height or x < 0 or x >= columns or width <= 0:
            return
        try:
            self.screen.addnstr(y, x, str(text).replace('\n', ' '), min(width, columns - x - 1), attr)
        except curses.error:
            pass

    def prompt_key(self):
        return self.screen.get_wch()

    def message(self, message):
        self.dialog('Message', str(message))

    def dialog(self, title, message):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        self.put(0, 0, title, width, curses.A_BOLD)
        lines = []
        for line in str(message).splitlines() or ['']:
            lines.extend(textwrap.wrap(line, width=max(1, width - 2)) or [''])
        for row, line in enumerate(lines[:max(0, height - 3)], 1):
            self.put(row, 0, line, width - 1)
        self.put(height - 1, 0, 'Press any key', width, curses.A_REVERSE)
        self.screen.refresh()
        self.prompt_key()

    def text(self, title, text='', input_type='text'):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        self.put(0, 0, title + ' (Enter to accept, Esc to cancel)', width)
        self.screen.refresh()
        value = list(str(text))
        while True:
            self.put(2, 0, ' ' * max(0, width - 1), width)
            display = '*' * len(value) if input_type in ('password', 'pin') else ''.join(value)
            self.put(2, 0, display[-max(1, width - 2):], width)
            self.screen.refresh()
            key = self.prompt_key()
            if key in ('\n', '\r', curses.KEY_ENTER):
                return ''.join(value)
            if key == '\x1b':
                return None
            if key in ('\x7f', '\b', curses.KEY_BACKSPACE):
                if value:
                    value.pop()
            elif isinstance(key, str) and key.isprintable():
                if input_type not in ('number', 'pin') or key.isdigit():
                    value.append(key)

    def yes_no(self, message):
        return self.select(['Yes', 'No'], message, 1) == 0

    def select(self, values, title, selection=0):
        if not values:
            return -1
        index = max(0, min(selection, len(values) - 1))
        while True:
            self.screen.erase()
            height, width = self.screen.getmaxyx()
            self.put(0, 0, title, width, curses.A_BOLD)
            visible = max(1, height - 3)
            start = max(0, min(index - visible + 1, len(values) - visible))
            for row, value in enumerate(values[start:start + visible], 1):
                self.put(row, 0, delete_colors(str(value)), width, curses.A_REVERSE if start + row - 1 == index else 0)
            self.put(height - 1, 0, 'Up/Down: select  Enter: confirm  Esc: cancel', width)
            self.screen.refresh()
            key = self.prompt_key()
            if key in (curses.KEY_UP, 'k'):
                index = max(0, index - 1)
            elif key in (curses.KEY_DOWN, 'j'):
                index = min(len(values) - 1, index + 1)
            elif key in ('\n', '\r', curses.KEY_ENTER):
                return index
            elif key in ('\x1b', 'q'):
                return -1

    def settings(self):
        entries = list(self.host.addon.settings.entries.values())
        while True:
            labels = []
            for entry in entries:
                value = self.host.addon.get_setting(entry['id'])
                labels.append('{}: {}'.format(entry.get('label', entry['id']),
                                               '********' if entry.get('type') == 'password' and value else value))
            selected = self.select(labels, 'Addon settings')
            if selected < 0:
                return
            entry = entries[selected]
            name, kind = entry['id'], entry.get('type', 'text')
            current = self.host.addon.get_setting(name)
            if kind == 'bool':
                value = not current
            elif kind in ('keyenum', 'labelenum', 'enum'):
                options = entry.get('values', entry.get('lvalues', '')).split('|')
                pairs = [(v.split(';', 1)[0], v.split(';', 1)[-1]) for v in options]
                chosen = self.select([v[1] for v in pairs], entry.get('label', name))
                if chosen < 0:
                    continue
                value = str(chosen) if kind == 'enum' else pairs[chosen][0]
            else:
                value = self.text(entry.get('label', name), str(current), kind)
                if value is None:
                    continue
            try:
                self.host.addon.set_setting(name, value)
                self.host.provider.logged_in = False
            except (ValueError, KeyError, OSError) as error:
                self.message('Cannot save setting: {}'.format(error))

    def fetch(self, params, title, replace=False):
        from tools_archivczsk.contentprovider.exception import AddonInfoException, AddonWarningException
        try:
            self.status = 'Loading...'
            self.draw()
            items = self.host.provider.run(None, params)
            if items is None:
                self.status = 'Cancelled'
                return
            if self.host.refresh_requested:
                self.host.refresh_requested = False
                if self.host.parent_refresh and len(self.stack) > 1:
                    self.stack.pop()
                self.host.parent_refresh = False
                if self.stack:
                    return self.fetch(self.stack[-1]['params'], self.stack[-1]['title'], True)
            frame = {'title': title, 'params': params, 'items': items}
            if replace and self.stack:
                self.stack[-1] = frame
            else:
                if self.stack:
                    self.stack[-1]['selection'] = self.index
                self.stack.append(frame)
            self.index = self.offset = 0
            self.status = '{} items'.format(len(items))
        except (AddonInfoException, AddonWarningException) as message:
            self.status = str(message)
            self.message(str(message))
        except Exception as error:
            log.exception('Addon action failed')
            self.status = str(error)
            self.message('Addon error: {}'.format(error))

    def details(self, item, resolve=False):
        info = item.get('info') or {}
        if hasattr(info, 'export'):
            if resolve and getattr(info, 'lazy_load', None):
                info = info()
                item['info'] = info
            else:
                info = info.export()
        elif callable(info):
            if not resolve:
                return 'Press i to load details'
            info = info()
            item['info'] = info
        if isinstance(info, tuple):
            info = info[0]
        if isinstance(info, dict):
            fields = []
            for key in ('rating', 'duration', 'year', 'genre', 'plot'):
                if info.get(key):
                    fields.append('{}: {}'.format(key.capitalize(), info[key]))
            return '\n'.join(fields)
        return str(info)

    def draw(self):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        self.put(0, 0, 'Enter: open  Backspace: back  c: menu  i: info  s: settings  q: quit', width, curses.A_REVERSE)
        path = ' / '.join(frame['title'] for frame in self.stack)
        self.put(1, 0, path or self.host.addon.name, width, curses.A_BOLD)
        if self.stack:
            items = self.stack[-1]['items']
            visible = max(1, height - 4)
            if self.index < self.offset:
                self.offset = self.index
            elif self.index >= self.offset + visible:
                self.offset = self.index - visible + 1
            split = width * 2 // 3 if width >= 70 else width
            for row, item in enumerate(items[self.offset:self.offset + visible], 2):
                marker = {'dir': '/', 'video': '>', 'play': '*', 'playlist': '='}.get(item['kind'], '?')
                self.put(row, 0, marker + ' ' + delete_colors(str(item['title'])), split - 1,
                         curses.A_REVERSE if self.offset + row - 2 == self.index else 0)
            if items and split < width:
                item = items[self.index]
                self.put(2, split, delete_colors(str(item['title'])), width - split, curses.A_BOLD)
                details = delete_colors(self.details(item))
                lines = []
                for line in details.splitlines():
                    lines.extend(textwrap.wrap(line, max(1, width - split - 1)) or [''])
                for row, line in enumerate(lines[:max(0, height - 5)], 4):
                    self.put(row, split, line, width - split)
        self.put(height - 1, 0, self.status, width)
        self.screen.refresh()

    def open_item(self, item):
        if item['kind'] == 'play':
            details = {key: item[key] for key in ('url', 'subtitles', 'settings', 'live') if item.get(key) is not None}
            self.dialog('Resolved stream', json.dumps(details, indent=2, ensure_ascii=False, default=str))
        elif item['kind'] == 'playlist':
            if self.stack:
                self.stack[-1]['selection'] = self.index
            self.stack.append({'title': item['title'], 'params': {}, 'items': item['items']})
            self.index = self.offset = 0
        else:
            self.fetch(item['action'], delete_colors(str(item['title'])))

    def run(self):
        self.host.load()
        self.fetch({}, self.host.addon.name)
        while not self.quit:
            self.draw()
            key = self.prompt_key()
            items = self.stack[-1]['items'] if self.stack else []
            if key in ('q', 'Q'):
                break
            if key in ('s', 'S'):
                self.settings()
                if not self.stack:
                    self.fetch({}, self.host.addon.name)
            elif key in (curses.KEY_UP, 'k'):
                self.index = max(0, self.index - 1)
            elif key in (curses.KEY_DOWN, 'j'):
                self.index = min(max(0, len(items) - 1), self.index + 1)
            elif key in (curses.KEY_PPAGE,):
                self.index = max(0, self.index - max(1, self.screen.getmaxyx()[0] - 4))
            elif key in (curses.KEY_NPAGE,):
                self.index = min(max(0, len(items) - 1), self.index + max(1, self.screen.getmaxyx()[0] - 4))
            elif key in ('\x7f', '\b', curses.KEY_BACKSPACE, curses.KEY_LEFT, '\x1b'):
                if len(self.stack) > 1:
                    self.stack.pop()
                    self.index = self.stack[-1].get('selection', 0)
                    self.offset = 0
            elif items and key in ('\n', '\r', curses.KEY_ENTER, curses.KEY_RIGHT):
                self.open_item(items[self.index])
            elif items and key in ('i', 'I'):
                try:
                    self.dialog('Details', self.details(items[self.index], True) or 'No details')
                except Exception as error:
                    log.exception('Could not load item details')
                    self.message('Could not load details: {}'.format(error))
            elif items and key in ('c', 'C'):
                menu = items[self.index].get('menu') or {}
                selected = self.select(list(menu), 'Context menu')
                if selected >= 0:
                    title = list(menu)[selected]
                    action = menu[title]
                    if isinstance(action, (list, tuple)):
                        action = action[1]
                    self.fetch(action, title)
