# Conaar development guide

## Purpose and related projects

Conaar (Console Archiv Addons Runner) is a Linux console host for developing
and testing ArchivCZSK addons without an Enigma2 set-top box. ArchivCZSK is the
Enigma2 host; the separate `archivczsk-doplnky` repository contains the addons.
Addons simulate access to external sites and apps; conaar runs their code, not
its own content catalog.

Most `plugin_video_*` addons use `tools_archivczsk` and its
`CommonContentProvider`. Conaar aims to provide the same addon-facing behavior
as ArchivCZSK where practical, with a terminal UI inspired by
`ArchivCZSKAddonContentScreenAdvanced`. It is not a full Enigma2 emulator.

## Architecture

- `conaar/__main__.py`: CLI, logging, curses lifecycle, and output redirection.
- `conaar/host.py`: addon discovery and loading, manifests and dependency
  checks, settings, translations, addon data paths, and host services.
- `conaar/ui.py`: curses navigation, dialogs, settings and formatted text.
- `conaar/artwork.py`: asynchronous artwork loading and terminal rendering.
- `conaar/httpserver.py`: loopback addon HTTP handlers and proxy support.
- In the **addon repository**, `tools_archivczsk/__init__.py` selects the host
  interfaces and provider. `tools_archivczsk/contentprovider/conaar_provider.py`
  injects conaar services into addon providers. Compare it with
  `tools_archivczsk/contentprovider/archivczsk_provider.py` when matching
  ArchivCZSK behavior. The selection is in `__init__.py`, not `compat.py`.

The two repositories are separate checkouts and may be located anywhere. Use
the addon repository path supplied by the user or passed to conaar; do not
assume a machine-specific absolute path. Changes to the bridge require editing
the addon repository, not a copy in conaar. Preserve real ArchivCZSK behavior
and test both host-selection paths when changing shared interfaces or imports.

## Development

- Conaar targets Python 3.8+ on Linux. Shared addon-repository Python must
  remain compatible with Python 2.7 and Python 3.8+; follow that repository's
  instructions when editing it.
- Read [README.md](README.md) for setup, command-line options, controls,
  output-capture limitations and supported features.
- Keep addon settings, translations, provider callbacks and playlist handling
  consistent with the real host. `ArchivCZSK.get_addon()` currently exposes
  referenced addon metadata through `get_info()`; do not assume it loads the
  referenced addon.
- Retain curses rendering, terminal restoration, color markup, monochrome and
  small-terminal behavior when changing the UI. Avoid printing into the
  terminal while curses is active. The README documents what logging captures.
- The HTTP server is loopback-only. Do not silently add external services,
  players, Enigma2 dependencies or unsupported DRM behavior.
- Addons execute with the user's permissions, and settings can contain
  plaintext credentials. Avoid exposing credentials in output or tests.

## Verification

Install the dependencies from `requirements.txt` if needed. From the conaar
repository root, run the focused tests for the change; the full suite is:

```sh
CONAAR_ADDON_REPOSITORY=/path/to/archivczsk-doplnky \
  python3 -m unittest discover -s tests -v
```

Tests use local fixtures and loopback HTTP connections rather than external
services. `tests/test_runner.py` covers addon/provider integration;
`tests/test_ui.py`, `tests/test_artwork.py`, `tests/test_output.py`, and
`tests/test_http_integration.py` cover their respective subsystems. Terminal
output tests use a pseudo-terminal. When changing shared addon code, also run
the relevant tests in the addon repository.
