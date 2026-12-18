"""Offline token counts for local Skill text only. Run with the Holmes interpreter."""

import hashlib
import importlib.util
import json
import os
import tempfile
from pathlib import Path

import tiktoken
from integration.skill_store import SkillStore


def measure():
    # Use LiteLLM's local copy of the o200k vocabulary, without a first-run download.
    cache = Path(importlib.util.find_spec("litellm").origin).parent / "litellm_core_utils/tokenizers"
    vocab = cache / "fb374d419588a4632f3f557e76b4b70aebbca790"
    expected = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
    if not vocab.exists() or hashlib.sha256(vocab.read_bytes()).hexdigest() != expected:
        raise RuntimeError("Missing verified local o200k_base vocabulary")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(cache)
    codec = tiktoken.get_encoding("o200k_base")
    with tempfile.TemporaryDirectory() as temp:
        session = SkillStore(Path(__file__).resolve().parents[1] / "skills", temp).session()
        full = "\n".join(doc.header + doc.body for doc in session.guides.values())
        return {
            "encoding": codec.name,
            "skills": len(session.guides),
            "index_only": len(codec.encode_ordinary(session.index())),
            "all_skill_md": len(codec.encode_ordinary(full)),
        }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
