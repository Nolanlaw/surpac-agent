"""Typed FastMCP tools for drillhole project intake in Surpac Companion v2.2."""
from __future__ import annotations

import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
from typing import Annotated, Any, Literal, Optional

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from surpac_bridge.project_intake import (
    TABLE_NAMES,
    REQUIRED_FIELDS,
    OPTIONAL_FIELDS,
    VALID_DIP_CONVENTIONS,
    VALID_AZIMUTH_CONVENTIONS,
    VALID_DISTANCE_UNITS,
    inspect_intake,
    normalize_intake,
    get_intake_capabilities as core_get_capabilities,
    resolve_safe_path,
    validate_run_id,
)

TableKey = Literal["collar", "survey", "lithology", "assay"]

SCIENTIFIC_CLAIMS = {
    "native_submission_claim": False,
    "qaqc_evaluable_claim": False,
    "reserve_estimation_claim": False,
    "limits_notice": (
        "Structural checks do not establish analytical QAQC or geological validity. "
        "No Surpac native database or mineral resource/reserve claims are made."
    ),
}


class StrictInput(BaseModel):
    """Base model enforcing strict type coercion and forbidding extra properties."""
    model_config = ConfigDict(extra="forbid", strict=True)


class ConventionsInput(StrictInput):
    dip_convention: Optional[str] = Field(
        default=None,
        description="SURPAC_STANDARD for the verified native path; POSITIVE_DOWN is inspect-only until converted and checked",
    )
    azimuth_convention: Optional[str] = Field(
        default=None,
        description="AZIMUTH_0_360_CW for the verified native path; other declared numeric north-based conventions need review/conversion",
    )
    crs: Optional[str] = Field(
        default="UNKNOWN",
        description="Coordinate Reference System name or EPSG code (e.g. EPSG:32608, CGCS2000, LOCAL_GRID)",
    )
    units: Optional[Any] = Field(
        default=None,
        description="Distance/length units (e.g. 'm', 'meter', 'feet', or dict {'coordinates': 'm', 'depth': 'm'})",
    )


class TemplatesInput(StrictInput):
    format: Literal["all", "csv", "xlsx"] = Field(
        default="all",
        description="Filter template formats: 'all', 'csv', or 'xlsx'",
    )


class InspectInput(StrictInput):
    paths: Optional[dict[TableKey, str]] = Field(
        default=None,
        description="Explicit project-local paths for collar, survey, lithology, assay CSV or XLSX files",
    )
    folder: Optional[str] = Field(
        default=None,
        description="Project-local folder path containing drillhole table CSVs or multi-sheet Excel file",
    )
    workbook: Optional[str] = Field(
        default=None,
        description="Project-local path to multi-sheet Excel file (.xlsx) containing collar, survey, lithology, assay sheets",
    )
    mapping: Optional[dict[TableKey, dict[str, str]]] = Field(
        default=None,
        description="Optional explicit column-to-field mapping overrides per table",
    )
    conventions: Optional[ConventionsInput] = Field(
        default=None,
        description="Survey dip/azimuth conventions, CRS, and distance units",
    )
    run_id: Optional[str] = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$",
        description="Optional run ID for receipt persistence; auto-generated if omitted",
    )


class ReadSavedInput(StrictInput):
    run_id: str = Field(
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$",
        description="Prior intake run ID whose saved receipt at runs/intake/<run_id>/intake_receipt.json should be read",
    )


class NormalizeInput(StrictInput):
    run_id: str = Field(
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$",
        description="Fresh unique project run ID for normalized output; must not already exist",
    )
    inspect_run_id: Optional[str] = Field(
        default=None,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$",
        description="Prior inspection run ID to bind source hashes and refuse source drift",
    )
    paths: Optional[dict[TableKey, str]] = Field(
        default=None,
        description="Project-local paths for collar, survey, lithology, assay if not using inspect_run_id or folder",
    )
    folder: Optional[str] = Field(
        default=None,
        description="Project-local folder containing drillhole files",
    )
    workbook: Optional[str] = Field(
        default=None,
        description="Project-local multi-sheet Excel workbook",
    )
    mapping: Optional[dict[TableKey, dict[str, str]]] = Field(
        default=None,
        description="Optional column mapping overrides",
    )
    conventions: Optional[ConventionsInput] = Field(
        default=None,
        description="Survey conventions, CRS, and units",
    )
    expected_source_hashes: Optional[dict[TableKey, str]] = Field(
        default=None,
        description="Expected SHA-256 hashes of source files; mismatch triggers SOURCE_DRIFT_REFUSED",
    )


def hints(readonly: bool, idempotent: bool = True) -> ToolAnnotations:
    return ToolAnnotations(
        readOnlyHint=readonly,
        destructiveHint=False,
        idempotentHint=idempotent,
        openWorldHint=False,
    )


def bound_issues(issues: list[dict], max_count: int = 20) -> tuple[list[dict], int]:
    """Sort issues error-first and return bounded top issues plus omitted count."""
    sorted_issues = sorted(
        issues,
        key=lambda i: (0 if i.get("severity") == "error" else 1, str(i.get("table", "")), i.get("source_line") or 0),
    )
    top_issues = []
    for iss in sorted_issues[:max_count]:
        top_issues.append({
            "rule_id": iss.get("rule_id"),
            "severity": iss.get("severity"),
            "table": iss.get("table"),
            "hole_id": iss.get("hole_id"),
            "source_line": iss.get("source_line"),
            "field": iss.get("field"),
            "detail_cn": iss.get("detail_cn") or iss.get("detail"),
        })
    omitted = max(0, len(issues) - max_count)
    return top_issues, omitted


def build_templates_response(project_root: Path, fmt: str = "all") -> dict:
    """Enumerate available intake templates and Chinese usage instructions."""
    template_rel = "templates/drillhole-intake"
    template_dir = project_root / template_rel

    csv_templates = {
        "collar": f"{template_rel}/empty_collar_template.csv",
        "survey": f"{template_rel}/empty_survey_template.csv",
        "lithology": f"{template_rel}/empty_lithology_template.csv",
        "assay": f"{template_rel}/empty_assay_template.csv",
    }
    csv_samples = {
        "collar": f"{template_rel}/sample_collar.csv",
        "survey": f"{template_rel}/sample_survey.csv",
        "lithology": f"{template_rel}/sample_lithology.csv",
        "assay": f"{template_rel}/sample_assay.csv",
    }
    xlsx_templates = {
        "workbook_template": f"{template_rel}/drillhole_intake_template.xlsx",
        "sample_workbook": f"{template_rel}/sample_drillholes.xlsx",
    }

    resp: dict[str, Any] = {
        "template_root": template_rel,
        "field_dictionary_path": f"{template_rel}/field_dictionary.json",
        "readme_path": f"{template_rel}/README.md",
        "placement_instructions_cn": (
            "用户可将4个CSV文件或单个包含collar/survey/lithology/assay四个工作表的XLSX文件"
            "放置于项目目录（例如 data/intake/），调用 intake_inspect 传入 folder='data/intake' "
            "即可自动完成列名自动映射与质量门禁检查，无需手写JSON或运行脚本。"
        ),
    }

    if fmt in ("all", "csv"):
        resp["csv_templates"] = csv_templates
        resp["csv_samples"] = csv_samples
    if fmt in ("all", "xlsx"):
        resp["xlsx_templates"] = xlsx_templates

    return resp


def register(mcp, project_root: Path | None = None):
    """Register drillhole intake tools on the MCP server instance."""
    root = (project_root or ROOT).resolve()

    @mcp.tool(name="intake_get_capabilities", annotations=hints(True))
    async def get_capabilities() -> dict:
        """Report drillhole intake engine capabilities, honest openpyxl detection, conventions, and scientific claim limits.

        Inspects environment capabilities without executing Surpac commands. Returns supported table keys,
        accepted dip/azimuth conventions, distance units, and honest non-claims.
        """
        caps = core_get_capabilities()
        return {
            "version": caps.get("version", "2.2.0"),
            "xlsx_supported": caps.get("xlsx_supported", False),
            "openpyxl_version": caps.get("openpyxl_version"),
            "supported_tables": list(TABLE_NAMES),
            "required_fields": REQUIRED_FIELDS,
            "optional_fields": OPTIONAL_FIELDS,
            "dip_conventions": sorted(VALID_DIP_CONVENTIONS),
            "azimuth_conventions": sorted(VALID_AZIMUTH_CONVENTIONS),
            "distance_units": sorted(VALID_DISTANCE_UNITS),
            "scientific_claims": SCIENTIFIC_CLAIMS,
            "limits": caps.get("limits", []),
            "notes_cn": (
                "支持纯标准库CSV解析（无需openpyxl依赖）；当环境中存在openpyxl时自动支持多Sheet Excel文件。"
                "严格执行项目路径验证（禁止跳出项目目录）。不伪造密度或分析质量QAQC。"
            ),
        }

    @mcp.tool(name="intake_get_templates", annotations=hints(True))
    async def get_templates(params: Optional[TemplatesInput] = None) -> dict:
        """Inventory available drillhole intake templates, field dictionary, and placement instructions.

        Returns paths to ready-to-use CSV and Excel templates, sample datasets, and field dictionaries.
        """
        fmt = params.format if params else "all"
        return build_templates_response(root, fmt=fmt)

    @mcp.tool(name="intake_inspect", annotations=hints(False))
    async def inspect(params: InspectInput) -> dict:
        """Inspect drillhole table copies, validate structure, check survey conventions, and report Chinese row/field issues.

        Accepts project-local paths, a folder containing CSVs, or a multi-sheet Excel workbook.
        Returns bounded top issues with Chinese diagnostic details, quality gates (QC/Native/Modeling),
        source SHA-256 digests, and saves full receipt to runs/intake/<run_id>/intake_receipt.json.
        """
        conv_dict = params.conventions.model_dump(exclude_none=True) if params.conventions else None
        receipt = inspect_intake(
            project_root=root,
            paths=params.paths,
            folder=params.folder,
            workbook=params.workbook,
            mapping=params.mapping,
            conventions=conv_dict,
            normalize=False,
            run_id=params.run_id,
        )

        top_issues, omitted = bound_issues(receipt.get("issues", []))
        res = {
            "intake_id": receipt["intake_id"],
            "timestamp": receipt["timestamp"],
            "status": receipt["status"],
            "errors": receipt["errors"],
            "warnings": receipt["warnings"],
            "hole_count": receipt["hole_count"],
            "record_counts": receipt["record_counts"],
            "gates": {
                "can_proceed_to_qc": receipt["can_proceed_to_qc"],
                "can_proceed_to_native": receipt["can_proceed_to_native"],
                "can_proceed_to_modeling": receipt["can_proceed_to_modeling"],
            },
            "source_files": receipt["source_files"],
            "previews": receipt["previews"],
            "mappings": receipt["mappings"],
            "conventions": receipt["conventions"],
            "top_issues": top_issues,
            "total_issues_count": len(receipt.get("issues", [])),
            "omitted_issues_count": omitted,
            "issues_by_rule": receipt["issues_by_rule"],
            "receipt_path": f"runs/intake/{receipt['intake_id']}/intake_receipt.json",
            "scientific_claims": SCIENTIFIC_CLAIMS,
        }
        return res

    @mcp.tool(name="intake_read_saved", annotations=hints(True))
    async def read_saved(params: ReadSavedInput) -> dict:
        """Read a previously persisted intake receipt by run_id without re-reading source tables.

        Loads runs/intake/<run_id>/intake_receipt.json and returns bounded summary, gates, and hashes.
        """
        clean_id = validate_run_id(params.run_id)
        receipt_file = resolve_safe_path(root, f"runs/intake/{clean_id}/intake_receipt.json", must_exist=False)
        if not receipt_file.exists():
            raise FileNotFoundError(f"Saved intake receipt not found: runs/intake/{clean_id}/intake_receipt.json")

        receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
        top_issues, omitted = bound_issues(receipt.get("issues", []))
        res = {
            "intake_id": receipt.get("intake_id", clean_id),
            "timestamp": receipt.get("timestamp"),
            "status": receipt.get("status"),
            "errors": receipt.get("errors", 0),
            "warnings": receipt.get("warnings", 0),
            "hole_count": receipt.get("hole_count", 0),
            "record_counts": receipt.get("record_counts", {}),
            "gates": {
                "can_proceed_to_qc": receipt.get("can_proceed_to_qc", True),
                "can_proceed_to_native": receipt.get("can_proceed_to_native", False),
                "can_proceed_to_modeling": receipt.get("can_proceed_to_modeling", False),
            },
            "source_files": receipt.get("source_files", {}),
            "conventions": receipt.get("conventions", {}),
            "normalized_outputs": receipt.get("normalized_outputs"),
            "top_issues": top_issues,
            "total_issues_count": len(receipt.get("issues", [])),
            "omitted_issues_count": omitted,
            "issues_by_rule": receipt.get("issues_by_rule", {}),
            "receipt_path": f"runs/intake/{clean_id}/intake_receipt.json",
            "scientific_claims": SCIENTIFIC_CLAIMS,
        }
        return res

    @mcp.tool(name="intake_normalize", annotations=hints(False, idempotent=False))
    async def normalize(params: NormalizeInput) -> dict:
        """Normalize drillhole tables into clean standard CSVs under a fresh run ID.

        Enforces that run_id does not already exist. If inspect_run_id or expected_source_hashes is provided,
        verifies source byte hashes; refuses normalization (SOURCE_DRIFT_REFUSED) if source files have changed.
        Writes standard collar.csv, survey.csv, lithology.csv, assay.csv into runs/intake/<run_id>/normalized/.
        Never overwrites original files.
        """
        conv_dict = params.conventions.model_dump(exclude_none=True) if params.conventions else None
        receipt = normalize_intake(
            project_root=root,
            paths=params.paths,
            folder=params.folder,
            workbook=params.workbook,
            mapping=params.mapping,
            conventions=conv_dict,
            run_id=params.run_id,
            inspect_run_id=params.inspect_run_id,
            expected_source_hashes=params.expected_source_hashes,
        )

        top_issues, omitted = bound_issues(receipt.get("issues", []))
        res = {
            "intake_id": receipt["intake_id"],
            "timestamp": receipt["timestamp"],
            "status": receipt["status"],
            "errors": receipt["errors"],
            "warnings": receipt["warnings"],
            "hole_count": receipt["hole_count"],
            "record_counts": receipt["record_counts"],
            "gates": {
                "can_proceed_to_qc": receipt["can_proceed_to_qc"],
                "can_proceed_to_native": receipt["can_proceed_to_native"],
                "can_proceed_to_modeling": receipt["can_proceed_to_modeling"],
            },
            "source_files": receipt["source_files"],
            "normalized_outputs": receipt.get("normalized_outputs"),
            "top_issues": top_issues,
            "total_issues_count": len(receipt.get("issues", [])),
            "omitted_issues_count": omitted,
            "issues_by_rule": receipt["issues_by_rule"],
            "receipt_path": f"runs/intake/{receipt['intake_id']}/intake_receipt.json",
            "scientific_claims": SCIENTIFIC_CLAIMS,
        }
        return res
