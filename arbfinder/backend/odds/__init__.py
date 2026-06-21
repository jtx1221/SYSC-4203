"""Provider factory: pick a live or offline odds source from config."""

from __future__ import annotations

from .base import OddsProvider
from .sample import SampleProvider
from .theoddsapi import TheOddsApiProvider


def get_provider(name: str, api_key: str = "") -> OddsProvider:
    if name == "theoddsapi":
        if not api_key:
            # No key configured -> fall back to sample so the app still runs.
            return SampleProvider()
        return TheOddsApiProvider(api_key)
    return SampleProvider()


__all__ = ["get_provider", "OddsProvider", "SampleProvider", "TheOddsApiProvider"]
