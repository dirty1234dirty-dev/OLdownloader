"""The loopback control surface shared by the GUI, the CLI and the extension.

``bridge`` is the implementation, ``console`` the page it serves and
``serialise`` the wire format. Keeping them in one package (rather than one
giant module) exists so the wire format can be reviewed and tested without
dragging the aiohttp route table along with it.
"""

from __future__ import annotations

from .bridge import (
    DEFAULT_PORT,
    PORT_SPAN,
    PROTOCOL_VERSION,
    BridgeHost,
    BridgeServer,
    wire_service,
)

__all__ = [
    "BridgeHost",
    "BridgeServer",
    "wire_service",
    "PROTOCOL_VERSION",
    "DEFAULT_PORT",
    "PORT_SPAN",
]
