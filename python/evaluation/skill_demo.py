"""Scripted two-session checks of the actual Skill tools and the read-only MCP path."""

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from core.skill_learning import Check, catalog, digest, render
from integration.holmes_smoke import server

from evaluation.run import call
from evaluation.skill_replay import (
    SCENARIOS,
    SyntheticModel,
    investigate,
    local_agent,
    probes_for,
    seed_catalog,
)


class AutomaticModel(SyntheticModel):
    def open_guide(self, messages, seen, skill):
        system = str(messages[0]["content"])
        if (
            "Local skill index:" not in system
            or "patch immediately" not in system
            or "Revision comparison worksheet" in system
            or "CPU measurements" in system
            or "Compare CPU with the alert baseline" in system
        ):
            raise ValueError("Missing system rules or premature disclosure")
        if skill and not seen:
            return call("guide", "skill_view", {"name": skill})
        if skill == "cpu-saturation":
            text = seen["guide"]
            if "references/metrics.md" not in text or "CPU measurements" in text:
                raise ValueError("Expected a resource list only")
            if "reference" not in seen:
                return call(
                    "reference", "skill_view", {"name": skill, "resource": "references/metrics.md"}
                )
            if (
                "CPU measurements" not in seen["reference"]
                or "Revision comparison worksheet" in seen["reference"]
            ):
                raise ValueError("Incorrect resource")
        if "proposal" in seen:
            if "Saved " not in seen["proposal"]:
                raise ValueError(seen["proposal"][-160:])
            if skill and "snapshot" not in seen:
                return call("snapshot", "skill_view", {"name": skill, "resource": ""})
            if skill and (
                "## Cross-check" in seen["snapshot"] or "Use read-only tools" not in seen["snapshot"]
            ):
                raise ValueError("In-flight view changed")
            self.server.saved.append(seen["proposal"])
        return None

    def suggest(self, skill, metric, signal, seen):
        # The offline model uses controlled prose. The runtime tool accepts validated Markdown.
        check = Check(trigger_metric=metric, check_metric=signal, updates_skill=skill)
        body = render(check, self.server.baseline)
        if skill:
            line = next(s for s in seen["guide"].splitlines() if s.startswith("Use read-only tools."))
            # A missing character deliberately exercises fuzzy patching in the first investigation.
            old = line.replace("observations", "observation") if skill == "cpu-saturation" else line
            params = {
                "action": "patch",
                "name": skill,
                "old_text": old,
                "new_text": body[body.index(line) :].rstrip(),
            }
        else:
            params = {"action": "create", "name": check.name, "content": body}
        return call("proposal", "skill_manage", params)


async def run(binary, work):
    seeds, overlay = work / "seeds", work / "learned"
    seed_catalog(seeds)
    cases = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    with server(binary, None, work, handler=AutomaticModel, skill_root=seeds, overlay=overlay) as (
        url,
        key,
        model,
    ):
        agent = local_agent(url, key, seeds, auto=True)
        model.baseline, model.saved = catalog(seeds), []
        for case in cases:
            await investigate(agent, model, case, "learn")
            print(f"Saved guide for {case['alert']}", flush=True)
        changed = catalog(overlay)
        if len(changed) != len(cases) or len(model.saved) != len(changed):
            raise RuntimeError("Missing or duplicate writes")
        if not any("cpu-saturation (fuzzy)" in r for r in model.saved):
            raise RuntimeError("Expected a fuzzy update")
        rows = []
        for case in cases:
            metric, signal = case["alert"], case["signal"]
            (name,) = [k for k, v in changed.items() if signal in probes_for(v, metric)]
            for phase in ("replay", "negative"):
                _, fetched, queries = await investigate(agent, model, case, phase)
                if fetched != [name] or queries != sorted([metric, signal]):
                    raise RuntimeError(f"Unexpected replay: {metric} {fetched} {queries}")
            rows.append(
                {
                    "name": name,
                    "action": "patch" if name in model.baseline else "create",
                    "sha256": digest(changed[name]),
                    "positive": "confirmed",
                    "negative": "manual_review",
                }
            )
            print(f"Replayed {name} with and without support", flush=True)
        if changed != catalog(overlay) or len(model.saved) != len(changed):
            raise RuntimeError("Unexpected replay changes")
        return {
            "mode": "scripted_auto_skills_synthetic_mcp",
            "seed": len(model.baseline),
            "resource_checked": "cpu-saturation/references/metrics.md",
            "fuzzy_patch_checked": "cpu-saturation",
            "created": len(changed.keys() - model.baseline.keys()),
            "patched": len(changed.keys() & model.baseline.keys()),
            "replays": 2 * len(rows),
            "results": rows,
        }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        report = asyncio.run(run(Path(sys.argv[1]), Path(directory)))
        if len(sys.argv) > 2:
            with Path(sys.argv[2]).open("x", encoding="utf-8") as out:
                json.dump(report, out, indent=2)
                out.write("\n")
        print({key: val for key, val in report.items() if key != "results"})
