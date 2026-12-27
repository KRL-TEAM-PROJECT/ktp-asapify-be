"""Compare both model configurations at the SDK boundary. Scripted replies cannot measure model accuracy."""
import json
from dataclasses import replace
from datetime import timedelta

import google.auth
import pytest
from google.auth.credentials import AnonymousCredentials
from google.genai import _api_client, types

from asapify_api.publication import auto_publish_at
from asapify_engine import firms, verifier
from test_imagery import NIGHT_RECORD, SHOWN, WEATHER, visual
from test_verifier import REGION, SETTINGS, row

MANUAL = "NEEDS_MANUAL_REVIEW"
MODELS = ("gemini-3.5-flash", "gemini-3.5-flash-lite")


@pytest.mark.parametrize("case,status,due", [
    ("night_smoke", "CONFIRMED", True),
    ("clouds", MANUAL, False),
    ("disagreeing_satellites", MANUAL, False),
    ("empty_firms", MANUAL, False),
    ("firms_offline", MANUAL, False),
    ("weak_hotspot", MANUAL, False),
    ("invented_image", MANUAL, False),
    ("contradiction", MANUAL, False),
    ("after_overpass", "CONFIRMED", True),
    ("invalid_schema", MANUAL, False),
    ("too_late", "CONFIRMED", False),
    ("rejected", "REJECTED", False),
])
def test_paired_verification_contract(monkeypatch, case, status, due):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "offline-tests")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    monkeypatch.setenv("GOOGLE_GENAI_USE_ENTERPRISE", "TRUE")
    monkeypatch.setenv("FIRMS_SOURCE", "VIIRS_NOAA20_NRT")
    for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(google.auth, "default", lambda *a, **kw: (AnonymousCredentials(), "offline-tests"))

    def fetch(*args):
        if case == "firms_offline":
            raise OSError("offline fixture")
        if case == "empty_firms":
            return []
        return [row("2026-10-10", "1750" if case == "after_overpass" else "0500",
                    confidence="l" if case == "weak_hotspot" else "n")]

    monkeypatch.setattr(firms, "fetch_firms", fetch)
    record = dict(NIGHT_RECORD)
    if case == "disagreeing_satellites":
        record["views"] = {**record["views"], "gk2a": {**record["views"]["gk2a"], "n_hot": 0, "max_anomaly_k": 0}}
    shown = None if case == "invented_image" else SHOWN
    delay = timedelta(hours=10) if case == "too_late" else timedelta(minutes=25)
    now = verifier._parse(record["observed_at"]) + delay
    reply = visual()
    if case in ("contradiction", "after_overpass"):
        reply = visual(smoke="not_visible", scar="not_visible", notes=" Both views clear.")
    elif case == "clouds":
        reply = visual(smoke="obscured", scar="obscured", status=MANUAL, notes=" Obscured.")
    elif case == "disagreeing_satellites":
        reply = visual(status=MANUAL)
    elif case == "invalid_schema":
        reply += "\nstatus: SAFE\n"
    elif case == "rejected":
        reply = visual(status="REJECTED")
    reply = reply.replace("firms_hotspot_count: 2", "firms_hotspot_count: 1")
    if case == "empty_firms":
        reply = reply.replace("firms_hotspot_count: 1", "firms_hotspot_count: 0").replace("330.5", "null")

    # Stop before any transport, after ADK and the Google SDK have prepared the request.
    calls = []

    async def offline(self, http_method, path, request_dict, http_options=None):
        calls.append((path, request_dict))
        part = ({"functionCall": {"name": "fetch_firms_data", "args": {"hours_window": 24}},
                 "thoughtSignature": "b2ZmbGluZQ=="} if len(calls) == 1 else {"text": reply})
        return types.HttpResponse(headers={}, body=json.dumps({
            "candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}],
            "usageMetadata": {"promptTokenCount": 110, "cachedContentTokenCount": 23, "candidatesTokenCount": 25,
                              "thoughtsTokenCount": 5, "totalTokenCount": 140}}))

    monkeypatch.setattr(_api_client.BaseApiClient, "async_request", offline)
    prompts = []
    for model in MODELS:
        calls.clear()
        result = verifier.analyze_region(REGION, record, now, trigger="auto", settings=replace(SETTINGS, gemini_model=model),
                                         look=lambda *a: shown, weather=lambda *a: WEATHER)
        assert len(calls) == 2 and len(result["tool_calls"]) == 1
        for path, request in calls:
            assert path.endswith(f"/{model}:generateContent")
            config = request["generationConfig"]
            assert config["maxOutputTokens"] == verifier.MAX_OUTPUT_TOKENS
            if model == MODELS[1]:
                assert "temperature" not in config
            else:
                assert config["temperature"] == 0.2
        prompts.append(calls[0][1]["contents"])
        assert sum("inlineData" in part for part in prompts[-1][0]["parts"]) == (2 if shown else 0)
        assert any("functionResponse" in p for c in calls[1][1]["contents"] for p in c["parts"])
        assert result["usage"] == {"prompt_tokens": 220, "cached_tokens": 46, "output_tokens": 50,
                                   "thought_tokens": 10, "model_calls": 2}
        assert result["error"] == ("INVALID_OUTPUT" if case == "invalid_schema" else None)
        assert result["validation_status"] == status and result["region_status"] == "ALERT"
        assert auto_publish_at(result) == (now + timedelta(hours=2) if due else None)
    assert prompts[0] == prompts[1]
