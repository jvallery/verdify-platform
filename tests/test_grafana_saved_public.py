import asyncio
import json
import re
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from verdify_public.grafana_public import CATALOG, BoundedWork, panel_metadata, public_panel, render_parameters

ROOT = Path(__file__).resolve().parents[1]


def test_exactly_approved_catalog_and_source_panels():
    root = ROOT
    assert len(CATALOG) == 20
    assert CATALOG == json.loads((root / "site/quartz/plugins/transformers/grafana-public-shares.json").read_text())
    for uid, row in CATALOG.items():
        source = (
            "grafana/provisioning/dashboards/json/weather.json"
            if uid == "greenhouse-weather"
            else f"grafana/dashboards/{uid}.json"
        )
        dashboard = json.loads((root / source).read_text())
        assert dashboard["uid"] == uid
        assert not dashboard.get("templating", {}).get("list")

        def ids(panels):
            return {p["id"] for p in panels if p.get("type") != "row"} | {
                i for p in panels for i in ids(p.get("panels", []))
            }

        assert set(row["panels"]) == ids(dashboard["panels"])


# Fields that only the internal dashboards show. A public panel shows what the house does, not why it was held.
INTERNAL_FIELDS = re.compile(
    r"solar_alt|solar_az|solar_phase|solar_sunrise|solar_noon|solar_sunset|sunrise_hour|natural_sunset_hour|fn_solar|occupan|occupied|firmware_reason|block_reason|block reason|overrides_active",
    re.IGNORECASE,
)
FOLDED_STATE = "CASE WHEN moisture_assist_state = 'blocked' THEN 'inactive' ELSE moisture_assist_state END"


def _public_panels():
    root = ROOT

    def flat(panels):
        for panel in panels:
            yield panel
            yield from flat(panel.get("panels", []))

    for uid in CATALOG:
        folder = "provisioning/dashboards/json/weather" if uid == "greenhouse-weather" else f"dashboards/{uid}"
        for panel in flat(json.loads((root / f"grafana/{folder}.json").read_text())["panels"]):
            yield uid, panel


def test_public_panels_leave_out_internal_fields():
    seen = 0
    for uid, panel in _public_panels():
        seen += 1
        text = json.dumps(panel)
        assert not INTERNAL_FIELDS.search(text), f"{uid} panel {panel.get('id')} shows an internal field"
        assert "moisture_assist_state" not in text.replace(FOLDED_STATE, ""), f"{uid} panel {panel.get('id')}"
        for target in panel.get("targets", []):
            sql = target.get("rawSql", "")
            if "system_state" in sql:
                assert re.search(r"entity\s*(=|IN\s*\()\s*'", sql), f"{uid} panel {panel.get('id')} reads every entity"
    assert seen > 150


def test_metadata_filters_copy_only_and_native_query_contract_stays_unchanged():
    original = {"dashboard": {"panels": [{"id": 2, "targets": [{"rawSql": "SAVED SQL"}], "gridPos": {}}, {"id": 3}]}}
    filtered = panel_metadata(original, 2)
    assert len(filtered["dashboard"]["panels"]) == 1
    assert filtered["dashboard"]["panels"][0]["targets"] == original["dashboard"]["panels"][0]["targets"]
    assert len(original["dashboard"]["panels"]) == 2
    with pytest.raises(ValueError):
        panel_metadata(original, 999)


def test_referrer_is_only_a_saved_panel_selection_not_an_authentication_claim():
    row = CATALOG["site-climate"]
    token, panel = row["token"], row["panels"][0]
    assert public_panel(token, f"https://graphs.verdify.ai/public-dashboards/{token}?panelId={panel}") == panel
    assert public_panel(token, f"https://evil.example/public-dashboards/{token}?panelId={panel}") is None
    with pytest.raises(ValueError):
        public_panel(token, f"https://graphs.verdify.ai/public-dashboards/{token}?panelId=999999")
    with pytest.raises(ValueError):
        public_panel("unknown", "")


@pytest.mark.parametrize(
    "params", [{"width": "99999"}, {"height": "-1"}, {"from": "now;select"}, {"theme": "https://evil"}]
)
def test_renderer_rejects_unbounded_or_injected_parameters(params):
    with pytest.raises(ValueError):
        render_parameters("site-climate", CATALOG["site-climate"]["panels"][0], params)


def test_renderer_target_is_fixed_and_caller_urls_or_credentials_are_ignored():
    panel = CATALOG["site-climate"]["panels"][0]
    url, options = render_parameters("site-climate", panel, {"url": "http://evil", "renderKey": "bad", "width": "800"})
    assert urlsplit(url).netloc == "graphs.verdify.ai"
    assert parse_qs(urlsplit(url).query)["panelId"] == [str(panel)]
    assert "evil" not in url and "bad" not in url
    assert options["width"] == "800"
    with pytest.raises(ValueError):
        render_parameters("private-dashboard", panel, {})


def test_cancellation_cannot_release_worker_capacity():
    async def run():
        started, release = threading.Event(), threading.Event()

        def work():
            started.set()
            assert release.wait(60)

        bounded = BoundedWork(1)
        task = asyncio.create_task(bounded.run(work))
        assert await asyncio.to_thread(started.wait, 60)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(OverflowError):
            await bounded.run(lambda: None)
        release.set()
        await asyncio.gather(*bounded.pending)
        await asyncio.sleep(0)
        assert not bounded.pending

    asyncio.run(run())


@pytest.mark.parametrize("value", ["now-6M/M", "now/M", "now-1y/y", "now-30d/d", "now+72h"])
def test_saved_calendar_date_math_is_preserved(value):
    panel = CATALOG["site-evidence-economics"]["panels"][0]
    url, _ = render_parameters("site-evidence-economics", panel, {"from": value})
    assert parse_qs(urlsplit(url).query)["from"] == [value]


@pytest.mark.parametrize("value", ["now-6M/M?url=evil", "now/d/../../etc", "now-1y;SELECT"])
def test_calendar_date_math_cannot_carry_paths_or_queries(value):
    with pytest.raises(ValueError):
        render_parameters("site-home", CATALOG["site-home"]["panels"][0], {"from": value})


def test_controller_state_mappings():
    header = (ROOT / "firmware/lib/greenhouse_types.h").read_text()

    def names(array):
        body = header.split(f"{array}[] = {{", 1)[1].split("}", 1)[0]
        return set(re.findall(r'"([A-Z0-9_]+)"', body))

    modes = names("MODE_NAMES")
    # controls.yaml publishes the stage suffix while SEALED_MIST is active.
    stages = {f"SEALED_MIST_{stage}" for stage in names("MIST_NAMES")}
    for dashboard, panel_id in (
        ("dashboards/site-home", 118),
        ("dashboards/site-evidence-operations", 4),
        ("dashboards/site-intelligence-data", 102),
        ("provisioning/dashboards/json/hydroponics", 903),
    ):
        panels = json.loads((ROOT / f"grafana/{dashboard}.json").read_text())["panels"]
        panel = next(p for p in panels if p.get("id") == panel_id)
        sql = panel["targets"][0]["rawSql"]
        rows = re.findall(r"\('([A-Z0-9_]+)', (\d+)\)", sql)
        assert {name for name, _ in rows} == modes | stages, dashboard
        assert len(rows) == len({code for _, code in rows}) == len(modes | stages)
        options = panel["fieldConfig"]["defaults"]["mappings"][0]["options"]
        assert {key: value["text"] for key, value in options.items()} == {
            "-1": "STALE",
            "0": "UNKNOWN",
            **{code: name for name, code in rows},
        }, dashboard


def test_dashboard_links_resolve_and_public_links_stay_public():
    root = ROOT / "grafana"
    dashboards = {}
    for folder in (root / "dashboards", root / "provisioning/dashboards/json"):
        for path in folder.glob("*.json"):
            dashboard = json.loads(path.read_text())
            dashboards[dashboard["uid"]] = dashboard

    shares = {f"/public-dashboards/{row['token']}": uid for uid, row in CATALOG.items()}
    assert dashboards["greenhouse-weather"]["links"]
    for uid, dashboard in dashboards.items():
        for link in dashboard.get("links", []):
            url = urlsplit(link["url"])
            assert url.netloc in ("", "graphs.verdify.ai"), (uid, link)
            if uid in CATALOG or url.path.startswith("/public-dashboards/"):
                assert shares.get(url.path) in dashboards, (uid, link)
            else:
                assert url.path.startswith("/d/") and url.path.split("/")[2] in dashboards, (uid, link)
