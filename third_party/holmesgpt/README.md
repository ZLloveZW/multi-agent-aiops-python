# HolmesGPT 0.49.0

This directory contains the HolmesGPT runtime from [HolmesGPT/holmesgpt](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d), tag [0.49.0](https://github.com/HolmesGPT/holmesgpt/releases/tag/0.49.0).

Copyright 2025 Robusta Dev LTD. Distributed under the [Apache License 2.0](LICENSE).

The upstream `holmes/` package (including its prompts and tools), `server.py`, `pyproject.toml` and `LICENSE` are preserved verbatim. This file documents the local integration. The upstream release process patches version strings, so an unmodified source checkout can report `0.0.0` or `dev-unknown`.

Project-specific code lives outside this directory. See the [integration guide](../../docs/holmesgpt.md) for installation, the monitoring-to-RCA adapter, and tests.

The native evaluation code in [tests/llm](tests/llm/), the pytest helpers, report generator and benchmark runner come from the same revision. All 307 native case definitions are included (294 investigations and questions, 7 compaction cases and 6 health checks). The source [fixtures](https://github.com/HolmesGPT/holmesgpt/tree/9b3654e2c05f10637bf9bb7cee6883762ed59b8d/tests/llm/fixtures) have Git tree ID `249d6d1565f4d70e9597d772eee376cc55a56c15` after local preparation.

From the project root, run `python run_three_agents.py --setup --collect-evals` to verify or download 24 local-only attachments using the pinned [SHA-256 manifest](../../python/evaluation/native-assets.json) and list tests. This keeps example credentials and conversation attachments out of version control. The command uses collection only. Some scenarios create and delete Kubernetes resources, so upstream integration tests are isolated from project test discovery. See the [evaluation guide](../../docs/rca-evaluation.md).
