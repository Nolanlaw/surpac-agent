"""Commercial terms, density coverage and sealed resource review evidence."""

from copy import deepcopy
from hashlib import sha256
from math import fsum, prod
import re

from .phase3_inputs import finite, identifier, index_rows, positive, provenance, vector
from .spatial_contracts import content_fingerprint, plan_recompute


def compute_block_nsr(blocks, terms, *, currency):
    """Calculate NSR per ore tonne and density-supported amounts in one currency."""
    identifier(currency, "currency")
    if not terms or not blocks:
        raise ValueError("Supply commercial terms and source blocks")
    index_rows(blocks, "block_id")
    normalized = {}
    for element, term in terms.items():
        identifier(element, "element")
        normalized[element] = dict(
            price=finite(term["price_per_payable_unit"], "price", minimum=0),
            recovery=finite(term["recovery"], "recovery", minimum=0, maximum=1),
            payable=finite(term["payable_fraction"], "payable fraction", minimum=0, maximum=1),
            deduction=finite(term["smelter_deduction_per_recovered_unit"], "smelter deduction", minimum=0),
            conversion=positive(term["grade_to_metal_units_per_tonne"], "grade conversion"),
            unit=identifier(term["metal_unit"], "metal unit"),
        )
    results = []
    for block in blocks:
        grades = block["grades"]
        if grades.keys() != terms.keys():
            raise ValueError("Every grade row must match the explicitly priced elements")
        volume = positive(block["volume_m3"], "block volume")
        bounds = block.get("bounds")
        if bounds is not None:
            box = vector(bounds, "block bounds", size=6)
            dimensions = [high-low for low, high in zip(box[:3], box[3:])]
            if min(dimensions) <= 0 or abs(prod(dimensions)-volume) > 1e-9 * volume:
                raise ValueError("Block volume must agree with its three-dimensional bounds")
        density = block.get("density_t_per_m3")
        tonnes = None if density is None else positive(density, "density_t_per_m3") * volume
        elements = {}
        for element, term in normalized.items():
            contained = finite(grades[element], f"{element} grade", minimum=0) * term["conversion"]
            recovered = contained * term["recovery"]
            payable = recovered * term["payable"]
            elements[element] = dict(
                metal_unit=term["unit"], nsr_per_t=payable*term["price"]-recovered*term["deduction"],
                contained_metal=None if tonnes is None else contained*tonnes,
                payable_metal=None if tonnes is None else payable*tonnes,
            )
        nsr = fsum(row["nsr_per_t"] for row in elements.values())
        row = dict(block_id=block["block_id"], volume_m3=volume, density_t_per_m3=density, tonnes=tonnes,
                   density_coverage=dict(blocks_with_density=int(tonnes is not None), blocks_total=1),
                   nsr_per_t=nsr, total_value=None if tonnes is None else nsr*tonnes, elements=elements)
        if bounds is not None:
            row["bounds"] = list(box)
        results.append(row)
    covered = [row for row in results if row["tonnes"] is not None]
    missing = [row["block_id"] for row in results if row["tonnes"] is None]
    volume = fsum(row["volume_m3"] for row in results)
    covered_volume = fsum(row["volume_m3"] for row in covered)
    return dict(currency=currency, blocks=results, tonnes=None if missing else fsum(row["tonnes"] for row in results),
                total_value=None if missing else fsum(row["total_value"] for row in results),
                density_coverage=dict(blocks_with_density=len(covered), blocks_total=len(results),
                                      volume_with_density_m3=covered_volume, volume_total_m3=volume,
                                      volume_fraction=covered_volume/volume, missing_block_ids=missing),
                provenance=provenance("payable sales less deductions per recovered metal unit",
                                      blocks=blocks, terms=terms, currency=currency))


_REVIEW_TEMPLATES = {
    "JORC_2012": {
        "status": "PUBLISHED_CODE",
        "source": "https://www.jorc.org/library/",
        "sections": ["Sampling and data", "Exploration results", "Mineral resources", "Ore reserves",
                     "Competent Person consent"],
    },
    "JORC_2026_DRAFT": {
        "status": "DRAFT_REVIEW_REFERENCE",
        "source": "https://www.jorc.org/code-update/",
        "sections": ["Sampling and data", "Exploration results", "Mineral resources", "Ore reserves",
                     "Competent Person relevant experience and consent", "Draft criteria applicability"],
    },
    "GBT_17766_2020": {
        "status": "PUBLISHED_CLASSIFICATION_STANDARD",
        "source": "https://std.samr.gov.cn/gb/search/gbDetailedCNF?id=A24AF19F40E25C2EE05397BE0A0A5E0D",
        "sections": ["Geological confidence", "Resource classification", "Modifying factors",
                     "Reserve conversion and classification", "Technical review sign-off"],
    },
}
_REQUIRED_EVIDENCE = (
    "source_data", "sampling_qaqc", "domaining", "density_coverage",
    "estimation_parameters", "qkna", "swath", "classification_basis",
)


def _summary(role, source):
    if role == "qkna":
        candidates = source.get("candidates", [])
        return dict(ranking=source.get("ranking", []),
                    candidates=[{key: row.get(key) for key in (
                        "candidate_id", "status", "sigma_b2", "sigma_ok2", "kriging_efficiency", "regression_slope",
                    )} for row in candidates])
    return dict(threshold_pct=source.get("threshold_pct"),
                axes={axis: dict(slice_count=len(rows),
                                 flagged_slice_count=sum(bool(row["flagged_methods"]) for row in rows),
                                 composite_count=sum(row["composite_count"] for row in rows),
                                 block_count=sum(row["block_count"] for row in rows))
                      for axis, rows in source.get("axes", {}).items()})


def build_resource_audit_bundle(evidence, *, standards, project_id, missing_evidence=()):
    """Seal inline evidence and its lineage in an unapproved JSON and Markdown review package."""
    identifier(project_id, "project_id")
    if not standards or len(set(standards)) != len(standards) or any(s not in _REVIEW_TEMPLATES for s in standards):
        raise ValueError("Choose distinct resource review templates")
    sources = index_rows(evidence, "evidence_id")
    nodes = {}
    artifacts = {}
    flags = []
    summaries = {"qkna": [], "swath": []}
    for evidence_id, row in sources.items():
        role = identifier(row["role"], "evidence role")
        payload = deepcopy(row["content"])
        if payload is None:
            raise ValueError(f"Evidence {evidence_id} has no content")
        digest = content_fingerprint(payload)
        if "expected_sha256" in row and row["expected_sha256"] != digest:
            raise ValueError(f"Evidence hash mismatch for {evidence_id}")
        depends = row.get("depends_on", [])
        if not isinstance(depends, (list, tuple)) or len(set(depends)) != len(depends):
            raise ValueError(f"Provide a list of distinct predecessors for {evidence_id}")
        trace = {}
        for field in ("original_reference", "recorded_by", "recorded_at"):
            trace[field] = row.get(field)
            if not trace[field]:
                flags.append(dict(role=role, evidence_id=evidence_id, reason=f"Missing {field}"))
            else:
                identifier(trace[field], field)
        nodes[evidence_id] = dict(depends=depends, recipe=role, inputs={"content": digest})
        artifacts[evidence_id] = dict(evidence_id=evidence_id, role=role, sha256=digest,
                                      depends_on=list(depends), content=payload, **trace)
        if role in summaries:
            if not isinstance(payload, dict) or not payload.get("candidates" if role == "qkna" else "axes"):
                flags.append(dict(role=role, evidence_id=evidence_id, reason="Missing numeric summary inputs"))
            else:
                summaries[role].append(dict(evidence_id=evidence_id, **_summary(role, payload)))
    roles = {row["role"] for row in artifacts.values()}
    flags.extend(dict(role=role, evidence_id=None, reason="Required source evidence absent")
                 for role in _REQUIRED_EVIDENCE if role not in roles)
    flags.extend(dict(role=None, evidence_id=None, reason=identifier(reason, "missing evidence reason"))
                 for reason in missing_evidence)
    plan = plan_recompute(nodes)
    document = dict(
        schema="surpac-resource-evidence/v1", project_id=project_id,
        certification_status="UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE",
        competent_person_signoff=dict(name=None, registration=None, signature=None, date=None),
        templates=[dict(template_id=value, **deepcopy(_REVIEW_TEMPLATES[value])) for value in standards],
        alcoa_plus_plus=dict(
            attributable="recorded_by", contemporaneous="recorded_at", original="original_reference",
            legible="JSON and Markdown", accurate="evidence version hashes and QA/QC references",
            complete="coverage denominators and missing evidence", consistent="dependency order",
            enduring="sealed evidence manifest", available="bundled evidence content", traceable="lineage signatures",
        ),
        evidence=[artifacts[key] for key in plan["order"]],
        lineage=dict(order=plan["order"], nodes=nodes, signatures=plan["signatures"]),
        qkna_summaries=summaries["qkna"], swath_summaries=summaries["swath"],
        missing_evidence=flags,
    )

    def line(value):
        return re.sub(r"([\\`*_[\]<>#|])", r"\\\1", " ".join(str(value).splitlines()))

    markdown = [
        f"# Resource evidence review · {line(project_id)}", "",
        "`UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE`", "",
        "## Review templates", "",
        *(f"- {row['template_id']} · {row['status']} · " + " / ".join(row["sections"])
          for row in document["templates"]),
        "", "## Evidence and lineage", "",
        *(f"- {line(key)} · {line(artifacts[key]['role'])} · `{artifacts[key]['sha256']}`"
          + (" · from " + ", ".join(map(line, nodes[key]["depends"])) if nodes[key]["depends"] else "")
          for key in plan["order"]),
        "", "## Missing evidence", "",
        *(f"- **Review required** · {line(item['role'] or 'Project')} · {line(item['reason'])}"
          for item in flags),
        "", "## QKNA and swath", "",
        *(f"- QKNA {line(row['evidence_id'])} · {len(row['candidates'])} candidates · "
          + ", ".join(map(line, row["ranking"])) for row in summaries["qkna"]),
        *(f"- Swath {line(row['evidence_id'])} · " + ", ".join(
            f"{line(axis)} {value['flagged_slice_count']}/{value['slice_count']} flagged"
            for axis, value in row["axes"].items()) for row in summaries["swath"]),
        "", "## Competent Person sign-off", "",
        "Name ____________________", "Registration ____________________",
        "Signature ____________________", "Date ____________________", "",
    ]
    rendered = "\n".join(markdown)
    manifest = dict(schema="surpac-resource-seal/v1", files={
        "resource-evidence.json": content_fingerprint(document),
        "resource-evidence.md": sha256(rendered.encode("utf-8")).hexdigest(),
    }, evidence_sha256={key: artifacts[key]["sha256"] for key in plan["order"]},
        json_encoding="UTF-8 canonical JSON with sorted keys and compact separators")
    return dict(json=document, markdown=rendered, sealed_manifest=manifest,
                manifest_sha256=content_fingerprint(manifest))
