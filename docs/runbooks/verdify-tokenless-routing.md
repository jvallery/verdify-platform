# The inner proxy verdify-traefik and its route file

`verdify-traefik` reads its routes from a file and has no access to the Kubernetes API: no token, no Role, no Binding.
Traefik's Kubernetes provider always wants to read Secrets, so the file provider replaced it in October 2026 (#1006).

## Change a route

The source is the `IngressRoute` and `Middleware` documents with the label `traefik-tier=verdify`.
`scripts/generate-verdify-traefik-file.py` turns the render of `overlays/prod` into
`deploy/k8s/overlays/prod/traefik/generated-routes.yaml`. Never edit that file by hand. Change the document, then:

```sh
python scripts/generate-verdify-traefik-file.py
python scripts/generate-verdify-traefik-file.py --check
python -m pytest -q tests/test_verdify_traefik_file.py tests/test_verdify_traefik_placement.py
```

It keeps match rules, priorities, the order of middlewares, removed identity headers, and Service names and ports. It
refuses TLS, a Service in another namespace, more than one backend, and a Service or middleware that does not exist.

The file is in a ConfigMap whose name holds its hash. A changed route therefore rolls the two replicas, one after the
other, with the next full sync. The first hop in front of this proxy is kept outside this repository.

## How it behaves

- The file also holds the route of `/ping`, which the probes ask. A file that does not load never becomes Ready, and the
  old pods go on serving.
- Backends are Service names. Kubernetes chooses the pod, so the cookie of the Grafana route sticks to the Service and not
  to one cache pod.

## Check and way back

The new pods run with the new ConfigMap, `/ping` answers, and every public name of the
[smoke checks](prod-promotion.md#operator-checks) does.

If the rollout stops, leave the old pods alone and read the parser's error in the new pod's log. The way back is to revert
the change of the route and sync again. Do not give the proxy access to the Kubernetes API to get around a bad file.
