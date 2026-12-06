from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from verdify_schemas import PublicPlannerDelivery, PublicPlannerHealthResponse

_MISSING_MODULE = object()
_MCP_STUB_MODULES = ("mcp", "mcp.server", "mcp.server.fastmcp")
ACTIVE_PLANNER_MODEL_LABEL = "hermes-iris/custom:gpt-6-luna/xhigh"


# #1458, #1910, #1939: the zot custody copy of official upstream hermes-agent v0.23.6
# (amd64 manifest of index 0baca7f8), no derived re-base.
HERMES_IMAGE = (
    "registry.vallery.net/jvallery/mirror-docker-io-nousresearch-hermes-agent"
    "@sha256:1baa7699ef3578af3292b740558f413459adb486b546192367da782877e7d547"
)
# v0.23.3's s6 /init and wrappers refuse UID 1000, so the pod exec's the venv binary.
HERMES_COMMAND = ["/opt/hermes/.venv/bin/hermes"]


def _install_fastmcp_test_stub() -> None:
    """Provide only the registration surface this isolated module test needs.

    The logic CI environment deliberately does not install the MCP runtime, and
    the repository's ``mcp/`` namespace shadows that distribution during test
    collection.  These tests call tool functions directly and monkeypatch all
    I/O, so a deterministic registration stub is the honest dependency boundary.
    """

    class _FastMCP:
        def __init__(self, *_args, **_kwargs) -> None:
            self._registered_tools: list[SimpleNamespace] = []

        def tool(self, *_args, **_kwargs):
            def decorator(func):
                self._registered_tools.append(SimpleNamespace(name=func.__name__))
                return func

            return decorator

        def custom_route(self, *_args, **_kwargs):
            return lambda func: func

        async def list_tools(self):
            return list(self._registered_tools)

        def run(self, *_args, **_kwargs) -> None:
            pass

    fastmcp_module = ModuleType("mcp.server.fastmcp")
    fastmcp_module.FastMCP = _FastMCP
    server_module = ModuleType("mcp.server")
    server_module.__path__ = []
    server_module.fastmcp = fastmcp_module
    mcp_module = ModuleType("mcp")
    mcp_module.__path__ = []
    mcp_module.server = server_module
    sys.modules["mcp"] = mcp_module
    sys.modules["mcp.server"] = server_module
    sys.modules["mcp.server.fastmcp"] = fastmcp_module


@pytest.fixture(scope="module")
def mcp_server():
    prior_modules = {name: sys.modules.get(name, _MISSING_MODULE) for name in _MCP_STUB_MODULES}
    _install_fastmcp_test_stub()
    try:
        path = REPO_ROOT / "mcp" / "server.py"
        spec = importlib.util.spec_from_file_location("verdify_mcp_server_health_test", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        yield module
    finally:
        for name, previous in prior_modules.items():
            if previous is _MISSING_MODULE:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _ReadyConnection:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.closed = False

    async def fetchval(self, sql: str):
        assert sql == "SELECT 1"
        if self.fail:
            raise OSError("temporary DB refusal")
        return 1

    async def close(self):
        self.closed = True


class _RequiredTunableConnection:
    def __init__(self, event_type="SUNRISE") -> None:
        self.event_type = event_type
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.closed = False

    def transaction(self):
        return _Transaction()

    async def fetchrow(self, sql: str, *_args):
        if "FROM plan_delivery_log" in sql:
            return {
                "id": 1,
                "trigger_id": "00000000-0000-0000-0000-000000000001",
                "event_type": self.event_type,
                "event_label": "Morning planning cycle",
                "status": "pending",
                "instance": "local",
            }
        assert "FROM planner_trigger_ledger" in sql
        return {
            "id": 2,
            "trigger_id": "00000000-0000-0000-0000-000000000001",
            "plan_delivery_log_id": 1,
            "event_type": self.event_type,
            "status": "delivered",
            "expected_action": "set_plan",
        }

    async def fetchval(self, sql: str, *args):
        if "INSERT INTO setpoint_plan" in sql:
            raise AssertionError(f"setpoint write reached after wrong action: {sql}")
        self.executed.append((sql, args))
        return 1 if "UPDATE plan_delivery_log" in sql else 2

    async def execute(self, sql: str, *args):
        self.executed.append((sql, args))

    async def close(self):
        self.closed = True


class _RequiredAckConnection:
    def __init__(self, event_type: str = "SUNSET") -> None:
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.closed = False
        self.event_type = event_type

    def transaction(self):
        return _Transaction()

    async def fetchrow(self, sql: str, *_args):
        if "FROM plan_delivery_log" in sql:
            return {
                "id": 1,
                "trigger_id": "00000000-0000-0000-0000-000000000001",
                "event_type": self.event_type,
                "event_label": f"{self.event_type.title()} planning cycle",
                "instance": "local",
                "status": "pending",
            }
        if "FROM planner_trigger_ledger" in sql:
            return {
                "id": 2,
                "trigger_id": "00000000-0000-0000-0000-000000000001",
                "plan_delivery_log_id": 1,
                "event_type": self.event_type,
                "status": "delivered",
                "expected_action": "set_plan",
            }
        assert "UPDATE plan_delivery_log" in sql
        return {
            "id": 1,
            "event_type": self.event_type,
            "instance": "local",
            "delivered_at": datetime.now(UTC),
            "status": "neutral_fallback",
        }

    async def fetchval(self, sql: str, *args):
        self.executed.append((sql, args))
        return 1 if "UPDATE plan_delivery_log" in sql else 2

    async def close(self):
        self.closed = True


class _AttemptConnection:
    def __init__(self, delivery: dict, ledger: dict | None) -> None:
        self.delivery = delivery
        self.ledger = ledger
        self.queries: list[str] = []

    async def fetchrow(self, sql: str, *_args):
        self.queries.append(sql)
        if "FROM plan_delivery_log" in sql:
            return self.delivery
        assert "FROM planner_trigger_ledger" in sql
        return self.ledger


def _trigger_payload() -> dict:
    now = datetime.now(UTC)
    return {
        "id": 1,
        "event_type": "SUNRISE",
        "event_label": "Morning planning cycle",
        "instance": "local",
        "expected_at": now - timedelta(minutes=10),
        "due_at": now + timedelta(minutes=20),
        "delivered_at": now - timedelta(minutes=9),
        "resolved_at": now - timedelta(minutes=5),
        "status": "plan_written",
        "expected_action": "set_plan",
        "trigger_id": "00000000-0000-0000-0000-000000000000",
        "resulting_plan_id": "iris-test",
    }


def test_public_planner_health_schema_includes_status_surface_fields():
    now = datetime.now(UTC)
    trigger = _trigger_payload()
    delivery = {
        "id": 1,
        "event_type": "FORECAST_DEVIATION",
        "event_label": "weather miss",
        "delivered_at": now,
        "status": "acked",
        "instance": "local",
        "session_key": "hermes:iris:main:trigger:00000000-0000-0000-0000-000000000000",
        "wake_mode": "now",
        "gateway_status": 202,
        "hermes_run_id": "run_test",
        "trigger_id": "00000000-0000-0000-0000-000000000000",
        "resulting_plan_id": None,
        "plan_written_at": None,
        "planner_gateway": "hermes-iris",
        "planner_model_label": ACTIVE_PLANNER_MODEL_LABEL,
    }

    response = PublicPlannerHealthResponse.model_validate(
        {
            "generated_at": now,
            "overall_status": "ok",
            "missed_expected_count": 0,
            "overdue_delivered_count": 0,
            "required_failure_count": 0,
            "recent_expected_count": 1,
            "resolved_count": 1,
            "latest_required": [trigger],
            "last_expected_trigger": trigger,
            "last_delivered_trigger": trigger,
            "last_resolved_trigger": trigger,
            "pending_by_sla_age": {
                "within_sla": 2,
                "overdue_lt_15m": 0,
                "overdue_15m_1h": 0,
                "overdue_gt_1h": 0,
            },
            "current_session_key": "hermes:iris:main:trigger:00000000-0000-0000-0000-000000000000",
            "current_model_label": ACTIVE_PLANNER_MODEL_LABEL,
            "current_hermes_run_id": "run_test",
            "active_plan_range_violation_count": 0,
            "recent_deliveries": [delivery],
            "recent_triggers": [trigger],
        }
    )

    assert response.last_expected_trigger is not None
    assert response.last_delivered_trigger is not None
    assert response.last_resolved_trigger is not None
    assert response.pending_by_sla_age["within_sla"] == 2
    assert response.current_model_label == ACTIVE_PLANNER_MODEL_LABEL
    assert response.recent_deliveries[0].planner_gateway == "hermes-iris"
    assert response.active_plan_range_violation_count == 0


def test_public_planner_delivery_schema_proves_gateway_model_session():
    delivery = PublicPlannerDelivery.model_validate(
        {
            "id": 1,
            "event_type": "MANUAL",
            "delivered_at": datetime.now(UTC),
            "status": "acked",
            "session_key": "hermes:iris:main:trigger:00000000-0000-0000-0000-000000000000",
            "hermes_run_id": "run_test",
            "planner_gateway": "hermes-iris",
            "planner_model_label": ACTIVE_PLANNER_MODEL_LABEL,
        }
    )

    assert delivery.session_key is not None
    assert delivery.hermes_run_id == "run_test"
    assert delivery.planner_model_label == ACTIVE_PLANNER_MODEL_LABEL


def test_public_planner_health_endpoint_queries_i_p1_1_sources():
    api_source = Path("api/main.py").read_text()
    endpoint = api_source[api_source.index("async def public_planner_health") :]

    for expected in (
        "last_expected_trigger",
        "last_delivered_trigger",
        "last_resolved_trigger",
        "pending_by_sla_age",
        "current_session_key",
        "current_model_label",
        "current_hermes_run_id",
        "active_plan_range_violation_count",
        "recent_deliveries",
        "plan_delivery_log",
        "session_key",
    ):
        assert expected in endpoint
    # #1734 C-7: no plan applies, so the endpoint no longer reads setpoint_plan to judge active plan values.
    assert "setpoint_plan" not in endpoint.split("\n@app.", 1)[0]
    assert "planner_gateway" in api_source
    assert "planner_model_label" in api_source
    assert f'"{ACTIVE_PLANNER_MODEL_LABEL}"' in api_source


def _hermes_config_documents() -> tuple[dict, dict, str]:
    manifest = yaml.safe_load((REPO_ROOT / "deploy/k8s/components/hermes-iris/hermes-config.yaml").read_text())
    profile = yaml.safe_load(manifest["data"]["config.yaml"])
    readiness_source = manifest["data"]["tool-readiness.py"]
    return manifest, profile, readiness_source


def test_hermes_profile_pins_openai_gpt_6_luna_xhigh_at_the_runtime_key():
    _manifest, embedded, _readiness_source = _hermes_config_documents()
    canonical = yaml.safe_load((REPO_ROOT / "hermes/iris/config.yaml").read_text())

    assert (
        embedded["model"]
        == canonical["model"]
        == {
            "default": "gpt-6-luna",
            "provider": "custom",
            "base_url": "https://api.openai.com/v1",
        }
    )
    assert "reasoning_effort" not in embedded["model"]
    assert "reasoning_effort" not in canonical["model"]
    assert embedded["agent"]["reasoning_effort"] == canonical["agent"]["reasoning_effort"] == "xhigh"

    # The embedded k3s profile must remain structurally equivalent as parsed,
    # except for the intentionally environment-specific MCP endpoint.
    normalized = json.loads(json.dumps(embedded))
    normalized["mcp_servers"]["verdify_greenhouse"]["url"] = canonical["mcp_servers"]["verdify_greenhouse"]["url"]
    assert normalized == canonical


def test_planner_audit_metadata_and_readme_match_live_hermes_profile():
    """Keep secondary planner truth aligned without rewriting dated evidence."""
    _manifest, profile, _readiness_source = _hermes_config_documents()
    expected_audit = {
        "provider": profile["model"]["provider"],
        "model": profile["model"]["default"],
        "base_url": profile["model"]["base_url"],
        "reasoning_effort": profile["agent"]["reasoning_effort"],
        "purpose": "Audit metadata for the live Hermes Iris profile. Runtime source: hermes/iris/config.yaml.",
    }
    ai_config = yaml.safe_load((REPO_ROOT / "config/ai.yaml").read_text())
    vision_copy = yaml.safe_load((REPO_ROOT / "deploy/k8s/vision/src/ai.yaml").read_text())
    assert ai_config["models"]["planner"] == expected_audit
    assert vision_copy == ai_config

    # Model truth is the source-owned runtime profile, audit copies, README and
    # public API label. Installed prompt/playbook text is separately source-bound;
    # changing a model must not force an ingestor or inventory payload rollout.
    readme = (REPO_ROOT / "README.md").read_text()
    assert "GPT-6 Luna / xhigh" in readme
    assert "GPT-5.6 Luna" not in readme


def test_api_public_planner_model_label_is_declarative_and_matches_active_profile():
    _manifest, profile, _readiness_source = _hermes_config_documents()
    expected = (
        f"hermes-iris/{profile['model']['provider']}:"
        f"{profile['model']['default']}/{profile['agent']['reasoning_effort']}"
    )
    assert expected == ACTIVE_PLANNER_MODEL_LABEL

    api_source = (REPO_ROOT / "api/main.py").read_text()
    assert f'"VERDIFY_PLANNER_MODEL_LABEL", "{ACTIVE_PLANNER_MODEL_LABEL}"' in api_source

    api_documents = yaml.safe_load_all((REPO_ROOT / "deploy/k8s/base/api-deployment.yaml").read_text())
    api_deployment = next(document for document in api_documents if document.get("kind") == "Deployment")
    api_container = api_deployment["spec"]["template"]["spec"]["containers"][0]
    env_by_name = {item["name"]: item.get("value") for item in api_container["env"]}
    assert env_by_name["VERDIFY_PLANNER_MODEL_LABEL"] == ACTIVE_PLANNER_MODEL_LABEL


def test_argocd_sync_waves_gate_mcp_then_hermes_then_ingestor_without_pod_template_churn():
    sources = {
        "mcp": REPO_ROOT / "deploy/k8s/base/mcp-deployment.yaml",
        "hermes": REPO_ROOT / "deploy/k8s/components/hermes-iris/hermes-iris.yaml",
        "ingestor": REPO_ROOT / "deploy/k8s/base/ingestor-deployment.yaml",
    }
    deployments = {
        name: next(
            document for document in yaml.safe_load_all(path.read_text()) if document.get("kind") == "Deployment"
        )
        for name, path in sources.items()
    }
    annotation = "argocd.argoproj.io/sync-wave"
    waves = {name: int(deployment["metadata"]["annotations"][annotation]) for name, deployment in deployments.items()}

    assert waves == {"mcp": 10, "hermes": 20, "ingestor": 30}
    assert waves["mcp"] < waves["hermes"] < waves["ingestor"]
    for deployment in deployments.values():
        assert annotation not in deployment["spec"]["template"]["metadata"].get("annotations", {})


def test_hermes_profile_revision_rolls_and_reseeds_on_config_change():
    manifest, _profile, _readiness_source = _hermes_config_documents()
    expected_profile = hashlib.sha256(manifest["data"]["config.yaml"].encode()).hexdigest()[:12]
    workloads = yaml.safe_load_all((REPO_ROOT / "deploy/k8s/components/hermes-iris/hermes-iris.yaml").read_text())
    workload = next(document for document in workloads if document.get("kind") == "Deployment")

    assert (
        workload["spec"]["template"]["metadata"]["annotations"]["verdify.io/hermes-profile-revision"]
        == expected_profile
    )
    init_by_name = {item["name"]: item for item in workload["spec"]["template"]["spec"]["initContainers"]}
    assert init_by_name["seed-config"]["command"] == [
        "sh",
        "-c",
        "python3 /etc/verdify/iris-inventory/seed-inventory.py && "
        "cp -f /etc/verdify/hermes-config/config.yaml /opt/data/config.yaml && "
        "echo 'seeded /opt/data/config.yaml from verdify-hermes-iris-config'",
    ]


def test_openai_rollback_removes_cortex_only_runtime_patch_machinery():
    manifest, _profile, _readiness_source = _hermes_config_documents()
    assert "hermes-compressor-oob-patch.py" not in manifest["data"]
    assert "hermes-request-estimator-oob-patch.py" not in manifest["data"]

    documents = yaml.safe_load_all((REPO_ROOT / "deploy/k8s/components/hermes-iris/hermes-iris.yaml").read_text())
    deployment = next(document for document in documents if document.get("kind") == "Deployment")
    pod_spec = deployment["spec"]["template"]["spec"]
    init_names = {item["name"] for item in pod_spec["initContainers"]}
    assert init_names == {"seed-config"}
    assert {volume["name"] for volume in pod_spec["volumes"]}.isdisjoint({"hermes-runtime-patch", "hermes-agent-patch"})
    main = pod_spec["containers"][0]
    assert {mount["name"] for mount in main["volumeMounts"]}.isdisjoint({"hermes-runtime-patch", "hermes-agent-patch"})
    env_names = {item["name"] for item in main["env"]}
    assert "HERMES_STREAM_STALE_TIMEOUT" not in env_names


def _readiness_required_tools(source: str) -> set[str]:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "REQUIRED" for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            return set(value)
    raise AssertionError("Hermes readiness REQUIRED set is missing")


def _hermes_probe_namespace(source: str) -> dict[str, object]:
    namespace = {"__name__": "hermes_probe_test"}
    exec(compile(source, "tool-readiness.py", "exec"), namespace)  # noqa: S102
    return namespace


def _hermes_mcp_log(stamp: str, message: str, level: str = "INFO", logger: str = "tools.mcp_tool") -> str:
    return f"{stamp} {level} {logger}: {message}\n"


def test_hermes_readiness_covers_the_exact_configured_mcp_allowlist(mcp_server):
    _manifest, profile, readiness_source = _hermes_config_documents()
    configured = set(profile["mcp_servers"]["verdify_greenhouse"]["tools"]["include"])

    assert _readiness_required_tools(readiness_source) == configured
    assert mcp_server.HERMES_REQUIRED_TOOLS == configured
    assert "review_write" in configured
    assert not {"set_plan", "set_tunable", "acknowledge_trigger", "plan_evaluate", "set_setting"} & configured


def test_hermes_readiness_parses_exact_tool_names_not_substrings():
    manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    configured_tool_names = namespace["configured_tool_names"]
    config_text = manifest["data"]["config.yaml"]
    without_lessons = config_text.replace("        - lessons\n", "")

    configured = configured_tool_names(without_lessons)

    assert "lessons_search" in configured
    assert "lessons" not in configured


def test_hermes_client_state_ignores_persistent_prestart_history(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 11:59:00,000",
            "MCP server 'verdify_greenhouse' failed after 5 reconnection attempts, giving up: old",
            "WARNING",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
        )
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "connected"
    assert state["fatal"] is False
    assert state["signal_source"] == "full_discovery_log"


@pytest.mark.parametrize("logger", ["tools.mcp_tool", "tools.mcp.client"])
def test_hermes_client_state_reads_the_mcp_client_logger_of_either_pinned_release(tmp_path, logger):
    """v0.23.5 logs the MCP client as tools.mcp_tool; v0.23.6 moved it to tools.mcp.client (#1939)."""
    _manifest, _profile, source = _hermes_config_documents()
    client_state = _hermes_probe_namespace(source)["hermes_client_state"]
    started_at = datetime(2026, 12, 6, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-12-06 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 28 tool(s): climate",
            logger=logger,
        )
    )

    state = client_state([str(log_path)], started_at)

    assert (state["state"], state["fatal"], state["signal_source"]) == ("connected", False, "full_discovery_log")


def test_hermes_persisted_state_does_not_inherit_immediate_prior_process_disconnect(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    first_started_at = datetime(2026, 7, 10, 11, 59, tzinfo=UTC).timestamp()
    replacement_started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    state_path = tmp_path / "probe-state.json"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 11:59:59,500",
            "MCP server 'verdify_greenhouse' connection lost (attempt 4/5), reconnecting in 60s: old process",
            "WARNING",
        )
    )

    first = client_state([str(log_path)], first_started_at, state_path=state_path)
    log_path.replace(tmp_path / "agent.log.1")
    log_path.write_text("")
    replacement = client_state([str(log_path)], replacement_started_at, state_path=state_path)

    assert first["state"] == "disconnected"
    assert replacement["state"] == "unknown"
    assert replacement["process_started_at"] == replacement_started_at
    assert replacement["unacknowledged_disconnect_since"] is None


def test_hermes_silent_background_reconnect_stays_latched_across_log_rotation(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    state_path = tmp_path / "probe-state.json"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:01:00,000",
            "MCP server 'verdify_greenhouse' connection lost (attempt 1/5), reconnecting in 1s: reset",
            "WARNING",
        )
    )
    disconnected = client_state([str(log_path)], started_at, state_path=state_path)

    # Exact pinned upstream behavior: _run_http() can reconnect successfully,
    # but emits no new full-discovery/registered line. Rotate away the first
    # negative marker and leave only later retry chatter in the active log.
    log_path.replace(tmp_path / "agent.log.1")
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:02:00,000",
            "MCP server 'verdify_greenhouse' connection lost (attempt 4/5), reconnecting in 8s: reset",
            "WARNING",
        )
    )
    after_rotation = client_state([str(log_path)], started_at, state_path=state_path)
    (tmp_path / "agent.log.1").unlink()
    log_path.write_text("")
    after_original_marker_is_gone = client_state([str(log_path)], started_at, state_path=state_path)

    expected_since = datetime(2026, 7, 10, 12, 1, tzinfo=UTC).timestamp()
    for state in (disconnected, after_rotation, after_original_marker_is_gone):
        assert state["state"] == "disconnected"
        assert state["fatal"] is False
        assert state["unacknowledged_disconnect_since"] == expected_since
    assert after_rotation["last_event_at"] == datetime(2026, 7, 10, 12, 2, tzinfo=UTC).timestamp()
    assert state_path.stat().st_mode & 0o777 == 0o600


def test_hermes_real_full_rediscovery_marker_acknowledges_latched_disconnect(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    state_path = tmp_path / "probe-state.json"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:01:00,000",
            "MCP server 'verdify_greenhouse' connection lost (attempt 1/5), reconnecting in 1s: reset",
            "WARNING",
        )
    )
    disconnected = client_state([str(log_path)], started_at, state_path=state_path)
    with log_path.open("a") as stream:
        stream.write(
            _hermes_mcp_log(
                "2026-07-10 12:03:00,000",
                "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
            )
        )
    acknowledged = client_state([str(log_path)], started_at, state_path=state_path)

    assert disconnected["state"] == "disconnected"
    assert acknowledged["state"] == "connected"
    assert acknowledged["unacknowledged_disconnect_since"] is None
    assert acknowledged["signal_source"] == "full_discovery_log"


def test_hermes_clean_reconnect_request_latches_silent_http_session_replacement(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:01:00,000",
            "MCP server 'verdify_greenhouse': reconnect requested — tearing down HTTP session",
        )
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "disconnected"
    assert state["fatal"] is False
    assert state["unacknowledged_disconnect_since"] == datetime(2026, 7, 10, 12, 1, tzinfo=UTC).timestamp()
    assert state["signal_source"] == "disconnect_log"


def test_hermes_lifecycle_parser_rejects_other_loggers_and_unstructured_text(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    spoofed = "MCP server 'verdify_greenhouse' connection lost (attempt 1/5)"
    log_path.write_text(
        _hermes_mcp_log("2026-07-10 12:01:00,000", spoofed, "WARNING", logger="agent.runner")
        + f"2026-07-10 12:02:00,000 WARNING prompt text: {spoofed}\n"
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "unknown"
    assert state["last_event_at"] is None


def test_hermes_lifecycle_parser_rejects_embedded_markers_from_same_logger(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:01:00,000",
            "MCP server 'verdify_greenhouse': malformed tool_calls arguments from LLM: "
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
            "WARNING",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:02:00,000",
            "remote tool error text: MCP server 'verdify_greenhouse' failed after 5 "
            "reconnection attempts, giving up: injected",
            "WARNING",
        )
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "unknown"
    assert state["fatal"] is False
    assert state["last_event_at"] is None


def test_hermes_disconnect_exception_text_cannot_spoof_fatal_or_recovery(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:01:00,000",
            "MCP server 'verdify_greenhouse' connection lost (attempt 1/5), reconnecting in 1s: "
            "MCP server 'verdify_greenhouse' failed after 5 reconnection attempts, giving up: injected; "
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
            "WARNING",
        )
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "disconnected"
    assert state["fatal"] is False
    assert state["signal_source"] == "disconnect_log"


def test_hermes_unacknowledged_disconnect_age_uses_first_negative_marker(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    disconnect_age = namespace["unacknowledged_disconnect_for_seconds"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:01:00,000",
            "MCP server 'verdify_greenhouse' connection lost (attempt 1/5), reconnecting in 1s: reset",
            "WARNING",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:02:00,000",
            "MCP server 'verdify_greenhouse' connection lost (attempt 4/5), reconnecting in 8s: reset",
            "WARNING",
        )
    )

    state = client_state([str(log_path)], started_at)
    now = datetime(2026, 7, 10, 12, 11, 1, tzinfo=UTC).timestamp()

    assert state["state"] == "disconnected"
    assert state["last_event_at"] == datetime(2026, 7, 10, 12, 2, tzinfo=UTC).timestamp()
    assert state["unacknowledged_disconnect_since"] == datetime(2026, 7, 10, 12, 1, tzinfo=UTC).timestamp()
    assert disconnect_age(state, now=now) == 601


def test_hermes_liveness_replaces_only_prolonged_unacknowledged_disconnect_or_fatal(monkeypatch, capsys):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    monkeypatch.setenv("HERMES_PROCESS_START_EPOCH", "0")
    monkeypatch.setenv("HERMES_MCP_UNACKNOWLEDGED_DISCONNECT_RESTART_SECONDS", "600")
    namespace["time"] = SimpleNamespace(time=lambda: 1_000.0)
    mcp_checks = []
    mcp_ready = {"value": True}

    def mcp_server_ready(timeout=4):
        mcp_checks.append(timeout)
        return mcp_ready["value"], [], None if mcp_ready["value"] else "URLError"

    namespace["mcp_server_ready"] = mcp_server_ready

    client = {
        "state": "disconnected",
        "fatal": False,
        "last_event_at": 500.0,
        "unacknowledged_disconnect_since": 401.0,
    }
    namespace["hermes_client_state"] = lambda *_args, **_kwargs: client
    assert namespace["main"](["--mode", "liveness"]) == 0
    recent = json.loads(capsys.readouterr().out)
    assert recent["alive"] is True
    assert recent["restart_reason"] is None
    # A recent disconnect never reaches MCP from the liveness probe.
    assert mcp_checks == []

    client["unacknowledged_disconnect_since"] = 400.0
    assert namespace["main"](["--mode", "liveness"]) == 1
    stale = json.loads(capsys.readouterr().out)
    assert stale["alive"] is False
    assert stale["unacknowledged_disconnect_for_seconds"] == 600
    assert stale["restart_reason"] == "mcp_client_unacknowledged_disconnect_timeout"
    assert stale["mcp_server_ready_for_restart"] is True
    assert mcp_checks == [3]

    # #1740: while MCP is still away a restart would only park a fresh client, so the process stays.
    mcp_ready["value"] = False
    assert namespace["main"](["--mode", "liveness"]) == 0
    waiting = json.loads(capsys.readouterr().out)
    assert waiting["alive"] is True
    assert waiting["restart_reason"] is None
    assert waiting["mcp_server_ready_for_restart"] is False
    mcp_ready["value"] = True

    client.update({"state": "unknown", "unacknowledged_disconnect_since": None})
    assert namespace["main"](["--mode", "liveness"]) == 0
    unknown = json.loads(capsys.readouterr().out)
    assert unknown["alive"] is True

    client.update({"state": "fatal", "fatal": True})
    assert namespace["main"](["--mode", "liveness"]) == 1
    fatal = json.loads(capsys.readouterr().out)
    assert fatal["restart_reason"] == "fatal_reconnect_exhaustion"


@pytest.mark.parametrize(
    ("configured", "expected_error"),
    [
        (None, None),
        ("not-a-number", "not_numeric"),
        ("nan", "outside_60_86400_seconds"),
        ("-1", "outside_60_86400_seconds"),
        ("59", "outside_60_86400_seconds"),
        ("86401", "outside_60_86400_seconds"),
    ],
)
def test_hermes_unacknowledged_disconnect_timeout_is_opt_in_and_invalid_values_fail_open(
    configured, expected_error, monkeypatch, capsys
):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    monkeypatch.setenv("HERMES_PROCESS_START_EPOCH", "0")
    if configured is None:
        monkeypatch.delenv("HERMES_MCP_UNACKNOWLEDGED_DISCONNECT_RESTART_SECONDS", raising=False)
    else:
        monkeypatch.setenv("HERMES_MCP_UNACKNOWLEDGED_DISCONNECT_RESTART_SECONDS", configured)
    namespace["time"] = SimpleNamespace(time=lambda: 10_000.0)
    namespace["hermes_client_state"] = lambda *_args, **_kwargs: {
        "state": "disconnected",
        "fatal": False,
        "last_event_at": 100.0,
        "unacknowledged_disconnect_since": 100.0,
    }

    assert namespace["main"](["--mode", "liveness"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["alive"] is True
    assert payload["unacknowledged_disconnect_restart_seconds"] is None
    assert payload["timeout_config_error"] == expected_error
    assert payload["restart_reason"] is None


def test_hermes_client_state_fatal_reconnect_exhaustion(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    client_state = namespace["hermes_client_state"]
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path = tmp_path / "errors.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 12:00:01,000",
            "MCP server 'verdify_greenhouse' (HTTP): registered 23 tool(s): climate",
        )
        + _hermes_mcp_log(
            "2026-07-10 12:02:00,000",
            "MCP server 'verdify_greenhouse' failed after 5 reconnection attempts, giving up: reset",
            "WARNING",
        )
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "fatal"
    assert state["fatal"] is True


V0236_RECONNECT_LINES = [
    (
        "MCP server 'verdify_greenhouse' keepalive failed, triggering reconnect (state: connected → degraded): "
        "ReadTimeout: timed out"
    ),
    "MCP server 'verdify_greenhouse': reconnect requested — tearing down HTTP session",
    "MCP server 'verdify_greenhouse' connection lost (attempt 1/5), reconnecting in 1s: reset",
]
V0236_PARK_LINES = [
    (
        "MCP server 'verdify_greenhouse' failed after 5 reconnection attempts, parking; will self-probe after 300s, "
        "backing off to 1h, until it recovers (state: degraded → parked): ConnectError: All connection attempts failed"
    ),
    (
        "MCP server 'verdify_greenhouse': 5 consecutive reconnects without a healthy session (rapid-drop budget "
        "exhausted), parking; will self-probe after 300s, backing off to 1h, until it recovers "
        "(state: degraded → parked)"
    ),
    (
        "MCP server 'verdify_greenhouse' failed initial connection after 3 attempts, parking until a reconnect is "
        "requested (state: connecting → parked): ConnectError: All connection attempts failed"
    ),
    (
        "MCP server 'verdify_greenhouse' hit a permanent error, parking without retries; will self-probe after 300s, "
        "backing off to 1h (state: connected → parked): McpError: gone"
    ),
]
V0236_REVIVED = (
    "MCP server 'verdify_greenhouse': revived — session healthy again after parking (state: parked → connected)"
)


@pytest.mark.parametrize("message", V0236_PARK_LINES)
def test_hermes_v0236_park_latches_a_non_fatal_disconnect(tmp_path, message):
    """#1740: v0.23.6 parks instead of giving up and logs its retries at DEBUG. On 2026-12-06 a park at 10:19:10Z
    left the probe at "connected" and the pod Ready from MCP's return at 10:24:41Z until the client revived at
    10:37:10Z with its tools deregistered in between."""
    _manifest, _profile, source = _hermes_config_documents()
    client_state = _hermes_probe_namespace(source)["hermes_client_state"]
    started_at = datetime(2026, 12, 6, 9, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-12-06 09:00:37,402",
            "MCP server 'verdify_greenhouse' (HTTP): registered 28 tool(s): climate",
            logger="tools.mcp.client",
        )
        + _hermes_mcp_log("2026-12-06 10:19:10,104", message, "WARNING", logger="tools.mcp.client")
    )

    state = client_state([str(log_path)], started_at)

    assert (state["state"], state["fatal"], state["signal_source"]) == ("disconnected", False, "disconnect_log")
    assert state["unacknowledged_disconnect_since"] == datetime(2026, 12, 6, 10, 19, 10, 104000, tzinfo=UTC).timestamp()


def test_hermes_v0236_keepalive_failure_or_teardown_alone_does_not_latch(tmp_path):
    """#1740 review: v0.23.6 reconnects silently inside its retry budget, so only a park may latch. A keepalive
    failure followed by a silent reconnect must not restart a healthy planner."""
    _manifest, _profile, source = _hermes_config_documents()
    client_state = _hermes_probe_namespace(source)["hermes_client_state"]
    started_at = datetime(2026, 12, 6, 9, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    lines = _hermes_mcp_log(
        "2026-12-06 09:00:37,402",
        "MCP server 'verdify_greenhouse' (HTTP): registered 28 tool(s): climate",
        logger="tools.mcp.client",
    )
    for second, message in enumerate(V0236_RECONNECT_LINES, start=10):
        lines += _hermes_mcp_log(f"2026-12-06 10:00:{second},000", message, "WARNING", logger="tools.mcp.client")
    log_path.write_text(lines)

    state = client_state([str(log_path)], started_at)

    assert (state["state"], state["fatal"], state["signal_source"]) == ("connected", False, "full_discovery_log")
    assert state["unacknowledged_disconnect_since"] is None


def test_hermes_v0236_revival_acknowledges_the_park(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    client_state = _hermes_probe_namespace(source)["hermes_client_state"]
    started_at = datetime(2026, 12, 6, 9, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    state_path = tmp_path / "probe-state.json"
    log_path.write_text(
        _hermes_mcp_log(
            "2026-12-06 09:00:37,402",
            "MCP server 'verdify_greenhouse' (HTTP): registered 28 tool(s): climate",
            logger="tools.mcp.client",
        )
        + _hermes_mcp_log("2026-12-06 10:19:10,104", V0236_PARK_LINES[0], "WARNING", logger="tools.mcp.client")
    )
    parked = client_state([str(log_path)], started_at, state_path=state_path)
    with log_path.open("a") as stream:
        stream.write(_hermes_mcp_log("2026-12-06 10:37:10,618", V0236_REVIVED, "WARNING", logger="tools.mcp.client"))
    revived = client_state([str(log_path)], started_at, state_path=state_path)

    assert parked["state"] == "disconnected"
    assert (revived["state"], revived["fatal"], revived["signal_source"]) == ("connected", False, "revived_log")
    assert revived["unacknowledged_disconnect_since"] is None


def test_hermes_revival_text_inside_another_line_does_not_acknowledge(tmp_path):
    _manifest, _profile, source = _hermes_config_documents()
    client_state = _hermes_probe_namespace(source)["hermes_client_state"]
    started_at = datetime(2026, 12, 6, 9, tzinfo=UTC).timestamp()
    log_path = tmp_path / "agent.log"
    log_path.write_text(
        _hermes_mcp_log("2026-12-06 10:19:10,104", V0236_PARK_LINES[1], "WARNING", logger="tools.mcp.client")
        + _hermes_mcp_log(
            "2026-12-06 10:20:00,000",
            "MCP server 'verdify_greenhouse': malformed tool_calls arguments from LLM: " + V0236_REVIVED,
            "WARNING",
            logger="tools.mcp.client",
        )
        + _hermes_mcp_log("2026-12-06 10:21:00,000", V0236_REVIVED, "WARNING", logger="agent.runner")
    )

    state = client_state([str(log_path)], started_at)

    assert state["state"] == "disconnected"
    assert state["signal_source"] == "disconnect_log"


def test_hermes_readiness_main_fails_closed_across_client_server_and_config_matrix(monkeypatch, capsys):
    manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    config_text = manifest["data"]["config.yaml"]
    missing_config = config_text.replace("        - lessons\n", "")
    unexpected_config = config_text.replace(
        "        - lessons\n",
        "        - lessons\n        - unexpected_tool\n",
    )
    monkeypatch.setenv("HERMES_PROCESS_START_EPOCH", "0")

    cases = [
        ("connected", False, (True, [], None), config_text, True),
        ("unknown", False, (True, [], None), config_text, False),
        ("disconnected", False, (True, [], None), config_text, False),
        ("fatal", True, (True, [], None), config_text, False),
        ("connected", False, (False, [], "TimeoutError"), config_text, False),
        ("connected", False, (False, ["set_plan"], None), config_text, False),
        ("connected", False, (True, [], None), missing_config, False),
        ("connected", False, (True, [], None), unexpected_config, False),
    ]
    for state, fatal, server_result, configured, expected_ready in cases:
        namespace["hermes_client_state"] = lambda *_args, _state=state, _fatal=fatal, **_kwargs: {
            "state": _state,
            "fatal": _fatal,
            "last_event_at": 1.0,
            "unacknowledged_disconnect_since": 1.0 if _state in {"disconnected", "fatal"} else None,
        }
        namespace["mcp_server_ready"] = lambda _result=server_result: _result
        namespace["open"] = lambda *_args, _configured=configured, **_kwargs: io.StringIO(_configured)

        return_code = namespace["main"](["--mode", "readiness"])
        payload = json.loads(capsys.readouterr().out)

        assert return_code == (0 if expected_ready else 1)
        assert payload["ready"] is expected_ready


def test_hermes_mcp_server_ready_checks_http_status_payload_and_required_tools(monkeypatch):
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)

    class Response(io.StringIO):
        def __init__(self, payload, status=200):
            super().__init__(json.dumps(payload))
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    # The first required tool an older MCP image must still serve leads the list.
    required = sorted(namespace["REQUIRED"], key=lambda name: (name in namespace["PLAN_OPTIONAL"], name))
    monkeypatch.setattr(
        namespace["urllib"].request,
        "urlopen",
        lambda *_args, **_kwargs: Response({"ready": True, "required_tools": required}),
    )
    assert namespace["mcp_server_ready"]() == (True, [], None)

    monkeypatch.setattr(
        namespace["urllib"].request,
        "urlopen",
        lambda *_args, **_kwargs: Response({"ready": True, "required_tools": required[1:]}),
    )
    ready, missing, error = namespace["mcp_server_ready"]()
    assert ready is False
    assert missing == [required[0]]
    assert error is None

    monkeypatch.setattr(
        namespace["urllib"].request,
        "urlopen",
        lambda *_args, **_kwargs: Response({"ready": True, "required_tools": required}, status=503),
    )
    assert namespace["mcp_server_ready"]()[0] is False

    def timeout(*_args, **_kwargs):
        raise TimeoutError("bounded test timeout")

    monkeypatch.setattr(namespace["urllib"].request, "urlopen", timeout)
    assert namespace["mcp_server_ready"]() == (False, [], "TimeoutError")


def test_an_mcp_image_from_before_the_irrigation_and_settings_tools_does_not_block_hermes(monkeypatch):
    """VD-58, VD-60, VD-61: the config moves at any sync and the image at its promotion, and Iris ends every trigger
    without them."""
    _manifest, _profile, source = _hermes_config_documents()
    namespace = _hermes_probe_namespace(source)
    optional = namespace["PLAN_OPTIONAL"]
    assert optional == {
        "activity",
        "irrigation_clear_fault",
        "irrigation_history",
        "irrigation_line_set",
        "irrigation_run",
        "irrigation_schedule",
        "irrigation_schedule_set",
        "irrigation_status",
        "irrigation_stop",
        "review_write",
        "settings",
    }
    assert optional <= namespace["REQUIRED"]

    def serves(tools):
        body = json.dumps({"ready": True, "required_tools": sorted(tools)})

        class Response(io.StringIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.close()

        monkeypatch.setattr(namespace["urllib"].request, "urlopen", lambda *_a, **_k: Response(body))

    before = namespace["REQUIRED"] - optional
    serves(before)
    assert namespace["mcp_server_ready"]() == (True, [], None)
    serves(before - {"scorecard"})
    assert namespace["mcp_server_ready"]() == (False, ["scorecard"], None)


@pytest.fixture
def ready_mcp_url():
    """A local stand-in for MCP's /readyz that reports every required tool."""
    import http.server
    import threading

    _manifest, _profile, source = _hermes_config_documents()
    body = json.dumps({"ready": True, "required_tools": sorted(_readiness_required_tools(source))}).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server interface
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/readyz"
    finally:
        server.shutdown()
        server.server_close()


def test_actual_python3_liveness_probe_replaces_unacknowledged_disconnect_or_fatal(tmp_path, ready_mcp_url):
    manifest, _profile, source = _hermes_config_documents()
    probe_path = tmp_path / "tool-readiness.py"
    log_path = tmp_path / "agent.log"
    probe_path.write_text(source)
    started_at = datetime(2026, 7, 10, 12, tzinfo=UTC).timestamp()
    log_path.write_text(
        _hermes_mcp_log(
            "2026-07-10 11:59:00,000",
            "MCP server 'verdify_greenhouse' failed after 5 reconnection attempts, giving up: old",
            "WARNING",
        )
    )
    env = {
        **os.environ,
        "HERMES_PROCESS_START_EPOCH": str(started_at),
        "HERMES_CLIENT_LOG_PATHS": str(log_path),
        "HERMES_MCP_PROBE_STATE_PATH": str(tmp_path / "probe-state.json"),
        "HERMES_MCP_UNACKNOWLEDGED_DISCONNECT_RESTART_SECONDS": "600",
        "HERMES_MCP_READINESS_URL": ready_mcp_url,
    }
    live = subprocess.run(
        ["python3", str(probe_path), "--mode", "liveness"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    with log_path.open("a") as stream:
        stream.write(
            _hermes_mcp_log(
                "2026-07-10 12:01:00,000",
                "MCP server 'verdify_greenhouse' connection lost (attempt 1/5), reconnecting in 1s: reset",
                "WARNING",
            )
        )
    disconnected = subprocess.run(
        ["python3", str(probe_path), "--mode", "liveness"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    with log_path.open("a") as stream:
        stream.write(
            _hermes_mcp_log(
                "2026-07-10 12:02:00,000",
                "MCP server 'verdify_greenhouse' failed after 5 reconnection attempts, giving up: reset",
                "WARNING",
            )
        )
    fatal = subprocess.run(
        ["python3", str(probe_path), "--mode", "liveness"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    container = manifest  # retain the rendered ConfigMap document for the assertion below
    workloads = yaml.safe_load_all((REPO_ROOT / "deploy/k8s/components/hermes-iris/hermes-iris.yaml").read_text())
    workload = next(document for document in workloads if document.get("kind") == "Deployment")
    probes = workload["spec"]["template"]["spec"]["containers"][0]

    assert live.returncode == 0
    assert disconnected.returncode == 1
    assert json.loads(disconnected.stdout)["restart_reason"] == ("mcp_client_unacknowledged_disconnect_timeout")
    assert fatal.returncode == 1
    assert json.loads(fatal.stdout)["client"]["fatal"] is True
    assert container["data"]["tool-readiness.py"] == source
    assert probes["readinessProbe"]["exec"]["command"][0] == "python3"
    assert probes["livenessProbe"]["exec"]["command"][-1] == "liveness"
    assert probes["livenessProbe"]["failureThreshold"] == 2
    env_by_name = {item["name"]: item["value"] for item in probes["env"]}
    assert env_by_name["HERMES_MCP_UNACKNOWLEDGED_DISCONNECT_RESTART_SECONDS"] == "120"
    assert workload["spec"]["replicas"] == 1
    assert workload["spec"]["strategy"]["type"] == "Recreate"
    expected_digest = HERMES_IMAGE
    assert probes["image"] == expected_digest
    init_by_name = {item["name"]: item for item in workload["spec"]["template"]["spec"]["initContainers"]}
    assert init_by_name["seed-config"]["image"] == expected_digest


def test_rendered_prod_hermes_supervision_preserves_singleton_exact_pin_and_both_probes():
    rendered = subprocess.run(
        ["kustomize", "build", "deploy/k8s/overlays/prod"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    resources = [resource for resource in yaml.safe_load_all(rendered) if isinstance(resource, dict)]
    workload = next(
        resource
        for resource in resources
        if resource.get("kind") == "Deployment" and resource.get("metadata", {}).get("name") == "verdify-hermes-iris"
    )
    pvc_by_name = {
        resource["metadata"]["name"]: resource
        for resource in resources
        if resource.get("kind") == "PersistentVolumeClaim"
    }
    container = workload["spec"]["template"]["spec"]["containers"][0]
    env_by_name = {item["name"]: item.get("value") for item in container["env"]}
    init_by_name = {item["name"]: item for item in workload["spec"]["template"]["spec"]["initContainers"]}
    volume_by_name = {item["name"]: item for item in workload["spec"]["template"]["spec"]["volumes"]}
    mount_by_name = {item["name"]: item for item in container["volumeMounts"]}
    expected_digest = HERMES_IMAGE
    readiness = container["readinessProbe"]
    liveness = container["livenessProbe"]

    assert workload["spec"]["replicas"] == 1
    assert workload["spec"]["strategy"]["type"] == "Recreate"
    assert container["image"] == expected_digest
    assert init_by_name["seed-config"]["image"] == expected_digest
    assert container["command"] == HERMES_COMMAND
    assert container["args"] == ["gateway", "run"]
    assert env_by_name["HOME"] == "/opt/data"
    assert readiness == {
        "exec": {"command": ["python3", "/etc/verdify/hermes-config/tool-readiness.py", "--mode", "readiness"]},
        "failureThreshold": 1,
        "initialDelaySeconds": 15,
        "periodSeconds": 10,
        "timeoutSeconds": 5,
    }
    assert liveness == {
        "exec": {"command": ["python3", "/etc/verdify/hermes-config/tool-readiness.py", "--mode", "liveness"]},
        "failureThreshold": 2,
        "periodSeconds": 15,
        "timeoutSeconds": 5,
    }
    # #1997 (STD-HA-06): a startupProbe, not a liveness delay, covers the start.
    assert container["startupProbe"] == {
        "exec": {"command": ["python3", "/etc/verdify/hermes-config/tool-readiness.py", "--mode", "liveness"]},
        "failureThreshold": 18,
        "periodSeconds": 10,
        "timeoutSeconds": 5,
    }
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert volume_by_name["tmp"]["emptyDir"] == {}
    assert volume_by_name["data"]["persistentVolumeClaim"]["claimName"] == (
        "verdify-hermes-iris-data-portable-20260801"
    )
    portable_pvc = pvc_by_name["verdify-hermes-iris-data-portable-20260801"]
    assert portable_pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == "Prune=false,Delete=false"
    assert portable_pvc["spec"] == {
        "accessModes": ["ReadWriteOnce"],
        "resources": {"requests": {"storage": "5Gi"}},
        "storageClassName": "longhorn-v1-rebuildable-rwo",
        "volumeMode": "Filesystem",
        "volumeName": "pvc-6b6b2f30-c414-4325-a803-87b19010851f",
    }
    assert portable_pvc["metadata"]["labels"]["storage.vallery.net/policy"] == "rebuildable-replicated-r2"
    assert "verdify-hermes-iris-data" not in pvc_by_name
    assert mount_by_name["tmp"]["mountPath"] == "/tmp"  # noqa: S108 - asserted ephemeral emptyDir mount
    assert env_by_name["HERMES_MCP_UNACKNOWLEDGED_DISCONNECT_RESTART_SECONDS"] == "120"
    assert env_by_name["HERMES_MCP_PROBE_STATE_PATH"] == (
        "/tmp/verdify-hermes-mcp-probe-state.json"  # noqa: S108 - non-secret per-process probe state
    )


def test_prod_source_cannot_recreate_retired_hermes_claim():
    rendered = subprocess.run(
        ["kustomize", "build", "deploy/k8s/overlays/prod"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    resources = [resource for resource in yaml.safe_load_all(rendered) if isinstance(resource, dict)]
    pvc_names = {
        resource["metadata"]["name"] for resource in resources if resource.get("kind") == "PersistentVolumeClaim"
    }
    assert "verdify-hermes-iris-data-portable-20260801" in pvc_names
    assert "verdify-hermes-iris-data" not in pvc_names

    # The Application's storage ignores are tested where the Application is declared (jvallery/estate-platform).


def _schema_max_length(schema: dict[str, object]) -> int:
    if "maxLength" in schema:
        return int(schema["maxLength"])
    for branch in schema.get("anyOf", []):
        if "maxLength" in branch:
            return int(branch["maxLength"])
    raise AssertionError(f"schema does not advertise maxLength: {schema}")


@pytest.mark.asyncio
async def test_mcp_readiness_fails_closed_when_a_required_tool_is_missing(mcp_server, monkeypatch):
    missing = "review_write"
    available = mcp_server.HERMES_REQUIRED_TOOLS - {missing}
    connection = _ReadyConnection()

    async def list_tools():
        return [SimpleNamespace(name=name) for name in available]

    async def db():
        return connection

    monkeypatch.setenv("VERDIFY_MCP_AUTH_MODE", "off")
    monkeypatch.setattr(mcp_server.mcp, "list_tools_unfiltered", list_tools)
    monkeypatch.setattr(mcp_server, "_db", db)
    response = await mcp_server.mcp_ready(None)
    payload = json.loads(response.body)

    assert response.status_code == 503
    assert payload["ready"] is False
    assert payload["missing_tools"] == [missing]
    assert connection.closed is True


@pytest.mark.asyncio
async def test_mcp_readiness_recovers_after_prolonged_db_refusal(mcp_server, monkeypatch):
    attempts = iter([True, True, True, False])

    async def list_tools():
        return [SimpleNamespace(name=name) for name in mcp_server.HERMES_REQUIRED_TOOLS]

    async def db():
        return _ReadyConnection(fail=next(attempts))

    monkeypatch.setenv("VERDIFY_MCP_AUTH_MODE", "off")
    monkeypatch.setattr(mcp_server.mcp, "list_tools_unfiltered", list_tools)
    monkeypatch.setattr(mcp_server, "_db", db)
    responses = [await mcp_server.mcp_ready(None) for _ in range(4)]

    assert [response.status_code for response in responses] == [503, 503, 503, 200]
    assert json.loads(responses[-1].body)["ready"] is True


@pytest.mark.asyncio
async def test_mcp_db_connections_enforce_server_side_query_budget(mcp_server, monkeypatch):
    captured: dict[str, object] = {}
    connection = object()

    async def connect(dsn, **kwargs):
        captured["dsn"] = dsn
        captured.update(kwargs)
        return connection

    monkeypatch.setattr(mcp_server.asyncpg, "connect", connect)
    result = await mcp_server._db()

    assert result is connection
    assert captured["dsn"] == mcp_server.DB_DSN
    assert captured["server_settings"] == {
        "application_name": "verdify-mcp",
        "statement_timeout": f"{mcp_server.MCP_DB_STATEMENT_TIMEOUT_MS}ms",
    }
    assert mcp_server.MCP_DB_STATEMENT_TIMEOUT_MS == 15000
