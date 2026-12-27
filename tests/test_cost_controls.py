"""Offline cost and memory regressions. No provider or live database is needed."""
import json
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from asapify_api.auto_publish import auto_publish
from asapify_engine import satellites, verifier
from asapify_engine.repo import FirestoreRepo
from asapify_engine.regions import load_regions
from test_geo import grid
from test_verifier import NOW, RECORD, REGION, SETTINGS, TOOL, YAML_OK, MemoryRepo, fake_run


def test_exact_slot_avoids_region_read_and_logs_only_counters(capsys):
    repo = MemoryRepo()
    repo.get_slot = Mock(return_value=RECORD)
    repo.get_region = Mock(side_effect=AssertionError("redundant read"))
    result = verifier.verify_region(repo, REGION, NOW, trigger="auto", observed_at=RECORD["observed_at"],
                                    settings=SETTINGS, run=fake_run(YAML_OK, [TOOL]))
    repo.get_slot.assert_called_once_with(REGION.id, RECORD["observed_at"])
    assert repo.used == 1 and repo.saved == [result]
    logged = json.loads(capsys.readouterr().out)
    assert logged["message"] == "verification_usage" and logged["model_calls"] == 2
    assert logged["age_s"] == 72 * 3600 and logged["tools"] == 1
    assert not ({"raw_output", "analysis", "requested_by", "region_id", "location", "imagery"} & logged.keys())


def test_missing_slot_keeps_latest_fallback_even_if_logging_fails(monkeypatch):
    repo = MemoryRepo()
    monkeypatch.setattr(verifier, "_log_usage", Mock(side_effect=BrokenPipeError()))
    result = verifier.verify_region(repo, REGION, NOW, trigger="auto", observed_at=RECORD["observed_at"],
                                    settings=SETTINGS, run=fake_run(YAML_OK, [TOOL]))
    assert repo.saved == [result] and result["validation_status"] == "CONFIRMED"


def test_sweep_projects_only_summary_and_document_id():
    repo = FirestoreRepo(Mock())
    query = repo.regions.where.return_value
    query.select.return_value.stream.return_value = [
        SimpleNamespace(id="a", to_dict=lambda: {"verification": {"id": "v"}}),
        SimpleNamespace(id="b", to_dict=lambda: {})]
    assert repo.alert_regions() == [{"id": "a", "verification": {"id": "v"}}, {"id": "b", "verification": None}]
    query.select.assert_called_once_with(["verification"])


@pytest.mark.parametrize("offset,expected", [(7199, 0), (7200, 1), (43199, 1), (43200, 0), (86400, 0)])
def test_only_candidates_in_the_publication_window_reach_transaction(monkeypatch, offset, expected):
    repo, decide = Mock(), Mock(return_value={"alert_id": "test"})
    monkeypatch.setattr("asapify_api.auto_publish.engine_routes.decide_verification", decide)
    brief = {"id": "v", "at": NOW.isoformat(), "observed_at": NOW.isoformat(), "validation_status": "CONFIRMED"}
    repo.alert_regions.return_value = [{"id": load_regions()[0].id, "verification": brief}]
    sent = auto_publish(repo, NOW + timedelta(seconds=offset))
    assert decide.call_count == len(sent) == expected


def test_lite_is_opt_in_and_preserves_limits(monkeypatch):
    from asapify_agent.agent import build_agent
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert verifier.Settings().gemini_model == "gemini-3.5-flash"
    main, lite = (build_agent(m) for m in ("gemini-3.5-flash", "gemini-3.5-flash-lite"))
    assert main.generate_content_config.temperature == 0.2
    assert "temperature" not in lite.generate_content_config.model_dump(exclude_none=True)
    for agent in (main, lite):
        assert agent.model.retry_options.attempts == 3
        assert agent.generate_content_config.max_output_tokens == verifier.MAX_OUTPUT_TOKENS
        assert agent.generate_content_config.thinking_config.thinking_level.value == "MINIMAL"
        assert agent.tools == [verifier.fetch_firms_data]


def test_grid_cache_is_bounded_and_region_specific(monkeypatch):
    monkeypatch.setattr(satellites, "_windows", {})
    monkeypatch.setattr(satellites, "_peat_shapes", lambda: {})
    area = SimpleNamespace(crs="test", shape=(4, 4), area_extent=(0, 0, 4, 4),
                           get_array_indices_from_lonlat=lambda *args: (np.array([1]), np.array([1])),
                           get_lonlats=lambda **kw: (np.zeros((3, 3)), np.zeros((3, 3))))
    a, b = load_regions()[:2]
    first = satellites._region_windows(area, (a,))
    assert satellites._region_windows(area, (a,)) is first
    assert set(satellites._region_windows(area, (b,))) == {b.id}
    for i in range(12):
        area.crs = str(i)
        satellites._region_windows(area, (a,))
    assert len(satellites._windows) == satellites.MAX_GRIDS and set(first) == {a.id}


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_decoder_promotes_selected_pixels_before_scoring(monkeypatch, dtype):
    sat = satellites.SATELLITES["himawari9"]
    mwir, lwir, peat, lat, lon = grid(9)
    mwir[4, 6] += 10
    lwir[8, 8] = np.nan
    inside = np.ones_like(peat)
    inside[:, 10] = False
    mwir, lwir = mwir.astype(dtype), lwir.astype(dtype)

    class Band:
        attrs = {"area": None}

        def __init__(self, values):
            self.values = values

        def __getitem__(self, item):
            return Band(self.values[item])

    scene = {sat.mwir: Band(mwir), sat.lwir: Band(lwir)}
    class Scene(dict):
        def load(self, *a, **kw):
            pass
    monkeypatch.setitem(sys.modules, "satpy", SimpleNamespace(Scene=lambda **kw: Scene(scene)))
    windows = {REGION.id: (slice(0, 20), slice(0, 20), inside, peat, lat, lon)}
    monkeypatch.setattr(satellites, "_region_windows", lambda *a: windows)
    expected = satellites.region_thermal(mwir.astype("float64")[inside], lwir.astype("float64")[inside],
                                         peat[inside], lat[inside], lon[inside])
    assert satellites.read_slot(sat, [], (REGION,)) == {REGION.id: expected}


def test_worker_plan_keeps_geo_memory_and_timeout_without_changing_api(capsys):
    from gcp.notifications import NotificationsDeploy
    deploy = NotificationsDeploy("asapify-test-project", "asia-southeast2", False)
    deploy.deploy("plan-test")
    deploy.deploy_worker("plan-test", "https://example.test")
    plan = capsys.readouterr().out.splitlines()
    worker = next(s for s in plan if "run deploy asapify-notify " in s)
    api = next(s for s in plan if "run deploy asapify-api " in s)
    assert all(flag in worker for flag in ("--memory=1Gi", "--timeout=300", "--min=0", "--max=2", "--concurrency=4"))
    assert "--memory=512Mi" in api and "--timeout=60" in api
