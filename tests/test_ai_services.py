"""Only synthetic data and offline provider replies."""

from concurrent.futures import ThreadPoolExecutor
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from afq import ai_transport as net, ai_service as svc, jobs, model_events
from afq.api import app

KEY = "fixture-credential-never-display"
ADVICE = json.dumps(
    dict(
        finding="No failure",
        hypothesis="Check backlog",
        verification="Compare two intervals",
    )
)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    for name in ("AFQ_DB_HOST", "AFQ_OPENAI_ENABLED", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AFQ_AI_MASTER", "ac" * 32)
    monkeypatch.setenv("AFQ_DEV_MODE", "0")
    monkeypatch.setenv("AFQ_TOKEN", "r" * 32)
    monkeypatch.setenv("AFQ_VIEWER_TOKEN", "v" * 32)
    monkeypatch.setenv("AFQ_RISK_TOKEN", "s" * 32)
    jobs.migrate()
    monkeypatch.setattr(net, "call", lambda *args: pytest.fail("No real HTTP"))
    return TestClient(app, headers={"Authorization": "Bearer " + "r" * 32})


def post(client, action, rev=1, code=200, **kw):
    response = client.post(
        "/api/v1/ai/" + action, json=dict(provider="OpenAI", revision=rev, **kw)
    )
    assert KEY not in response.text
    assert response.status_code == code, response.text
    return response.json()


def settings(**kw):
    return dict(
        dict(
            day=1,
            month=5,
            single=0.1,
            input_rate=1,
            cached_rate=0.5,
            output_rate=2,
            model="gpt-fixture",
            grants=["training"],
            retention=True,
            events=True,
        ),
        **kw,
    )


def setup(client, monkeypatch, **kw):
    post(client, "save", 0, key=KEY, settings=settings(**kw))

    def fake(p, k, path, body=None):
        assert p == "OpenAI" and k == KEY
        if body is None:
            assert path == "/models"
            return {"data": [{"id": "gpt-fixture"}]}
        assert path == "/responses" and body["store"] is False and KEY not in str(body)
        assert set(json.loads(body["input"].split("\n")[-1])) == {
            "center",
            "running",
            "waiting",
            "failed",
        }
        return dict(
            status="completed",
            output=[
                dict(type="message", content=[dict(type="output_text", text=ADVICE)])
            ],
            usage=dict(input_tokens=100, output_tokens=20),
        )

    monkeypatch.setattr(net, "call", fake)
    assert post(client, "connect")["state"] == "CONNECTED"


def test_configuration_and_event_worker(client, monkeypatch):
    setup(client, monkeypatch)
    assert not model_events._config()[0]
    post(client, "enable", confirm=True, code=409)
    post(client, "probe", code=422)
    assert post(client, "probe", confirm=True)["cost"] == 140
    post(client, "enable", confirm=True)
    cfg = model_events._config()[0]
    assert svc.event_key(cfg) == KEY
    post(client, "diagnose", 2, confirm=True, purpose="data", code=403)
    assert (
        post(client, "diagnose", 2, confirm=True, purpose="training")["state"]
        == "COMPLETED"
    )
    result = client.get("/api/v1/ai")
    assert KEY not in result.text
    info = result.json()
    assert info["success"] == 1 and info["services"][0]["usage"]["day"] == 280
    uid = info["findings"][0]["id"]
    post(client, "review", request_id=uid, verdict="accept")
    post(client, "review", request_id=uid, verdict="reject", code=409)
    with jobs.connect() as db:
        assert model_events._ledger(db, model_events.utc())["day"] == 280
        assert KEY not in svc.row(db, "OpenAI")["credential"]
    post(client, "save", 1, settings=settings(), code=409)
    client.headers["Authorization"] = "Bearer " + "s" * 32
    post(client, "pause", 2)
    assert not svc.event_key(cfg)
    client.headers["Authorization"] = "Bearer " + "r" * 32
    post(client, "delete", 3, confirm=True)
    assert not client.get("/api/v1/ai").json()["services"][0]["credential"]


def test_access_and_no_secret_echo(client, monkeypatch):
    client.headers["Authorization"] = "Bearer " + "v" * 32
    post(client, "save", 0, key=KEY, settings=settings(), code=403)
    assert client.get("/api/v1/ai").status_code == 200
    client.headers["Authorization"] = "Bearer " + "r" * 32
    post(
        client,
        "save",
        0,
        key=KEY,
        settings=settings(endpoint="https://example.com"),
        code=422,
    )
    monkeypatch.delenv("AFQ_AI_MASTER")
    post(client, "save", 0, key=KEY, settings=settings(), code=409)


def test_uncertain_charge_held(client, monkeypatch):
    setup(client, monkeypatch, day=0.01024, single=0.01024)

    def timeout(*a):
        raise httpx.ReadTimeout(KEY)

    monkeypatch.setattr(net, "call", timeout)
    assert post(client, "probe", confirm=True)["state"] == "TIMEOUT"
    post(client, "connect", code=200)
    u = client.get("/api/v1/ai").json()["services"][0]["usage"]
    assert u["held"] == 10240 and u["day"] == 10240


def test_atomic_cap(client, monkeypatch):
    setup(client, monkeypatch, daily_calls=1)

    def probe(_):
        return client.post(
            "/api/v1/ai/probe", json=dict(provider="OpenAI", revision=1, confirm=True)
        ).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(probe, range(2))) == [200, 409]


@pytest.mark.parametrize(
    "p,d",
    [
        (
            "DeepSeek",
            dict(
                choices=[{"message": {"content": ADVICE}}],
                usage=dict(prompt_tokens=10, completion_tokens=5),
            ),
        ),
        (
            "Gemini",
            dict(
                candidates=[{"content": {"parts": [{"text": ADVICE}]}}],
                usageMetadata=dict(promptTokenCount=10, totalTokenCount=15),
            ),
        ),
        (
            "Claude",
            dict(
                content=[{"type": "text", "text": ADVICE}],
                usage=dict(input_tokens=10, output_tokens=5),
            ),
        ),
        (
            "Ollama",
            dict(message={"content": ADVICE}, prompt_eval_count=10, eval_count=5),
        ),
    ],
)
def test_other_adapters(p, d):
    assert net.usage(p, d) == (10, 0, 5)
    assert net.extract(p, d) == json.loads(ADVICE)
    assert net.payload(p, svc.Settings(model="test"), {})[0].startswith("/")


def test_autonomous_anomaly_requires_opt_in_and_never_replays(client, monkeypatch):
    from afq import ai_research, runtime_control

    setup(client, monkeypatch, automatic=True)
    post(client, "probe", confirm=True)
    post(client, "enable", confirm=True)
    monkeypatch.setattr(runtime_control, "allowed", lambda *a: True)
    center = dict(key="training", failed=False, waiting=0, running=1, permitted=True)
    monkeypatch.setattr(runtime_control, "overview", lambda db: {"centers": [center]})
    assert ai_research.cycle() is None
    center["waiting"] = 3
    assert ai_research.cycle()["state"] == "COMPLETED"
    assert ai_research.cycle() is None
    post(client, "pause", 2)
    assert ai_research.cycle() is None


def test_global_disable_and_key_rotation(client, monkeypatch):
    setup(client, monkeypatch)
    post(client, "probe", confirm=True)
    post(client, "enable", confirm=True)
    before = model_events._config()[0]
    post(client, "save", 2, key="other-secret-example", settings=settings())
    assert not svc.event_key(before)
    assert not model_events._config()[0]
    post(client, "probe", 3, confirm=True, code=409)
    monkeypatch.setenv("AFQ_AI_MASTER", "bb" * 32)
    post(client, "connect", 3, code=409)


def test_event_grant_suspended_on_failed_recheck(client, monkeypatch):
    setup(client, monkeypatch)
    post(client, "probe", confirm=True)
    post(client, "enable", confirm=True)
    cfg = model_events._config()[0]
    monkeypatch.setattr(net, "models", lambda *args: [])
    assert post(client, "connect", 2)["state"] == "EMPTY"
    assert not model_events._config()[0]
    assert not svc.event_key(cfg)
