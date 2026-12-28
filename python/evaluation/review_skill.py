"""Review an auto-generated Skill locally and test its exact contents before activation."""

import argparse
import asyncio
import difflib
import json
import os
import tempfile
from pathlib import Path

from core.skill_learning import SKILLS
from integration.holmes_smoke import server
from integration.skill_review import ReviewStore

from evaluation.skill_replay import (
    SCENARIOS,
    SyntheticModel,
    investigate,
    local_agent,
    probes_for,
)


async def replay(binary, work, name, guides):
    cases = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    selected = [case for case in cases if probes_for(guides[name], case["alert"]) == [case["signal"]]]
    if not selected:
        raise ValueError("No supported cross-check. Add a matching test scenario before publication.")
    root = work / "guides"
    for slug, text in guides.items():
        path = root / slug / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    with server(binary, None, work, handler=SyntheticModel, skill_root=root) as (url, token, model):
        agent = local_agent(url, token, root)
        for case in selected:
            for phase in ("replay", "negative"):
                proposal, fetched, queries = await investigate(agent, model, case, phase)
                if proposal or fetched != [name] or queries != sorted([case["alert"], case["signal"]]):
                    raise RuntimeError(f"Unexpected replay for {name}")
                print(name, case["alert"], phase, "passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["list", "diff", "publish", "rollback"])
    parser.add_argument("revision", nargs="?")
    args = parser.parse_args()
    home = Path(os.getenv("HOLMES_CONFIGPATH_DIR", "~/.holmes")).expanduser().resolve()
    store = ReviewStore(Path(os.getenv("OPS_SKILLS_DIR", SKILLS)), home / "learned-skills")
    key = args.revision
    if args.operation == "list":
        with store.journal() as db:
            for row in db.execute("SELECT id,name,state,updated FROM revisions ORDER BY rowid DESC"):
                print(*row)
    elif not key:
        parser.error("provide a revision id")
    elif args.operation == "diff":
        with store.journal() as db:
            row = store.get(db, key)
            print(
                "\n".join(
                    difflib.unified_diff(
                        row["previous"].splitlines(),
                        row["candidate"].splitlines(),
                        "active-at-creation",
                        "candidate",
                        lineterm="",
                    )
                )
            )
    elif args.operation == "rollback":
        store.rollback(key)
        print("Reverted", key)
    else:
        binary = SKILLS.parent / ".venv-holmes" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        name, guides = store.preview(key)
        with tempfile.TemporaryDirectory() as work:
            asyncio.run(replay(binary, Path(work), name, guides))
        store.publish(key, guides)
        print("Published", key)


if __name__ == "__main__":
    main()
