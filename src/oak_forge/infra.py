"""Inference Infra task contracts, platform adapters and candidate workflows."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import sys

from . import catalog
from .acceptance import check
from .runtime.kernel import RuntimeErrorCode, checked_policy, digest, safe_name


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
# Public development gates used when a task does not declare acceptance.public.
DEFAULT_PUBLIC = {"public_quality": {"numeric_pass": "E_NUMERICAL", "state_exact": "E_STATE"},
                  "public_performance": {"latency_ms": "E_PERFORMANCE", "memory_bytes": "E_PERFORMANCE"}}
PUBLIC_CATEGORIES = {"public_quality": {"E_NUMERICAL", "E_STATE"}, "public_performance": {"E_PERFORMANCE"}}
# Platform adapters: which target fields inventory must prove, on which measurement scope.
ADAPTERS = {
    "qairt-htp": {"scope": "target_device", "identity": ["backend", "soc_model", "sdk_version", "htp_arch"],
                  "equal": {"backend_version": "sdk_version"}, "allowed": {"htp_arch": ["V81"]},
                  "accelerator_coverage": True, "device_resources": True},
    "cpu-fixture": {"scope": "cpu_protocol_fixture", "identity": ["backend", "soc_model", "sdk_version"],
                    "equal": {}, "allowed": {}, "accelerator_coverage": False, "device_resources": False}}
PHASES_BY_KIND = {kind: list(PHASES) for kind in KINDS}
PHASES_BY_KIND["compiler_deployment"] = [p for p in PHASES if p != "implement"]
# Phases that do not depend on a hypothesis may run once per campaign.
SHAREABLE = ["inventory", "reference", "profile"]
GATED = {"inventory", "public_quality", "public_performance"}
PUBLIC_FAILURES = {"E_NUMERICAL", "E_STATE", "E_PERFORMANCE"}


def shared_phases(task):
    declared = task.get("shared_phases", [])
    return [phase for phase in PHASES_BY_KIND[task["kind"]] if phase in declared]


def candidate_phases(task):
    shared = shared_phases(task)
    return [phase for phase in PHASES_BY_KIND[task["kind"]] if phase not in shared]


def stage_ids(phases):
    return [name for phase in phases for name in ([phase, phase + "_gate"] if phase in GATED else [phase])]


def adapter(task):
    """The built-in or task-declared platform adapter for the target backend, or None."""
    backend = (task.get("target") or {}).get("backend")
    declared = task.get("adapters")
    if backend in ADAPTERS:
        return ADAPTERS[backend]
    if isinstance(backend, str) and isinstance(declared, dict) and isinstance(declared.get(backend), dict):
        # A project adapter always means real hardware: only the built-in fixture may skip the accelerator.
        return {"scope": "target_device", "equal": {}, "allowed": {}, "accelerator_coverage": True,
                "device_resources": True, **declared[backend]}
    return None


def adapter_issues(task):
    issues = []
    declared = task.get("adapters", {})
    if not isinstance(declared, dict):
        return ["adapters must map a backend name to its adapter"]
    for name, spec in declared.items():
        strings = lambda value: isinstance(value, list) and all(isinstance(item, str) and item for item in value)
        if name in ADAPTERS:
            issues.append("built-in adapter cannot be redefined: " + name)
        elif (not isinstance(spec, dict) or set(spec) - {"identity", "equal", "allowed", "device_resources"}
              or not strings(spec.get("identity")) or not {"backend", "soc_model", "sdk_version"} <= set(spec["identity"])
              or not isinstance(spec.get("equal", {}), dict)
              or not all(isinstance(key, str) and isinstance(value, str) for key, value in spec.get("equal", {}).items())
              or not isinstance(spec.get("allowed", {}), dict) or not all(strings(v) for v in spec.get("allowed", {}).values())
              or type(spec.get("device_resources", True)) is not bool):
            issues.append("adapter needs identity fields including backend, soc_model and sdk_version: " + str(name))
    return issues


def public_gates(task, phase):
    """Ordered {metric: {rule, category}} that a public development phase must measure."""
    gates, declared = task["acceptance"]["gates"], task["acceptance"].get("public")
    if declared is None:
        return {name: {"rule": gates[name], "category": category} for name, category in DEFAULT_PUBLIC[phase].items()}
    return {name: {"rule": spec.get("rule", gates[name]), "category": spec["category"]}
            for name, spec in declared[phase].items()}


def public_issues(task):
    """Validate acceptance.public: which final gates are also measured on public development data."""
    gates, declared = task["acceptance"]["gates"], task["acceptance"].get("public")
    if declared is None:
        missing = [name for names in DEFAULT_PUBLIC.values() for name in names if name not in gates]
        return ["numerical/state/accelerator/latency/memory gates required"] if missing else []
    if not isinstance(declared, dict) or set(declared) != set(DEFAULT_PUBLIC):
        return ["acceptance.public needs public_quality and public_performance"]
    issues, seen = [], set()
    for phase, entries in declared.items():
        if not isinstance(entries, dict) or not entries:
            issues.append("acceptance.public needs at least one gate: " + phase)
            continue
        for name, spec in entries.items():
            if (name not in gates or name == "accelerator_coverage" or name in seen or not isinstance(spec, dict)
                    or set(spec) - {"category", "rule"} or spec.get("category") not in PUBLIC_CATEGORIES[phase]):
                issues.append("public gate needs a final gate of the same name and a public failure category: " + str(name))
                continue
            seen.add(name)
            if "rule" in spec:
                check({"gates": {name: spec["rule"]}}, {})
    categories = {spec.get("category") for entries in declared.values() if isinstance(entries, dict)
                  for spec in entries.values() if isinstance(spec, dict)}
    if not issues and not PUBLIC_FAILURES <= categories:
        issues.append("public gates must cover numerical, state and performance failures")
    return issues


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
            "shared_phases": list(SHAREABLE),
            "acceptance": {"gates": gates},
            "measurement_protocol": {"latency_scope": "CPU Python fixture" if fixture else None,
                "memory_scope": "Python tracemalloc peak" if fixture else None,
                "workload_identity": "fixture-v1" if fixture else None},
            "budget": {"max_candidates": 3, "wall_seconds": 3600, "stage_timeout_s": 600, "candidate_retries": 0},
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
    declared = adapter_issues(task)
    issues += declared
    platform = None if declared else adapter(task)
    if platform is None and not declared:
        issues.append("unregistered platform backend; declare its adapter in task.json adapters")
    elif platform:
        for name in platform["identity"]:
            if target.get(name) in (None, "", "unconfirmed") and "configure target." + name not in issues:
                issues.append("configure target." + name)
        for name, allowed in platform["allowed"].items():
            if target.get(name) not in allowed:
                issues.append("adapter %s supports target.%s in %s; declare another adapter for a different target"
                              % (target.get("backend"), name, allowed))
        if task.get("scope") != platform["scope"]:
            issues.append("backend %s requires measurement scope %s" % (target.get("backend"), platform["scope"]))
    try:
        gates = task["acceptance"]["gates"]
        check(task["acceptance"], {})
        issues += public_issues(task)
        if any(name in gates and gates[name] != {"equals": True} for name in ("numeric_pass", "state_exact")):
            issues.append("numerical and state correctness gates must require true")
        if platform and gates.get("accelerator_coverage") != {"equals": platform["accelerator_coverage"]}:
            issues.append("accelerator coverage gate must match the declared execution scope")
    except (KeyError, ValueError, TypeError, AttributeError):
        issues.append("configure valid fixed acceptance gates")
    budget = task.get("budget", {})
    for key in ["max_candidates", "wall_seconds", "stage_timeout_s", "queue_timeout_s", "router_calls"]:
        value = budget.get(key, 1 if key in ("queue_timeout_s", "router_calls") else None)
        if type(value) is not int or value <= 0:
            issues.append("positive integer budget required: " + key)
    retries = budget.get("candidate_retries", 0)
    if type(retries) is not int or not 0 <= retries <= 10:
        issues.append("candidate_retries must be an integer 0..10")
    shared = task.get("shared_phases", [])
    if not isinstance(shared, list) or any(phase not in SHAREABLE for phase in shared) or len(shared) != len(set(shared)):
        issues.append("shared_phases may only list inventory, reference and profile")
    objective = task.get("objective")
    try:
        measured = list(public_gates(task, "public_performance"))
    except (KeyError, TypeError, AttributeError):
        measured = []
    if objective is not None and (not isinstance(objective, dict) or set(objective) != {"metric", "direction"}
                                  or objective["metric"] not in measured
                                  or objective["direction"] not in ("min", "max")):
        issues.append("objective needs a public performance metric and a min/max direction")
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
    names = lambda value: isinstance(value, list) and all(isinstance(item, str) and item and "=" not in item for item in value)
    if not names(project.get("env_passthrough", [])):
        issues.append("env_passthrough must list environment variable names: project.json")
    if project.get("resource_policy") is not None:
        try:
            checked_policy(project["resource_policy"])
        except RuntimeErrorCode:
            issues.append("resource_policy needs requires/implies/yields_to maps of resource names")
    shared = task.get("shared_phases") if isinstance(task.get("shared_phases"), list) else []
    for phase in PHASES_BY_KIND.get(task.get("kind"), PHASES):
        argv = tools.get(phase, {}).get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(x, str) for x in argv):
            issues.append("configure registered tool argv: " + phase)
        elif phase in shared and any("{proposal}" in x or "{parent}" in x for x in argv):
            issues.append("shared phase cannot depend on a proposal: " + phase)
        retries = tools.get(phase, {}).get("retries", 0)
        if type(retries) is not int or not 0 <= retries <= 5:
            issues.append("tool retries must be an integer 0..5: " + phase)
        elif retries and phase == "evaluate":
            issues.append("the independent evaluator is never retried automatically")
        if tools.get(phase, {}).get("capture", "stdout") != "stdout":
            issues.append("tool capture may only be stdout: " + phase)
        if not names(tools.get(phase, {}).get("env_passthrough", [])):
            issues.append("env_passthrough must list environment variable names: " + phase)
        timeout = tools.get(phase, {}).get("timeout_s", 1)
        if type(timeout) not in (int, float) or not 0 < timeout <= 7 * 86400:
            issues.append("tool timeout_s must be a positive number of seconds: " + phase)
        if (adapter(task) or {}).get("device_resources") and phase in {"deploy", "public_quality", "public_performance", "evaluate"}:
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
    if set(proposal) - {"id", "hypothesis", "technique", "parameters", "on_failure", "advances",
                        "parent", "priority", "on_accepted"}:
        raise ValueError("proposal cannot override commands, target, references or acceptance")
    if not isinstance(proposal.get("on_failure", []), list):
        raise ValueError("on_failure must be a list of public failure categories")
    if any(c not in PUBLIC_FAILURES for c in proposal.get("on_failure", [])):
        raise ValueError("automatic replanning uses public development feedback only")
    if type(proposal.get("priority", 0)) is not int:
        raise ValueError("priority must be an integer")
    if type(proposal.get("on_accepted", False)) is not bool:
        raise ValueError("on_accepted must be a boolean")
    if proposal.get("on_accepted") and proposal.get("on_failure"):
        raise ValueError("a proposal follows a public failure or an acceptance, not both")
    if "parent" in proposal:
        if safe_name(proposal["parent"], "proposal") == proposal["id"]:
            raise ValueError("a proposal cannot be its own parent")
        if not proposal.get("on_failure") and not proposal.get("on_accepted"):
            raise ValueError("a child proposal follows its parent's public failure or acceptance")


def _pins(link):
    pins = list(link.get("receipts", {}).values())
    pins += [item for items in link.get("outputs", {}).values() for item in items]
    return pins + ([link["outcome"]] if "outcome" in link else [])


def _chain(frozen, phases, task_path, data_inputs, values, label):
    task, selected = frozen["task"], frozen["selection"]["selected"]
    gate = Path(__file__).with_name("infra_gate.py")
    # A tool's inputs belong to its own phase. Other stages neither pin nor are handed them,
    # so development stages are not given the evaluator's held-out inputs.
    private = {item["path"] for tool in frozen["tools"].values() for item in tool.get("inputs", [])}
    data_inputs = [item for item in data_inputs if item["path"] not in private]
    stage_list, previous = [], None
    for phase in phases:
        tool = frozen["tools"][phase]
        argv = tool["argv"]
        for key, value in values.items():
            argv = [text.replace(key, value) for text in argv]
        stage = {"id": phase, "role": ROLES[phase], "domain_phase": phase,
                 "skill_names": [s["name"] for s in selected if phase in s["metadata"]["phases"]],
                 "summary": label + " / " + phase,
                 "needs": [previous] if previous else [], "argv": argv,
                 "inputs": copy.deepcopy(data_inputs) + list(tool.get("inputs", [])),
                 "resources": tool.get("resources", []),
                 "timeout_s": tool.get("timeout_s", task["budget"]["stage_timeout_s"]),
                 # Bound the wait for device leases; a stage that never started is safe to cancel or retry.
                 **({"queue_timeout_s": task["budget"]["queue_timeout_s"]}
                    if "queue_timeout_s" in task["budget"] and tool.get("resources") else {}),
                 "outputs": [{"id": OUTPUTS[phase], "path": "{workspace}/" + OUTPUTS[phase] + ".json"}]
                            + tool.get("outputs", [])}
        if tool.get("retries"):
            stage["retries"] = tool["retries"]
        if tool.get("env_passthrough"):
            stage["env_passthrough"] = tool["env_passthrough"]
        if tool.get("capture") == "stdout":
            # For a tool run under another identity: it prints the phase JSON and needs no write access.
            stage["stdout_output"] = OUTPUTS[phase]
        if phase == "evaluate":
            stage["role"] = "evaluator"
            stage["acceptance"] = {"measurements": "{workspace}/measurements.json", "contract": task["acceptance"]}
        stage_list.append(stage)
        previous = phase
        if phase in GATED:
            gate_id = phase + "_gate"
            stage_list.append({"id": gate_id, "role": "domain_contract_validator", "needs": [phase],
                "argv": ["{python}", "-m", "oak_forge.infra_gate", "--phase", phase,
                         "--task", str(task_path), "--metrics", "{workspace}/" + OUTPUTS[phase] + ".json",
                         "--feedback", "{workspace}/" + gate_id + ".json"],
                "inputs": data_inputs + [{"path": str(gate), "sha256": digest(gate)}],
                "timeout_s": 60, "outputs": [{"id": "feedback", "path": "{workspace}/" + gate_id + ".json"}]})
            previous = gate_id
    return stage_list


def _infra(frozen, **extra):
    task = frozen["task"]
    return {"kind": task["kind"], "target": task["target"], "workload": task["workload"],
            "skill_applicability": frozen["selection"]["selected"], "scope": task["scope"], "task": task, **extra}


def shared_plan(frozen: dict, directory: Path, campaign_root: Path):
    """Candidate-independent phases, run once and pinned by every candidate."""
    task = frozen["task"]
    task_path = campaign_root / "task.json"
    data_inputs = frozen["pins"] + [{"path": str(campaign_root / "campaign.json"),
                                     "sha256": digest(campaign_root / "campaign.json")}]
    binding = frozen.get("goal_binding")
    if binding:
        # A changed goal must stop shared work exactly as it stops a bound candidate.
        data_inputs.append({"path": binding["path"], "sha256": binding["sha256"]})
    values = {"{project}": frozen["project_root"], "{task}": str(task_path), "{shared}": str(directory)}
    return {"schema_version": 1, "name": "infra-shared", "goal": task["goal"],
            "resources": frozen["resources"], "max_parallel": 1,
            "env_passthrough": frozen.get("env_passthrough", []),
            **({"resource_policy": frozen["resource_policy"]} if frozen.get("resource_policy") else {}),
            "skill_roots": [s["path"] for s in frozen["selection"]["selected"]],
            "stages": _chain(frozen, shared_phases(task), task_path, data_inputs, values, "campaign shared phase"),
            "infra": _infra(frozen, shared_phases=shared_phases(task))}


def candidate_plan(frozen: dict, proposal: dict, directory: Path, campaign_root: Path, feedback=None,
                   shared=None, parent=None):
    task = frozen["task"]
    data_inputs = frozen["pins"] + [{"path": str(campaign_root / "campaign.json"), "sha256": digest(campaign_root / "campaign.json")},
                                  {"path": str(directory / "proposal.json"), "sha256": digest(directory / "proposal.json")}]
    task_path = campaign_root / "task.json"
    if feedback:
        data_inputs.append(feedback)
    for link in (shared, parent):
        if link:
            data_inputs += _pins(link)
    # Without shared phases {shared} is the candidate itself, so one tool command fits both layouts.
    values = {"{project}": frozen["project_root"], "{task}": str(task_path),
              "{proposal}": str(directory / "proposal.json"),
              "{shared}": shared["workspace"] if shared else str(directory),
              "{parent}": parent["workspace"] if parent else ""}
    binding = frozen.get("goal_binding")
    return {"schema_version": 1, "name": "infra-" + proposal["id"], "goal": task["goal"],
            **({"goal_contract": binding["path"]} if binding else {}),
            "resources": frozen["resources"], "max_parallel": 1,
            "env_passthrough": frozen.get("env_passthrough", []),
            **({"resource_policy": frozen["resource_policy"]} if frozen.get("resource_policy") else {}),
            "external_stages": stage_ids(shared_phases(task)) if shared else [],
            "skill_roots": [s["path"] for s in frozen["selection"]["selected"]],
            "stages": _chain(frozen, candidate_phases(task) if shared else PHASES_BY_KIND[task["kind"]],
                             task_path, data_inputs, values, proposal["hypothesis"]),
            "infra": _infra(frozen, hypothesis=proposal, development_feedback=feedback, shared=shared, parent=parent)}
