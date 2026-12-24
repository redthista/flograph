"""Which way round this PC writes a date, for a flow that doesn't say.

`03/04/2026` is 3 April or 4 March, and nothing in the text settles it. A flow
keeps one order for all its steps (`Graph.date_order`). One that has none yet,
because it is new or was saved before flows had one, takes this PC's.
"""
from __future__ import annotations


def for_this_pc() -> str:
    """"day" or "month", by the short date in this PC's region settings."""
    from PySide6.QtCore import QLocale

    from flograph.core.dates import region_order
    system = QLocale.system()
    return region_order(system.dateFormat(QLocale.FormatType.ShortFormat))
