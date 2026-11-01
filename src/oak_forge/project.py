"""Create a portable, model-independent engineering team example."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys


def initialize(directory: str | Path) -> dict:
    root = Path(directory).expanduser().resolve()
    if root.exists():
        raise ValueError("project directory already exists; choose a new directory")
    root.mkdir(parents=True)
    data = Path(__file__).parent / "data"
    shutil.copyfile(data / "team_worker.py", root / "worker.py")
    shutil.copytree(data / "skills", root / "skills")
    settings = {"method": "formula", "sizes": [0, 1, 2, 3, 10, 31, 32, 33, 64, 127]}
    (root / "settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    stages = []
    for name, role, needs, output in [
        ("plan", "planner", [], "plan"),
        ("engineer", "engineer", ["plan"], "candidate"),
        ("review", "reviewer", ["engineer"], "review"),
        ("evaluate", "evaluator", ["review"], "measurements"),
        ("archive", "archiver", ["evaluate"], "archive"),
    ]:
        stage = {"id": name, "role": role, "needs": needs,
                 "summary": "Synthetic CPU engineering team: " + name,
                 "argv": ["{python}", str(root / "worker.py"), name,
                          "--workspace", "{workspace}", "--settings", str(root / "settings.json")],
                 "inputs": [{"path": str(root / "worker.py")}, {"path": str(root / "settings.json")}],
                 "outputs": [{"id": output, "path": "{workspace}/" + output + ".json"}],
                 "timeout_s": 60}
        if name == "evaluate":
            stage["acceptance"] = {"measurements": "{workspace}/measurements.json",
                "contract": {"gates": {"all_cases_match": {"equals": True},
                                         "review_passed": {"equals": True}}}}
        stages.append(stage)
    workflow = {"schema_version": 1, "name": root.name,
                "goal": "Demonstrate engineering, review, independent evaluation and archival without a model or API.",
                "max_parallel": 2, "skill_roots": [str(root / "skills")], "stages": stages}
    path = root / "workflow.json"
    path.write_text(json.dumps(workflow, indent=2) + "\n")
    (root / "AGENT_TASK.md").write_text(
        "# Engineering Worker task\n\n"
        "Read the frozen handoff from oak-forge context. Write candidate.json with\n"
        "sizes and values for sum(k*k for k in range(n)). Read sizes from settings.json.\n"
        "A separate reviewer and evaluator check your result. Keep their code and\n"
        "the acceptance thresholds unchanged. Use a new workspace for a repair.\n\n"
        "The bundled Worker is deterministic CPU fixture code, not an LLM Agent.\n"
        "Replace the engineer argv with your configured foreground Agent adapter\n"
        "to run a real coding Agent. Pin that adapter as a workflow input.\n")
    return {"project": str(root), "manifest": str(path), "template": "agent-team",
            "next": [f"oak-forge plan {path} --workspace {root / 'runs' / 'first'}",
                     f"oak-forge run --workspace {root / 'runs' / 'first'}"]}
