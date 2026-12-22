"""Smoke tests: the planned module layout is importable."""

import importlib

import pytest

MODULES = [
    "apps.api",
    "apps.api.telegram",
    "core.ingestion",
    "core.telemetry",
    "core.machine_registry",
    "core.event_engine",
    "core.event_engine.notifications",
    "intelligence.predictive",
    "intelligence.anomaly",
    "intelligence.agent",
    "intelligence.retrieval",
    "intelligence.evaluation",
    "intelligence.acoustic",
    "intelligence.vision",
    "integrations.camera",
    "integrations.mqtt",
    "integrations.opcua",
    "integrations.simulator",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_importable(name: str) -> None:
    importlib.import_module(name)
