"""Deployment-time MCP capability profiles."""
from __future__ import annotations

import os


PROFILES = ("core", "resource", "mining", "survey", "full", "legacy", "isolated_gui")

RESOURCE_TOOLS = frozenset({
    "intake_get_capabilities", "intake_get_templates", "intake_inspect", "intake_normalize",
    "intake_read_saved", "surpac_inspect_deposit", "surpac_plan_deposit_model",
    "surpac_submit_deposit_model", "surpac_get_deposit_job", "surpac_validate_deposit_estimate",
    "surpac_analyze_deposit_samples", "surpac_report_blocks", "surpac_write_deposit_report",
    "surpac_update_deposit_profile", "surpac_compare_deposit_models",
})
MINING_TOOLS = RESOURCE_TOOLS | {
    "surpac_function_catalog", "surpac_function_open", "surpac_function_get",
    "surpac_app_catalog", "surpac_app_call", "surpac_build_surface", "surpac_inspect_mesh_artifact",
    "surpac_prepare_surface_envelope", "surpac_verify_surface_envelope", "surpac_trace_mesh_ray",
    "surpac_trace_mesh_pixel",
}
SURVEY_TOOLS = frozenset({
    "surpac_prepare_survey_adjustment", "surpac_measure_xyz", "surpac_report_measurement",
    "surpac_verify_measurement_report", "surpac_session_stage_inputs", "surpac_stage_mesh_pair",
})
EXTENSIONS = dict(resource=RESOURCE_TOOLS, mining=MINING_TOOLS, survey=SURVEY_TOOLS)

_RESOURCE_GROUPS = frozenset({"geostat", "resource", "solid"})
_MINING_GROUPS = _RESOURCE_GROUPS | {"openpit", "underground", "blast", "plotting", "drill_pattern"}
_SURVEY_GROUPS = frozenset({"survey", "plotting", "solid"})
PHASE3_GROUPS = dict(core=_MINING_GROUPS | _SURVEY_GROUPS, full=_MINING_GROUPS | _SURVEY_GROUPS,
                     resource=_RESOURCE_GROUPS, mining=_MINING_GROUPS, survey=_SURVEY_GROUPS,
                     legacy=frozenset(), isolated_gui=frozenset())


def resolve_profile(profile=None):
    selected = os.environ.get("SURPAC_TOOL_PROFILE", "core") if profile is None else profile
    if selected not in PROFILES:
        raise ValueError("Unknown Surpac tool profile. Choose " + ", ".join(PROFILES) + ".")
    return selected


def select_tools(profile, core, legacy, *, isolated_names):
    if profile == "core":
        return list(core)
    if profile == "legacy":
        return list(legacy)
    if profile == "isolated_gui":
        return [tool for tool in legacy if tool.name in isolated_names]
    core_names = {tool.name for tool in core}
    additions = (
        {tool.name for tool in legacy} - isolated_names if profile == "full" else EXTENSIONS[profile]
    )
    return [*core, *(tool for tool in legacy if tool.name in additions - core_names)]
