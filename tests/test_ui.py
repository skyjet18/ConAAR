import curses
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from conaar.ui import ConsoleUI, cell_width, markup_spans, rich_lines


class Screen:
    def __init__(self, height=24, width=80, keys=()):
        self.height, self.width = height, width
        self.keys = iter(keys)
        self.cells = {}

    def keypad(self, value):
        pass

    def bkgd(self, char, attr):
        pass

    def getmaxyx(self):
        return self.height, self.width

    def erase(self):
        self.cells.clear()

    def addnstr(self, y, x, text, count, attr):
        for char in text[:count]:
            if cell_width(char):
                self.cells[y, x] = (char, attr)
                x += cell_width(char)

    def refresh(self):
        pass

    def get_wch(self):
        return next(self.keys)

    def text(self, row, start, end):
        return ''.join(self.cells.get((row, col), (' ', 0))[0] for col in range(start, end))


class UITest(unittest.TestCase):
    def setUp(self):
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch('conaar.ui.curses.curs_set'))
        self.patches.enter_context(patch('conaar.ui.curses.has_colors', return_value=True))
        self.patches.enter_context(patch('conaar.ui.curses.start_color'))
        self.patches.enter_context(patch('conaar.ui.curses.init_pair'))
        self.patches.enter_context(patch('conaar.ui.curses.color_pair', side_effect=lambda n: n << 8))
        self.patches.enter_context(patch('conaar.ui.curses.COLORS', 256, create=True))
        self.patches.enter_context(patch('conaar.ui.curses.COLOR_PAIRS', 256, create=True))

    def ui(self, screen):
        addon = SimpleNamespace(name='Fixture', path='.', get_setting=lambda name: False)
        return ConsoleUI(screen, SimpleNamespace(addon=addon))

    def test_nested_inline_markup_and_line_breaks(self):
        spans = list(markup_spans('a[COLOR red]b[B]c[I]d[/I]e[/B]f[/COLOR]g[CR]h'))
        self.assertEqual(spans, [
            ('a', (None, False, False)), ('b', ('red', False, False)),
            ('c', ('red', True, False)), ('d', ('red', True, True)),
            ('e', ('red', True, False)), ('f', ('red', False, False)),
            ('g', (None, False, False)), ('\n', (None, False, False)),
            ('h', (None, False, False)),
        ])
        self.assertEqual(''.join(text for text, _ in markup_spans('a[/B]b')), 'a[/B]b')
        lines = rich_lines('[B]ab[COLOR red]界d[/COLOR]e[/B][CR]f', 4)
        self.assertEqual([''.join(char for char, _ in line) for line in lines],
                         ['ab界', 'de', 'f'])
        self.assertEqual(lines[1][0][1], ('red', True, False))
        self.assertEqual(lines[1][1][1], (None, True, False))

    def test_colored_item_rows_and_information_panel(self):
        screen = Screen()
        ui = self.ui(screen)
        ui.stack = [{'title': 'Fixture', 'items': [
            {'kind': 'dir', 'title': 'Selected'},
            {'kind': 'video', 'title': 'Plain [COLOR red]red [B]bold[/B][/COLOR] [I]italic[/I] end'},
        ]}]
        ui.draw()
        self.assertEqual(screen.text(3, 1, 36).strip(),
                         '> Plain red bold italic end')
        self.assertEqual(screen.cells[3, 3][1], ui.color_attr('white', 'blue'))
        self.assertEqual(screen.cells[3, 9][1], ui.color_attr('red', 'blue'))
        self.assertEqual(screen.cells[3, 13][1], ui.color_attr('red', 'blue') | curses.A_BOLD)
        self.assertEqual(screen.cells[3, 18][1],
                         ui.color_attr('white', 'blue') | getattr(curses, 'A_ITALIC', curses.A_UNDERLINE))
        self.assertEqual(screen.cells[2, 3][1], ui.color_attr('white', 'black', True))
        self.assertIn('Picture', screen.text(1, 53, 80))
        self.assertIn('Information', screen.text(12, 53, 80))
        self.assertEqual(screen.cells[2, 0][0], '│')

    def test_artwork_is_drawn_above_information(self):
        screen = Screen()
        ui = self.ui(screen)
        image = Image.new('RGB', (8, 8), 'red')
        item = {'kind': 'video', 'title': 'Movie', 'image': '/tmp/cover.jpg',
                'info': {'plot': 'Description'}}
        ui.stack = [{'title': 'Fixture', 'items': [item]}]
        with patch.object(ui.artwork, 'select', return_value=('ready', image)) as select:
            ui.draw()
        select.assert_called_with(id(item), '/tmp/cover.jpg', True)
        self.assertTrue(any(char == '▀' for (row, col), (char, _) in screen.cells.items()
                            if 2 <= row < 11 and 54 <= col < 79))
        self.assertIn('Movie', screen.text(13, 55, 79))
        self.assertIn('Description', screen.text(15, 55, 79))
        self.assertTrue(all(pair >= ui.image_pair_start for pair in (
            attr >> 8 for attr in ui.image_pairs.values())))

    def test_info_image_overrides_item_image_and_can_disable_cache(self):
        ui = self.ui(Screen())
        item = {'image': 'fallback.png', 'info': {'img': ['cover.jpg'], 'img_cache': False}}
        self.assertEqual(ui.image_source(item), ('cover.jpg', False))

    def test_monochrome_artwork_is_visible(self):
        with patch('conaar.ui.curses.has_colors', return_value=False):
            screen = Screen()
            ui = self.ui(screen)
            ui.stack = [{'title': 'Fixture', 'items': [{'kind': 'video', 'title': 'Movie'}]}]
            with patch.object(ui.artwork, 'select', return_value=('ready', Image.new('RGB', (8, 8), 'white'))):
                ui.draw()
            self.assertTrue(any(char == '@' for (row, col), (char, _) in screen.cells.items()
                                if 2 <= row < 11 and 54 <= col < 79))

    def test_select_and_dialog_preserve_markup(self):
        screen = Screen(keys=('\n', 'x'))
        ui = self.ui(screen)
        self.assertEqual(ui.select(['[COLOR red]Red[/COLOR] item'], 'Choices'), 0)
        self.assertEqual(screen.text(2, 2, 10), 'Red item')
        self.assertEqual(screen.cells[2, 2][1], ui.color_attr('red', 'black', True))
        ui.dialog('Details', '[B]Bold[/B][CR]and [I]italic[/I]')
        self.assertEqual(screen.text(2, 2, 6), 'Bold')
        self.assertTrue(screen.cells[2, 2][1] & curses.A_BOLD)
        self.assertEqual(screen.text(3, 2, 12), 'and italic')
        self.assertTrue(screen.cells[3, 6][1] & getattr(curses, 'A_ITALIC', curses.A_UNDERLINE))

    def test_message_returns_confirmation_or_cancellation(self):
        for key, expected in (('\n', True), ('\r', True), (curses.KEY_ENTER, True),
                              ('\x1b', False), ('\x7f', False), ('\b', False),
                              (curses.KEY_BACKSPACE, False)):
            with self.subTest(key=key):
                screen = Screen(keys=('x', key))
                ui = self.ui(screen)
                self.assertIs(ui.message('Test message'), expected)
                self.assertIn('Enter', screen.text(23, 0, 80))
                self.assertIn('Esc', screen.text(23, 0, 80))

    def test_settings_display_enum_labels_and_keep_stored_keys(self):
        ui = self.ui(Screen())
        entries = [
            {'id': 'quality', 'label': 'Quality', 'type': 'keyenum',
             'values': '0;Unlimited|8;8 Mbit/s'},
            {'id': 'region', 'label': 'Region', 'type': 'labelenum',
             'lvalues': 'sk;Slovakia|cz;Czech Republic'},
            {'id': 'plain', 'type': 'labelenum', 'values': 'SK|CZ'},
            {'id': 'unknown', 'type': 'keyenum', 'values': 'a;Option A'},
            {'id': 'password', 'type': 'password'},
            {'id': 'index', 'type': 'enum', 'values': 'First|Second'},
        ]
        values = {'quality': '0', 'region': 'cz', 'plain': 'SK', 'unknown': 'old',
                  'password': 'secret', 'index': '1'}
        ui.host.addon.settings = SimpleNamespace(entries={e['id']: e for e in entries})
        ui.host.addon.get_setting = values.get
        ui.host.addon.set_setting = values.__setitem__
        ui.host.provider = SimpleNamespace(logged_in=True)
        with patch.object(ui, 'select', side_effect=[0, 1, 1, 0, -1]) as select:
            ui.settings()

        self.assertEqual(select.call_args_list[0].args[0], [
            'Quality: Unlimited', 'Region: Czech Republic', 'plain: SK', 'unknown: old',
            'password: ********', 'index: 1'])
        self.assertEqual(select.call_args_list[1].args[0], ['Unlimited', '8 Mbit/s'])
        self.assertEqual(select.call_args_list[2].args[0][0], 'Quality: 8 Mbit/s')
        self.assertEqual(select.call_args_list[3].args[0], ['Slovakia', 'Czech Republic'])
        self.assertEqual(select.call_args_list[4].args[0][1], 'Region: Slovakia')
        self.assertEqual(values['quality'], '8')
        self.assertEqual(values['region'], 'sk')
        self.assertFalse(ui.host.provider.logged_in)

    def test_monochrome_small_screen_and_scroll(self):
        with patch('conaar.ui.curses.has_colors', return_value=False):
            screen = Screen(8, 24)
            ui = self.ui(screen)
            ui.stack = [{'title': 'Fixture', 'items': [
                {'kind': 'dir', 'title': 'item {}'.format(i)} for i in range(6)
            ]}]
            ui.index = 5
            ui.draw()
            self.assertEqual(ui.visible_rows(), 3)
            self.assertEqual(ui.offset, 3)
            self.assertIn('item 5', screen.text(4, 1, 23))
            self.assertTrue(screen.cells[4, 3][1] & curses.A_REVERSE)

    def test_eight_color_gray_is_distinct_from_white(self):
        with patch('conaar.ui.curses.COLORS', 8):
            ui = self.ui(Screen())
            self.assertNotEqual(ui.color_attr('gray', 'blue'), ui.color_attr('white', 'blue'))


if __name__ == '__main__':
    unittest.main()
