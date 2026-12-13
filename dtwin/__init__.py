"""automatic Digital Twin of an SDN network built from the Ryu REST API."""

from __future__ import annotations

import logging


def get_logger(name: str) -> logging.Logger:
    """Return a standard logging.Logger, even once Mininet has been imported.

    Importing Mininet calls logging.setLoggerClass(MininetLogger)
    Every logger created afterwards would get Mininet's
    class, with its own console handler and level 25 ('output'), which silently
    drops our INFO messages (e.g. "sync ADD_LINK ..."). So our loggers are
    always created with the standard class, whatever the import order.
    """
    current = logging.getLoggerClass()
    logging.setLoggerClass(logging.Logger)
    try:
        return logging.getLogger(name)
    finally:
        logging.setLoggerClass(current)
