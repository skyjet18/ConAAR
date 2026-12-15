import errno
import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest


SCRIPT = r'''
import os, subprocess, sys, threading, warnings
from unittest.mock import patch
from conaar import __main__ as app

class Host:
    def __init__(self, *args):
        print("HOST-STDOUT")
        print("HOST-STDERR", file=sys.stderr)

    def close(self):
        print("CLOSE-STDOUT")

class UI:
    def __init__(self, screen, host):
        self.screen = screen

    def run(self):
        self.screen.addstr(0, 0, "VISIBLE-UI")
        self.screen.refresh()
        print("UI-STDOUT")
        print("UI-STDERR", file=sys.stderr)
        os.write(2, b"NATIVE-STDERR\n")
        subprocess.check_call([sys.executable, "-c", 'import os; os.write(2, b"CHILD-STDERR\\n")'])
        warnings.warn("REQUEST-WARNING")
        thread = threading.Thread(target=lambda: print("THREAD-OUTPUT"))
        thread.start()
        thread.join()
        if sys.argv[2] == "fail":
            raise RuntimeError("fixture failure")

with patch.object(app, "Host", Host), patch.object(app, "ConsoleUI", UI):
    status = app.main(["unused", "addon", "--data-dir", sys.argv[1], "--tmp-dir", sys.argv[1]])
print("AFTER-STDOUT")
print("AFTER-STDERR", file=sys.stderr)
os.write(2, b"RESTORED-FD2\n")
sys.exit(status)
'''


class OutputTest(unittest.TestCase):
    def run_terminal(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
            process = subprocess.Popen([sys.executable, '-c', SCRIPT, directory, mode],
                                       stdin=slave, stdout=slave, stderr=slave,
                                       env=dict(os.environ, TERM='xterm-256color'))
            os.close(slave)
            output = bytearray()
            try:
                deadline = time.monotonic() + 15
                while process.poll() is None or select.select([master], [], [], 0)[0]:
                    if time.monotonic() > deadline:
                        self.fail('Terminal process did not exit')
                    if select.select([master], [], [], 0.1)[0]:
                        try:
                            output.extend(os.read(master, 65536))
                        except OSError as error:
                            if error.errno != errno.EIO:
                                raise
                            break
                process.wait(timeout=5)
                with open(os.path.join(directory, 'conaar.log'), encoding='utf-8') as stream:
                    return process.returncode, bytes(output), stream.read()
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
                os.close(master)

    def test_ui_output_is_logged_and_terminal_is_restored(self):
        status, terminal, log = self.run_terminal('ok')
        self.assertEqual(status, 0)
        self.assertIn(b'VISIBLE-UI', terminal)
        self.assertIn(b'AFTER-STDOUT', terminal)
        self.assertIn(b'AFTER-STDERR', terminal)
        self.assertIn(b'RESTORED-FD2', terminal)
        for marker in ('HOST-STDOUT', 'HOST-STDERR', 'UI-STDOUT', 'UI-STDERR',
                       'NATIVE-STDERR', 'CHILD-STDERR', 'REQUEST-WARNING', 'THREAD-OUTPUT', 'CLOSE-STDOUT'):
            self.assertNotIn(marker.encode(), terminal)
            self.assertIn(marker, log)

    def test_error_is_reported_after_terminal_restoration(self):
        status, terminal, log = self.run_terminal('fail')
        self.assertEqual(status, 1)
        self.assertIn(b'conaar: fixture failure', terminal)
        self.assertIn(b'AFTER-STDOUT', terminal)
        self.assertIn('CLOSE-STDOUT', log)
        self.assertIn('RuntimeError: fixture failure', log)


if __name__ == '__main__':
    unittest.main()
