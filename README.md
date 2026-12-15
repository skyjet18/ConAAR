# Console Archiv Addons Runner

Conaar runs compatible ArchivCZSK addons in a Linux terminal without Enigma2.
It executes addon code with your user account's permissions: only run addons you
trust. Addons may contact their services and store data on disk.

## Setup and usage

Use Python 3.8 or newer with curses and install the dependencies in
`requirements.txt`. For example:

```sh
python3 -m pip install -r requirements.txt
python3 -m conaar /path/to/archivczsk-doplnky plugin.video.ivysilani
```

Run the command from this directory. The addon may also be specified as a
directory name, such as `plugin_video_tvlux`. Use `--help` for all options:
`--data-dir` controls persistent addon data and logs, `--tmp-dir` controls
Python temporary files, `--http-port` sets the local proxy port (default: an
available port), and `--language` selects an addon translation such as `cs`.

The default data directory is `~/.local/share/conaar`. Addon settings, including
passwords, are stored as plaintext in each addon's `settings.json`; protect
this directory accordingly. Detailed diagnostics and Python stdout/stderr are
written to `conaar.log` in the data directory. Native stderr is also captured;
native or subprocess output written directly to stdout may still affect the
display. The default SSL verification setting follows ArchivCZSK and can be
enabled in the addon settings.

## Controls

- Arrow keys or `j`/`k`: select an item; Page Up/Down: scroll.
- Enter or Right: open; Backspace, Left or Escape: go back.
- Message dialogs: Enter confirms; Backspace or Escape cancels.
- `i`: load item details; `c`: context menu; `s`: addon settings; `q`: quit.

The interface uses a Midnight Commander-inspired layout and colors when the
terminal supports them, and falls back to monochrome otherwise. Addon text
supports inline `[COLOR name]...[/COLOR]`, `[B]...[/B]`, `[I]...[/I]` and
`[CR]` formatting.

On wide terminals, the selected item's local or HTTP(S) artwork appears above
its information. Pillow converts images to terminal characters; the preview
uses the terminal's available colors or monochrome shading. Artwork loads in
the background and follows the addon's SSL verification setting. On small
terminals the preview is hidden.

Selecting a resolved stream displays its URL and associated information; no
player is launched. The addon HTTP proxy listens only on `127.0.0.1` and runs
only while conaar is open, so proxy URLs stop working when conaar exits.
If an HTTP proxy is configured, make sure `127.0.0.1` and `localhost` are in
`NO_PROXY` for clients accessing these URLs.

## Compatibility

The initial targets are iVysílání and TV Lux, using the
`CommonContentProvider` interface. Other addons using that interface may work,
but addon-specific Enigma2 dependencies or services may be unavailable.
Legacy `tools_xbmc` addons are not supported. Supporter-only features,
Enigma2 management endpoints, hardware-specific services and native DRM are
not implemented. Available URLs do not guarantee that protected streams can
be played. Third-party sites, login requirements and dependencies can change.

`ArchivCZSK.get_addon(id).get_info(...)` supports metadata and data paths for
addons in the supplied repository. Other methods on referenced addons are not
implemented.

Run the tests with (they use loopback connections but no external services):

```sh
CONAAR_ADDON_REPOSITORY=/path/to/archivczsk-doplnky \
  python3 -m unittest discover -s tests -v
```
