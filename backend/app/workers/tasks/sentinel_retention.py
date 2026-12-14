"""Poll-loop entry for OmniGuard scan retention (``app.services.sentinel_retention``)."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

# A pass is bounded (see PASS_BUDGET_SECONDS), so hourly works a large backlog down within a day or two.
_INTERVAL = timedelta(hours=1)
_last_run: Optional[datetime] = None
_running = False


async def sentinel_retention_task() -> None:
    """Delete OmniGuard scan runs past the retention period, at most hourly and never overlapped. Never raises."""
    global _last_run, _running
    from app.services import sentinel_retention

    if _running or sentinel_retention.retention_days() <= 0:
        return
    if _last_run is not None and datetime.utcnow() - _last_run < _INTERVAL:
        return
    _last_run = datetime.utcnow()
    _running = True
    try:
        await sentinel_retention.prune()
    except Exception as e:  # noqa: BLE001 - upkeep must not break the poll cycle
        logger.error("OmniGuard retention pass failed: %s", e, exc_info=True)
    finally:
        _running = False
