import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from secrets import token_hex

import httpx
import pytest

from src.resume import openai_ordering as module
from src.resume.openai_ordering import (
    BUDGET_MICROS, BudgetLedger, ENDPOINT, MAX_OUTPUT_TOKENS, MODEL,
    OpenAIOrderingProvider, OrderingNotStarted, OrderingUnavailable, RESERVATION_MICROS,
)
from src.resume.evidence_tailoring import EvidenceSlot, Topic, prepare_ordering, suggest_ordering

SYNTHETIC_KEY = "sk-" + "fixture_key_not_real_" * 2


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    # Unit tests never use the real owner store. ACL tested separately with
    # actual Windows owner/SYSTEM directory in a disposable smoke test.
    if module.os.name == "nt":
        monkeypatch.setattr(module, "_windows_private_acl", lambda path: None)
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    return BudgetLedger.initialize(folder / "ledger.sqlite3", approved=True)


def req():
    return {"request_id": token_hex(16), "target_topics": ["cpp"],
            "facts": [{"id": "f0", "topics": ["python"]},
                      {"id": "f1", "topics": ["cpp"]}]}


def completed(request):
    payload = {"request_id": request["request_id"], "ordered_fact_ids": ["f1", "f0"]}
    return {"status": "completed", "error": None, "service_tier": "default",
            "model": MODEL, "usage": {"input_tokens": 700, "output_tokens": 300,
            "output_tokens_details": {"reasoning_tokens": 250}},
            "output": [{"type": "reasoning", "summary": []},
                       {"type": "message", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(payload)}]}]}


def provider(ledger, handler, *, enabled=True, credential=lambda: SYNTHETIC_KEY):
    def streaming(outgoing):
        response = handler(outgoing)
        if response.is_stream_consumed:
            return httpx.Response(response.status_code, headers=response.headers,
                                  stream=httpx.ByteStream(response.content))
        return response
    return OpenAIOrderingProvider(ledger, enabled=enabled, credential=credential,
                                  transport=httpx.MockTransport(streaming))


def test_closed_schema_and_exact_single_request(ledger):
    request = req()
    calls = []
    def handler(outgoing):
        calls.append(outgoing)
        assert outgoing.method == "POST" and str(outgoing.url) == ENDPOINT
        assert outgoing.headers["Authorization"] == "Bearer " + SYNTHETIC_KEY
        body = json.loads(outgoing.content)
        assert json.loads(body["input"]) == request
        assert body["model"] == MODEL and body["store"] is False
        assert body["service_tier"] == "default" and body["max_output_tokens"] == MAX_OUTPUT_TOKENS
        assert body["reasoning"] == {"effort": "low"}
        assert "tools" not in body and "metadata" not in body
        assert body["text"]["format"]["strict"] is True
        assert body["text"]["format"]["schema"]["additionalProperties"] is False
        return httpx.Response(200, json=completed(request))
    p = provider(ledger, handler)
    assert p.suggest_order(request)["ordered_fact_ids"] == ["f1", "f0"]
    assert len(calls) == 1
    assert ledger.reserved_micros() == RESERVATION_MICROS
    with pytest.raises(OrderingUnavailable, match="already reserved"):
        p.suggest_order(request)
    assert len(calls) == 1


def test_real_core_integration_synthetic(ledger):
    from io import BytesIO
    from docx import Document
    doc = Document()
    doc.add_paragraph("Synthetic Applicant | private@example.invalid")
    doc.add_paragraph("Python fixture evidence")
    doc.add_paragraph("C++ fixture evidence")
    data = BytesIO()
    doc.save(data)
    prepared = prepare_ordering(data.getvalue(), slots=(
        EvidenceSlot(1, (Topic.PYTHON,)), EvidenceSlot(2, (Topic.CPP,))),
        target_topics=(Topic.CPP,))
    def handler(outgoing):
        body = json.loads(outgoing.content)
        assert b"private@example.invalid" not in outgoing.content
        assert b"fixture evidence" not in outgoing.content
        assert prepared.source_digest.encode() not in outgoing.content
        return httpx.Response(200, json=completed(json.loads(body["input"])))
    assert suggest_ordering(prepared, provider(ledger, handler), enabled=True).ids == ("f1", "f0")


@pytest.mark.parametrize("modify", [
    lambda r: r.update({"email": "private@example.invalid"}),
    lambda r: r.update({"request_id": "private@example.invalid"}),
    lambda r: r["target_topics"].append("secret claimant name"),
    lambda r: r["facts"][0].update({"text": "private real history"}),
    lambda r: r["facts"][0].update({"id": "private/name"}),
    lambda r: r["facts"][0]["topics"].append("python"),
    lambda r: r["facts"][0]["topics"].append({"private": "value"}),
])
def test_bad_input_never_reads_key_or_reserves_or_calls(ledger, modify):
    request = req()
    modify(request)
    def forbidden(*args):
        pytest.fail("External request or key read")
    p = provider(ledger, forbidden, credential=forbidden)
    with pytest.raises(OrderingNotStarted):
        p.suggest_order(request)
    assert ledger.reserved_micros() == 0


def test_disabled_and_missing_credential_no_reservation(ledger):
    def forbidden(*args):
        pytest.fail("External request or key read")
    with pytest.raises(PermissionError):
        provider(ledger, forbidden, enabled=False, credential=forbidden).suggest_order(req())
    with pytest.raises(OrderingNotStarted):
        provider(ledger, forbidden, credential=lambda: "wrong").suggest_order(req())
    assert ledger.reserved_micros() == 0


@pytest.mark.parametrize("status", [301, 400, 401, 403, 429, 500, 503])
def test_non_success_no_redirect_retry_or_raw_error(ledger, status):
    calls = []
    def handler(outgoing):
        calls.append(outgoing)
        return httpx.Response(status, headers={"location": "https://wrong.invalid"},
                              content=b"private emergency token or error")
    with pytest.raises(OrderingUnavailable) as exc:
        provider(ledger, handler).suggest_order(req())
    assert "private" not in str(exc.value)
    assert len(calls) == 1 and ledger.reserved_micros() == RESERVATION_MICROS


def test_timeout_retains_reservation_no_retry(ledger):
    calls = []
    def handler(outgoing):
        calls.append(outgoing)
        raise httpx.ReadTimeout("private raw trace", request=outgoing)
    with pytest.raises(OrderingUnavailable) as exc:
        provider(ledger, handler).suggest_order(req())
    assert "raw trace" not in str(exc.value)
    assert not isinstance(exc.value, OrderingNotStarted)
    assert len(calls) == 1 and ledger.reserved_micros() == RESERVATION_MICROS


@pytest.mark.parametrize("mutation", [
    lambda r: r.update({"status": "incomplete"}),
    lambda r: r["output"][1]["content"][0].update({"type": "refusal"}),
    lambda r: r["output"].append({"type": "function_call"}),
    lambda r: r["output"].append(r["output"][1]),
    lambda r: r["output"][1]["content"][0].update({"text": '{"request_id":"wrong","ordered_fact_ids":["f0","f1"]}'}),
    lambda r: r["output"][1]["content"][0].update({"text": '{"request_id":"wrong","request_id":"other","ordered_fact_ids":["f0","f1"]}'}),
    lambda r: r["output"][1]["content"][0].update({"text": "private prose instead of JSON"}),
    lambda r: r["output"][1]["content"][0].update({"text": '{"request_id":"wrong","ordered_fact_ids":["f0","f0"]}'}),
    lambda r: r.pop("usage"),
])
def test_refusals_malformed_or_unexpected_output_never_escaped(ledger, mutation):
    request = req()
    response = completed(request)
    mutation(response)
    calls = []
    def handler(outgoing):
        calls.append(outgoing)
        return httpx.Response(200, json=response)
    with pytest.raises(OrderingUnavailable):
        provider(ledger, handler).suggest_order(request)
    assert ledger.reserved_micros() == RESERVATION_MICROS and len(calls) == 1


@pytest.mark.parametrize("change", [
    lambda r: r.update({"model": "wrong-model"}),
    lambda r: r.update({"service_tier": "priority"}),
    lambda r: r["usage"].update({"input_tokens": 8_001}),
    lambda r: r["usage"].update({"output_tokens": 2_001}),
])
def test_unexpected_cost_blocks_further_requests(ledger, change):
    request = req()
    response = completed(request)
    change(response)
    calls = []
    def handler(outgoing):
        calls.append(outgoing)
        return httpx.Response(200, json=response)
    p = provider(ledger, handler)
    with pytest.raises(OrderingUnavailable, match="blocked"):
        p.suggest_order(request)
    with pytest.raises(OrderingUnavailable, match="blocked"):
        p.suggest_order(req())
    assert len(calls) == 1


def test_malicious_extra_field_and_wrong_permutation(ledger):
    for ids, extra in ((["f0", "f0"], {}), (["f1", "invented claim"], {}),
                        (["f1", "f0"], {"claim": "invented"})):
        request = req()
        response = completed(request)
        response["output"][1]["content"][0]["text"] = json.dumps(
            {"request_id": request["request_id"], "ordered_fact_ids": ids, **extra})
        with pytest.raises(OrderingUnavailable):
            provider(ledger, lambda outgoing: httpx.Response(200, json=response)).suggest_order(request)


def test_response_size_and_encoding_bounded(ledger):
    for response in (httpx.Response(200, content=b"a" * (module.MAX_RESPONSE_BYTES + 1)),
                     httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"gzip"))):
        with pytest.raises(OrderingUnavailable):
            provider(ledger, lambda outgoing: response).suggest_order(req())


def test_ledger_concurrent_process_reservations_never_exceed_limit(ledger):
    def reserve(_):
        try:
            # Separate ledger objects/connections simulate desktop/mobile concurrency.
            BudgetLedger(ledger.path).reserve(token_hex(16))
            return True
        except OrderingUnavailable:
            return False
    with ThreadPoolExecutor(max_workers=8) as executor:
        outcomes = list(executor.map(reserve, range(40)))
    assert sum(outcomes) == BUDGET_MICROS // RESERVATION_MICROS == 34
    assert ledger.reserved_micros() == 34 * RESERVATION_MICROS


def test_no_implicit_recreate_or_reset(ledger):
    with pytest.raises(OrderingUnavailable):
        BudgetLedger.initialize(ledger.path, approved=True)
    missing = ledger.path.with_name("missing.sqlite")
    with pytest.raises(OrderingUnavailable):
        BudgetLedger(missing).reserve(token_hex(16))
    assert not missing.exists()


def test_corrupt_ledger_blocks_before_http(ledger):
    import sqlite3
    with sqlite3.connect(ledger.path) as db:
        db.execute("UPDATE ledger SET marker='wrong'")
    def forbidden(*args):
        pytest.fail("External request")
    with pytest.raises(OrderingUnavailable):
        provider(ledger, forbidden).suggest_order(req())


def test_default_transport_disallows_environment_ca_overrides(ledger, monkeypatch):
    request = req()
    created = []
    def make_transport(**options):
        created.append(options)
        data = json.dumps(completed(request)).encode("utf-8")
        return httpx.MockTransport(lambda outgoing: httpx.Response(
            200, stream=httpx.ByteStream(data)))
    monkeypatch.setattr(module.httpx, "HTTPTransport", make_transport)
    p = OpenAIOrderingProvider(ledger, enabled=True, credential=lambda: SYNTHETIC_KEY)
    assert p.suggest_order(request)["ordered_fact_ids"] == ["f1", "f0"]
    assert created == [{"retries": 0, "verify": True, "trust_env": False}]


def test_missing_key_and_exhausted_budget_are_provably_not_started(ledger):
    def forbidden(*args):
        pytest.fail("HTTP request must not be made")
    def missing():
        raise OrderingUnavailable("Missing credential")
    with pytest.raises(OrderingNotStarted):
        provider(ledger, forbidden, credential=missing).suggest_order(req())
    assert ledger.reserved_micros() == 0
    for _ in range(BUDGET_MICROS // RESERVATION_MICROS):
        ledger.reserve(token_hex(16))
    with pytest.raises(OrderingNotStarted, match="exhausted"):
        provider(ledger, forbidden).suggest_order(req())
    assert ledger.reserved_micros() == 34 * RESERVATION_MICROS


def test_http_error_is_not_a_provable_no_call(ledger):
    with pytest.raises(OrderingUnavailable) as error:
        provider(ledger, lambda outgoing: httpx.Response(401)).suggest_order(req())
    assert not isinstance(error.value, OrderingNotStarted)
    assert ledger.reserved_micros() == RESERVATION_MICROS

@pytest.mark.skipif(module.os.name != "nt", reason="Windows Known Folder metadata only")
def test_windows_budget_path_ignores_injected_environment(monkeypatch):
    # No file access: ask the Windows shell for its canonical folder metadata.
    canonical = module.windows_budget_path()
    monkeypatch.setenv("LOCALAPPDATA", r"Z:\synthetic-override")
    assert module.windows_budget_path() == canonical
    assert canonical.name == "openai-budget.sqlite3"
    assert canonical.parent.name == "AJobApplyPrivate"
