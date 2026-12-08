"""Synthetic policy tests; no database or application imports required."""
import unittest
from datetime import datetime, timezone
from v46_project_evidence_dry_run import (
    parse_diff, stable_history, audit_supports, evidence_supports,
)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.ref = {"document_id": "doc", "page_no": 1, "quote_text": "Oracle"}
        self.diff = dict(review_status="ACCEPTED", field_name="skills",
                         candidate_path="projects[0].skills[0]",
                         existing_target_id="p", change_type="UPDATE",
                         new_value={"code": "TECH-ORACLE", "source_refs": [self.ref]},
                         decided_value=None)
        self.project = dict(id="p", project_name="Project A", customer_name="Customer",
                            start_date="2020-01-01", end_date="2020-12-31",
                            skills=[{"code": "TECH-ORACLE"}],
                            expertise=[{"code": "EXP-A", "evidence_type": "EXPLICIT"}])
        self.time = datetime.now(timezone.utc)
        self.revisions = [
            dict(revision_no=4, project=self.project, created_at=None, source_type="AI_CONFIRMED"),
            dict(revision_no=5, project=dict(self.project, project_summary="edited"),
                 created_at=self.time, source_type="USER"),
        ]
        self.evidence = dict(allowed_document=True, live_document=True,
                             same_person=True, page_matches=True, offset_matches=True,
                             extraction_method="TEXT_PARSER", document_id="doc",
                             page_no=1, quote_text="Oracle")

    def test_direct_relation(self):
        self.assertEqual(parse_diff(self.diff)[2][:3], ("skills", "TECH-ORACLE", "TECH-ORACLE"))

    def test_rejected_modified_pending(self):
        for status in ("REJECTED", "MODIFIED", "PENDING"):
            self.assertEqual(parse_diff(dict(self.diff, review_status=status))[0], "EXCLUDED")

    def test_root_and_missing_target(self):
        for patch in (dict(field_name=None), dict(existing_target_id=None)):
            self.assertEqual(parse_diff(dict(self.diff, **patch))[0], "REVIEW_REQUIRED")

    def test_decided_value(self):
        self.assertEqual(parse_diff(dict(self.diff, decided_value={"code":"X"}))[0], "REVIEW_REQUIRED")

    def test_bad_path(self):
        self.assertEqual(parse_diff(dict(self.diff, candidate_path="projects[0].jobs[0]"))[0], "REVIEW_REQUIRED")

    def test_same_and_merged_are_review(self):
        for status in ("SAME", "MERGED"):
            self.assertEqual(parse_diff(dict(self.diff, review_status=status))[0], "REVIEW_REQUIRED")

    def test_scalar_literal(self):
        d = dict(self.diff, field_name="responsibilities", candidate_path="projects[0].responsibilities",
                 new_value={"value": "Oracle", "source_refs": [self.ref]})
        self.assertEqual(parse_diff(d)[2][:3], ("responsibilities", None, "Oracle"))
        self.assertFalse(evidence_supports(self.evidence, [self.ref], "responsibilities", "Other"))

    def test_stable_history(self):
        self.assertEqual(stable_history("p", "skills", "TECH-ORACLE", "TECH-ORACLE",
                                       self.revisions, 5, self.project), (None, None))

    def test_missing_revision(self):
        self.assertEqual(stable_history("p", "skills", "TECH-ORACLE", "TECH-ORACLE",
                                       self.revisions[:1], 5, self.project)[1], "REVISION_GAP")

    def test_changed_then_reverted(self):
        revisions = self.revisions + [dict(revision_no=6, project=self.project)]
        revisions[1] = dict(revisions[1], project=dict(self.project, skills=[]))
        self.assertEqual(stable_history("p", "skills", "TECH-ORACLE", "TECH-ORACLE",
                                       revisions, 6, self.project)[0], "EXCLUDED")

    def test_exp_type_changed(self):
        current = dict(self.project, expertise=[{"code":"EXP-A", "evidence_type":"INFERRED"}])
        self.assertEqual(stable_history("p", "expertise", "EXP-A", "EXPLICIT",
                                       self.revisions, 5, current)[0], "EXCLUDED")

    def test_identity_changed(self):
        self.assertEqual(stable_history("p", "skills", "TECH-ORACLE", "TECH-ORACLE",
                                       self.revisions, 5, dict(self.project, project_name="B"))[1],
                         "IDENTITY_CHANGED")

    def test_audit_exact_timestamp_and_membership(self):
        obj = dict(id="p", person_id="person", tech_codes=["TECH-ORACLE"])
        audit = dict(created_at=self.time, before_json=obj, after_json=obj)
        self.assertTrue(audit_supports(audit, "p", "person", "skills", "TECH-ORACLE",
                                       "TECH-ORACLE", self.revisions))
        self.assertFalse(audit_supports(dict(audit, after_json=dict(obj, tech_codes=[])),
                                        "p", "person", "skills", "TECH-ORACLE",
                                        "TECH-ORACLE", self.revisions))

    def test_evidence_exact_ref(self):
        self.assertTrue(evidence_supports(self.evidence, [self.ref], "skills", "TECH-ORACLE"))
        self.assertFalse(evidence_supports(self.evidence, [dict(self.ref, page_no=2)],
                                           "skills", "TECH-ORACLE"))

    def test_evidence_invalid_origin(self):
        for flag in ("allowed_document", "live_document", "same_person", "page_matches", "offset_matches"):
            self.assertFalse(evidence_supports(dict(self.evidence, **{flag: False}),
                                               [self.ref], "skills", "TECH-ORACLE"))
        self.assertFalse(evidence_supports(dict(self.evidence, extraction_method="VLM"),
                                           [self.ref], "skills", "TECH-ORACLE"))


if __name__ == "__main__":
    unittest.main()
