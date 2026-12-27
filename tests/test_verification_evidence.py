"""A wider search must not accidentally validate figures from a different one."""
from datetime import timedelta
from unittest.mock import Mock

import pytest

from asapify_api import auto_publish, engine_routes
from asapify_api.alert_text import _firms
from asapify_api.publication import auto_publish_at
from asapify_engine import firms, verifier
from asapify_engine.regions import load_regions
from test_engine_ingest import FakeRepo
from test_verifier import HOTSPOT, RECORD, SETTINGS, TOOL, YAML_OK, fake_run

WIDE = dict(TOOL, hours_window=48, buffer_km=25.0, hotspot_count=5, confident_count=3,
            highest_brightness_temp_k=355.5, hotspots=[dict(HOTSPOT, confidence="h")])
WEAK = dict(TOOL, confident_count=0, hotspots=[dict(HOTSPOT, confidence="l")])
EMPTY = dict(TOOL, hotspot_count=0, confident_count=0, highest_brightness_temp_k=None, hotspots=[])
REGION = load_regions()[0]
NOW = verifier._parse(RECORD["observed_at"]) + timedelta(minutes=40)


def verify(reply, tools):
    return verifier.analyze_region(REGION, RECORD, NOW, trigger="manual", settings=SETTINGS,
                                   run=fake_run(reply, tools, region=REGION), look=lambda *a: None, weather=lambda *a: None)


@pytest.mark.parametrize("reply,tools", [
    (YAML_OK.replace("count: 2", "count: 0").replace("330.5", "null"), [EMPTY, WIDE]),
    (YAML_OK.replace("330.5", "355.5"), [TOOL, WIDE]),
    (YAML_OK, [WEAK, WIDE]),
    (YAML_OK, [dict(TOOL, confident_count=3)]),
    (YAML_OK, [dict(TOOL, error="unavailable"), WIDE]),
    (YAML_OK, [dict(TOOL, highest_brightness_temp_k=None), WIDE]),
])
def test_inconsistent_confirmations_do_not_enter_the_automatic_sweep(monkeypatch, reply, tools):
    record = verify(reply, tools)
    assert record["validation_status"] == "NEEDS_MANUAL_REVIEW" and record["checks"]
    assert not record["evidence"] and _firms(record) is None and auto_publish_at(record) is None
    db = FakeRepo()
    db.docs[REGION.id] = {"id": REGION.id, "status": "ALERT"}
    db.save_verification(REGION.id, record)
    decide = Mock()
    monkeypatch.setattr(engine_routes, "decide_verification", decide)
    assert not auto_publish.auto_publish(db, NOW + timedelta(hours=2))
    decide.assert_not_called()


@pytest.mark.parametrize("last", [dict(WIDE, hotspot_count=2, confident_count=1), dict(WEAK, hours_window=48)])
def test_map_and_alert_use_the_search_that_supports_confirmation(last):
    record = verify(YAML_OK, [TOOL, last])
    assert record["validation_status"] == "CONFIRMED" and not record["checks"]
    assert record["evidence"] == [HOTSPOT]
    assert "±24 h" in _firms(record)
    assert auto_publish_at(record) == NOW + timedelta(hours=2)


def test_wider_search_can_be_the_matching_one():
    record = verify(YAML_OK.replace("count: 2", "count: 5").replace("330.5", "355.5"), [TOOL, WIDE])
    assert record["validation_status"] == "CONFIRMED" and record["evidence"] == WIDE["hotspots"]
    assert "±48 h" in _firms(record)


@pytest.mark.parametrize("temperature,ok", [(330.45, True), (330.55, True), (330.56, False), (None, True)])
def test_reported_temperature_keeps_half_a_tenth_tolerance(temperature, ok):
    assert bool(firms.select_result([TOOL], 2, temperature, confirmed=True)) == ok


def test_rejection_and_missing_temperature_still_support_a_real_empty_search():
    record = verify(YAML_OK.replace("count: 2", "count: 0").replace("330.5", "null")
                    .replace("CONFIRMED", "REJECTED"), [EMPTY, WIDE])
    assert record["validation_status"] == "REJECTED" and not record["checks"]
    assert "0 hotspots" in _firms(record) and auto_publish_at(record) is None
