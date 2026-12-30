from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from conftest import rendered_objects

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "deploy/k8s/components/grafana"
BOARD = "0123456789abcdef" * 2


def _documents(name: str) -> list[dict]:
    return [
        document
        for document in yaml.safe_load_all((COMPONENT / name).read_text(encoding="utf-8"))
        if isinstance(document, dict)
    ]


def test_public_render_path_uses_cache_without_becoming_a_second_grafana_front_door():
    ingress = _documents("graphs-ingressroute.yaml")[0]
    routes = ingress["spec"]["routes"]

    assert len(routes) == 3
    metadata, render, dashboard = routes
    assert metadata["match"] == (
        "Host(`graphs.verdify.ai`) && Method(`GET`) && PathRegexp(`^/api/public/dashboards/[a-f0-9]{32}$`)"
    )
    assert metadata["priority"] == 200
    assert metadata["services"] == [{"name": "verdify-api", "port": 8080}]
    assert render["match"] == "Host(`graphs.verdify.ai`) && PathPrefix(`/render/`)"
    assert render["priority"] == 100
    assert render["services"] == [
        {
            "name": "verdify-grafana-render-cache",
            "port": 8080,
            "sticky": {
                "cookie": {
                    "name": "verdify_render_cache",
                    "httpOnly": True,
                    "secure": True,
                    "sameSite": "Lax",
                    "path": "/render/",
                    "maxAge": 300,
                }
            },
        }
    ]
    assert dashboard["match"] == "Host(`graphs.verdify.ai`) && !PathPrefix(`/metrics`) && !PathPrefix(`/swagger`)"
    # Written out: Traefik ranks a rule without a priority by its length, and /render/ must win over this one.
    assert dashboard["priority"] < render["priority"]
    assert dashboard["services"] == [{"name": "verdify-grafana", "port": 3000}]

    config = (COMPONENT / "nginx-render-cache.conf").read_text(encoding="utf-8")
    assert "location /render/" in config
    assert "location / {\n        return 404;" in config
    assert "proxy_pass http://verdify-api:8080;" in config
    # The renderer is reached only through the loopback limit server.
    assert config.count("proxy_pass http://verdify-api:8080;") == 1


@pytest.mark.parametrize(
    ("method", "path", "service"),
    [
        ("GET", f"/public-dashboards/{BOARD}", "verdify-grafana"),
        ("GET", f"/api/public/dashboards/{BOARD}", "verdify-api"),
        ("POST", f"/api/public/dashboards/{BOARD}/panels/30/query", "verdify-grafana"),
        ("GET", "/d-solo/site-home/home", "verdify-grafana"),
        ("GET", "/public/build/app.js", "verdify-grafana"),
        ("GET", "/render/d-solo/site-home/home", "verdify-grafana-render-cache"),
        ("GET", "/login", "verdify-grafana"),
        ("GET", "/metrics", None),
        ("GET", "/metrics/plugins/any", None),
        ("GET", "/swagger", None),
        ("GET", "/swagger-ui", None),
    ],
)
def test_the_chart_host_serves_what_the_site_embeds(method, path, service):
    """The Service of the highest rule that matches; None is the 404 of a path that no rule lists."""
    matchers = {
        "Host": lambda value: value == "graphs.verdify.ai",
        "Method": lambda value: value == method,
        "PathPrefix": path.startswith,
        "PathRegexp": lambda value: re.search(value, path) is not None,
    }
    matching = [
        route
        for route in _documents("graphs-ingressroute.yaml")[0]["spec"]["routes"]
        if all(
            matchers[name](value) != bool(negated)
            for negated, name, value in re.findall(r"(!?)(\w+)\(`([^`]+)`\)", route["match"])
        )
    ]
    highest = max(matching, key=lambda route: route["priority"], default=None)
    assert (highest and highest["services"][0]["name"]) == service


def test_api_chart_path_cannot_bypass_cache():
    """Every public way to a chart picture, on both listeners, ends at the shared cache."""
    sources = [
        COMPONENT / "graphs-ingressroute.yaml",
        ROOT / "deploy/k8s/overlays/prod/traefik/verdify-traefik-routes.yaml",
    ]
    hosts = {"api.verdify.ai": [], "graphs.verdify.ai": []}
    for source in sources:
        for document in yaml.safe_load_all(source.read_text(encoding="utf-8")):
            if not document or document["kind"] != "IngressRoute":
                continue
            for route in document["spec"]["routes"]:
                for host, services in hosts.items():
                    if f"Host(`{host}`)" in route["match"] and "`/render/" in route["match"]:
                        services.append((document["spec"]["entryPoints"], route["services"][0]["name"]))
    assert hosts["api.verdify.ai"] == []
    assert sorted(hosts["graphs.verdify.ai"]) == [
        (["verdify-tunnel"], "verdify-grafana-render-cache"),
        (["verdify-web"], "verdify-grafana-render-cache"),
    ]


def _known_pictures() -> re.Pattern:
    config = (COMPONENT / "nginx-render-cache.conf").read_text(encoding="utf-8")
    (pattern,) = re.findall(r'^    "~(.+)" 1;$', config, re.MULTILINE)
    return re.compile(pattern)


def test_the_cache_knows_every_picture_that_the_site_asks_for():
    """The ranges and heights of the pages, in the sizes that the site's transformer and browser script make of them."""
    known = _known_pictures()
    script = (ROOT / "site/quartz/components/GrafanaEmbeds.tsx").read_text(encoding="utf-8")
    widths = {int(width) for width in re.findall(r"bucket = (\d+);", script)}
    assumed = {int(a): int(b) for a, b in re.findall(r"bucket === (\d+) \? (\d+)", script)}
    (last,) = widths - assumed.keys()
    assumed[last] = int(re.search(r"\? \d+ : (\d+);", script)[1])
    assert len(assumed) == 4
    seen = 0
    for page in (ROOT / "deploy/k8s/lab-content/pages").glob("**/*.md"):
        for frame in re.findall(r"<iframe[^>]*graphs\.verdify\.ai/d-solo/[^>]*>", page.read_text(encoding="utf-8")):
            seen += 1
            query = dict(re.findall(r"[?&](?:amp;)?(\w+)=([^&\"]+)", frame))
            height = int(re.search(r'height="(\d+)"', frame)[1])
            sizes = {(min(1600, max(640, height * 4)), height)}
            sizes |= {(width, max(160, int(height * width / css + 0.5))) for width, css in assumed.items()}
            for theme in ("light", "dark"):
                for width, tall in sizes:
                    asked = f"{query['panelId']} {query['from']} {query['to']} {theme} {width}x{tall}"
                    assert known.search(asked), f"{page.name}: {asked}"
    assert seen >= 10


def test_render_cache_coalesces_cold_renders_without_unbounded_server_stale():
    config = (COMPONENT / "nginx-render-cache.conf").read_text(encoding="utf-8")

    for contract in (
        "max_size=200m",
        "inactive=24h",
        "proxy_cache_lock on;",
        "proxy_cache_lock_age 65s;",
        'proxy_cache_key "$scheme$proxy_host$uri?$args";',
        "proxy_cache_valid 200 5m;",
        'Cache-Control "public, max-age=60, stale-while-revalidate=300"',
        "X-Cache-Status $upstream_cache_status",
        'proxy_set_header Authorization "";',
        'proxy_set_header Cookie "";',
        "proxy_hide_header Set-Cookie;",
    ):
        assert contract in config

    assert 'Cache-Control "public, max-age=60, stale-while-revalidate=300" always' not in config
    assert "proxy_cache_use_stale" not in config
    assert "proxy_cache_background_update" not in config


def _server_blocks(config: str) -> list[str]:
    return ["server {" + block for block in config.split("server {")[1:]]


def test_render_cache_limits_uncached_renders_with_429():
    config = (COMPONENT / "nginx-render-cache.conf").read_text(encoding="utf-8")
    public, limiter = _server_blocks(config)

    assert "limit_req_zone all zone=render_misses:1m rate=60r/m;" in config
    assert "limit_req_zone $http_x_render_client zone=render_visitor:1m rate=20r/m;" in config
    assert "limit_conn_zone $http_x_render_client zone=render_visitor_open:1m;" in config

    # Public server: cache first; only misses go to the limiter, which receives
    # its key from this server and never from the caller.
    assert "listen 8080;" in public
    assert "limit_req " not in public
    assert "proxy_cache render_cache;" in public
    assert "proxy_cache_valid 200 5m;" in public
    assert "proxy_pass http://127.0.0.1:8081;" in public
    assert "proxy_no_cache $upstream_http_x_render_limited;" in public
    assert "proxy_pass http://verdify-api:8080;" not in public

    # Limiter: loopback only, rejects excess with 429 before the API is called.
    assert "listen 127.0.0.1:8081;" in limiter
    assert "listen 8081" not in limiter
    assert "limit_req zone=render_visitor burst=10 nodelay;" in limiter
    assert "limit_req zone=render_misses burst=30 nodelay;" in limiter
    assert "limit_conn render_visitor_open 3;" in limiter
    assert "limit_conn_status 429;" in limiter
    assert "limit_req_status 429;" in limiter
    assert "error_page 429 = @render_limited;" in limiter
    assert "proxy_intercept_errors" not in limiter  # the API's own 429 passes through
    assert "proxy_pass http://verdify-api:8080;" in limiter
    assert 'proxy_set_header X-Render-Client "";' in limiter
    refusal = limiter.split("location @render_limited {", 1)[1].split("}", 1)[0]
    assert "add_header Retry-After 2 always;" in refusal
    assert "add_header X-Render-Limited 1 always;" in refusal
    assert "return 429" in refusal
    assert "proxy_pass" not in refusal


def test_the_visitor_key_comes_only_from_the_tunnel_listener():
    # On the general listener any caller can send any header, Cf-Connecting-Ip
    # included, so that route strips it and the cache applies the shared limit only.
    config = (COMPONENT / "nginx-render-cache.conf").read_text(encoding="utf-8")
    public, _ = _server_blocks(config)
    keys = [line.strip() for line in public.splitlines() if "proxy_set_header X-Render-Client" in line]
    assert keys == ["proxy_set_header X-Render-Client $render_visitor;"]
    assert "map $http_cf_connecting_ip $render_visitor {" in config

    routes_file = ROOT / "deploy/k8s/overlays/prod/traefik/verdify-traefik-routes.yaml"
    documents = {
        document["metadata"]["name"]: document
        for document in yaml.safe_load_all(routes_file.read_text(encoding="utf-8"))
        if document
    }
    stripped = documents["verdify-strip-client-headers"]["spec"]["headers"]["customRequestHeaders"]
    assert stripped["Cf-Connecting-Ip"] == ""
    ordinary = _documents("graphs-ingressroute.yaml")[0]["spec"]
    tunnel = documents["verdify-t2-graphs-tunnel"]["spec"]
    for spec, entry_point, strips in ((ordinary, "verdify-web", True), (tunnel, "verdify-tunnel", False)):
        assert spec["entryPoints"] == [entry_point]
        (render,) = [route for route in spec["routes"] if "`/render/`" in route["match"]]
        assert ({"name": "verdify-strip-client-headers"} in render["middlewares"]) is strips


def test_render_cache_runtime_is_pinned_unprivileged_and_credential_free():
    documents = _documents("grafana-render-cache.yaml")
    deployment = next(document for document in documents if document["kind"] == "Deployment")
    disruption_budget = next(document for document in documents if document["kind"] == "PodDisruptionBudget")
    service = next(document for document in documents if document["kind"] == "Service")
    policy = next(document for document in documents if document["kind"] == "NetworkPolicy")
    pod = deployment["spec"]["template"]["spec"]
    container = pod["containers"][0]

    assert deployment["spec"]["replicas"] == 2
    assert pod["nodeSelector"] == {"agentfleet.vallery.net/control-plane": "false"}
    assert pod["topologySpreadConstraints"][0]["topologyKey"] == "kubernetes.io/hostname"
    assert pod["topologySpreadConstraints"][0]["minDomains"] == 2
    assert pod["topologySpreadConstraints"][0]["whenUnsatisfiable"] == "DoNotSchedule"
    assert pod["topologySpreadConstraints"][0]["nodeTaintsPolicy"] == "Honor"
    assert pod["automountServiceAccountToken"] is False
    assert disruption_budget["spec"]["maxUnavailable"] == 1
    assert disruption_budget["spec"]["unhealthyPodEvictionPolicy"] == "AlwaysAllow"
    assert "minAvailable" not in disruption_budget["spec"]
    assert container["image"].startswith(
        "registry.vallery.net/jvallery/mirror-docker-io-library-nginx:1.30.9-alpine-slim-f8c02640176d@sha256:"
    )
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert "env" not in container and "envFrom" not in container
    assert service["spec"]["ports"] == [{"name": "http", "port": 8080, "targetPort": "http"}]
    assert service["spec"]["sessionAffinity"] == "ClientIP"
    assert service["spec"]["sessionAffinityConfig"] == {"clientIP": {"timeoutSeconds": 600}}
    assert policy["spec"]["ingress"][0]["from"][0]["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/component": "edge-traefik"
    }

    kustomization = yaml.safe_load((COMPONENT / "kustomization.yaml").read_text(encoding="utf-8"))
    assert "grafana-render-cache.yaml" in kustomization["resources"]
    assert kustomization["configMapGenerator"] == [
        {
            "name": "verdify-grafana-render-cache-config",
            "files": ["default.conf=nginx-render-cache.conf"],
        }
    ]


def test_the_renderer_has_a_core_for_each_picture_of_one_visitor():
    """In the production render, where a patch sets the limits: with one core, pictures drawn together time out."""
    deployment = next(
        document
        for document in rendered_objects()
        if document["kind"] == "Deployment" and document["metadata"]["name"] == "verdify-grafana"
    )
    (renderer,) = [c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "renderer"]
    config = (COMPONENT / "nginx-render-cache.conf").read_text(encoding="utf-8")
    together = int(re.search(r"limit_conn render_visitor_open (\d+);", config)[1])
    assert int(renderer["resources"]["limits"]["cpu"]) >= together


def test_grafana_service_never_selects_band_curve_maintenance_jobs():
    grafana_documents = _documents("grafana.yaml")
    deployment = next(document for document in grafana_documents if document["kind"] == "Deployment")
    service = next(document for document in grafana_documents if document["kind"] == "Service")
    database_policy = next(
        document
        for document in grafana_documents
        if document["kind"] == "NetworkPolicy" and document["metadata"]["name"] == "allow-db-from-grafana"
    )
    refresh = _documents("band-curve-refresh-cronjob.yaml")[0]

    service_selector = service["spec"]["selector"]
    grafana_labels = deployment["spec"]["template"]["metadata"]["labels"]
    refresh_labels = refresh["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]

    assert all(grafana_labels.get(key) == value for key, value in service_selector.items())
    assert not all(refresh_labels.get(key) == value for key, value in service_selector.items())
    assert refresh_labels["app.kubernetes.io/component"] == "grafana-maintenance"

    allowed_components = {
        peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
        for peer in database_policy["spec"]["ingress"][0]["from"]
    }
    assert allowed_components == {"grafana", "grafana-maintenance"}


def test_render_cache_serves_the_same_panel_once(tmp_path):
    """Run both nginx servers on private sockets with a local stand-in for the renderer."""
    import shutil
    import subprocess
    import tempfile
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    if not shutil.which("nginx"):
        pytest.skip("requires nginx, provided by CI validation")

    requests = []

    class Renderer(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.send_header("Cache-Control", "private")
            self.end_headers()
            self.wfile.write(b"panel")

    config = (COMPONENT / "nginx-render-cache.conf").read_text()
    # Keep socket names short even inside a deeply nested pytest working directory.
    with tempfile.TemporaryDirectory() as directory, HTTPServer(("localhost", 0), Renderer) as api:
        front = Path(directory) / "front"
        backend = Path(directory) / "misses"
        config = config.replace("/var/cache/nginx/render", "cache")
        config = config.replace("listen 8080;", f"listen unix:{front};")
        config = re.sub(r"listen [\d.]+:8081;", f"listen unix:{backend};", config)
        config = re.sub(r"proxy_pass http://[\d.]+:8081;", f"proxy_pass http://unix:{backend}:;", config)
        assert re.findall(r"(?m)^\s*listen (.*);", config) == [f"unix:{front}", f"unix:{backend}"]
        config = config.replace("verdify-api:8080", f"{api.server_address[0]}:{api.server_port}")
        (tmp_path / "nginx.conf").write_text(
            "daemon off; master_process off; pid nginx.pid; error_log stderr; events {}\n"
            "http { access_log off; client_body_temp_path body; proxy_temp_path proxy; fastcgi_temp_path fastcgi; "
            "uwsgi_temp_path uwsgi; scgi_temp_path scgi;\n" + config + "\n}"
        )

        def get(path, visitor=None):
            header = ["-H", f"Cf-Connecting-Ip: {visitor}"] if visitor else []
            return subprocess.check_output(
                ["curl", "-siS", *header, "--unix-socket", str(front), "http://localhost" + path], text=True, timeout=5
            )

        thread = threading.Thread(target=api.serve_forever, daemon=True)
        with subprocess.Popen(["nginx", "-e", "stderr", "-p", str(tmp_path), "-c", "nginx.conf"]) as server:
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while not front.exists():
                    assert server.poll() is None and time.monotonic() < deadline
                    time.sleep(0.02)
                assert "404 Not Found" in get("/admin")
                path = "/render/d-solo/site-home/home"
                assert "404 Not Found" in get("/render/unknown?panelId=4")
                miss = get(path + "?panelId=4&extra=first&panelId=5")
                assert "X-Cache-Status: MISS" in miss and miss.endswith("panel")
                canonical = (
                    "/render/d-solo/site-home/chart?panelId=4&from=now-6h&to=now&theme=light&width=1000&height=400"
                )
                assert requests == [canonical]
                for target in (
                    path + "?panelId=4",
                    path + "?_qts=2&panelId=4&unknown=anything",
                    canonical + "&new=value",
                ):
                    hit = get(target)
                    assert "X-Cache-Status: HIT" in hit and hit.endswith("panel")
                    assert "Cache-Control: public" in hit and "private" not in hit
                assert requests == [canonical]
                for before, after in (
                    ("site-home", "site-irrigation"),
                    ("panelId=4", "panelId=5"),
                    ("from=now-6h", "from=now-24h"),
                    ("theme=light", "theme=dark"),
                    ("width=1000&height=400", "width=320&height=80"),
                ):
                    changed = canonical.replace(before, after)
                    assert "X-Cache-Status: MISS" in get(changed)
                    assert requests[-1] == changed
                # Free values never reach the renderer, so they use up nobody's budget.
                asked = len(requests)
                for before, after in (
                    ("panelId=4", "panelId=04"),
                    ("panelId=4&", ""),
                    ("from=now-6h", "from=now-5h"),
                    ("from=now-6h", "from=NOW-6H"),
                    ("from=now-6h", "from=1700000000000"),
                    ("to=now", "to=now%2Fd"),
                    ("theme=light", "theme=blue"),
                    ("width=1000", "width=1001"),
                    ("height=400", "height=399"),
                ):
                    assert " 422 " in get(canonical.replace(before, after)).splitlines()[0], after
                assert len(requests) == asked
                # One visitor spends its own budget and leaves the others theirs.
                codes = [
                    get(f"{path}?panelId={panel}", "198.51.100.1").splitlines()[0].split()[1]
                    for panel in range(100, 160)  # more than the shared burst of 30
                ]
                assert codes[:11] == ["200"] * 11 and "429" in codes[11:]
                refused = get(f"{path}?panelId=200", "198.51.100.1")
                assert " 429 " in refused.splitlines()[0] and "X-Cache-Status: MISS" in refused
                assert "X-Cache-Status: MISS" in get(f"{path}?panelId=200", "198.51.100.2")
                # The addresses of one IPv6 network are one visitor.
                for number, network in enumerate(("2001:db8:1:2:", "2001:db8:5:")):
                    codes = [
                        get(f"{path}?panelId={1000 * (number + 1) + host}", f"{network}:{host:x}").split()[1]
                        for host in range(1, 40)
                    ]
                    assert codes.count("429") > 20, network
                assert "X-Cache-Status: MISS" in get(f"{path}?panelId=300", "2001:db8:1:3::1")
                # What is stored stays free for everybody.
                assert "X-Cache-Status: HIT" in get(f"{path}?panelId=200", "198.51.100.1")
            finally:
                server.terminate()
                api.shutdown()
                thread.join()
