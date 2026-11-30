"""`schematerial [folder]`: start the local server and open the interface."""

from __future__ import annotations

import argparse
import socket
import threading
import webbrowser
from pathlib import Path

from schematerial import __version__


def free_port(preferred: int) -> int:
    for port in (preferred, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return probe.getsockname()[1]
    raise RuntimeError("no free port on 127.0.0.1")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="schematerial", description="Map bam-masterdata v0 to v1 and to PMDco in your browser."
    )
    parser.add_argument(
        "folder",
        nargs="?",
        default=".",
        type=Path,
        help="project folder; crosswalks go to <folder>/mappings (default: here)",
    )
    parser.add_argument("--port", type=int, default=8765, help="preferred port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--version", action="version", version=f"schematerial {__version__}")
    arguments = parser.parse_args(argv)

    import uvicorn

    from schematerial.project import Project
    from schematerial.server import create_app
    from schematerial.sources import schema

    folder = arguments.folder.expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    port = free_port(arguments.port)
    app = create_app(Project(folder), port=port)
    address = f"http://127.0.0.1:{port}/"

    def warm_up() -> None:  # load the schemas while the browser opens
        for key in ("bam-v0", "bam-v1", "pmdco"):
            schema(key)

    threading.Thread(target=warm_up, daemon=True).start()
    print(f"schematerial {__version__}: {folder}\nOpen {address} (Ctrl+C to stop)", flush=True)
    if not arguments.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(address,)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
