import json
from pathlib import Path
import tempfile
import unittest

from surpac_bridge.project_tasks import ProjectTaskStore


class ProjectTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "project"
        self.root.mkdir()

    def _write_action(self, arguments):
        target = self.root / arguments["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(arguments["content"], encoding="utf-8")
        return {
            "status": "SUCCEEDED",
            "output": {"path": arguments["path"], "content": arguments["content"]},
            "evidence": {"artifacts": [arguments["path"]]},
        }

    def test_composes_novel_steps_and_binds_prior_result(self):
        seen = []

        def summarize(arguments):
            source = self.root / arguments["source"]
            content = source.read_text(encoding="utf-8")
            seen.append(content)
            return self._write_action(
                {"path": arguments["destination"], "content": content.upper()}
            )

        store = ProjectTaskStore(
            self.root,
            actions={"write": self._write_action, "summarize": summarize},
        )
        steps = [
            {
                "id": "source",
                "action": "write",
                "arguments": {"path": "outputs/source.txt", "content": "north ridge"},
                "depends_on": [],
            },
            {
                "id": "summary",
                "action": "summarize",
                "arguments": {
                    "source": {"$step": "source", "path": ["output", "path"]},
                    "destination": "outputs/summary.txt",
                },
                "depends_on": ["source"],
            },
        ]

        planned = store.plan("ridge-summary", steps)
        self.assertEqual("PLANNED", planned["status"])
        receipt = store.submit("ridge-summary")

        self.assertEqual("SUCCEEDED", receipt["status"])
        self.assertEqual(["north ridge"], seen)
        self.assertEqual(
            "NORTH RIDGE",
            (self.root / "outputs/summary.txt").read_text(encoding="utf-8"),
        )
        self.assertEqual(
            "outputs/source.txt",
            receipt["steps"][1]["resolved_input"]["source"],
        )
        self.assertEqual("COMPLETED", receipt["steps"][1]["state"])
        self.assertTrue(receipt["steps"][1]["artifact_readback"])

    def test_duplicate_submit_returns_saved_receipt_without_repeating_effect(self):
        store = ProjectTaskStore(self.root, actions={"write": self._write_action})
        steps = [
            {
                "id": "output",
                "action": "write",
                "arguments": {"path": "outputs/once.txt", "content": "once"},
                "depends_on": [],
            }
        ]
        store.plan("one-shot", steps)

        first = store.submit("one-shot")
        second = store.submit("one-shot")

        self.assertEqual("SUCCEEDED", first["status"])
        self.assertEqual(first, second)
        self.assertEqual("once", (self.root / "outputs/once.txt").read_text("utf-8"))

    def test_unknown_after_side_effect_is_never_replayed_and_completed_steps_stay_done(self):
        effects = self.root / "effects.log"

        def append_once(arguments):
            with effects.open("a", encoding="utf-8") as stream:
                stream.write(arguments["value"] + "\n")
            if arguments["value"] == "uncertain":
                raise RuntimeError("action response lost after the file write")
            return {
                "status": "SUCCEEDED",
                "output": {"value": arguments["value"]},
                "evidence": {"observed": arguments["value"]},
            }

        store = ProjectTaskStore(self.root, actions={"append": append_once})
        store.plan(
            "interrupted",
            [
                {
                    "id": "certain",
                    "action": "append",
                    "arguments": {"value": "certain"},
                    "depends_on": [],
                },
                {
                    "id": "uncertain",
                    "action": "append",
                    "arguments": {"value": "uncertain"},
                    "depends_on": ["certain"],
                },
            ],
        )

        first = store.submit("interrupted")
        replay_attempt = store.submit("interrupted")
        reconciled = store.resume("interrupted")

        self.assertEqual("UNKNOWN", first["status"])
        self.assertEqual("UNKNOWN", replay_attempt["status"])
        self.assertEqual("UNKNOWN", reconciled["status"])
        self.assertEqual(
            ["certain", "uncertain"],
            effects.read_text(encoding="utf-8").splitlines(),
        )
        self.assertEqual("COMPLETED", reconciled["steps"][0]["state"])
        self.assertEqual("UNKNOWN", reconciled["steps"][1]["state"])

    def test_changed_plan_and_tampered_persisted_plan_are_rejected(self):
        store = ProjectTaskStore(self.root, actions={"write": self._write_action})
        steps = [
            {
                "id": "output",
                "action": "write",
                "arguments": {"path": "outputs/original.txt", "content": "original"},
                "depends_on": [],
            }
        ]
        planned = store.plan("hash-bound", steps)
        changed = [
            {
                **steps[0],
                "arguments": {
                    "path": "outputs/changed.txt",
                    "content": "changed",
                },
            }
        ]
        with self.assertRaises(ValueError):
            store.plan("hash-bound", changed)

        record_path = self.root / "runs/project-tasks/tasks/hash-bound.json"
        persisted = json.loads(record_path.read_text(encoding="utf-8"))
        persisted["plan"]["steps"][0]["arguments"]["content"] = "tampered"
        record_path.write_text(json.dumps(persisted), encoding="utf-8")

        with self.assertRaises(ValueError):
            store.get("hash-bound")
        self.assertEqual(64, len(planned["plan_sha256"]))
        self.assertFalse((self.root / "outputs/changed.txt").exists())

    def test_traversal_and_symlink_artifacts_cannot_be_read_as_project_evidence(self):
        store = ProjectTaskStore(self.root, actions={"evidence": lambda _: {
            "status": "SUCCEEDED",
            "evidence": {"artifacts": ["../outside.txt"]},
        }})
        store.plan(
            "traversal",
            [
                {
                    "id": "readback",
                    "action": "evidence",
                    "arguments": {},
                    "depends_on": [],
                }
            ],
        )
        traversal = store.submit("traversal")
        self.assertEqual("FAILED", traversal["status"])
        self.assertEqual("FAILED", traversal["steps"][0]["state"])

        external = self.root.parent / "external"
        external.mkdir()
        artifact = external / "evidence.txt"
        artifact.write_text("outside", encoding="utf-8")
        alias = self.root / "alias"
        try:
            alias.symlink_to(external, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"directory symlinks are unavailable here: {error}")

        linked_store = ProjectTaskStore(
            self.root,
            actions={"evidence": lambda _: {
                "status": "SUCCEEDED",
                "evidence": {"artifacts": ["alias/evidence.txt"]},
            }},
        )
        linked_store.plan(
            "symlink",
            [
                {
                    "id": "readback",
                    "action": "evidence",
                    "arguments": {},
                    "depends_on": [],
                }
            ],
        )
        symlinked = linked_store.submit("symlink")
        self.assertEqual("FAILED", symlinked["status"])
        self.assertEqual("FAILED", symlinked["steps"][0]["state"])

    def test_missing_artifact_readback_is_not_success(self):
        store = ProjectTaskStore(
            self.root,
            actions={"missing": lambda _: {
                "status": "SUCCEEDED",
                "evidence": {"artifacts": ["outputs/not-created.txt"]},
            }},
        )
        store.plan(
            "missing-output",
            [
                {
                    "id": "missing",
                    "action": "missing",
                    "arguments": {},
                    "depends_on": [],
                }
            ],
        )

        receipt = store.submit("missing-output")

        self.assertEqual("FAILED", receipt["status"])
        self.assertEqual("FAILED", receipt["steps"][0]["state"])

    def test_unrecognized_action_status_is_unknown_and_never_replayed(self):
        calls = []

        def waiting(_arguments):
            calls.append("called")
            return {"status": "WAITING", "evidence": {"observed": True}}

        store = ProjectTaskStore(self.root, actions={"waiting": waiting})
        store.plan(
            "unrecognized-status",
            [
                {
                    "id": "wait",
                    "action": "waiting",
                    "arguments": {},
                    "depends_on": [],
                }
            ],
        )

        first = store.submit("unrecognized-status")
        duplicate = store.submit("unrecognized-status")
        reconciled = store.resume("unrecognized-status")

        self.assertEqual("UNKNOWN", first["status"])
        self.assertEqual("UNKNOWN", duplicate["status"])
        self.assertEqual("UNKNOWN", reconciled["status"])
        self.assertEqual(["called"], calls)

    def test_project_recipe_reuses_steps_for_a_new_batch_with_new_inputs(self):
        store = ProjectTaskStore(self.root, actions={"write": self._write_action})
        store.save_recipe(
            "save-summary",
            [
                {
                    "id": "write",
                    "action": "write",
                    "arguments": {},
                    "depends_on": [],
                }
            ],
            version="v1",
            provenance={"source": "project-session", "accepted_by": "user"},
        )

        for task_id, path, content in (
            ("batch-a", "outputs/a.txt", "A"),
            ("batch-b", "outputs/b.txt", "B"),
        ):
            store.plan_recipe(
                task_id,
                "save-summary",
                step_arguments={"write": {"path": path, "content": content}},
            )
            store.submit(task_id)

        self.assertEqual("A", (self.root / "outputs/a.txt").read_text("utf-8"))
        self.assertEqual("B", (self.root / "outputs/b.txt").read_text("utf-8"))
        self.assertEqual("v1", store.get_recipe("save-summary")["version"])

    def test_accepted_project_knowledge_keeps_provenance_and_versions(self):
        store = ProjectTaskStore(self.root, actions={})
        first = store.save_knowledge(
            "rule",
            "section-naming",
            {"pattern": "section-<number>"},
            provenance={"source": "user-confirmation", "date": "2026-10-23"},
            version="v1",
        )
        second = store.save_knowledge(
            "rule",
            "section-naming",
            {"pattern": "section-<number>-<side>"},
            provenance={"source": "user-confirmation", "date": "2026-10-23"},
            version="v2",
        )

        saved = store.get_knowledge("rule", "section-naming")
        self.assertEqual("ACCEPTED", first["state"])
        self.assertEqual("v2", second["version"])
        self.assertEqual(["v1", "v2"], [item["version"] for item in saved["versions"]])
        self.assertEqual("user-confirmation", saved["versions"][0]["provenance"]["source"])


if __name__ == "__main__":
    unittest.main()
