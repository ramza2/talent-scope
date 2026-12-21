"""No real evidence, marker, subprocess, Docker or remote transport."""
import contextlib
import io
import unittest

import v49e3e_r2 as adapter


class CompositionTests(unittest.TestCase):
    def test_changed_template_rejected(self):
        with self.assertRaisesRegex(ValueError, "TEMPLATE_CHANGED"):
            adapter.compose(b"fixture")

    def test_duplicate_anchor_rejected(self):
        with self.assertRaisesRegex(ValueError, "ANCHOR"):
            adapter._once("duplicate duplicate", "duplicate", "new")

    def test_report_precedence(self):
        # Small synthetic shape with the same pinned insertion points.
        fixture = """def accounting(lines,one):
    live=one('LIVE_ANALYSIS_RESULT');embed=one('EMBEDDING_ISOLATION')
    cert=one('FINAL_CERTIFICATION_QUALITY')
    return cert

def project(rows):
    if True:
        assert len(rows)==1 and isinstance(rows[0][1],dict)
        return rows[0][1]['projects']
STAGE=project_audit
project_audit result
STAGE=live_result
require LIVE_RESULT
STAGE=project_result
"""
        transformed = adapter._reports(fixture)
        self.assertLess(transformed.index("STAGE=provider_failure"), transformed.index("require LIVE_RESULT"))
        self.assertLess(transformed.index("require LIVE_RESULT"), transformed.index("project_audit result"))
        ns = {}
        exec(transformed.split("if grep")[0], ns)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            for candidate in (None, {}, {"projects": None}, {"projects": "bad"}):
                with self.assertRaises(SystemExit) as stop:
                    ns["project"]([(1, candidate)])
                self.assertEqual(stop.exception.code, 1)
            self.assertEqual(ns["project"]([(1, {"projects": []})]), [])
            for status, lines in [
                ("FAILED", ["ISOLATED_FIRST_FAILURE: {}", "FINAL_CERTIFICATION_QUALITY: UNVERIFIED"]),
                ("FAILED", []),
                ("REVIEWING", ["FINAL_CERTIFICATION_QUALITY: UNVERIFIED"]),
            ]:
                def one(tag):
                    self.assertNotEqual(tag, "FINAL_CERTIFICATION_QUALITY")
                    return dict(status=status, persisted_status=status)
                with self.assertRaises(SystemExit):
                    ns["accounting"](lines, one)
        for expected in ("UNVERIFIED_CANDIDATE", "PROVIDER", "ANALYSIS", "CERTIFICATION: UNVERIFIED"):
            self.assertIn(expected, out.getvalue())
        self.assertEqual(ns["accounting"]([], lambda _: dict(status="REVIEWING",
                         persisted_status="REVIEWING"))["status"], "REVIEWING")
