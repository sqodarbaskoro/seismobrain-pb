# Runbook: Air-gapped deployment

**Author:** Sri Yanto Qodarbaskoro  
**Date:** 2026-09-16

```bash
npm run docker:up -- --air-gapped
npm run egress:test
```

Default-deny egress NetworkPolicies apply in Production Helm (`networkPolicy.airGapped: true`).
Offline model bundles required; no external DNS from application pods.

## Embedding and reranker models

With `AIR_GAPPED=true` the models are loaded from the local cache only and never
downloaded. On a machine with network access:

```bash
SB_MODELS_CACHE_DIR=./models-bundle npm run models:download
```

Copy `models-bundle/` to the air-gapped host and point `SB_MODELS_CACHE_DIR` at it
(Starter default: `<SB_DATA_DIR>/models`). Without the files the service still runs,
with keyword-only retrieval; `GET /ready` reports `"retrieval": "keyword_only"`.
