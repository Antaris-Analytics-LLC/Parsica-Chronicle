"""The ASGI entry point for uvicorn: `uvicorn parsica_chronicle.asgi:app`.

Configuration is read here, at import, so a service that cannot read its
configuration fails at start with the reason in the log instead of serving.
"""

from __future__ import annotations

import logging

from .app import create_app
from .backup import BackupError
from .config import load

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

try:
    app = create_app(load())
except BackupError as exc:
    # The copy that goes before a layout change could not be made, so the store was left unopened. Said plainly, in
    # the log, and the service does not start.
    logging.getLogger("parsica_chronicle").error("the service could not start: %s", exc)
    raise SystemExit(f"chronicle: {exc}") from None
