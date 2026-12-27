import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from verdify_public.grafana_public import CATALOG

ROOT = Path(__file__).resolve().parents[1] / "grafana"
LEGACY = ROOT / "provisioning/dashboards/json"


def test_dashboard_links_resolve_and_public_links_stay_public():
    dashboards = {}
    for folder in (ROOT / "dashboards", LEGACY):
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


def test_soil_series_check_their_own_sensor_trust():
    dashboard = json.loads((LEGACY / "greenhouse-soil.json").read_text())
    for panel in dashboard["panels"]:
        for target in panel["targets"]:
            sql = target["rawSql"]
            channel = re.search(r"\bsoil_\w+", sql)[0]
            assert f"WHERE (SELECT trusted FROM sensor_registry WHERE sensor_id = 'climate.{channel}')" in sql
