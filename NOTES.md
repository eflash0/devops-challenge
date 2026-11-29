# Notes

## Problems I found

**App**
- `/api/checks` returned `403` where the spec says `401`. The existing tests failed.
- `app.run(debug=True)`: the Werkzeug debugger gives anyone who can reach the port remote code execution.
- The token was compared with `!=`, which leaks it through response timing. Minor, but free to fix.

**Dockerfile**
- `ENV API_TOKEN=changeme-super-secret`: a secret baked into the image, visible to anyone with `docker inspect` or `docker history`, or with pull access to the registry.
- `ENV FLASK_DEBUG=1` and the Flask dev server as the production server.
- `EXPOSE 5000`, but the app listens on `8080`.
- `python:latest`: unpinned (builds aren't reproducible) and the full Debian image with compilers (large, big CVE surface).
- Runs as root.
- Shell-form `CMD`: `/bin/sh` is PID 1 and doesn't forward SIGTERM, so every stop waits for SIGKILL and in-flight requests are cut.
- `COPY . .` with no `.dockerignore`: `.git`, any `.env`, local venvs and tests end up in the image. Copying everything before `pip install` also breaks layer caching.
- `requirements.txt` was unpinned and put pytest and flake8 into the runtime image.

**CI**
- `.github/workflows/ci.yml` did not exist, so there was no pipeline at all.

**Kubernetes**
- The Deployment selector `app: pingboard` didn't match the template label `app: pingboard-api`, so the API server rejected the Deployment.
- The Service selected `app: pingboard-web`, which matches nothing: no endpoints, and `port-forward svc/...` fails.
- `containerPort` and `targetPort` were `5000`; the app is on `8080`.
- The liveness probe hit `/health` (404) on port 5000 every 2s with `failureThreshold: 1`, a guaranteed CrashLoopBackOff.
- `pingboard:latest` with `imagePullPolicy: Always`: the image loaded into kind or minikube is ignored, and the pull from Docker Hub fails (`ErrImagePull`).
- `API_TOKEN` was in plaintext in the manifest.
- No readiness probe, so traffic reached pods during the 10s warm-up and `/readyz` was never used.
- No resources, no securityContext, the service-account token mounted for no reason, a single replica, no disruption budget.

**Repo history**
- The upstream commit `cdb3259` contains `API_TOKEN` in plain text (Dockerfile and deployment). My commits don't add it. For a real service, I would treat that token as leaked and rotate it. Rewriting the shared history isn't worth it once a value has been pushed.

## What I changed and why

**App** (behaviour matches the README table): 401 plus `WWW-Authenticate: Bearer`, `hmac.compare_digest`, debug off. Added tests for `/readyz` (503 during the delay, then 200), for failing closed when `API_TOKEN` is unset, and for the `/` payload.

**Image**
- `python:3.13-slim-trixie` pinned by digest. Multi-stage: dependencies go into a venv in a build stage and only the venv and app code are copied over.
- Base choice: slim rather than Alpine (musl breaks wheels and has odd DNS edge cases) or distroless (smaller, but no shell for debugging and no `sleep` for the preStop hook). That's the right next step once a debug sidecar or ephemeral containers are the norm.
- gunicorn, 2 workers × 4 threads (`gthread`), configured in `gunicorn.conf.py` from env vars. It binds to `$PORT` and puts worker heartbeats on `/dev/shm`, so a read-only root filesystem works. I disabled gunicorn 27's unused control socket, which otherwise tries to write to `$HOME` and logs an error.
- No pip in the runtime image. The venv is created `--without-pip` and the system pip is uninstalled. The first Trivy run found 5 HIGH CVEs, all in libraries vendored inside pip (msgpack, setuptools, urllib3), none in the app's own dependencies. The runtime image doesn't need a package installer, so removing pip was the right fix rather than ignoring the CVEs.
- `apt-get upgrade` in the runtime stage. Trivy also flagged `libzstd1` (HIGH). The fix was already in `trixie-security` but not yet in the newest official image. The digest pin keeps the base reproducible, the upgrade keeps it patched, and Dependabot's digest bumps make the upgrade a no-op over time.
- A fixed non-root UID `10001`, numeric so that Kubernetes `runAsNonRoot` can verify it. Exec-form `CMD`, so a stop takes about 2s instead of waiting for SIGKILL. An allowlist `.dockerignore`.
- `APP_VERSION` is a build arg: CI sets it to the commit SHA, so `GET /` says exactly what is running.
- No secret anywhere in the image. The token only arrives at runtime.

**CI**: `lint` (flake8, hadolint) and `test` (pytest) are separate jobs, so each failure shows up independently. Then come two jobs gated on both:
- `image`: build with a GHA layer cache, then hygiene checks that fail if the user is root or `API_TOKEN` appears in the image config or history. Then a smoke test of the container running hardened (read-only, `--cap-drop ALL`) that asserts 200, 401, 401 and 200, and a Trivy scan.
- `k8s-e2e`: creates a fresh kind cluster and runs exactly the commands below, curls through the Service, then waits 45s and fails if any pod restarted.

Every action is pinned to a commit SHA, the token is `contents: read`, there's a concurrency group and job timeouts, and Dependabot keeps the pip, Docker digest and action pins current.

**Kubernetes**
- Consistent `app.kubernetes.io/name` labels, with the selector kept to that one label (selectors are immutable). Named port `http` on 8080, and the Service on 80 pointing at `targetPort: http`.
- Probes are split by purpose. A `startupProbe` on `/healthz` allows up to 60s to boot. After that, liveness on `/healthz` is strict (10s × 3). Readiness on `/readyz` holds traffic back during the warm-up. A startupProbe rather than `initialDelaySeconds` means nobody has to guess boot time, and liveness never depends on readiness, so a slow warm-up can't cause restarts.
- The token comes from a `secretKeyRef` to a Secret created out of band. I deliberately didn't commit a placeholder Secret. With a placeholder, `kubectl apply -f k8s/` would overwrite a real token with a known value. In production this would come from External Secrets or Sealed Secrets.
- 2 replicas, `maxUnavailable: 0`, a soft topology spread, a PDB with `minAvailable: 1`, and a 5s `preStop` sleep. gunicorn's `graceful_timeout` of 20s fits inside the 30s grace period, so rollouts and drains don't drop requests.
- Requests: 50m CPU / 128Mi memory. Limits: 500m / 256Mi. CPU limits are debatable because they throttle; I kept one because many clusters enforce it through LimitRange or policy.
- Hardened pod: `runAsNonRoot`, `readOnlyRootFilesystem` (with an emptyDir at `/tmp`), no privilege escalation, `drop: [ALL]`, `RuntimeDefault` seccomp, `automountServiceAccountToken: false`.
- Image `pingboard:0.1.0` with `IfNotPresent`. A versioned tag so a locally loaded image is actually used; in a real cluster this would be a registry image pinned by digest.

**Stretch (one):** image scanning in CI with Trivy. It runs the vuln and secret scanners and fails on HIGH or CRITICAL findings that have a fix available. Unfixed CVEs are reported but don't block, since there's nothing to upgrade to. That keeps the gate actionable.

### Deploying to a fresh cluster

kind:

```bash
docker build -t pingboard:0.1.0 .
kind create cluster --name pingboard
kind load docker-image pingboard:0.1.0 --name pingboard

kubectl create secret generic pingboard --from-literal=API_TOKEN="$(openssl rand -hex 32)"
kubectl apply -f k8s/
kubectl rollout status deploy/pingboard
kubectl port-forward svc/pingboard 8080:80 &

TOKEN=$(kubectl get secret pingboard -o jsonpath='{.data.API_TOKEN}' | base64 -d)
curl localhost:8080/healthz
curl -H "Authorization: Bearer $TOKEN" localhost:8080/api/checks
```

minikube: the same, but replace the kind lines with `minikube start` and `minikube image load pingboard:0.1.0`.

If the Secret is missing, pods stay in `CreateContainerConfigError`. That's intentional: the service fails loudly instead of starting without auth.

## How I verified it

**CI:** every push to `solution` runs the full pipeline ([runs](https://github.com/eflash0/devops-challenge/actions/workflows/ci.yml?query=branch%3Asolution)). The `k8s-e2e` job runs the deploy commands above on a fresh kind cluster on every push.

**Image** (`docker build -t pingboard:0.1.0 .`):
- 129 MB. Runs as `uid=10001(app)`. `import pip` fails and no `urllib3`, `msgpack` or `setuptools` is left on disk. The venv holds only the 8 pinned runtime packages. `libzstd1` is at `1.5.7+dfsg-1+deb13u1`, the fixed version.
- Trivy 0.70.0 with the CI settings (`--severity CRITICAL,HIGH --ignore-unfixed --exit-code 1`): no findings, exit 0. Before the pip removal it found 6 (5 in pip's vendored libraries, 1 in `libzstd1`).
- Run hardened (`--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges -e API_TOKEN=...`):

  | Request | Result |
  | --- | --- |
  | `/healthz` | `200 {"status":"ok"}` |
  | `/api/checks`, no token | `401` |
  | `/api/checks`, wrong token | `401` |
  | `/api/checks`, valid token | `200` |
  | `docker stop` | about 3s (SIGTERM handled, no wait for SIGKILL) |

**Kubernetes** (minikube, Kubernetes v1.31.0, using the steps in "Deploying to a fresh cluster"):

```
deployment.apps/pingboard   2/2     2            2           10m
pod/pingboard-f88669996-96vsq   1/1     Running   0          10m
pod/pingboard-f88669996-fj5vf   1/1     Running   0          10m
poddisruptionbudget.policy/pingboard   1   N/A   1   10m
```

Through `kubectl port-forward svc/pingboard 8080:80`: `/healthz` returns `200 {"status":"ok"}`, `/api/checks` with the Secret's token returns `200`, and without it `401`.

## What I left out, and what I would do next

- **Registry and supply chain:** push to GHCR from `main` only, with immutable tags. Deploy by digest. Sign with cosign and attach an SBOM and provenance. Today CI builds and tests but deliberately pushes nothing.
- **Secrets:** External Secrets Operator or Sealed Secrets instead of `kubectl create secret`, and rotate the token that is in upstream history.
- **Network and exposure:** a dedicated namespace, a default-deny NetworkPolicy that only allows 8080 from the ingress controller, and an Ingress with TLS.
- **Scaling and observability:** an HPA (needs metrics-server), a `/metrics` endpoint with a ServiceMonitor, and alerts on readiness and 5xx rates.
- **Packaging:** Kustomize overlays per environment, so the image tag and replica count aren't hard-coded. I left it out so that `kubectl apply -f k8s/` keeps working as specified.
- **Reproducibility:** hash-locked requirements (`pip-compile --generate-hashes` or `uv lock`), and a pinned kind node image in CI. The e2e job rebuilds the image from cache instead of passing it as an artifact; that's simpler, but not strictly the same bytes.
- **App quirk:** each gunicorn worker measures `STARTUP_DELAY_SECONDS` from its own import. If a worker is recycled, roughly half of `/readyz` calls return 503 for about 10s and the pod can briefly drop out of the Service. I left the behaviour alone because the spec defines it. `preload_app` would change it.

## Tools and time

- **Time:** about 3 hours.
- **AI:** I used Claude Code (Anthropic) as a pair programmer throughout. It drafted most of the changes and these notes. I reviewed, ran and understood each one before committing it, and I can walk through and extend any of it.
- **Other tools:** Docker Desktop, minikube for the local cluster, kind (in CI), Trivy, hadolint, flake8, pytest and GitHub Actions.
