from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx2
import pytest
from openai import APIConnectionError, APIStatusError

from app.config import Settings
from app.evaluation_ledger import EvaluationBudgetRejected, EvaluationLedger, charge_evaluation
from app.personal_openai import build_personal_openai, classify_openai_failure
from scripts.check_personal_openai import MODELS, verify
from scripts.run_personal_trial import _frontend_environment

PERSONAL = "sk-proj-" + "A" * 24
ORG = "org-testIndividual"
PROJECT = "proj_testAdaptive"
SETTINGS = Settings(
    openai_api_key=PERSONAL, openai_organization_id=ORG, openai_project_id=PROJECT,
    openai_credential_state="configured",
)


def test_company_shell_cannot_change_wire_scope_host_or_headers(monkeypatch):
    foreign = {
        "OPENAI_API_KEY": "ambient-bearer", "OPENAI_ADMIN_KEY": "ambient-admin",
        "OPENAI_ORG_ID": "org-ambient", "OPENAI_PROJECT_ID": "proj_ambient",
        "OPENAI_BASE_URL": "https://unexpected.invalid/v1", "OPENAI_WEBHOOK_SECRET": "ambient-hook",
        "AZURE_OPENAI_ENDPOINT": "https://azure.invalid", "AZURE_OPENAI_API_KEY": "azure-bearer",
        "HTTPS_PROXY": "http://unexpected.invalid:445", "SSL_CERT_FILE": "missing-ambient-cert",
        "OPENAI_CUSTOM_HEADERS": "authorization: ambient-bearer\nopenai-project: proj_ambient\n"
                                 "Content-Type: application/octet-stream\nX-Unrelated-Token: outside",
    }
    for name, value in foreign.items():
        monkeypatch.setenv(name, value)
    seen = []

    def upstream(request):
        seen.append(request)
        assert str(request.url) == "https://api.openai.com/v1/models/gpt-6.2-sol"
        assert request.headers["OpenAI-Organization"] == ORG
        assert request.headers["OpenAI-Project"] == PROJECT
        assert request.headers["Authorization"] == "Bearer " + PERSONAL
        assert request.headers["Host"] == "api.openai.com"
        assert "X-Unrelated-Token" not in request.headers and "X-Unexpected" not in request.headers
        return httpx2.Response(200, json={"id": "gpt-6.2-sol", "object": "model", "created": 0, "owned_by": "fixture"})

    async def run():
        async with build_personal_openai(SETTINGS, transport=httpx2.MockTransport(upstream)) as client:
            assert client.admin_api_key == "" and client.webhook_secret == ""
            model = await client.models.retrieve(
                "gpt-6.2-sol", extra_headers={"OpenAI-Project": "proj_mutated", "X-Unexpected": "outside"},
            )
            assert model.id == "gpt-6.2-sol"
            with pytest.raises(APIConnectionError):
                await client.responses.retrieve("resp_existing")

    asyncio.run(run())
    assert len(seen) == 1


def test_personal_transport_does_not_forward_redirect_or_start_without_scope():
    calls = []

    def redirect(request):
        calls.append(request.url.host)
        return httpx2.Response(307, headers={"Location": "https://outside.invalid"})

    async def run():
        async with build_personal_openai(SETTINGS, transport=httpx2.MockTransport(redirect)) as client:
            with pytest.raises(APIStatusError) as err:
                await client.models.retrieve("gpt-6-luna")
            assert err.value.status_code == 307
        # Use normal construction: absence of the ids fails at the request hook, before a socket write.
        async with build_personal_openai(Settings(openai_api_key="fixture")) as client:
            with pytest.raises(APIConnectionError) as err:
                await client.models.retrieve("gpt-6-luna")
            assert isinstance(err.value.__cause__, ValueError)

    asyncio.run(run())
    assert calls == ["api.openai.com"]


def test_sdk_semantic_client_clone_cannot_reimport_company_content_headers(monkeypatch):
    seen = []

    def upstream(request):
        seen.append(request)
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["User-Agent"] == "Adaptive-Character-Lab"
        assert request.headers["Authorization"] == "Bearer " + PERSONAL
        assert request.headers["OpenAI-Project"] == PROJECT
        assert json.loads(request.content)["input"] == "synthetic"
        return httpx2.Response(401, json={"error": {"code": "invalid_api_key", "message": "fixture"}})

    async def run():
        async with build_personal_openai(SETTINGS, transport=httpx2.MockTransport(upstream)) as client:
            monkeypatch.setenv(
                "OPENAI_CUSTOM_HEADERS", "Content-Type: multipart/form-data\nUser-Agent: outside\nAccept: outside",
            )
            scoped = client.with_options(max_retries=0)
            with pytest.raises(APIStatusError, match="fixture"):
                await scoped.responses.create(model="gpt-6.2-sol", input="synthetic", store=False)

    asyncio.run(run())
    assert len(seen) == 1


@pytest.mark.parametrize(("code", "reason"), [
    ("credit_balance_exhausted", "quota"), ("project_spend_limit_exceeded", "quota"),
    ("insufficient_quota", "quota"), ("rate_limit_exceeded", "rate_limit"), ("slow_down", "rate_limit"),
])
def test_429_distinguishes_account_quota_from_temporary_throttling(code, reason):
    assert classify_openai_failure(429, code) == reason


def test_diagnostic_reads_metadata_and_reserves_separate_synthetic_generation(monkeypatch):
    seen = []

    def upstream(request):
        seen.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx2.Response(200, json={
                "id": request.url.path.rsplit("/", 1)[1], "object": "model", "created": 0, "owned_by": "fixture",
            })
        content = json.loads(request.content)
        assert content["store"] is False and content["max_output_tokens"] == 128
        assert content["input"].startswith("架空の確認")
        return httpx2.Response(429, json={"error": {"code": "credit_balance_exhausted", "message": "private marker"}})

    def factory(settings, **kwargs):
        return build_personal_openai(settings, **kwargs, transport=httpx2.MockTransport(upstream))

    monkeypatch.setattr("scripts.check_personal_openai.build_personal_openai", factory)
    not_run = asyncio.run(verify(SETTINGS, remote=True, generate=True, ceiling=Decimal(".01")))
    assert not_run["status"] == "local_budget_denied" and seen == []
    list_only = asyncio.run(verify(SETTINGS, remote=True, generate=False))
    assert list_only["metadata_requests"] == len(MODELS) and list_only["generation_attempts"] == 0
    seen.clear()
    report = asyncio.run(verify(SETTINGS, remote=True, generate=True, ceiling=Decimal(".03")))
    assert report["status"] == "quota" and report["generation_attempts"] == 1
    assert seen[-1] == ("POST", "/v1/responses")
    assert not report["credit_verified_by_api"]
    assert "private marker" not in str(report) and PERSONAL not in str(report) and PROJECT not in str(report)


def test_metadata_access_failure_is_reported_as_authentication_not_success(monkeypatch):
    def upstream(_request):
        return httpx2.Response(401, json={"error": {"code": "invalid_api_key", "message": "never print this"}})

    def factory(settings, **kwargs):
        return build_personal_openai(settings, **kwargs, transport=httpx2.MockTransport(upstream))

    monkeypatch.setattr("scripts.check_personal_openai.build_personal_openai", factory)
    report = asyncio.run(verify(SETTINGS, remote=True, generate=False))
    assert report["status"] == "authentication" and report["metadata_requests"] == 1
    assert report["generation_attempts"] == 0 and "never print this" not in str(report)


def test_aggregate_ledger_denies_a_retry_before_dispatch_and_survives_reopen(tmp_path):
    calls = []
    path = tmp_path / "budget.sqlite3"
    ledger = EvaluationLedger(path, Decimal(".10"))

    def upstream(request):
        calls.append(request.method)
        return httpx2.Response(503, headers={"Retry-After": "0.01"}, json={"error": {"message": "fixture"}})

    async def run():
        async with build_personal_openai(SETTINGS, transport=httpx2.MockTransport(upstream), max_retries=1) as client:
            with pytest.raises(APIConnectionError) as error:
                await client.responses.create(model="gpt-6.2-sol", input="fixture", max_output_tokens=128, store=False)
            assert isinstance(error.value.__cause__, EvaluationBudgetRejected)

    with charge_evaluation(ledger):
        asyncio.run(run())
    report = EvaluationLedger(path, Decimal(".1")).report()
    assert calls == ["POST"]
    assert report["reserved_attempts"] == report["not_metered"] == 1
    assert report["reserved_usd"] == .08128
    with pytest.raises(EvaluationBudgetRejected):
        EvaluationLedger(path, Decimal(".2"))


def test_trial_process_configuration_fails_closed_when_a_task_lacks_the_ledger(monkeypatch):
    monkeypatch.setenv("ADAPTIVE_EVALUATION_REQUIRED", "1")

    def upstream(_request):
        pytest.fail("A paid trial without a ledger must never reach the transport.")

    async def run():
        async with build_personal_openai(SETTINGS, transport=httpx2.MockTransport(upstream)) as client:
            with pytest.raises(APIConnectionError) as error:
                await client.responses.create(
                    model="gpt-6.2-sol", input="fixture", max_output_tokens=128, store=False,
                )
            assert isinstance(error.value.__cause__, EvaluationBudgetRejected)

    asyncio.run(run())


def test_trial_vite_process_has_no_personal_or_ambient_credentials(monkeypatch):
    for name in ("OPENAI_API_KEY", "ADAPTIVE_PERSONAL_OPENAI_API_KEY", "AZURE_OPENAI_API_KEY", "VITE_INJECTED"):
        monkeypatch.setenv(name, "synthetic-marker")
    env = _frontend_environment(18278, 15278, "web-test-token")
    assert "synthetic-marker" not in env.values()
    assert env["BACKEND_PROXY_TARGET"] == "http://127.0.0.1:18278"
    assert env["ADAPTIVE_CORE_WEB_TOKEN"] == "web-test-token"


def test_evaluation_preserves_stream_events_and_meters_reported_usage(tmp_path):
    ledger = EvaluationLedger(tmp_path / "budget.sqlite3", Decimal(".10"))

    class Events(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b'event: response.completed\ndata: {"type":"response.completed","response":'
            yield b'{"usage":{"input_tokens":42,"output_tokens":10,"total_tokens":52}}}\n\n'

    def upstream(_request):
        return httpx2.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Events())

    async def run():
        async with build_personal_openai(SETTINGS, transport=httpx2.MockTransport(upstream)) as client:
            stream = await client.responses.create(
                model="gpt-6.2-sol", input="fixture", max_output_tokens=128, store=False, stream=True,
            )
            async with stream:
                assert [event.type async for event in stream] == ["response.completed"]

    with charge_evaluation(ledger):
        asyncio.run(run())
    report = ledger.report()
    assert report["reserved_attempts"] == report["metered_attempts"] == 1
    assert report["input_tokens_from_metered_attempts"] == 42
    assert report["output_tokens_from_metered_attempts"] == 10
