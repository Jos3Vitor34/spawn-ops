# Security Policy

## Supported Versions

SpawnOps is continuously deployed from the `main` branch. Security fixes are applied exclusively to the latest commit on `main`.

| Version / Branch | Supported |
| --- | --- |
| `main` (Phase 2) | Yes |
| Older commits / tags | No |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, use GitHub's private vulnerability reporting feature (**Security → Advisories → Report a vulnerability**) on this repository, and include:

- A clear description of the issue and affected component (`collector-go`, `analytics-py`, `telegram-bot-go`, `infra/terraform`, `workflows/n8n`, or CI/CD).
- Steps to reproduce or a minimal proof of concept.
- Potential impact and any suggested remediation.

You can expect an initial acknowledgement within **72 hours** and status updates until a fix or mitigation is released.

## Security Model Summary

SpawnOps enforces the following controls by default (Constitution Principle IV):

- **Zero static GCP credentials:** CI/CD authenticates via GitHub Actions OIDC + Workload Identity Federation (WIF), and runtime secrets are retrieved exclusively from GCP Secret Manager.
- **Authenticated internal boundaries:** Pub/Sub push deliveries verify Google-signed OIDC tokens (signature, issuer, audience, and authorized service account); service-to-service search calls (`analytics-py` → `collector-go`) enforce Cloud Run IAM (`roles/run.invoker`); operator write endpoints require Bearer token authentication, and the service refuses to start on Cloud Run with a token shorter than 32 characters; the public Telegram webhook (`telegram-bot-go`) compares its secret header in constant time before it reads a request, and obeys only the owner's chat.
- **Input & SSRF hardening:** Storefront URLs are validated against a strict per-storefront HTTPS host allowlist before persistence, and public comparison endpoints enforce per-caller sliding-window rate limiting plus short-TTL caching.
- **Browser hardening:** Every `analytics-py` response carries HSTS, `nosniff`, frame denial, a no-referrer policy and a Content-Security-Policy that denies everything except the CDN assets of `/docs` and `/redoc`.
- **Pinned base images:** Every service Dockerfile pins its base images by digest, and Dependabot proposes the updates.
- **Automated supply-chain & static gates:** Every PR and push to `main` runs `gitleaks`, `Trivy` (filesystem and IaC), `govulncheck`, `pip-audit`, `golangci-lint`, `ruff`, `mypy --strict`, and CodeQL (Go, Python and the GitHub Actions workflows, also weekly); the deploy pipeline blocks the `collector-go`, `analytics-py` and `telegram-bot-go` images on fixable HIGH/CRITICAL findings (`trivy image`). The upstream n8n image is mirrored and scanned by the operator before each upgrade with a tiered gate ([docs/decisions.md](docs/decisions.md#11-the-n8n-image-is-an-upstream-mirror-with-a-tiered-trivy-gate)).
