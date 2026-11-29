# Sizing

**Author:** Sri Yanto Qodarbaskoro  
**NFR:** NFR-MAINT-01  
**Date:** 2026-09-16 · updated 2026-11-29

## Planning defaults

- Chunks ≈ words ÷ 90 (100-word child chunks, plus table row groups and summaries)
- Dense vector RAM ≈ chunks × 384 × 4 bytes (Starter keeps vectors in memory; ×1.5 for Qdrant before quantization)
- Embedding + reranker models (Starter, in-process): ~420 MB RAM, 152 MB disk
- Chat rerank latency ≈ 10 ms per candidate on a laptop-class CPU (50 candidates per question)
- Team: start with 2 API replicas; enable PgBouncer above 4 API replicas
- Production: separate pools for API, workers, models, and data

See also Helm `values.yaml` resource and replica defaults.
