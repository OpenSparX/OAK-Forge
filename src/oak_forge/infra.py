"""Inference Infra task contracts, platform adapters and candidate workflows."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import sys

from . import catalog
from .acceptance import check
from .runtime.kernel import digest, safe_name


KINDS = {"inference_acceleration", "operator_development", "compiler_deployment"}
PHASES = ["inventory", "reference", "profile", "hypothesis", "implement", "compile", "deploy",
          "public_quality", "public_performance", "evaluate"]
ROLES = {"inventory": "platform_expert", "reference": "correctness_engineer",
         "profile": "performance_analyst", "hypothesis": "optimization_planner",
         "implement": "operator_engineer", "compile": "compiler_expert", "deploy": "device_executor",
         "public_quality": "numerical_validator", "public_performance": "performance_analyst",
         "evaluate": "independent_evaluator"}
OUTPUTS = {"inventory": "inventory", "reference": "reference", "profile": "profile",
           "hypothesis": "hypothesis", "implement": "implementation", "compile": "build",
           "deploy": "deployment", "public_quality": "quality", "public_performance": "performance",
           "evaluate": "measurements"}
METRICS = {"public_quality": ["numeric_pass", "state_exact"],
           "public_performance": ["latency_ms", "memory_bytes"],
           "evaluate": ["numeric_pass", "state_exact", "accelerator_coverage", "latency_ms", "memory_bytes"]}
PHASES_BY_KIND = {kind: list(PHASES) for kind in KINDS}
PHASES_BY_KIND["compiler_deployment"] = [p for p in PHASES if p != "implement"]


def builtin_skills():
    return Path(__file__).parent / "data/skills"


def create_project(directory, kind="inference_acceleration", fixture=False):
    if kind not in KINDS:
        raise ValueError("unsupported Infra task kind")
    root = Path(directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=False)
    shutil.copytree(builtin_skills(), root / "skills")
    target = {"backend": "cpu-fixture" if fixture else "qairt-htp",
              "htp_arch": None if fixture else "V81", "connection_label": "fixture" if fixture else "SA8397",
              "soc_model": "CPU-fixture" if fixture else None,
              "sdk_version": "fixture-v1" if fixture else None}
    gates = {"numeric_pass": {"equals": True}, "state_exact": {"equals": True},
             "accelerator_coverage": {"equals": not fixture},
             "latency_ms": {"max": 10.0 if fixture else None},
             "memory_bytes": {"max": 1048576 if fixture else None}}
    task = {"schema_version": 1, "kind": kind,
            "goal": "Optimize an inference workload under fixed numerical, state and resource constraints",
            "target": target, "workload": {"family": "fixture" if fixture else None,
            "precision": "baseline" if fixture else None, "io_contract": "fixture-v1" if fixture else None},
            "scope": "cpu_protocol_fixture" if fixture else "target_device",
            "acceptance": {"gates": gates},
            "measurement_protocol": {"latency_scope": "CPU Python fixture" if fixture else None,
                "memory_scope": "Python tracemalloc peak" if fixture else None,
                "workload_identity": "fixture-v1" if fixture else None},
            "budget": {"max_candidates": 3, "wall_seconds": 3600, "stage_timeout_s": 600},
            "assets": [] if fixture else [{"kind": kind, "path": None} for kind in ["workload", "reference", "io_contract"]]}
    tools = {phase: {"argv": ["{python}", "-m", "oak_forge.infra_fixture", phase,
                              "--workspace", "{workspace}"]} if fixture else {"argv": None}
             for phase in PHASES_BY_KIND[kind]}
    proposals = [{"id": "baseline", "hypothesis": "Establish a measured reference candidate",
                  "technique": "establish_baseline", "parameters": {"method": "bad" if fixture else "baseline"},
                  "on_failure": []},
                 {"id": "repair-numerics", "hypothesis": "Restore reference-equivalent arithmetic before tuning performance",
                  "technique": "restore_equivalence", "parameters": {"method": "correct"},
                  "on_failure": ["E_NUMERICAL", "E_STATE"]}] if fixture else [
                    {"id": "baseline", "hypothesis": "Establish the accepted floating-point baseline",
                     "technique": "establish_baseline", "parameters": {}, "on_failure": []}]
    values = {"task.json": task, "tools.json": tools, "hypotheses.json": proposals,
              "project.json": {"schema_version": 1, "skill_roots": ["skills"], "skill_metadata": {}, "resources": {}}}
    for name, value in values.items():
        (root / name).write_text(json.dumps(value, indent=2) + "\n")
    (root / "AGENT_TASK.md").write_text(
        "# Inference Infra engineering task\n\n"
        "Read task.json, tools.json and the selected Skill applicability before acting.\n"
        "Pin workload IO/state/reference identities. Diagnose the first divergent boundary.\n"
        "Generate a hypothesis and implementation for the configured task and platform.\n"
        "Write phase outputs; keep public development feedback separate from independent evaluation.\n"
        "Do not change campaign acceptance, reference or platform while trying a new candidate.\n"
        "Propose new bounded hypothesis parameters through infra propose; commands stay registered.\n"
        "The cpu-fixture project exercises the protocol only, with explicitly synthetic performance.\n")
    return {"project": str(root), "kind": kind, "scope": task["scope"],
            "next": "oak-forge infra plan --project " + str(root)}


def validate_task(task):
    issues = []
    if task.get("schema_version") != 1 or task.get("kind") not in KINDS:
        issues.append("invalid Infra task schema/kind")
    for key in ["target.backend", "target.soc_model", "target.sdk_version", "workload.family",
                "workload.precision", "workload.io_contract"]:
        if catalog.field(task, key) in (None, "", "unconfirmed"):
            issues.append("configure " + key)
    target = task.get("target", {})
    if target.get("backend") == "qairt-htp" and target.get("htp_arch") != "V81":
        issues.append("first QAIRT adapter supports declared V81; register another adapter for a different target")
    if target.get("backend") not in {"qairt-htp", "cpu-fixture"}:
        issues.append("unregistered platform backend")
    if target.get("backend") == "cpu-fixture" and task.get("scope") != "cpu_protocol_fixture":
        issues.append("CPU fixture must retain its explicit validation scope")
    if target.get("backend") == "qairt-htp" and task.get("scope") != "target_device":
        issues.append("QAIRT tasks require target-device measurement evidence")
    try:
        gates = task["acceptance"]["gates"]
        if not set(METRICS["evaluate"]) <= set(gates):
            issues.append("numerical/state/accelerator/latency/memory gates required")
        check(task["acceptance"], {})
        if gates.get("numeric_pass") != {"equals": True} or gates.get("state_exact") != {"equals": True}:
            issues.append("numerical and state correctness gates must require true")
        if gates.get("accelerator_coverage") != {"equals": target.get("backend") != "cpu-fixture"}:
            issues.append("accelerator coverage gate must match the declared execution scope")
    except (KeyError, ValueError, TypeError):
        issues.append("configure valid fixed acceptance gates")
    budget = task.get("budget", {})
    for key in ["max_candidates", "wall_seconds", "stage_timeout_s"]:
        value = budget.get(key)
        if type(value) is not int or value <= 0:
            issues.append("positive integer budget required: " + key)
    for key in ["latency_scope", "memory_scope", "workload_identity"]:
        if not task.get("measurement_protocol", {}).get(key):
            issues.append("configure measurement protocol: " + key)
    if task.get("scope") == "target_device":
        if not {"workload", "reference", "io_contract"} <= {a.get("kind") for a in task.get("assets", [])}:
            issues.append("workload/reference/IO identity manifests required")
    return issues


def load_project(directory, extra_roots=None):
    root = Path(directory).resolve()
    paths = {name: root / name for name in ["project.json", "task.json", "tools.json", "hypotheses.json"]}
    project, task, tools, hypotheses = [json.loads(paths[n].read_text()) for n in paths]
    roots = [str((root / p).resolve()) for p in project.get("skill_roots", [])] + list(extra_roots or [])
    overrides = {name: str((root / value).resolve()) for name, value in project.get("skill_metadata", {}).items()}
    selection = catalog.select(roots, task, overrides)
    issues = validate_task(task)
    for phase in PHASES_BY_KIND.get(task.get("kind"), PHASES):
        argv = tools.get(phase, {}).get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(x, str) for x in argv):
            issues.append("configure registered tool argv: " + phase)
        if task.get("target", {}).get("backend") == "qairt-htp" and phase in {"deploy", "public_quality", "public_performance", "evaluate"}:
            resources = tools.get(phase, {}).get("resources", [])
            if not resources or any(r not in project.get("resources", {}) for r in resources):
                issues.append("configure device resource lease: " + phase)
    if not selection["selected"]:
        issues.append("no applicable domain Skills selected")
    for item in task.get("assets", []):
        if not isinstance(item.get("path"), str) or not item["path"]:
            issues.append("configure task asset: " + str(item.get("kind")))
            continue
        path = (root / item["path"]).resolve()
        if not path.is_file() or (item.get("sha256") and digest(path) != item["sha256"]):
            issues.append("missing or changed task asset: " + item["path"])
    return {"root": root, "task": task, "tools": tools, "hypotheses": hypotheses, "project": project,
            "selection": selection, "issues": issues,
            "project_pins": [{"path": str(p), "sha256": digest(p)} for p in paths.values()]}


def planning_report(directory, extra_roots=None):
    value = load_project(directory, extra_roots)
    return {"ready": not value["issues"], "kind": value["task"]["kind"], "target": value["task"]["target"],
            "configuration_issues": value["issues"], "skill_selection": value["selection"],
            "phases": [{"phase": phase, "role": ROLES[phase]} for phase in PHASES_BY_KIND[value["task"]["kind"]]],
            "note": "Applicability matches are knowledge routing, not SDK support or device-execution proof"}


def validate_proposal(proposal):
    safe_name(proposal.get("id"), "proposal")
    if len(proposal["id"]) > 48:
        raise ValueError("proposal id too long")
    if not all(isinstance(proposal.get(k), str) and proposal[k] for k in ["hypothesis", "technique"]):
        raise ValueError("hypothesis and technique required")
    if not isinstance(proposal.get("parameters"), dict):
        raise ValueError("proposal parameters object required")
    def guard(value):
        if isinstance(value, dict):
            if set(value) & {"argv", "cwd", "env", "acceptance", "reference", "target", "resources", "tools", "budget"}:
                raise ValueError("proposal parameters cannot override execution or acceptance")
            for item in value.values():
                guard(item)
        elif isinstance(value, list):
            for item in value:
                guard(item)
    guard(proposal["parameters"])
    if set(proposal) - {"id", "hypothesis", "technique", "parameters", "on_failure", "advances"}:
        raise ValueError("proposal cannot override commands, target, references or acceptance")
    if not isinstance(proposal.get("on_failure", []), list):
        raise ValueError("on_failure must be a list of public failure categories")
    if any(c not in {"E_NUMERICAL", "E_STATE", "E_PERFORMANCE"} for c in proposal.get("on_failure", [])):
        raise ValueError("automatic replanning uses public development feedback only")


def candidate_plan(frozen: dict, proposal: dict, directory: Path, campaign_root: Path, feedback=None):
    task = frozen["task"]
    selected = frozen["selection"]["selected"]
    data_inputs = frozen["pins"] + [{"path": str(campaign_root / "campaign.json"), "sha256": digest(campaign_root / "campaign.json")},
                                  {"path": str(directory / "proposal.json"), "sha256": digest(directory / "proposal.json")}]
    task_path = campaign_root / "task.json"
    if feedback:
        data_inputs.append(feedback)
    stage_list, previous = [], None
    for phase in PHASES_BY_KIND[task["kind"]]:
        argv = [s.replace("{project}", frozen["project_root"]).replace("{task}", str(task_path))
                 .replace("{proposal}", str(directory / "proposal.json")) for s in frozen["tools"][phase]["argv"]]
        input_files = copy.deepcopy(data_inputs)
        for file in frozen["tools"][phase].get("inputs", []):
            input_files.append(file)
        skill_names = [s["name"] for s in selected if phase in s["metadata"]["phases"]]
        stage = {"id": phase, "role": ROLES[phase], "domain_phase": phase, "skill_names": skill_names,
                 "summary": proposal["hypothesis"] + " / " + phase,
                 "needs": [previous] if previous else [], "argv": argv,
                 "inputs": input_files, "resources": frozen["tools"][phase].get("resources", []),
                 "timeout_s": task["budget"]["stage_timeout_s"],
                 "outputs": [{"id": OUTPUTS[phase], "path": "{workspace}/" + OUTPUTS[phase] + ".json"}]}
        stage["outputs"] += frozen["tools"][phase].get("outputs", [])
        if phase == "evaluate":
            stage["role"] = "evaluator"
            stage["acceptance"] = {"measurements": "{workspace}/measurements.json", "contract": task["acceptance"]}
        stage_list.append(stage)
        previous = phase
        if phase in {"inventory", "public_quality", "public_performance"}:
            gate_id = phase + "_gate"
            stage_list.append({"id": gate_id, "role": "domain_contract_validator", "needs": [phase],
                "argv": ["{python}", "-m", "oak_forge.infra_gate", "--phase", phase,
                         "--task", str(task_path), "--metrics", "{workspace}/" + OUTPUTS[phase] + ".json",
                         "--feedback", "{workspace}/" + gate_id + ".json"],
                "inputs": data_inputs + [{"path": str(Path(__file__).with_name("infra_gate.py")),
                                         "sha256": digest(Path(__file__).with_name("infra_gate.py"))}],
                "timeout_s": 60, "outputs": [{"id": "feedback", "path": "{workspace}/" + gate_id + ".json"}]})
            previous = gate_id
    binding = frozen.get("goal_binding")
    return {"schema_version": 1, "name": "infra-" + proposal["id"], "goal": task["goal"],
            **({"goal_contract": binding["path"]} if binding else {}),
            "resources": frozen["resources"], "max_parallel": 1,
            "skill_roots": [s["path"] for s in selected], "stages": stage_list,
            "infra": {"kind": task["kind"], "target": task["target"], "workload": task["workload"],
                      "hypothesis": proposal, "development_feedback": feedback,
                      "skill_applicability": selected, "scope": task["scope"], "task": task}}
