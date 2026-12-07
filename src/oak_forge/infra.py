"""Inference Infra task contracts, platform adapters and candidate workflows."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import shutil
import sys

from . import catalog, discipline
from .acceptance import check
from .runtime.kernel import RuntimeErrorCode, checked_hooks, checked_policy, digest, safe_name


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
                    "equal": {}, "allowed": {}, "accelerator_coverage": False, "device_resources": False},
    # Real measurements taken on a CPU host: no accelerator, but evidence files are verified
    # and real asset manifests are required, exactly as on a device. "No accelerator" and
    # "evidence unchecked" are separate statements; only the protocol fixture skips evidence.
    "cpu-measured": {"scope": "cpu_measured", "identity": ["backend", "soc_model", "sdk_version"],
                     "equal": {}, "allowed": {}, "accelerator_coverage": False, "device_resources": False},
    # An NVIDIA GPU, inventoried with `oak-forge probe --cuda`: soc_model is the product name nvidia-smi reports
    # ("NVIDIA H20"), sdk_version the CUDA version of the driver ("12.4"), compute_capability e.g. "9.0".
    # gpu_uuid and driver_version are compared only when the target names them; the inventory must report
    # no other process on the GPU (foreign_processes == []); allow_tf32, when the target names it, must be
    # reported by the final evaluation with the same value.
    "cuda-gpu": {"scope": "target_device", "identity": ["backend", "soc_model", "sdk_version", "compute_capability"],
                 "equal": {}, "allowed": {}, "accelerator_coverage": True, "device_resources": True,
                 "optional_identity": ["gpu_uuid", "driver_version"], "clean": ["foreign_processes"],
                 "final_identity": ["allow_tf32"]}}
MEASURED_SCOPES = {"target_device", "cpu_measured"}
# How a paired gate is computed from the Worker's same-job pairs, the keys each one takes,
# the keys it requires, and which side of the gate it may be judged on.
#   ratio             geometric-mean candidate/baseline ratio widened by the range of the pairs
#   ratio_bound       one-sided Student-t confidence bound on the geometric-mean ratio
#   discordant_sign   exact one-sided sign test that the candidate wins more 0/1 items (a p-value)
#   paired_difference one-sided score lower confidence bound on candidate minus baseline accuracy
# A two-sided test cannot be a gate: it passes a large loss exactly as it passes a large gain.
PAIRED_STATISTICS = {"ratio": {"min_pairs", "noise_floor"}, "ratio_bound": {"min_pairs", "confidence"},
                     "discordant_sign": {"min_pairs"}, "paired_difference": {"min_pairs", "confidence"}}
PAIRED_REQUIRED = {"ratio_bound": {"confidence"}, "paired_difference": {"confidence"}}
PAIRED_SIDES = {"ratio": {"min", "max"}, "ratio_bound": {"min", "max"},
                "discordant_sign": {"max"}, "paired_difference": {"min"}}
PHASES_BY_KIND = {kind: list(PHASES) for kind in KINDS}
PHASES_BY_KIND["compiler_deployment"] = [p for p in PHASES if p != "implement"]
# Phases that do not depend on a hypothesis may run once per campaign.
SHAREABLE = ["inventory", "reference", "profile"]
# Phases at which work made outside a campaign may enter a candidate's chain (infra submit). The
# phases before them that prove the platform or calibrate a gate still run; every later one does too.
SUBMISSION_ENTRIES = ("implement", "compile", "deploy")
GATED = {"inventory", "public_quality", "public_performance"}
PUBLIC_FAILURES = {"E_NUMERICAL", "E_STATE", "E_PERFORMANCE"}
NOT_PROMOTED = "E_NOT_PROMOTED"
# The phases that produce what is judged. A candidate whose produced artifacts are byte-identical
# to those of a candidate this campaign already judged is closed as E_NO_OP before any measurement.
PRODUCER_PHASES = SUBMISSION_ENTRIES
NO_OP, NO_OP_GATE = "E_NO_OP", "artifact_gate"
MEASURED_PHASES = ("public_quality", "public_performance", "evaluate")


def shared_phases(task):
    declared = task.get("shared_phases", [])
    return [phase for phase in PHASES_BY_KIND[task["kind"]] if phase in declared]


def candidate_phases(task):
    shared = shared_phases(task)
    return [phase for phase in PHASES_BY_KIND[task["kind"]] if phase not in shared]


def gated(task, phase):
    """Is this phase followed by a framework gate? implement is, once the task declares discipline."""
    return phase in GATED or (phase == "implement" and isinstance((task or {}).get("discipline"), dict))


def submission_entries(task):
    """Phases at which a submission may enter this task's candidate chain."""
    return [phase for phase in candidate_phases(task) if phase in SUBMISSION_ENTRIES]


def submission_replaces(task, entry):
    """The candidate phases a submission entering at `entry` stands in for: the entry and every
    earlier candidate phase except inventory, reference and profile, which still run."""
    entries = submission_entries(task)
    if entry not in entries:
        raise ValueError("a submission enters at one of: " + ", ".join(entries) if entries
                         else "this task has no phase a submission can enter at")
    phases = candidate_phases(task)
    return [phase for phase in phases[:phases.index(entry) + 1] if phase not in SHAREABLE]


def submission_slots(task, tools, entry):
    """The files a submission entering at `entry` may supply, by name: the outputs the replaced
    phases' tools declare and those phases' own records. Required are the entry tool's declared
    outputs, because later tools read them. name -> {"phase", "target", "required"}."""
    slots = {}
    for phase in submission_replaces(task, entry):
        declared = [(OUTPUTS[phase], "{workspace}/" + OUTPUTS[phase] + ".json", False)]
        declared += [(item.get("id"), item.get("path"), phase == entry) for item in tools.get(phase, {}).get("outputs", [])]
        for name, path, required in declared:
            target = path[len("{workspace}/"):] if isinstance(path, str) and path.startswith("{workspace}/") else None
            if target is None or not target or Path(target).is_absolute() or ".." in Path(target).parts or "{" in target:
                if required:
                    raise ValueError("%s declares output %s outside {workspace}/, where a submission cannot place it"
                                     % (phase, name))
                continue
            if name in slots:
                raise ValueError("output %s is declared by two phases; a submission could not tell them apart" % name)
            slots[name] = {"phase": phase, "target": target, "required": required}
    return slots


def _declared_artifacts(tools, phases):
    """{phase: [workspace-relative path]} of the outputs the producer phases' tools declare."""
    declared = {}
    for phase in phases:
        if phase not in PRODUCER_PHASES:
            continue
        for item in (tools.get(phase) or {}).get("outputs", []):
            path = item.get("path") if isinstance(item, dict) else None
            relative = path[len("{workspace}/"):] if isinstance(path, str) and path.startswith("{workspace}/") else ""
            if relative and "{" not in relative and ".." not in Path(relative).parts:
                declared.setdefault(phase, []).append(relative)
    return declared


def judged_artifacts(task, tools, phases):
    """The files the no-op check compares (workspace-relative), or [] when there is nothing to compare.

    By default: the outputs declared by the last producer phase of the chain that declares any,
    which is what the measuring phases consume. `task.no_op` may name them ({"artifacts": [...]})
    or turn the check off (false). Phase records (implementation.json, build.json) are never
    compared: they can hold anything, and identical records do not mean identical work."""
    setting = task.get("no_op", True)
    if setting is False:
        return []
    declared = _declared_artifacts(tools, phases)
    if isinstance(setting, dict):
        known = {path for paths in declared.values() for path in paths}
        return [path for path in setting.get("artifacts", []) if path in known]
    last = [phase for phase in phases if phase in declared]
    return declared[last[-1]] if last else []


def no_op_issues(task, tools):
    setting = task.get("no_op", True)
    if setting is True or setting is False:
        return []
    if (not isinstance(setting, dict) or set(setting) != {"artifacts"} or not isinstance(setting["artifacts"], list)
            or not setting["artifacts"] or any(not isinstance(item, str) or not item for item in setting["artifacts"])):
        return ["no_op is true, false or {\"artifacts\": [paths]}: the produced files to compare with judged candidates"]
    known = {path for paths in _declared_artifacts(tools, PHASES).values() for path in paths}
    unknown = [path for path in setting["artifacts"] if path not in known]
    return (["no_op names files no implement, compile or deploy tool declares under {workspace}/: " + ", ".join(unknown)]
            if unknown else [])


def stage_ids(phases, task=None, tools=None):
    """Stage ids of these phases in order: an optional negative test, the phase, an optional gate."""
    names = []
    for phase in phases:
        names += [phase + "_canary"] if (tools or {}).get(phase, {}).get("canary") else []
        names += [phase, phase + "_gate"] if gated(task, phase) else [phase]
    return names


def known_terms(task, proposal=None):
    """Identifiers the task itself declares: gate names, phases, categories, the target's fields.

    The workload description is prose and is deliberately left out: that is where a project's
    jargon is written first, and repeating a term there does not define it.
    """
    section = lambda value: value if isinstance(value, dict) else {}
    values = list(section(section(task.get("acceptance")).get("gates"))) + PHASES + sorted(PUBLIC_FAILURES) + [NOT_PROMOTED]
    values += [discipline.CATEGORY] + list(section(task.get("adapters")))
    values += list(section(task.get("target")).values())
    if proposal:
        parameters = section(proposal.get("parameters"))
        values += [proposal.get("id"), proposal.get("technique")] + list(parameters) + list(parameters.values())
    return discipline.words(values)


def term_issues(task, proposal):
    """Undefined coined terms in a hypothesis, when the task keeps a glossary."""
    glossary = (task.get("discipline") or {}).get("glossary") if isinstance(task.get("discipline"), dict) else None
    if glossary is None or not isinstance(proposal, dict) or not isinstance(proposal.get("hypothesis"), str):
        return []  # a malformed proposal is reported by validate_proposal
    text = proposal["hypothesis"] + ("\n" + proposal["rationale"] if isinstance(proposal.get("rationale"), str) else "")
    terms = discipline.undefined_terms(text, glossary, known_terms(task, proposal))
    return ["hypothesis %s uses undefined terms (%s): add them to discipline.glossary or write TERM (meaning)"
            % (proposal.get("id"), ", ".join(terms))] if terms else []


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
                    or set(spec) - {"category", "rule", "calibrate"} or spec.get("category") not in PUBLIC_CATEGORIES[phase]):
                issues.append("public gate needs a final gate of the same name and a public failure category: " + str(name))
                continue
            seen.add(name)
            if "rule" in spec:
                check({"gates": {name: spec["rule"]}}, {})
                looser = looser_sides(spec["rule"], gates[name])
                if looser:
                    # Passing the public gates is what sends a candidate to the held-out data, so
                    # the public rule is the promotion rule. One looser than the final gate
                    # promotes candidates the development data already places past the final
                    # threshold, and each of them spends a held-out read to learn what was known.
                    issues.append("public gate %s %s is looser than its final gate %s on %s: a candidate the development "
                                  "data already places past the final threshold would be sent to the held-out data; "
                                  "tighten the public rule or leave it out to inherit the final rule"
                                  % (name, json.dumps(spec["rule"], sort_keys=True),
                                     json.dumps(gates[name], sort_keys=True), "/".join(looser)))
            if "calibrate" in spec:
                # The public tolerance is measured, not chosen: a multiple of how much the
                # reference disagrees with itself, never looser than the final gate.
                number = lambda value, low: type(value) in (int, float) and value >= low
                calibrate = spec["calibrate"]
                if ("rule" in spec or not isinstance(calibrate, dict) or set(calibrate) - {"factor", "floor", "min_samples"}
                        or not number(calibrate.get("factor", 2.0), 1) or not number(calibrate.get("floor", 0.0), 0)
                        or type(calibrate.get("min_samples", 3)) is not int or calibrate.get("min_samples", 3) < 2
                        or set(gates[name]) != {"max"} or name in task["acceptance"].get("paired", {})):
                    issues.append("calibrate needs factor >= 1, floor >= 0, min_samples >= 2 and a final max gate: " + name)
    categories = {spec.get("category") for entries in declared.values() if isinstance(entries, dict)
                  for spec in entries.values() if isinstance(spec, dict)}
    if not issues and not PUBLIC_FAILURES <= categories:
        issues.append("public gates must cover numerical, state and performance failures")
    return issues


SAME_JOB_STATISTICS = ("ratio", "ratio_bound")


def same_job_possible(task, spec):
    """Can this promotion rule time the challenger against the incumbent in one job? It needs beats_incumbent,
    direction min and a metric judged as a paired ratio or ratio_bound gate."""
    paired = ((task.get("acceptance") or {}).get("paired") or {}).get(spec.get("metric"))
    return (spec.get("beats_incumbent") is True and spec.get("direction") == "min"
            and isinstance(paired, dict) and paired.get("statistic") in SAME_JOB_STATISTICS)


def same_job(task, phase):
    """Does promotion in this phase time the challenger against the incumbent in the same job?

    The default since v0.4.2 wherever it is possible; `promote.<phase>.paired_with_incumbent: false` compares across
    jobs instead. Between jobs the load can move a challenger/baseline ratio by more than any gain worth promoting:
    on an exclusive GPU the same kernel's public ratio ranged 0.048-0.098 across separate jobs; on a shared GPU the
    Welch comparison between jobs (v0.4.1's default) promoted an identical kernel in up to 21% of decisions, and in
    56-68% while the load switched, where same-job timing promoted it in 0 of 240 at a 2% margin; and in the agent
    study with rounds v0.4.0's comparison between jobs promoted 4 challengers that were not faster, same-job timing
    none in 31 decisions."""
    spec = ((task.get("acceptance") or {}).get("promote") or {}).get(phase)
    if not isinstance(spec, dict):
        return False
    if "paired_with_incumbent" in spec:
        return spec["paired_with_incumbent"] is True
    return same_job_possible(task, spec)


def cross_job_promotion(task):
    """Promotion rules that compare a challenger with candidates measured in other jobs, per phase."""
    found = {}
    for phase, spec in ((task.get("acceptance") or {}).get("promote") or {}).items():
        if not isinstance(spec, dict):
            continue
        rules = (["top_k"] if spec.get("top_k") is not None else []) + \
                (["beats_incumbent"] if spec.get("beats_incumbent") is True and not same_job(task, phase) else [])
        if rules:
            found[phase] = rules
    return found


def promote_issues(task):
    """Validate optional acceptance.promote: tiered funnel gates that filter candidates before
    expensive downstream public checks or held-out evaluation (e.g. fast KL proxy -> long generation -> eval)."""
    declared = (task.get("acceptance") or {}).get("promote")
    if declared is None:
        return []
    if not isinstance(declared, dict) or not declared or set(declared) - {"public_quality", "public_performance"}:
        return ["acceptance.promote must map public_quality and/or public_performance to promotion rules"]
    issues = []
    for phase, spec in declared.items():
        try:
            measured = set(public_gates(task, phase))
        except (KeyError, TypeError, AttributeError):
            measured = set()
        if not isinstance(spec, dict) or set(spec) - {"metric", "direction", "top_k", "beats_incumbent", "min_relative_gain",
                                                      "confidence", "paired_with_incumbent"}:
            issues.append("acceptance.promote.%s takes metric, direction, top_k, beats_incumbent, min_relative_gain, "
                          "confidence, paired_with_incumbent" % phase)
            continue
        if "paired_with_incumbent" in spec:
            if type(spec["paired_with_incumbent"]) is not bool:
                issues.append("acceptance.promote.%s.paired_with_incumbent must be true or false (true is the default "
                              "wherever it is possible)" % phase)
            elif spec["paired_with_incumbent"] and not same_job_possible(task, spec):
                issues.append("acceptance.promote.%s.paired_with_incumbent: true needs beats_incumbent, direction min and "
                              "a metric judged as a paired ratio or ratio_bound gate; the %s tool then times the "
                              "challenger against {incumbent} in the same job and reports pairs[METRIC@incumbent]"
                              % (phase, phase))
        if "confidence" in spec and (type(spec["confidence"]) not in (int, float) or not 0.5 < spec["confidence"] < 1):
            issues.append("acceptance.promote.%s.confidence must be a number in (0.5, 1)" % phase)
        metric, direction = spec.get("metric"), spec.get("direction")
        if metric not in measured or direction not in ("min", "max"):
            issues.append("acceptance.promote.%s needs a metric measured in %s and min/max direction" % (phase, phase))
        top_k = spec.get("top_k")
        beats = spec.get("beats_incumbent", False)
        gain = spec.get("min_relative_gain", 0.0)
        if top_k is None and beats is not True:
            issues.append("acceptance.promote.%s must set top_k (positive int) and/or beats_incumbent: true" % phase)
        if top_k is not None and (type(top_k) is not int or top_k < 1):
            issues.append("acceptance.promote.%s.top_k must be a positive integer" % phase)
        if type(beats) is not bool:
            issues.append("acceptance.promote.%s.beats_incumbent must be true or false" % phase)
        if type(gain) not in (int, float) or gain < 0 or gain >= 1:
            issues.append("acceptance.promote.%s.min_relative_gain must be a number in [0, 1)" % phase)
    return issues


def looser_sides(rule, final):
    """The sides on which a public rule admits a value its final gate refuses.

    With a paired statistic the public value is the final gate's own statistic computed on the
    development pairs; with fewer development pairs its bound is wider, so the same threshold
    is the stricter screen there. A threshold that is looser on top of that is what this finds.
    """
    if "equals" in final:
        return [] if "equals" in rule and rule["equals"] == final["equals"] else ["equals"]
    number = lambda value: type(value) in (int, float)
    sides = []
    for side, tighter in (("min", lambda public, fixed: public >= fixed), ("max", lambda public, fixed: public <= fixed)):
        if side not in final:
            continue
        if side not in rule or not (number(rule[side]) and number(final[side]) and tighter(rule[side], final[side])):
            sides.append(side)
    return sides


def unscreened_gates(task):
    """Final gates that no public gate measures: the first time a candidate meets them is a held-out read.

    accelerator_coverage is left out: it is decided by the declared scope, not measured per candidate."""
    try:
        gates, declared = task["acceptance"]["gates"], task["acceptance"].get("public")
        measured = ({name for entries in declared.values() for name in entries} if isinstance(declared, dict)
                    else {name for names in DEFAULT_PUBLIC.values() for name in names})
    except (KeyError, TypeError, AttributeError):
        return []
    return sorted(name for name in gates if name not in measured and name != "accelerator_coverage")


def paired_issues(task):
    """Validate acceptance.paired: how the framework turns same-job pairs into a gate value.

    The statistic is named explicitly and has no default. A gate on a quantity that is not a
    ratio -- a p-value, a count, a score difference -- must never be silently judged as one,
    so an unlabelled pairing rule is a configuration issue rather than a ratio by default.
    """
    gates, declared = task["acceptance"]["gates"], task["acceptance"].get("paired", {})
    if not isinstance(declared, dict):
        return ["acceptance.paired must map a gate name to its pairing rule"]
    issues = []
    for name, spec in declared.items():
        statistic = spec.get("statistic") if isinstance(spec, dict) else None
        if statistic not in PAIRED_STATISTICS:
            issues.append("paired gate needs an explicit statistic (%s): %s"
                          % ("/".join(sorted(PAIRED_STATISTICS)), name))
            continue
        if (name not in gates or len(set(gates[name]) & {"min", "max"}) != 1 or set(gates[name]) - {"min", "max"}
                or set(spec) - {"statistic"} - PAIRED_STATISTICS[statistic]
                or type(spec.get("min_pairs", 3)) is not int or spec.get("min_pairs", 3) < 2
                or type(spec.get("noise_floor", 0.015)) not in (int, float) or not 0 <= spec.get("noise_floor", 0.015) < 1):
            issues.append("paired gate needs a final min or max gate, min_pairs >= 2 and 0 <= noise_floor < 1: " + str(name))
            continue
        missing = PAIRED_REQUIRED.get(statistic, set()) - set(spec)
        if missing:
            issues.append("paired gate %s needs %s; a confidence level has no default" % (name, ", ".join(sorted(missing))))
            continue
        confidence = spec.get("confidence", 0.95)
        if type(confidence) is not float or not 0.5 < confidence < 1:
            issues.append("paired gate confidence must be a number strictly between 0.5 and 1: " + str(name))
            continue
        side = next(iter(set(gates[name]) & {"min", "max"}))
        if side not in PAIRED_SIDES[statistic]:
            # A p-value passes below its level; a lower confidence bound passes above its margin.
            issues.append("paired gate %s with statistic %s is judged with %s, not %s"
                          % (name, statistic, "/".join(sorted(PAIRED_SIDES[statistic])), side))
            continue
        threshold = gates[name][side]
        if statistic == "discordant_sign" and not 0 < threshold < 1:
            issues.append("discordant_sign gate is a p-value level strictly between 0 and 1: " + str(name))
        if statistic == "paired_difference" and not -1 < threshold < 1:
            issues.append("paired_difference gate is an accuracy-difference margin strictly between -1 and 1: " + str(name))
    return issues


def calibrated(task):
    """Does any public gate take its tolerance from the reference phase?"""
    declared = task["acceptance"].get("public") or {}
    return any("calibrate" in spec for entries in declared.values() for spec in entries.values())


def release_manifest():
    """The recorded release this installation can be compared against, or None.

    Only a source tree carries evidence/release-validation.json; an installed wheel does not,
    and then no byte-level statement about which release this is can be made at all.
    """
    path = Path(__file__).resolve().parents[2] / "evidence/release-validation.json"
    try:
        recorded = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    files = recorded.get("source_files_sha256")
    return None if not isinstance(files, dict) else {"path": path, "release": recorded.get("release"), "files": files}


def release_state(pins):
    """Compare the framework source this campaign just pinned against the recorded release.

    A pin says "these bytes did not change during this campaign". It does not say which
    version of the deciding arithmetic they are: the anchor is whatever was on disk at
    freeze time. This records that difference instead of leaving it unstated. Development
    drift is normal and never refuses a run -- the point is that it is written down.
    """
    manifest = release_manifest()
    if manifest is None:
        return {"release": None, "verified": False,
                "note": "no release manifest in this installation; the framework source version is unrecorded"}
    package = Path(__file__).resolve().parent
    frozen = {}
    for pin in pins:
        path = Path(pin["path"])
        if path.is_relative_to(package) and path.suffix == ".py":
            frozen["src/" + str(path.relative_to(package.parent))] = pin["sha256"]
    # Only the executable framework sources, because those are what a campaign pins. The
    # whole recorded release, data files included, is scripts/release_check.py's business.
    recorded = {name: sha for name, sha in manifest["files"].items()
                if name.startswith("src/") and name.endswith(".py")}
    changed = sorted(name for name, sha in recorded.items() if name in frozen and frozen[name] != sha)
    absent, unlisted = sorted(set(recorded) - set(frozen)), sorted(set(frozen) - set(recorded))
    return {"release": manifest["release"], "manifest": str(manifest["path"]),
            "verified": not (changed or absent or unlisted),
            "matched": sorted(name for name, sha in recorded.items() if frozen.get(name) == sha),
            "changed": changed, "absent": absent, "unlisted": unlisted,
            "note": "changed/absent/unlisted files are expected between releases; they mean the pinned "
                    "arithmetic is not the released arithmetic, not that anything was tampered with"}


def interfaces(root, task):
    """Interface contracts this task provides or requires. Returns (loaded, issues).

    A contract is a versioned file both sides freeze: named conditions, each an acceptance
    rule. A condition counts only when this task has a final gate with exactly that rule and
    measures it on public data too, so a boundary the other side relies on is never just
    written down: it is judged by the framework on every candidate.
    """
    declared = task.get("interfaces", [])
    if not isinstance(declared, list):
        return [], ["interfaces must list interface contracts"]
    section = lambda value: value if isinstance(value, dict) else {}
    acceptance = section(task.get("acceptance"))
    gates, public = section(acceptance.get("gates")), acceptance.get("public")
    measured = ({name for entries in public.values() if isinstance(entries, dict) for name in entries}
                if isinstance(public, dict) else {name for names in DEFAULT_PUBLIC.values() for name in names})
    loaded, issues = [], []
    for entry in declared:
        name = entry.get("name") if isinstance(entry, dict) else None
        if (not isinstance(name, str) or not name or set(entry) - {"name", "path", "role", "version"}
                or not isinstance(entry.get("path"), str) or entry.get("role") not in ("provides", "requires")):
            issues.append("interface needs name, path and role provides/requires: " + str(name))
            continue
        path = (root / entry["path"]).resolve()
        try:
            contract = json.loads(path.read_text())
        except (OSError, ValueError):
            issues.append("interface contract unreadable: " + name)
            continue
        conditions = contract.get("conditions") if isinstance(contract, dict) else None
        if (not isinstance(conditions, dict) or not conditions or contract.get("interface") != name
                or type(contract.get("version")) is not int
                or any(not isinstance(item, dict) or not isinstance(item.get("rule"), dict) for item in conditions.values())):
            issues.append("interface contract needs interface, an integer version and conditions with rules: " + name)
            continue
        if "version" in entry and entry["version"] != contract["version"]:
            issues.append("interface %s is version %s; the task expects version %s"
                          % (name, contract["version"], entry["version"]))
        for condition, item in conditions.items():
            if gates.get(condition) != item["rule"]:
                issues.append("interface %s condition %s needs a final gate with the same rule" % (name, condition))
            elif condition not in measured:
                issues.append("interface %s condition %s is not measured by a public gate" % (name, condition))
        loaded.append({"name": name, "role": entry["role"], "version": contract["version"], "path": str(path),
                       "sha256": digest(path), "conditions": {key: item["rule"] for key, item in conditions.items()}})
    return loaded, issues


def upstream_links(root, task, own):
    """Accepted deliverables of other campaigns this task builds on. Returns (links, issues).

    The link pins the upstream candidate's outcome, its receipts and the bytes of every output
    those receipts record, plus any further file of that workspace the task names under
    `consumes`. A downstream stage reads artifacts, not receipts: pinning only the records
    would let the artifact change underneath an intact receipt. So a changed artifact is
    drift and stops the run. Whether the upstream has since delivered something newer is a
    separate question (staleness), answered when the status is read.
    """
    declared = task.get("upstream", [])
    if not isinstance(declared, list):
        return [], ["upstream must list campaigns"]
    required = {item["name"]: item for item in own if item["role"] == "requires"}
    links, issues, seen = [], [], set()
    for entry in declared:
        name = entry.get("name") if isinstance(entry, dict) else None
        try:
            safe_name(name, "upstream")
        except (RuntimeErrorCode, ValueError, TypeError):
            name = None
        consumes = entry.get("consumes", []) if isinstance(entry, dict) else None
        if (name is None or name in seen or not {"name", "campaign"} <= set(entry) or set(entry) - {"name", "campaign", "consumes"}
                or not isinstance(entry["campaign"], str)
                or not isinstance(consumes, list) or not all(isinstance(item, str) and item for item in consumes)):
            issues.append("upstream needs a unique name and a campaign path: " + str(name))
            continue
        seen.add(name)
        folder = (root / entry["campaign"]).resolve()
        try:
            state, frozen = json.loads((folder / "result.json").read_text()), json.loads((folder / "campaign.json").read_text())
            identity = json.loads((folder / "freeze.json").read_text())["campaign_sha256"]
        except (OSError, ValueError, KeyError):
            issues.append("upstream campaign unreadable: " + name)
            continue
        accepted = state.get("accepted_candidate")
        candidate = folder / "candidates" / str(accepted)
        if not accepted or not (candidate / "outcome.json").is_file():
            issues.append("upstream %s has no accepted candidate to build on" % name)
            continue
        provided = {item["name"]: item for item in frozen.get("interfaces", []) if item["role"] == "provides"}
        for shared in sorted(set(required) & set(provided)):
            if required[shared]["sha256"] != provided[shared]["sha256"]:
                issues.append("upstream %s provides interface %s version %s; this task requires version %s"
                              % (name, shared, provided[shared]["version"], required[shared]["version"]))
        receipts, outputs = {}, {}
        for path in sorted((candidate / "receipts").glob("*.json")):
            receipts[path.stem] = {"path": str(path), "sha256": digest(path)}
            try:
                recorded = [{"path": item["path"], "sha256": item["sha256"]} for item in json.loads(path.read_text())["outputs"]]
            except (OSError, ValueError, KeyError, TypeError):
                issues.append("upstream %s receipt unreadable: %s" % (name, path.stem))
                continue
            for item in recorded:
                # Pin what the receipt recorded, not what is on disk now: an artifact that already
                # differs from its own receipt is reported here instead of being frozen as it is.
                try:
                    same = digest(item["path"]) == item["sha256"]
                except OSError:
                    same = False
                if not same:
                    issues.append("upstream %s artifact no longer matches its receipt: %s" % (name, item["path"]))
            outputs[path.stem] = recorded
        consumed = []
        for relative in consumes:
            path = (candidate / relative).resolve()
            if not path.is_relative_to(candidate.resolve()) or not path.is_file():
                issues.append("upstream %s consumes a file that is not in its accepted workspace: %s" % (name, relative))
                continue
            consumed.append({"path": str(path), "sha256": digest(path)})
        if consumed:
            outputs["consumes"] = consumed
        links.append({"name": name, "campaign": str(folder), "campaign_sha256": identity, "candidate_id": accepted,
                      "workspace": str(candidate), "receipts": receipts, "outputs": outputs,
                      "outcome": {"path": str(candidate / "outcome.json"), "sha256": digest(candidate / "outcome.json")},
                      "provides": sorted(provided)})
    return links, issues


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
            # New real projects review how tools and changes are written; the synthetic
            # fixture's stand-in tools publish no change report, so it leaves this out.
            **({} if fixture else {"discipline": {"fallbacks": {}, "glossary": {}}}),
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
        "Try a variant on development data first with infra explore: it runs the candidate's stages without\n"
        "the held-out evaluation, is not evidence and spends no candidate or held-out budget.\n"
        "Work made outside the campaign (your own scripts, a notebook) is judged with infra submit: the files\n"
        "are stored and every later stage runs with the frozen tools, public gates before the held-out data.\n"
        "If frozen inputs change, continue in a successor campaign with infra rebase instead of starting over.\n"
        "A fixed bug in an implement/compile/deploy tool script is recorded with infra hotfix instead.\n"
        "Let errors fail the stage. A fallback that must exist is marked oak-fallback: <id> and declared\n"
        "in task.json discipline.fallbacks; coined terms go in discipline.glossary or are defined in place.\n"
        "After losing context run infra resume and trust it over memory. Record a decision, assumption,\n"
        "finding or open question with infra note so the next session gets it back.\n"
        "The cpu-fixture project exercises the protocol only, with explicitly synthetic performance.\n")
    return {"project": str(root), "kind": kind, "scope": task["scope"],
            "next": "oak-forge infra plan --project " + str(root)}


DELIVERY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
DELIVERY_RESERVED = {"oak_forge", "reason"}


def delivery_issues(spec):
    """task.delivery: the names a delivery record must carry, so the framework writes the task's own
    format. `artifacts` are receipted files (--artifact), null in a record of no delivery; `fields`
    are text the deliverer states (--field), such as a method, a claim and its evidence."""
    if not isinstance(spec, dict) or not spec or not set(spec) <= {"artifacts", "fields"}:
        return ['delivery declares the names its record carries: {"artifacts": [...], "fields": [...]}']
    issues = []
    for key in ("artifacts", "fields"):
        names = spec.get(key, [])
        if not isinstance(names, list) or len(set(map(str, names))) != len(names) or any(
                not isinstance(name, str) or not DELIVERY_NAME.fullmatch(name) or name in DELIVERY_RESERVED
                for name in names):
            issues.append("delivery.%s lists unique names of letters, digits, _ . - (not %s)"
                          % (key, ", ".join(sorted(DELIVERY_RESERVED))))
    if not issues and set(spec.get("artifacts", [])) & set(spec.get("fields", [])):
        issues.append("a delivery name is an artifact or a field, not both")
    return issues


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
        issues += paired_issues(task)
        issues += public_issues(task)
        issues += promote_issues(task)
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
    patience = budget.get("patience_candidates")
    min_gain = budget.get("min_relative_gain", 0.01)
    if patience is not None:
        if type(patience) is not int or patience < 1:
            issues.append("patience_candidates must be a positive integer")
        elif task.get("objective") is None:
            issues.append("budget.patience_candidates requires task.objective")
    elif "min_relative_gain" in budget:
        issues.append("budget.min_relative_gain requires budget.patience_candidates")
    if "min_relative_gain" in budget and (type(min_gain) not in (int, float) or not 0 <= min_gain < 1):
        issues.append("budget.min_relative_gain must be a number in [0, 1)")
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
    holdout = budget.get("holdout_uses")
    if holdout is not None and (type(holdout) is not int or holdout <= 0):
        issues.append("holdout_uses must be a positive integer")
    elif "holdout_set" in budget and (holdout is None or not isinstance(budget["holdout_set"], str)
                                      or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", budget["holdout_set"])):
        issues.append("holdout_set names the held-out data a holdout_uses budget counts against: 1-64 letters, digits, . _ -")
    elif objective is not None and holdout is None:
        # With an objective the campaign keeps tuning after an acceptance, and every further
        # final evaluation reads the held-out data again; how often is fixed before work starts.
        issues.append("a task with an objective must declare budget.holdout_uses: how many final evaluations may read "
                      "the held-out data")
    for key in ["latency_scope", "memory_scope", "workload_identity"]:
        if not task.get("measurement_protocol", {}).get(key):
            issues.append("configure measurement protocol: " + key)
    if "discipline" in task:
        issues += discipline.config_issues(task["discipline"])
    if "delivery" in task:
        issues += delivery_issues(task["delivery"])
    if task.get("scope") in MEASURED_SCOPES:
        if not {"workload", "reference", "io_contract"} <= {a.get("kind") for a in task.get("assets", [])}:
            issues.append("workload/reference/IO identity manifests required")
    return issues


def load_project(directory, extra_roots=None):
    root = Path(directory).resolve()
    paths = {name: root / name for name in ["project.json", "task.json", "tools.json", "hypotheses.json"]}
    project, task, tools, hypotheses = [json.loads(paths[n].read_text()) for n in paths]
    issues, roots = [], []
    for declared in project.get("skill_roots", []):
        path = (root / str(declared)).resolve()
        # A misconfigured Skill root is a configuration issue like any other, not a traceback
        # out of plan: the whole point of plan is to list what is wrong before anything runs.
        if path.exists():
            roots.append(str(path))
        else:
            issues.append("missing skill_roots entry: " + str(declared))
    roots += list(extra_roots or [])
    overrides = {name: str((root / value).resolve()) for name, value in project.get("skill_metadata", {}).items()}
    try:
        selection = catalog.select(roots, task, overrides)
    except (OSError, ValueError) as error:
        selection = {"selected": [], "requires_review": [], "excluded": []}
        issues.append("domain Skill catalog unreadable: " + str(error))
    issues += validate_task(task)
    names = lambda value: isinstance(value, list) and all(isinstance(item, str) and item and "=" not in item for item in value)
    if not names(project.get("env_passthrough", [])):
        issues.append("env_passthrough must list environment variable names: project.json")
    if project.get("resource_policy") is not None:
        try:
            checked_policy(project["resource_policy"])
        except RuntimeErrorCode:
            issues.append("resource_policy needs requires/implies/yields_to maps of resource names")
    if project.get("lease_hooks") is not None:
        try:
            checked_hooks(project["lease_hooks"], project.get("resources", {}))
        except RuntimeErrorCode as error:
            issues.append("lease_hooks: " + str(error))
    shared = task.get("shared_phases") if isinstance(task.get("shared_phases"), list) else []
    for phase in PHASES_BY_KIND.get(task.get("kind"), PHASES):
        argv = tools.get(phase, {}).get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(x, str) for x in argv):
            issues.append("configure registered tool argv: " + phase)
        elif phase in shared and any("{proposal}" in x or "{parent}" in x or "{incumbent}" in x for x in argv):
            issues.append("shared phase cannot depend on a proposal: " + phase)
        elif same_job(task, phase) and not any("{incumbent}" in x for x in argv):
            issues.append("acceptance.promote.%s times the challenger against the incumbent in the same job (the default "
                          "for a beats_incumbent rule on a paired ratio metric since v0.4.2), so the %s tool must take "
                          "{incumbent}, the incumbent's workspace, and report pairs[METRIC@incumbent]; or set "
                          "paired_with_incumbent: false to compare across jobs, where the load can move the ratio by more "
                          "than the gain" % (phase, phase))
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
        canary = tools.get(phase, {}).get("canary")
        if canary is not None and (
                not isinstance(canary, dict) or set(canary) - {"argv", "expect"} or not isinstance(canary.get("argv"), list)
                or not canary["argv"] or any(not isinstance(x, str) for x in canary["argv"]) or canary["argv"] == argv
                or not isinstance(canary.get("expect", "x"), str) or not canary.get("expect", "x")
                or (phase in shared and any("{proposal}" in x or "{parent}" in x for x in canary["argv"]))):
            issues.append("canary needs its own argv that feeds the tool a broken input: " + phase)
        if (adapter(task) or {}).get("device_resources") and phase in {"deploy", "public_quality", "public_performance", "evaluate"}:
            resources = tools.get(phase, {}).get("resources", [])
            if not resources or any(r not in project.get("resources", {}) for r in resources):
                issues.append("configure device resource lease: " + phase)
    issues += no_op_issues(task, tools)
    if not selection["selected"]:
        issues.append("no applicable domain Skills selected")
    for item in task.get("assets", []):
        if not isinstance(item.get("path"), str) or not item["path"]:
            issues.append("configure task asset: " + str(item.get("kind")))
            continue
        path = (root / item["path"]).resolve()
        if not path.is_file() or (item.get("sha256") and digest(path) != item["sha256"]):
            issues.append("missing or changed task asset: " + item["path"])
    contracts, found = interfaces(root, task)
    issues += found
    links, found = upstream_links(root, task, contracts)
    issues += found
    if "predecessor" in task and not (isinstance(task["predecessor"], str)
                                      and ((root / task["predecessor"]).resolve() / "campaign.json").is_file()):
        issues.append("predecessor must be the path of an earlier campaign")
    review = None
    if isinstance(task.get("discipline"), dict) and not discipline.config_issues(task["discipline"]):
        review = tool_review(root, task, tools)
        issues += ["undeclared error handling in a registered tool: %s:%s %s"
                   % (item["file"], item["line"], item["rule"]) for item in review["violations"]]
        for proposal in hypotheses if isinstance(hypotheses, list) else []:
            issues += term_issues(task, proposal)
    return {"root": root, "task": task, "tools": tools, "hypotheses": hypotheses, "project": project,
            "selection": selection, "issues": issues, "discipline": review,
            "interfaces": contracts, "upstream": links,
            "project_pins": [{"path": str(p), "sha256": digest(p)} for p in paths.values()]}


def tool_review(root, task, tools):
    """Review the project's own tool sources: declared inputs and scripts named in a tool command.

    These are the scripts that measure. One that catches an error and carries on reports a
    number where it should have failed, and no later check can tell the difference.
    """
    paths = []
    for tool in tools.values():
        if not isinstance(tool, dict):
            continue
        paths += [root / item["path"] for item in tool.get("inputs", [])
                  if isinstance(item, dict) and isinstance(item.get("path"), str)]
        for argv in (tool.get("argv"), (tool.get("canary") or {}).get("argv") if isinstance(tool.get("canary"), dict) else None):
            for word in argv if isinstance(argv, list) else []:
                path = Path(word.replace("{project}", str(root))) if isinstance(word, str) else None
                if path is not None and path.is_absolute() and path.is_file():
                    paths.append(path)
    try:
        return discipline.review(paths, task["discipline"].get("fallbacks", {}), root, discipline.gate_names(task))
    except ValueError as error:
        return {"files": [], "fallbacks": [], "violations": [{"file": str(root), "line": 0, "rule": str(error)}]}


# What to do about a source-review finding in a project tool. A pilot with live agents showed an agent
# reading the bare finding as a reason to stop, when fixing the tool before freezing is the intended step.
TOOL_REVIEW_REMEDY = ("a project tool is part of the project, not of the frozen contract, until a campaign is created: "
                      "fix each listed line so the error fails the stage, or, if the fallback must stay, mark the line "
                      "`oak-fallback: <id>` and declare the id with its reason in task.json discipline.fallbacks; "
                      "then plan again")


def remedies(issues):
    return [TOOL_REVIEW_REMEDY] if any(issue.startswith("undeclared error handling in a registered tool") for issue in issues) else []


def planning_report(directory, extra_roots=None):
    value = load_project(directory, extra_roots)
    review = value["discipline"]
    unscreened = unscreened_gates(value["task"])
    across = cross_job_promotion(value["task"])
    return {"ready": not value["issues"], "kind": value["task"]["kind"], "target": value["task"]["target"],
            "configuration_issues": value["issues"], **({"remedies": remedies(value["issues"])} if remedies(value["issues"]) else {}),
            # Not an issue: some gates can only be measured on the target. Each one listed is first
            # checked by a held-out read, so a candidate that fails it spends a read to find out.
            **({"unscreened_final_gates": {"gates": unscreened,
                                           "note": "first judged when a candidate reads the held-out data; a public gate "
                                                   "of the same name would catch a failure on development data instead"}}
               if unscreened else {}),
            # Not an issue either: a rule may have to compare across jobs. Between jobs the load can move a ratio by
            # more than the gain, which no statistic of either job's pairs can see.
            **({"cross_job_promotion": {"rules": across,
                                        "note": "these promotion rules compare the challenger with candidates measured in "
                                                "other jobs, where the load can move the measured ratio by more than the "
                                                "gain; only a beats_incumbent rule on a paired ratio metric can time both "
                                                "in one job (the default unless paired_with_incumbent is false)"}}
               if across else {}),
            "skill_selection": value["selection"],
            **({"discipline": {"reviewed_files": review["files"], "declared_fallbacks_in_use": review["fallbacks"],
                               "violations": review["violations"],
                               "negative_tests": [phase for phase, tool in value["tools"].items()
                                                  if isinstance(tool, dict) and tool.get("canary")],
                               "note": "covers the listed files only; it follows no imports"}} if review else {}),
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
                        "parent", "diff_from", "priority", "on_accepted", "rationale", "submission"}:
        raise ValueError("proposal cannot override commands, target, references or acceptance")
    rationale = proposal.get("rationale", "why")
    if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 400:
        # Why this, why now: the part of a proposal that is otherwise only in its author's context.
        raise ValueError("rationale must be 1..400 characters")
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
    if "diff_from" in proposal:
        if safe_name(proposal["diff_from"], "proposal") == proposal["id"]:
            raise ValueError("a proposal cannot diff against itself")
    if "submission" in proposal:
        value = proposal["submission"]
        if (not isinstance(value, dict) or set(value) != {"entry", "manifest", "sha256"}
                or value["entry"] not in SUBMISSION_ENTRIES or not isinstance(value["manifest"], str)
                or not isinstance(value["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", value["sha256"])):
            raise ValueError("a submission names its entry phase, its stored manifest and the manifest's sha256")
        if proposal.get("on_failure") or proposal.get("on_accepted") or "parent" in proposal:
            raise ValueError("a submission runs because it was submitted, not on another candidate's result")


def _pins(link):
    pins = list(link.get("receipts", {}).values())
    pins += [item for items in link.get("outputs", {}).values() for item in items]
    return pins + ([link["outcome"]] if "outcome" in link else [])


def _development_inputs(frozen, data_inputs):
    """A tool's inputs belong to its own phase. Other stages neither pin nor are handed them,
    so development stages are not given the evaluator's held-out inputs."""
    private = {item["path"] for tool in frozen["tools"].values() for item in tool.get("inputs", [])}
    return [item for item in data_inputs if item["path"] not in private]


def _chain(frozen, phases, task_path, data_inputs, values, label, previous=None):
    task, selected = frozen["task"], frozen["selection"]["selected"]
    gate = Path(__file__).with_name("infra_gate.py")
    data_inputs = _development_inputs(frozen, data_inputs)
    stage_list = []
    for phase in phases:
        tool = frozen["tools"][phase]
        argv = tool["argv"]
        for key, value in values.items():
            argv = [text.replace(key, value) for text in argv]
        # What the tool needs to run at all is the same for the phase and for its negative test.
        running = {"inputs": copy.deepcopy(data_inputs) + list(tool.get("inputs", [])),
                   "resources": tool.get("resources", []),
                   "timeout_s": tool.get("timeout_s", task["budget"]["stage_timeout_s"]),
                   # Bound the wait for device leases; a stage that never started is safe to cancel or retry.
                   **({"queue_timeout_s": task["budget"]["queue_timeout_s"]}
                      if "queue_timeout_s" in task["budget"] and tool.get("resources") else {}),
                   **({"env_passthrough": tool["env_passthrough"]} if tool.get("env_passthrough") else {})}
        if tool.get("canary"):
            # A negative test: the same tool on an input the project broke on purpose must refuse.
            # It runs before the phase, so a tool that turns failures into results never measures.
            name, scratch = phase + "_canary", "{workspace}/canary/" + phase
            command = tool["canary"]["argv"]
            for key, value in {**values, "{canary}": scratch}.items():
                command = [text.replace(key, value) for text in command]
            wrapper = Path(__file__).with_name("discipline.py")
            stage_list.append({
                "id": name, "role": "domain_contract_validator", "summary": label + " / " + phase + " refuses a broken input",
                "needs": [previous] if previous else [],
                "argv": ["{python}", "-m", "oak_forge.discipline", "canary", "--phase", phase,
                         "--result", "{workspace}/" + name + ".json", "--scratch", scratch]
                        + (["--expect=" + tool["canary"]["expect"]] if "expect" in tool["canary"] else []) + ["--"] + command,
                **copy.deepcopy(running),
                "outputs": [{"id": "canary", "path": "{workspace}/" + name + ".json"}]})
            stage_list[-1]["inputs"].append({"path": str(wrapper), "sha256": digest(wrapper)})
            previous = name
        stage = {"id": phase, "role": ROLES[phase], "domain_phase": phase,
                 "skill_names": [s["name"] for s in selected if phase in s["metadata"]["phases"]],
                 "summary": label + " / " + phase,
                 "needs": [previous] if previous else [], "argv": argv, **running,
                 "outputs": [{"id": OUTPUTS[phase], "path": "{workspace}/" + OUTPUTS[phase] + ".json"}]
                            + tool.get("outputs", [])}
        if tool.get("retries"):
            stage["retries"] = tool["retries"]
        if tool.get("capture") == "stdout":
            # For a tool run under another identity: it prints the phase JSON and needs no write access.
            stage["stdout_output"] = OUTPUTS[phase]
        if phase == "evaluate":
            stage["role"] = "evaluator"
            stage["acceptance"] = {"measurements": "{workspace}/measurements.json", "contract": task["acceptance"]}
        stage_list.append(stage)
        previous = phase
        if phase == "implement" and gated(task, phase):
            # The implement gate judges how the change is written and reported, before anything
            # is compiled or measured: swallowed errors, undeclared fallbacks, undefined terms.
            gate_id = phase + "_gate"
            sources = [word for output in tool.get("outputs", []) for word in ("--source", output["path"])]
            stage_list.append({"id": gate_id, "role": "domain_contract_validator", "needs": [phase],
                "argv": ["{python}", "-m", "oak_forge.infra_gate", "--phase", phase,
                         "--task", str(task_path), "--metrics", "{workspace}/" + OUTPUTS[phase] + ".json",
                         "--feedback", "{workspace}/" + gate_id + ".json"] + sources,
                "inputs": data_inputs + [{"path": str(path), "sha256": digest(path)}
                                         for path in (gate, gate.with_name("discipline.py"))],
                "timeout_s": 120, "outputs": [{"id": "feedback", "path": "{workspace}/" + gate_id + ".json"}]})
            previous = gate_id
        if phase in GATED:
            gate_id = phase + "_gate"
            # A calibrated public gate reads the reference phase's own error, from this
            # workflow when it ran the reference phase and from the shared one otherwise.
            reference = ["--reference", ("{workspace}" if "reference" in phases else values["{shared}"])
                         + "/" + OUTPUTS["reference"] + ".json"] if phase != "inventory" and calibrated(task) else []
            promote_arg = (["--campaign", values["{campaign}"]]
                           if phase in ((task["acceptance"].get("promote") or {})) and values.get("{campaign}") else [])
            if promote_arg and values.get("{incumbent_id}") and same_job(task, phase):
                promote_arg += ["--incumbent", values["{incumbent_id}"]]
            stage_list.append({"id": gate_id, "role": "domain_contract_validator", "needs": [phase],
                "argv": ["{python}", "-m", "oak_forge.infra_gate", "--phase", phase,
                         "--task", str(task_path), "--metrics", "{workspace}/" + OUTPUTS[phase] + ".json",
                         "--feedback", "{workspace}/" + gate_id + ".json"] + reference + promote_arg,
                "inputs": data_inputs + [{"path": str(gate), "sha256": digest(gate)}],
                "timeout_s": 60, "outputs": [{"id": "feedback", "path": "{workspace}/" + gate_id + ".json"}]})
            previous = gate_id
    return stage_list


DISCIPLINE_RULES = [
    "Let an error fail the stage: no broad except without re-raise, no discarded exception, no ignored exit status",
    "A fallback path that must exist carries `oak-fallback: <id>` with an id from task.discipline.fallbacks",
    "implementation.json lists `sources` and a `report` with changed, expected and unverified",
    "A coined term outside task.discipline.glossary is spelled out or defined in place: TERM (meaning)"]


def _pointers(campaign_root):
    """Where a stage finds the frozen task and the campaign's notes. Pointers, not pins:
    notes keep growing while the campaign runs."""
    return {"task_file": str(campaign_root / "task.json"), "notes_file": str(campaign_root / "notes.json")}


def _upstream(frozen, data_inputs, values):
    """Hand every stage the upstream deliverables: pinned inputs and an argv placeholder each."""
    for link in frozen.get("upstream", []):
        data_inputs += _pins(link)
        values["{upstream:%s}" % link["name"]] = link["workspace"]
    return [{key: link[key] for key in ("name", "campaign", "candidate_id", "workspace", "provides")}
            for link in frozen.get("upstream", [])]


def _infra(frozen, **extra):
    task = frozen["task"]
    return {"kind": task["kind"], "target": task["target"], "workload": task["workload"],
            "skill_applicability": frozen["selection"]["selected"], "scope": task["scope"], "task": task,
            **({"discipline_rules": DISCIPLINE_RULES} if isinstance(task.get("discipline"), dict) else {}), **extra}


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
    upstream = _upstream(frozen, data_inputs, values)
    return {"schema_version": 1, "name": "infra-shared", "goal": task["goal"],
            "resources": frozen["resources"], "max_parallel": 1,
            "env_passthrough": frozen.get("env_passthrough", []),
            **({"resource_policy": frozen["resource_policy"]} if frozen.get("resource_policy") else {}),
            **({"lease_hooks": frozen["lease_hooks"]} if frozen.get("lease_hooks") else {}),
            "skill_roots": [s["path"] for s in frozen["selection"]["selected"]],
            "stages": _chain(frozen, shared_phases(task), task_path, data_inputs, values, "campaign shared phase"),
            "infra": _infra(frozen, shared_phases=shared_phases(task), **_pointers(campaign_root),
                            **({"upstream": upstream} if upstream else {}))}


def exploration_phases(task, shared=None):
    """The development phases an exploration may run: a candidate's chain without the evaluation."""
    phases = candidate_phases(task) if shared else PHASES_BY_KIND[task["kind"]]
    return [phase for phase in phases if phase != "evaluate"]


def explore_plan(frozen: dict, proposal: dict, directory: Path, campaign_root: Path, shared=None, parent=None,
                 until=None):
    """A candidate's development stages on a workspace of its own, with no independent evaluation.

    The same frozen tools, inputs, gates and discipline review run as for a candidate, so what an
    exploration reports is what the candidate would be told. The evaluate stage and its private
    inputs are not in the plan at all, and neither is a goal contract: an exploration reads no
    held-out data and is evidence for nothing. `until` stops after that phase and its gate.
    """
    task = frozen["task"]
    phases = exploration_phases(task, shared)
    if until is not None:
        if until not in phases:
            raise ValueError("an exploration may stop after one of: " + ", ".join(phases))
        phases = phases[:phases.index(until) + 1]
    plan = candidate_plan(frozen, proposal, directory, campaign_root, None, shared, parent, is_exploration=True)
    keep = set(stage_ids(phases, task, frozen["tools"]))
    plan["stages"] = [stage for stage in plan["stages"] if stage["id"] in keep]
    plan.pop("goal_contract", None)
    plan["name"] = "explore-" + proposal["id"]
    plan["infra"]["exploration"] = {"evidence": False, "phases": phases,
                                    "note": "development feedback only; no held-out data is read"}
    return plan


def _submission_chain(frozen, phases, submission, task_path, data_inputs, values, label):
    """A submitted candidate's chain, and the stage ids it leaves out.

    Inventory, reference and profile run as usual when they are candidate phases: they prove the
    platform and calibrate the public gates, and a submission does not replace them. Then one
    framework stage, named after the entry phase, publishes the stored copies of the submitted
    files as that phase's outputs. Every later phase runs with the frozen tools as for any other
    candidate, public gates before the independent evaluation.
    """
    task, entry = frozen["task"], submission["entry"]
    manifest = Path(submission["manifest"])
    if digest(manifest) != submission["sha256"]:
        raise ValueError("submission manifest changed after it was registered: " + str(manifest))
    record = json.loads(manifest.read_text())
    for item in record["files"]:
        try:
            same = digest(item["stored"]) == item["sha256"]
        except OSError:
            same = False
        if not same:
            raise ValueError("submitted %s changed after it was submitted (%s): only the submitted bytes can be judged; "
                             "submit the new file under a fresh id" % (item["name"], item["stored"]))
    replaced = submission_replaces(task, entry)
    index = phases.index(entry)
    stages = _chain(frozen, [phase for phase in phases[:index] if phase not in replaced], task_path, data_inputs,
                    values, label)
    files = record["files"]
    outputs = [{"id": item["name"], "path": "{workspace}/" + item["target"]} for item in files]
    if record["record"] not in {item["name"] for item in files}:
        outputs.insert(0, {"id": record["record"], "path": "{workspace}/" + record["record"] + ".json"})
    module = Path(__file__).with_name("submission.py")
    stages.append({
        "id": entry, "role": "submission", "summary": label + " / " + entry + " (submitted: made outside the campaign)",
        "needs": [stages[-1]["id"]] if stages else [],
        "argv": ["{python}", "-m", "oak_forge.submission", "--manifest", str(manifest), "--workspace", "{workspace}"],
        "inputs": copy.deepcopy(_development_inputs(frozen, data_inputs))
                  + [{"path": str(manifest), "sha256": submission["sha256"]}]
                  + [{"path": item["stored"], "sha256": item["sha256"]} for item in files]
                  + [{"path": str(module), "sha256": digest(module)}],
        "timeout_s": task["budget"]["stage_timeout_s"], "outputs": outputs,
        "submission": {"entry": entry, "replaces": replaced, "manifest": str(manifest), "sha256": submission["sha256"]}})
    stages += _chain(frozen, phases[index + 1:], task_path, data_inputs, values, label, previous=entry)
    return stages, [name for name in stage_ids(replaced, task, frozen["tools"]) if name != entry]


def candidate_plan(frozen: dict, proposal: dict, directory: Path, campaign_root: Path, feedback=None,
                   shared=None, parent=None, *, is_exploration: bool = False, incumbent=None):
    task = frozen["task"]
    data_inputs = frozen["pins"] + [{"path": str(campaign_root / "campaign.json"), "sha256": digest(campaign_root / "campaign.json")},
                                  {"path": str(directory / "proposal.json"), "sha256": digest(directory / "proposal.json")}]
    task_path = campaign_root / "task.json"
    if feedback:
        data_inputs.append(feedback)
    for link in (shared, parent, incumbent):
        if link:
            data_inputs += _pins(link)
    # Without shared phases {shared} is the candidate itself, so one tool command fits both layouts.
    values = {"{project}": frozen["project_root"], "{task}": str(task_path),
              "{proposal}": str(directory / "proposal.json"),
              "{shared}": shared["workspace"] if shared else str(directory),
              "{parent}": parent["workspace"] if parent else "",
              # The accepted candidate a challenger is timed against in the same job (promote.paired_with_incumbent);
              # empty when there is none yet. Its receipts and receipted outputs are pinned like a parent's.
              "{incumbent}": incumbent["workspace"] if incumbent else "",
              "{incumbent_id}": incumbent["candidate_id"] if incumbent else "",
              "{campaign}": "" if is_exploration else str(campaign_root)}
    binding = frozen.get("goal_binding")
    upstream = _upstream(frozen, data_inputs, values)
    phases = candidate_phases(task) if shared else PHASES_BY_KIND[task["kind"]]
    if proposal.get("submission"):
        stages, skipped = _submission_chain(frozen, phases, proposal["submission"], task_path, data_inputs, values,
                                            proposal["hypothesis"])
    else:
        stages, skipped = _chain(frozen, phases, task_path, data_inputs, values, proposal["hypothesis"]), []
    artifacts = [] if is_exploration else judged_artifacts(task, frozen["tools"], phases)
    # A goal contract names every stage; one written before v0.5.0 does not know this one, so the
    # check is off for it until the contract lists artifact_gate.
    contract_stages = (binding or {}).get("contract", {}).get("stages") if binding else None
    no_op = "on" if artifacts else "off: no implement, compile or deploy tool declares an output under {workspace}/"
    if artifacts and isinstance(contract_stages, dict) and NO_OP_GATE not in contract_stages:
        artifacts, no_op = [], "off: the goal contract does not list " + NO_OP_GATE
    if artifacts:
        stages = _with_no_op_gate(stages, artifacts, campaign_root, proposal["id"])
    return {"schema_version": 1, "name": "infra-" + proposal["id"], "goal": task["goal"],
            **({"goal_contract": binding["path"]} if binding else {}),
            "resources": frozen["resources"], "max_parallel": 1,
            "env_passthrough": frozen.get("env_passthrough", []),
            **({"resource_policy": frozen["resource_policy"]} if frozen.get("resource_policy") else {}),
            **({"lease_hooks": frozen["lease_hooks"]} if frozen.get("lease_hooks") else {}),
            # Stages that ran elsewhere: once for the campaign (shared phases), or outside the campaign
            # altogether for a submission. A goal contract may still name them; none runs here.
            "external_stages": (stage_ids(shared_phases(task), task, frozen["tools"]) if shared else []) + skipped,
            "skill_roots": [s["path"] for s in frozen["selection"]["selected"]],
            "stages": stages,
            "infra": _infra(frozen, hypothesis=proposal, development_feedback=feedback, shared=shared, parent=parent,
                            **_pointers(campaign_root), **({"upstream": upstream} if upstream else {}),
                            **({} if is_exploration else {"no_op_check": {"state": no_op, "artifacts": artifacts}}))}


def _with_no_op_gate(stages, artifacts, campaign_root, candidate_id):
    """Insert the no-op check right before the first measuring stage (or its negative test).

    It compares the produced files with the receipted outputs of every candidate this campaign
    already judged; byte-identical files would be measured again for nothing, and a final
    evaluation would spend a held-out read on bytes that already have a verdict."""
    first = next((index for index, stage in enumerate(stages)
                  if stage.get("domain_phase") in MEASURED_PHASES or stage["id"] in {p + "_canary" for p in MEASURED_PHASES}),
                 None)
    if first is None:
        return stages
    module = Path(__file__).with_name("noop.py")
    gate = {"id": NO_OP_GATE, "role": "domain_contract_validator",
            "summary": "the produced files differ from every judged candidate's",
            "needs": [stages[first - 1]["id"]] if first else [],
            "argv": ["{python}", "-m", "oak_forge.noop", "--campaign", str(campaign_root), "--candidate", candidate_id,
                     "--workspace", "{workspace}", "--result", "{workspace}/" + NO_OP_GATE + ".json"]
                    + [word for path in artifacts for word in ("--artifact", path)],
            "inputs": [{"path": str(module), "sha256": digest(module)}], "timeout_s": 600,
            "outputs": [{"id": NO_OP_GATE, "path": "{workspace}/" + NO_OP_GATE + ".json"}]}
    stages = [dict(stage) for stage in stages]
    stages[first]["needs"] = [NO_OP_GATE]
    return stages[:first] + [gate] + stages[first:]
