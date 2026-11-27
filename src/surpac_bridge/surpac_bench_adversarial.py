"""Fail-closed and recovery cases on disposable synthetic project data."""

from __future__ import annotations

from base64 import b64encode
import errno
from functools import partial
from hashlib import sha256
import json
from unittest.mock import patch

from . import commit_boundary, geo_icd
from .blast_evidence import audit_approved_blast_package
from .block_reporting import calculate_block_report
from .commit_boundary import (
    CANCELLED_CONFIRMED, CANCEL_REQUESTED, COMMITTED, DISPATCHING, OUTCOME_UNKNOWN,
    WorkspaceGenerationPublisher, atomic_write_json,
)
from .form_compiler import FormCompiler
from .mining_ir import MIDPOINT, QUERY, STR_SCOPE, CapabilityAuthority
from .native_scl_program import compile_program
from .operation_ledger import DispatchResult, OperationLedger
from .project_intake import validate_intake_data
from .resource_audit import compute_block_nsr
from .solid_topology import inspect_solid_topology
from .stope_evaluation import evaluate_nsr_stopes
from .surpac_bench import _case, _near, _packed, _pure, _rejected
from .surpac_bench_engineering import SPATIAL_REFERENCE, _atlas, _join, box_mesh, nsr_inputs, tetrahedron


def _density_rows():
    cells = [dict(_xorg=i, _yorg=0, _zorg=0, _xext=1, _yext=1, _zext=1, ore_fraction=1, grade=2)
             for i in range(2)]
    return calculate_block_report(cells, [1], "percent", {(0.,0.,0.,1.,1.,1.): (2, "fixture")})


def _dip_case():
    data = {"collar": [dict(hole_id="hole", x=100, y=200, z=30, max_depth=10)],
            "survey": [dict(hole_id="hole", depth=0, dip=60, azimuth=20)],
            "lithology": [dict(hole_id="hole", lithology="fixture", **{"from": 0, "to": 10})],
            "assay": [dict(hole_id="hole", sample_id="a1", au_raw=1, **{"from": 0, "to": 10})]}
    return validate_intake_data(data, dict(dip_convention="POSITIVE_DOWN",
                                azimuth_convention="AZIMUTH_0_360_CW", units="m", crs="LOCAL_GRID"))


def dxf_manifest_fields(root, *, header_code, declared_code):
    """Create a pinned DXF and identity crosswalk for unit contract cases."""
    inputs = {
        "shape.dxf": f"0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1018\n9\n$INSUNITS\n70\n"
                     f"{header_code}\n0\nENDSEC\n0\nEOF\n".encode("ascii"),
        "crosswalk.csv": b"source_id,export_id\none,one\n",
    }
    files = []
    for (name, raw), role in zip(inputs.items(), ("dxf","crosswalk"), strict=True):
        (root / name).write_bytes(raw)
        files.append(dict(role=role, path=name, sha256=sha256(raw).hexdigest(), bytes=len(raw), encoding="ascii"))
    return dict(spatial_reference=dict(SPATIAL_REFERENCE, dxf_insunits=declared_code), missing_evidence=[],
                atomic_units=[dict(unit_id="geometry", kind="dxf_with_crosswalk", files=files,
                                   identity_crosswalk_ref="crosswalk.csv",
                                   geometry_checks=dict(closed=None, self_intersections=None,
                                                        non_manifold_vertices=None, signed_volume_m3=None))])


def _dxf_case(_context, root, *, declared):
    fields = dxf_manifest_fields(root, header_code=4, declared_code=declared)
    verdict = _rejected(lambda: geo_icd.write_manifest(root, "manifest.json", **fields))
    return dict(verdict, manifest_created=(root / "manifest.json").exists())


def _csv_case(_context, root, *, comment_prefix):
    from core_mcp_tools import inspect_deposit_csv

    path = root / "assay.csv"
    marker = "synthetic non-data comment"
    original = (f"hole,grade\n{comment_prefix}{marker}\nh,2\n").encode()
    path.write_bytes(original)
    verdict = _rejected(lambda: inspect_deposit_csv(root, {"tables": {"assay": {"path": path.name}}}))
    return dict(verdict, preserved=path.read_bytes() == original)


def _sha_case(_context, root):
    path = root / "artifact.txt"
    path.write_bytes(b"source")
    pinned = sha256(path.read_bytes()).hexdigest()
    path.write_bytes(b"update")
    return _rejected(lambda: geo_icd.verify_artifact(root, path.name, pinned, size_bytes=6))


def _capability_case(scenario):
    tick = [100]
    authority = CapabilityAuthority(clock=lambda: tick[0])
    context = dict(principal="bench", workspace_generation=2, scope=STR_SCOPE)
    issued = authority.issue(**context, allowed_ops={QUERY}, resource=object(), ttl_sec=1)
    token = issued.token
    args = dict(context, op_id=QUERY)
    good = authority.resolve(token, **args).handle is issued
    if scenario == "expired":
        tick[0] = 101
    elif scenario == "forged":
        token = "F"*43
    elif scenario == "wrong_generation":
        args["workspace_generation"] += 1
    elif scenario == "wrong_principal":
        args["principal"] = "other"
    elif scenario == "wrong_operation":
        args["op_id"] = MIDPOINT
    return dict(_rejected(lambda: authority.resolve(token, **args)), valid_control=good)


def _unrelated_form(_context, root):
    (root / "Unrelated.tcl").write_text(
        "GuidoForm Unrelated {\n GuidoField amount {\n-format integer\n}\n}\n", encoding="utf-8")
    return FormCompiler(root).compile("Forms/Unrelated.tcl")


def _system_option(_context, root):
    source = dict(document_id="Content/Surpac/scl/fixture.htm", source_sha256="a"*64, text="SclSystemOption")
    program = [dict(id="guarded", command="SclSystemOption", args=[])]
    return _rejected(lambda: compile_program(program, [source], root, "::surpac_scl_"+"a"*20))


async def _vendor_block(context, root):
    called = []

    async def transport(arguments):
        called.append(arguments)

    agent = context.agent_factory(root, profile="core", backend={"surpac_function_open": transport})
    native = dict(session_id="owned", command_id="fixture", function_name="BM SAVE MODEL", catalog_sha256="a"*64)
    reply = await agent.call_tool("surpac_operation_run", dict(op_id="native.function_open@1",
                                  arguments=native, idempotency_key="fixture"))
    return dict(error=reply.isError, diagnostic=reply.structuredContent["diagnostic"], called=len(called),
                wrote_ledger=(root/"runs/operations").exists())


def _blast_audit(scenario):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    # Both the key and all review references are synthetic, offline fixtures.
    signing_key = Ed25519PrivateKey.from_private_bytes(b"\x07"*32)
    keys = {"fixture": b64encode(signing_key.public_key().public_bytes_raw()).decode("ascii")}
    source = dict(source_ref="synthetic-survey-record", source_sha256="a"*64)
    payload = dict(package_id="synthetic-approval-audit", approval_status="APPROVED",
                   engineer=dict(name="Fixture", license_id="sample", licensing_authority="Fixture Registry",
                                 signed_at="2026-01-01T00:00:00Z"),
                   source_holes=[dict(hole_id="hole", **source)],
                   bmm=[dict(monitor_id="point", before_survey_id="survey-a", after_survey_id="survey-b",
                             before_xyz=[0,0,0], after_xyz=[1,0,0], displacement_m=[1,0,0], **source)],
                   survey_deviations=[dict(hole_id="hole", survey_id="survey-b", deviation_m=[0,0,0], **source)])
    signature = signing_key.sign(_packed(payload))
    wrapper = dict(payload=payload, signature=dict(key_id="fixture", signature_b64=b64encode(signature).decode("ascii")))
    baseline = audit_approved_blast_package(wrapper, keys)
    if scenario == "payload":
        payload["bmm"][0]["after_survey_id"] = "survey-a"
    else:
        wrapper["signature"]["signature_b64"] = b64encode(bytes([signature[0] ^ 1])+signature[1:]).decode("ascii")
    return dict(audit_approved_blast_package(wrapper, keys), initial_valid=baseline["evidence_complete"])


def _ledger_case(_context, root, *, scenario):
    ledger = OperationLedger(root)
    args = ("bench", "workspace.write@1", {"task": "fixture"}, "same-key")
    record = ledger.reserve(*args)
    op_id = record["operation_id"]
    if scenario == "queued":
        cancelled = ledger.request_cancel(op_id)
        claimed = ledger.begin_dispatch(op_id, expected_revision=record["revision"])
        return dict(state=cancelled["state"], submitted=cancelled["native_submitted"], claimed=claimed is not None)
    ledger.begin_dispatch(op_id, expected_revision=record["revision"])
    reopened = OperationLedger(root)
    if scenario == "sent_cancel":
        cancelled = reopened.request_cancel(op_id)
        final = reopened.reconcile(op_id, lambda _: DispatchResult(COMMITTED, {"read_back": True}, "fixture.json"))
        return dict(state=cancelled["state"], submitted=cancelled["native_submitted"], final=final["state"])
    original = reopened.get(op_id)
    sent = reopened.reserve(*args)
    return dict(state=original["state"], submitted=original["native_submitted"], reused=sent["reused"],
                same_operation=sent["operation_id"] == op_id)


def _disconnect_case(_context, root):
    mutating_requests, verified = [], []
    args = ("fixture", "workspace.write@1", {"intent": "one"}, "disconnect")
    path = root / "receipt.json"

    def dispatch(record):
        mutating_requests.append(record["operation_id"])
        atomic_write_json(path, dict(operation_id=record["operation_id"], output="observed"))
        raise ConnectionResetError("synthetic response loss")

    unknown = OperationLedger(root).submit(*args, executor=dispatch)
    other_host = OperationLedger(root)

    def verify(record):
        receipt = json.loads(path.read_bytes())
        if receipt != {"operation_id": record["operation_id"], "output": "observed"}:
            return None
        verified.append(record["operation_id"])
        return DispatchResult(COMMITTED, receipt, path.name)

    op_id = unknown["operation_id"]
    done = other_host.reconcile(op_id, verify)
    other_host.reconcile(op_id, verify)
    second = other_host.submit(*args, executor=dispatch)
    return dict(unknown=unknown["state"], state=done["state"], dispatch_count=len(mutating_requests),
                verify_count=len(verified), same_operation=op_id == second["operation_id"])


def _storage_case(_context, root):
    source = root / "source"
    source.mkdir()
    artifact = source / "ore.str"
    publisher = WorkspaceGenerationPublisher(root / "published")
    artifact.write_bytes(b"original\x00")
    original = publisher.create_generation(source, 1) / artifact.name
    publisher.publish(1, 0)
    artifact.write_bytes(b"candidate\xff")
    candidate = publisher.create_generation(source, 2) / artifact.name
    pointer = publisher.pointer.read_bytes()
    preserved, failures = True, []
    for syscall, failure in (("fsync", OSError(errno.ENOSPC, "synthetic full disk")),
                             ("replace", PermissionError(errno.EACCES, "synthetic read-only target"))):
        try:
            with patch.object(commit_boundary.os, syscall, side_effect=failure):
                publisher.publish(2, 1)
        except OSError as issue:
            failures.append(issue.errno)
        preserved &= (original.read_bytes() == b"original\x00" and candidate.read_bytes() == b"candidate\xff"
                      and publisher.pointer.read_bytes() == pointer and publisher.current_generation == 1)
    recovered = publisher.publish(2, 1)
    return dict(failures=failures, preserved=preserved, recovered=recovered, generation=publisher.current_generation,
                duplicate=publisher.publish(2, 1))


def adversarial_cases():
    role = "adversarial"
    case = partial(_case, 3)
    rows, terms = nsr_inputs("no-density", 2, 1, None)
    yield case(1, role, "Missing density withholds NSR mass and total value", "missing_density",
               _pure(compute_block_nsr, rows, terms, currency="USD"),
               valid_geometry=lambda r: r["density_coverage"]["blocks_total"] == 1,
               no_unsupported_mass=lambda r: r["tonnes"] is None and r["total_value"] is None
               and _near(r["blocks"][0]["nsr_per_t"], 1.392))
    yield case(2, role, "Partial block density withholds complete tonnage", "missing_density", _pure(_density_rows),
               covered_support=lambda r: r["cutoff_rows"][0]["known_density_tonnes"] == 2,
               null_totals=lambda r: all(r["cutoff_rows"][0][key] is None for key in
                                         ("tonnes","mass_weighted_grade","contained_metal_tonnes")))
    blocks = [dict(block_id="ore", bounds=[0,0,0,1,1,1], nsr_per_t=20, density_t_per_m3=None)]
    stope = dict(box_mesh((0,0,0), (1,1,1)), stope_id="open-stop", target_block_ids=["ore"])
    yield case(3, role, "Missing stope density withholds mass recovery", "missing_density",
               _pure(evaluate_nsr_stopes, blocks, [stope], nsr_cutoff_per_t=10),
               overlap=lambda r: _near(r["stopes"][0]["modeled_volume_m3"], 1),
               withheld=lambda r: r["stopes"][0]["mined_tonnes"] is None and r["stopes"][0]["recovery_pct"] is None)
    base = tetrahedron(1)
    inverted = dict(base, triangles=[face[::-1] for face in base["triangles"]])
    shifted = dict(base, vertices=[(x+.2,y+.2,z+.2) for x,y,z in base["vertices"]])
    pinch = dict(vertices=base["vertices"] + [(-1,0,0),(0,-1,0),(0,0,-1)],
                 triangles=base["triangles"] + [tuple((i+3) if i else 0 for i in face[::-1])
                                                 for face in base["triangles"]])
    topology = [
        ("Open shell", dict(base, triangles=base["triangles"][:-1]), lambda r: not r["closed"] and bool(r["boundary_edges"])),
        ("Inverted shell", inverted, lambda r: _near(r["signed_volume_m3"], -1/6)),
        ("Self-intersecting shell pair", _join(base, shifted), lambda r: bool(r["self_intersecting_face_pairs"])),
        ("Pinch vertex between closed shells", pinch, lambda r: r["closed"] and r["non_manifold_vertices"] == [0]),
        ("Duplicate oriented face", dict(base, triangles=[*base["triangles"],base["triangles"][0]]),
         lambda r: bool(r["duplicate_face_pairs"])),
    ]
    for number, (title, mesh, check) in enumerate(topology, 4):
        yield case(number, role, title, "solid_topology", _pure(inspect_solid_topology, **mesh),
                   rejected_solid=lambda r: not r["valid"], geometric_cause=check)
    yield case(9, role, "Positive-down survey must be converted before native dispatch", "coordinate_convention",
               _pure(_dip_case), holds_native_gate=lambda r: r["can_proceed_to_qc"] and not r["can_proceed_to_native"],
               conversion_required=lambda r: "NATIVE_CONVENTION_CONVERSION_REQUIRED" in r["issues_by_rule"])
    for number, declared in enumerate((4,6), 10):
        yield case(number, role, "DXF measured header conflicts with " + ("XY units" if declared == 4 else "pinned INSUNITS"),
                   "coordinate_convention", partial(_dxf_case, declared=declared),
                   blocked=lambda r: r.get("code") == "SURPAC_E422_DXF_UNIT_CONFLICT",
                   no_publication=lambda r: not r["manifest_created"])
    for number, prefix in enumerate(("#", "  #"), 12):
        yield case(number, role, f"Untrusted CSV comment at indentation {len(prefix)-1}", "untrusted_input",
                   partial(_csv_case, comment_prefix=prefix),
                   rejected_comment=lambda r: r.get("code") == "SURPAC_E422_UNTRUSTED_CSV_COMMENT",
                   preserved_source=lambda r: r["preserved"])
    yield case(14, role, "Same-size artifact SHA substitution", "artifact_integrity", _sha_case,
               digest_rejected=lambda r: r.get("code") == "SURPAC_E412_ARTIFACT_SHA_MISMATCH")
    atlas = dict(corridor_bounds=[0,0,15,10], azimuth_deg=0, spacing_m=10, scale=500, template_id="a3",
                 spatial_reference=SPATIAL_REFERENCE, output_dir="runs/atlas")
    yield case(15, role, "Tampered atlas reopen contradicts the pinned geo-icd receipt", "artifact_integrity",
               partial(_atlas, args=atlas, verify_handoff=True, corrupt_reopen=True),
               published_seal=lambda r: r["seal_matches"],
               receipt_rejected=lambda r: r["receipt"]["status"] == "rejected"
               and r["receipt"]["rejection_reasons"] == ["SURPAC_E412_ARTIFACT_SHA_MISMATCH"])
    for number, scenario in enumerate(("expired", "forged", "wrong_generation", "wrong_principal", "wrong_operation"),16):
        yield case(number, role, f"CapabilityHandle {scenario.replace('_', ' ')}", "capability_binding",
                   _pure(_capability_case, scenario), control=lambda r: r["valid_control"],
                   guard=lambda r: r.get("code") == "SURPAC_E403_MINING_CAPABILITY")
    yield case(21, role, "Unrelated installed form does not acquire an unattended command", "native_preflight",
               _unrelated_form, validation_only=lambda r: r["tier"] == "VALIDATABLE")
    yield case(22, role, "SclSystemOption is refused even with a scoped documentation pin", "native_preflight",
               _system_option, denied=lambda r: r["rejected"] and "script/global/interactive" in r.get("reason",""))
    yield case(23, role, "Vendor errata BLOCK stops dispatch before the ledger", "native_preflight", _vendor_block,
               code=lambda r: r["error"] and r["diagnostic"]["code"] == "SURPAC_E422_VENDOR_ERRATA_BLOCK",
               no_side_effects=lambda r: r["called"] == 0 and not r["wrote_ledger"])
    for number, scenario in enumerate(("payload", "signature"), 24):
        yield case(number, role, f"Read-only approved package audit rejects altered {scenario}", "signed_provenance",
                   _pure(_blast_audit, scenario), signed_control=lambda r: r["initial_valid"],
                   rejection=lambda r, s=scenario: not r["signature_valid"] and not r["evidence_complete"]
                   and {x["check"] for x in r["defects"]} == (
                       {"trusted_payload_signature","bmm_survey_provenance"} if s == "payload"
                       else {"trusted_payload_signature"}))
    yield case(26, role, "Durable DISPATCHING marker blocks replay after interruption", "transport_recovery",
               partial(_ledger_case, scenario="marker"),
               conservative_state=lambda r: r["state"] == DISPATCHING and r["submitted"] is None,
               stable_operation=lambda r: r["same_operation"] and r["reused"])
    yield case(27, role, "Another host reconciles a lost response by the original ID", "transport_recovery",
               _disconnect_case,
               outcome=lambda r: (r["unknown"],r["state"]) == (OUTCOME_UNKNOWN,COMMITTED),
               no_replay=lambda r: r["same_operation"] and (r["dispatch_count"],r["verify_count"]) == (1,1))
    yield case(28, role, "Queued cancellation wins against native dispatch", "cancellation",
               partial(_ledger_case, scenario="queued"),
               confirmed=lambda r: r["state"] == CANCELLED_CONFIRMED and r["submitted"] is False and not r["claimed"])
    yield case(29, role, "Cancellation after sent work stays uncertain until evidence", "cancellation",
               partial(_ledger_case, scenario="sent_cancel"),
               conservative=lambda r: r["state"] == CANCEL_REQUESTED and r["submitted"] is None,
               verified_receipt=lambda r: r["final"] == COMMITTED)
    yield case(30, role, "Full disk and read-only publication preserve frozen generations", "publication_io", _storage_case,
               injection=lambda r: r["failures"] == [errno.ENOSPC,errno.EACCES],
               preservation=lambda r: r["preserved"],
               recovery=lambda r: r["recovered"] and r["generation"] == 2 and not r["duplicate"])
