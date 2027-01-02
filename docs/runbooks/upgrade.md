# Runbook: Upgrade

**Author:** Sri Yanto Qodarbaskoro  
**Date:** 2026-09-16

> **Status:** the upgrade script is currently a smoke-test scaffold. The image update, restart, and readiness steps are placeholders.

```bash
npm run upgrade -- --dry-run-smoke
```

Sequence: backup → image update → migrate → restart → readiness → smoke evaluation.
Stops on failure with rollback instructions.

## Starter: what happens on first start after an upgrade

- **Re-chunking.** Documents chunked by an older chunker version are re-ingested from
  their stored files in the background (tags and corrected metadata are kept). Until a
  document is done, its old chunks keep serving search.
- **Embeddings.** Chunks without a vector for the current embedding model are embedded
  once the models load. Changing `SB_MODELS_EMBED_MODEL` triggers the same.
- **Models.** If `data/models` is empty, the models are downloaded (~480 MB; ~330 MB more for installs that
  already have the retrieval models) unless
  `AIR_GAPPED=true`; run `npm run models:download` beforehand to avoid the wait. Until
  they load, `GET /ready` reports `"retrieval": "keyword_only"`.

Large collections take a while to re-chunk and embed; plan the restart outside working
hours.
