from __future__ import annotations

import logging

from fastapi import APIRouter

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/health")
async def health() -> dict:
    """Health check endpoint.

    Returns:
        JSON response indicating service is healthy.
    """
    logger.debug("Health check requested")
    return {"ok": True, "status": "healthy"}
