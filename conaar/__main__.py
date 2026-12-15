import argparse
import curses
import logging
import os
import sys
import tempfile
from contextlib import contextmanager, redirect_stderr, redirect_stdout

from .host import Host
from .ui import ConsoleUI


@contextmanager
def redirect_output(log_path):
    with open(log_path, 'a', encoding='utf-8', errors='backslashreplace', buffering=1) as output:
        original_stderr = os.dup(2)
        try:
            os.dup2(output.fileno(), 2)
            with redirect_stdout(output), redirect_stderr(output):
                yield
        finally:
            try:
                os.dup2(original_stderr, 2)
            finally:
                os.close(original_stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run ArchivCZSK addons in a Linux terminal.')
    parser.add_argument('repository', help='Path to archivczsk-doplnky')
    parser.add_argument('addon', help='Addon directory or plugin.video ID')
    parser.add_argument('--data-dir', default=os.path.expanduser('~/.local/share/conaar'), help='Addon data directory')
    parser.add_argument('--tmp-dir', default=os.path.join(os.environ.get('TMPDIR', '/tmp'), 'conaar'), help='Temporary directory')
    parser.add_argument('--http-port', type=int, default=0, help='Loopback HTTP port (0 selects a free port)')
    parser.add_argument('--language', default=None, help='Addon language code, e.g. cs or sk')
    args = parser.parse_args(argv)
    if not 0 <= args.http_port <= 65535:
        parser.error('HTTP port must be between 0 and 65535')
    os.makedirs(args.data_dir, exist_ok=True)
    os.makedirs(args.tmp_dir, exist_ok=True)
    tempfile.tempdir = os.path.abspath(args.tmp_dir)
    log_path = os.path.join(args.data_dir, 'conaar.log')
    logging.basicConfig(filename=log_path, level=logging.DEBUG,
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    try:
        with redirect_output(log_path):
            host = None
            try:
                host = Host(args.repository, args.addon, args.data_dir, args.tmp_dir, args.http_port, args.language)
                curses.wrapper(lambda screen: ConsoleUI(screen, host).run())
            finally:
                if host is not None:
                    host.close()
        return 0
    except Exception as error:
        logging.exception('conaar failed')
        print('conaar: {}'.format(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
