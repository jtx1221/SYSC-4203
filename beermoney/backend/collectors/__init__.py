"""Collector registry: maps app_key -> Collector instance.

Apps without a public earnings API fall back to NoApiCollector, which reports
"no_api" and relies on container-health monitoring instead.
"""

from __future__ import annotations

from ..settings import get_registry
from .base import Collector, CollectorResult, NoApiCollector
from .earnapp import EarnAppCollector
from .honeygain import HoneygainCollector

# Concrete API-backed collectors.
_API_COLLECTORS: dict[str, Collector] = {
    HoneygainCollector.app_key: HoneygainCollector(),
    EarnAppCollector.app_key: EarnAppCollector(),
}


def get_collector(app_key: str) -> Collector:
    if app_key in _API_COLLECTORS:
        return _API_COLLECTORS[app_key]
    spec = get_registry().get(app_key)
    name = spec.name if spec else app_key
    return NoApiCollector(app_key, name)


__all__ = ["get_collector", "Collector", "CollectorResult"]
