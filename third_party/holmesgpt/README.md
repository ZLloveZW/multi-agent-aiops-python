# HolmesGPT 0.49.0

This directory contains the HolmesGPT runtime from [HolmesGPT/holmesgpt](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d), tag [0.49.0](https://github.com/HolmesGPT/holmesgpt/releases/tag/0.49.0).

Copyright 2025 Robusta Dev LTD. Distributed under the [Apache License 2.0](LICENSE).

The upstream `holmes/` package (including its prompts and tools), `server.py`, `pyproject.toml` and `LICENSE` are preserved verbatim. This file documents the local integration. The upstream release process patches version strings, so an unmodified source checkout can report `0.0.0` or `dev-unknown`.

Project-specific code lives outside this directory. See the [integration guide](../../docs/holmesgpt.md) for installation, the monitoring-to-RCA adapter, and tests.

The native evaluation code in [tests/llm](tests/llm/), its pytest configuration and helpers, the report generator and the local benchmark runner come from the same upstream revision. The imported fixtures cover eight investigation scenarios, six compaction cases and six check cases. The [full upstream fixtures](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d/tests/llm/fixtures) are available separately.

Some upstream scenarios provision and remove Kubernetes resources. They are excluded from project test discovery. See the [evaluation guide](../../docs/rca-evaluation.md) for the isolated synthetic suite and the optional live model judge.
