"""Curses interface for browsing addon content."""
import curses
import json
import logging
import re
import unicodedata

from .host import delete_colors


log = logging.getLogger('conaar.ui')

COLORS = {
    'black': 0x000000, 'red': 0xff0000, 'white': 0xffffff,
    'cyan': 0x00ffff, 'silver': 0xc0c0c0, 'blue': 0x0000ff,
    'gray': 0x808080, 'grey': 0x808080, 'darkblue': 0x0000a0,
    'lightblue': 0xadd8e6, 'orange': 0xffa500, 'purple': 0x800080,
    'brown': 0xa52a2a, 'yellow': 0xffff00, 'maroon': 0x800000,
    'lime': 0x00ff00, 'green': 0x008000, 'magenta': 0xff00ff,
    'olive': 0x808000,
}

TAG = re.compile(r'\[(?:(COLOR)\s+([^\]]+)|(/?)(B|I|COLOR)|(CR))\]', re.IGNORECASE)


def markup_spans(text):
    """Yield text and its nested color, bold and italic attributes."""
    text = str(text)
    style = (None, False, False)
    stack = []
    position = 0
    for match in TAG.finditer(text):
        if match.start() > position:
            yield text[position:match.start()], style
        if match.group(5):
            yield '\n', style
        elif match.group(1):
            stack.append(('COLOR', style))
            style = (match.group(2).strip().lower(), style[1], style[2])
        elif match.group(3):
            tag = match.group(4).upper()
            if stack and stack[-1][0] == tag:
                style = stack.pop()[1]
            else:
                yield match.group(), style
        else:
            tag = match.group(4).upper()
            if tag == 'COLOR':
                yield match.group(), style
            else:
                stack.append((tag, style))
                style = (style[0], style[1] or tag == 'B', style[2] or tag == 'I')
        position = match.end()
    if position < len(text):
        yield text[position:], style


def cell_width(char):
    if unicodedata.combining(char) or unicodedata.category(char) in ('Mn', 'Me', 'Cf'):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1


def rich_lines(text, width):
    """Wrap styled text by terminal cell width, preserving nested styles."""
    width = max(1, width)
    lines, line, used = [], [], 0
    for span, style in markup_spans(str(text)):
        for char in span:
            if char == '\n':
                lines.append(line)
                line, used = [], 0
                continue
            if unicodedata.category(char) == 'Cc':
                char = ' '
            size = cell_width(char)
            if used + size > width and line:
                spaces = [i for i, (value, _) in enumerate(line) if value == ' ']
                if spaces and spaces[-1] > 0:
                    split = spaces[-1]
                    lines.append(line[:split])
                    line = line[split + 1:]
                    while line and line[0][0] == ' ':
                        line.pop(0)
                    used = sum(cell_width(value) for value, _ in line)
                else:
                    lines.append(line)
                    line, used = [], 0
            if used + size <= width:
                line.append((char, style))
                used += size
    lines.append(line)
    return lines


class ConsoleUI:
    def __init__(self, screen, host):
        self.screen = screen
        self.host = host
        self.stack = []
        self.index = 0
        self.offset = 0
        self.status = ''
        self.quit = False
        self.colors = False
        self.pairs = {}
        self.color_cache = {}
        host.ui = self
        screen.keypad(True)
        curses.curs_set(0)
        try:
            if curses.has_colors():
                curses.start_color()
                self.colors = curses.COLORS >= 8 and curses.COLOR_PAIRS > 1
        except curses.error:
            log.warning('Terminal colors are unavailable', exc_info=True)
        if self.colors:
            self.screen.bkgd(' ', self.color_attr('white', 'blue'))

    def color_attr(self, foreground, background, selected=False):
        if not self.colors:
            return curses.A_REVERSE if selected else 0
        cache_key = (foreground, background, selected)
        if cache_key in self.color_cache:
            return self.color_cache[cache_key]
        rgb = COLORS.get(foreground, COLORS['white'])
        palette = [
            (curses.COLOR_BLACK, 0x000000), (curses.COLOR_RED, 0x800000),
            (curses.COLOR_GREEN, 0x008000), (curses.COLOR_YELLOW, 0x808000),
            (curses.COLOR_BLUE, 0x000080), (curses.COLOR_MAGENTA, 0x800080),
            (curses.COLOR_CYAN, 0x008080), (curses.COLOR_WHITE, 0xc0c0c0),
        ]
        if curses.COLORS >= 16:
            palette += [(index + 8, color) for index, color in enumerate(
                (0x808080, 0xff0000, 0x00ff00, 0xffff00,
                 0x0000ff, 0xff00ff, 0x00ffff, 0xffffff))]
        if curses.COLORS >= 256:
            palette += [(16 + 36 * r + 6 * g + b,
                         (levels[r] << 16) | (levels[g] << 8) | levels[b])
                        for levels in ((0, 95, 135, 175, 215, 255),)
                        for r in range(6) for g in range(6) for b in range(6)]
            palette += [(232 + i, ((8 + 10 * i) << 16) | ((8 + 10 * i) << 8) | (8 + 10 * i))
                        for i in range(24)]
        def distance(entry):
            value = entry[1]
            return sum((((rgb >> shift) & 255) - ((value >> shift) & 255)) ** 2
                       for shift in (16, 8, 0))
        fg = min(palette, key=distance)[0]
        bg = {'blue': curses.COLOR_BLUE, 'black': curses.COLOR_BLACK,
              'cyan': curses.COLOR_CYAN}[background]
        if fg == bg:
            bg = curses.COLOR_BLACK if bg != curses.COLOR_BLACK else curses.COLOR_BLUE
        key = (fg, bg)
        if key not in self.pairs:
            if len(self.pairs) + 1 >= curses.COLOR_PAIRS:
                result = curses.A_REVERSE if selected else 0
                self.color_cache[cache_key] = result
                return result
            pair = len(self.pairs) + 1
            try:
                curses.init_pair(pair, fg, bg)
            except curses.error:
                log.warning('Cannot initialize terminal color pair %s', key, exc_info=True)
                result = curses.A_REVERSE if selected else 0
                self.color_cache[cache_key] = result
                return result
            self.pairs[key] = curses.color_pair(pair)
        self.color_cache[cache_key] = self.pairs[key]
        if curses.COLORS < 16 and max((rgb >> shift) & 255 for shift in (16, 8, 0)) > 192:
            self.color_cache[cache_key] |= curses.A_BOLD
        return self.color_cache[cache_key]

    def put(self, y, x, text, width, attr=0):
        height, columns = self.screen.getmaxyx()
        if y < 0 or y >= height or x < 0 or x >= columns or width <= 0:
            return
        width = min(width, columns - x - (1 if y == height - 1 else 0))
        chars, used = [], 0
        for char in str(text):
            if unicodedata.category(char) == 'Cc':
                char = ' '
            size = cell_width(char)
            if used + size > width:
                break
            chars.append(char)
            used += size
        if not chars:
            return
        try:
            self.screen.addnstr(y, x, ''.join(chars), len(chars), attr)
        except curses.error:
            pass

    def put_rich(self, y, x, text, width, background='blue', selected=False):
        line, used = [], 0
        for span, style in markup_spans(text):
            for char in span:
                if unicodedata.category(char) == 'Cc':
                    char = ' '
                size = cell_width(char)
                if used + size > width:
                    self.put_styled(y, x, line, width, background, selected)
                    return
                line.append((char, style))
                used += size
        self.put_styled(y, x, line, width, background, selected)

    def put_styled(self, y, x, line, width, background='blue', selected=False):
        position, start, chars, previous = 0, 0, [], None
        for char, style in line + [('', None)]:
            if style is not None and style == previous:
                chars.append(char)
                position += cell_width(char)
                continue
            if chars:
                color, bold, italic = previous
                attr = self.color_attr(color or 'white', background, selected)
                if bold:
                    attr |= curses.A_BOLD
                if italic:
                    attr |= getattr(curses, 'A_ITALIC', curses.A_UNDERLINE)
                self.put(y, x + start, ''.join(chars), width - start, attr)
            if style is None:
                break
            start, chars, previous = position, [char], style
            position += cell_width(char)

    def fill(self, y, x, width, foreground='white', background='blue', selected=False):
        self.put(y, x, ' ' * max(0, width), width,
                 self.color_attr(foreground, background, selected))

    def panel(self, y, x, height, width, title):
        if height < 2 or width < 3:
            return
        border = self.color_attr('cyan', 'blue')
        self.put(y, x, '┌' + '─' * (width - 2) + '┐', width, border)
        for row in range(y + 1, y + height - 1):
            self.put(row, x, '│', 1, border)
            self.put(row, x + width - 1, '│', 1, border)
        self.put(y + height - 1, x, '└' + '─' * (width - 2) + '┘', width, border)
        self.put_rich(y, x + 2, ' {} '.format(title), max(0, width - 4))

    def bars(self, title, footer):
        height, width = self.screen.getmaxyx()
        self.fill(0, 0, width, 'black', 'cyan')
        self.put(0, 1, title, width - 2, self.color_attr('black', 'cyan') | curses.A_BOLD)
        self.fill(height - 1, 0, width, 'black', 'cyan')
        self.put(height - 1, 1, footer, width - 2, self.color_attr('black', 'cyan'))

    def visible_rows(self):
        height, width = self.screen.getmaxyx()
        return max(1, height - (5 if height >= 6 and width >= 12 else 3))

    def prompt_key(self):
        return self.screen.get_wch()

    def message(self, message):
        self.dialog('Message', str(message))

    def dialog(self, title, message):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        self.bars(' CONAAR ', 'Press any key')
        self.panel(1, 0, height - 2, width, title)
        for row, line in enumerate(rich_lines(message, width - 4)[:max(0, height - 4)], 2):
            self.put_styled(row, 2, line, width - 4)
        self.screen.refresh()
        self.prompt_key()

    def text(self, title, text='', input_type='text'):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        self.bars(' CONAAR ', 'Enter: accept  Esc: cancel')
        self.panel(1, 0, height - 2, width, title)
        self.screen.refresh()
        value = list(str(text))
        while True:
            self.fill(2, 2, width - 4, 'white', 'black')
            display = '*' * len(value) if input_type in ('password', 'pin') else ''.join(value)
            self.put(2, 2, display[-max(1, width - 4):], width - 4,
                     self.color_attr('white', 'black'))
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
            self.bars(' CONAAR ', 'Up/Down: select  Enter: confirm  Esc: cancel')
            framed = height >= 6 and width >= 12
            if framed:
                self.panel(1, 0, height - 2, width, title)
            else:
                self.put_rich(1, 0, title, width)
            visible = self.visible_rows()
            start = max(0, min(index - visible + 1, len(values) - visible))
            x, item_width, top = (1, width - 2, 2) if framed else (0, width, 2)
            for offset, value in enumerate(values[start:start + visible]):
                selected = start + offset == index
                background = 'black' if selected else 'blue'
                self.fill(top + offset, x, item_width, 'white', background, selected)
                self.put_rich(top + offset, x + 1, value, item_width - 2, background, selected)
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
        self.bars(' CONAAR  │  Addon browser ',
                  'Enter Open  Backspace Back  c Menu  i Info  s Settings  q Quit')
        path = ' / '.join(frame['title'] for frame in self.stack)
        framed = height >= 6 and width >= 12
        split = width * 2 // 3 if framed and width >= 70 else width
        if framed:
            self.panel(1, 0, height - 3, split, path or self.host.addon.name)
            if split < width:
                self.panel(1, split, height - 3, width - split, 'Information')
        else:
            self.put_rich(1, 0, path or self.host.addon.name, width)
        if self.stack:
            items = self.stack[-1]['items']
            visible = self.visible_rows()
            if self.index < self.offset:
                self.offset = self.index
            elif self.index >= self.offset + visible:
                self.offset = self.index - visible + 1
            x, item_width = (1, split - 2) if framed else (0, split)
            for offset, item in enumerate(items[self.offset:self.offset + visible]):
                row = offset + 2
                marker = {'dir': '/', 'video': '>', 'play': '*', 'playlist': '='}.get(item['kind'], '?')
                selected = self.offset + offset == self.index
                background = 'black' if selected else 'blue'
                self.fill(row, x, item_width, 'white', background, selected)
                self.put_rich(row, x, marker + ' ' + str(item['title']), item_width, background, selected)
            if items and split < width:
                item = items[self.index]
                info_x, info_width = split + 2, width - split - 4
                self.put_rich(2, info_x, item['title'], info_width)
                for row, line in enumerate(rich_lines(self.details(item), info_width)[:max(0, height - 7)], 4):
                    self.put_styled(row, info_x, line, info_width)
        if framed:
            self.fill(height - 2, 0, width)
            self.put_rich(height - 2, 1, self.status, width - 2)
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
                self.index = max(0, self.index - self.visible_rows())
            elif key in (curses.KEY_NPAGE,):
                self.index = min(max(0, len(items) - 1), self.index + self.visible_rows())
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
