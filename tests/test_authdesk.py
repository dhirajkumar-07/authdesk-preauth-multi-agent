"""Automated verification suite for AuthDesk (both FastAPI app/ and root Streamlit/CLI modules)."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app import case_record, common, evaluation, llm, orchestrator, rag
from app.main import NewCase, Review, app as fastapi_app
from pydantic import ValidationError


class TestAppRAG(unittest.TestCase):
    def test_indexes_both_collections_including_plan_7_3(self):
        counts = rag.clause_counts()
        self.assertGreaterEqual(counts["plan_docs"], 15)
        self.assertGreaterEqual(counts["guidelines"], 10)
        self.assertTrue(rag.clause_text("PLAN-7.3"))
        self.assertTrue(rag.clause_text("GL-MRI-3.1"))

    def test_empty_query_returns_empty_list(self):
        self.assertEqual(rag.retrieve("", "plan_docs"), [])
        self.assertEqual(rag.retrieve("   ", "guidelines"), [])

    def test_retrieve_mri_clause(self):
        hits = rag.retrieve("MRI lumbar spine low back pain 8 weeks", "guidelines", k=3)
        self.assertTrue(hits)
        ids = {h["clause_id"] for h in hits}
        self.assertIn("GL-MRI-3.1", ids)


class TestAppPipelineAndAgents(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {"FORCE_RULES": "1"})
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()

    def test_parser_separates_provider_and_plan(self):
        raw = (
            "Request MRI lumbar spine for patient P-1001. "
            "Diagnosis: chronic low back pain for 8 weeks, failed 6 weeks of physiotherapy. "
            "Provider: Dr. Rao, City Ortho (in-network). Plan: Gold-500."
        )
        c = asyncio.run(orchestrator.run_case(raw, persist=False))
        self.assertEqual(c["parsed"]["patient"], "P-1001")
        self.assertEqual(c["parsed"]["treatment"], "MRI lumbar spine")
        self.assertEqual(c["parsed"]["provider"], "Dr. Rao, City Ortho (in-network)")
        self.assertEqual(c["parsed"]["plan"], "Gold-500")
        self.assertNotIn("Plan:", c["parsed"]["provider"])

    def test_procedure_prefers_primary_treatment_over_physio_history(self):
        raw = "Request MRI lumbar spine for P-1001. Diagnosis: failed 6 weeks of physiotherapy."
        self.assertEqual(common.procedure(raw, "MRI lumbar spine"), "mri")
        self.assertEqual(common.procedure(raw), "mri")

    def test_emergency_out_of_network_not_excluded(self):
        raw = "Request CT head scan for P-9001. Emergency fall with loss of consciousness. Provider: Dr. X (out-of-network)."
        c = asyncio.run(orchestrator.run_case(raw, persist=False))
        self.assertNotIn("PLAN-4.3", c["cited_clauses"])
        self.assertEqual(c["ai_decision"], "APPROVE")

    def test_reconstructive_rhinoplasty_covered_for_airway_obstruction(self):
        raw = "Request rhinoplasty for P-9002. Diagnosis: severe airway obstruction after nasal fracture. Provider: Dr. ENT (in-network)."
        c = asyncio.run(orchestrator.run_case(raw, persist=False))
        self.assertEqual(c["coverage_findings"]["status"], "COVERED_PRIOR_AUTH")
        self.assertIn("PLAN-2.5", c["coverage_findings"]["clauses"])

    def test_bariatric_bmi_36_without_comorbidity_denied(self):
        raw = "Request bariatric surgery for P-9003. Diagnosis: obesity BMI 36, no diabetes or sleep apnea. 12 months supervised diet."
        c = asyncio.run(orchestrator.run_case(raw, persist=False))
        self.assertEqual(c["ai_decision"], "DENY")
        self.assertIn("GL-BAR-5.1", c["cited_clauses"])

    def test_ephemeral_run_does_not_leak_into_store(self):
        before = set(case_record.STORE.keys())
        c = asyncio.run(orchestrator.run_case("Request MRI lumbar spine for P-9999. 8 weeks pain.", persist=False))
        self.assertNotIn(c["case_id"], case_record.STORE)
        self.assertEqual(set(case_record.STORE.keys()), before)

    def test_letter_wording_matches_decision(self):
        approve = asyncio.run(orchestrator.run_case(
            "Request MRI lumbar spine for P-1001. Diagnosis: chronic low back pain for 8 weeks. Provider: Dr. Rao (in-network).",
            persist=False,
        ))
        self.assertIn("APPROVED", approve["letter"])
        self.assertNotIn("may appeal", approve["letter"].lower())

    def test_evaluation_benchmarks_100_percent(self):
        for ds in ("test_requests.json", "test_cases.json"):
            res = asyncio.run(evaluation.evaluate(ds))
            self.assertEqual(res["decision_accuracy"], 1.0, f"{ds} decision accuracy failed: {res}")
            self.assertEqual(res["clause_correctness"], 1.0, f"{ds} clause correctness failed: {res}")
            self.assertEqual(res["average_recall"], 1.0, f"{ds} recall failed: {res}")

    def test_review_lifecycle_with_temp_store(self):
        raw = "Request rhinoplasty for P-1005 to improve nose shape. No breathing problems. Provider: Dr. Shah."
        with tempfile.TemporaryDirectory() as td:
            tmp_path = os.path.join(td, "cases.json")
            with patch.object(case_record, "PATH", tmp_path):
                c = asyncio.run(orchestrator.run_case(raw, persist=True))
                try:
                    self.assertEqual(c["status"], "PENDING_HUMAN_REVIEW")
                    updated = asyncio.run(orchestrator.apply_review(c["case_id"], "UPHOLD", "Dr. Tester", "Confirmed cosmetic."))
                    self.assertEqual(updated["status"], "COMPLETED")
                    self.assertEqual(updated["decision"], "DENY")
                    self.assertIn("Dr. Tester", updated["letter"])
                    self.assertTrue(os.path.exists(tmp_path))
                finally:
                    case_record.STORE.pop(c["case_id"], None)


class TestAppLLMAndValidation(unittest.TestCase):
    def test_extract_gemini_text_handles_malformed_payload(self):
        with self.assertRaises(RuntimeError):
            llm._extract_gemini_text({})
        with self.assertRaises(RuntimeError):
            llm._extract_gemini_text({"candidates": [{"content": {"parts": []}}]})
        self.assertEqual(
            llm._extract_gemini_text({"candidates": [{"content": {"parts": [{"text": " hello "}]}}]}),
            "hello",
        )

    def test_extract_interaction_text_steps_and_output_text(self):
        payload = {
            "status": "completed",
            "steps": [
                {"type": "thought", "summary": [{"type": "text", "text": "internal thought"}]},
                {"type": "model_output", "content": [{"type": "text", "text": '{"ok": true}'}]},
            ],
        }
        self.assertEqual(llm._extract_gemini_text(payload), '{"ok": true}')
        self.assertEqual(llm._extract_gemini_text({"output_text": " direct "}), "direct")
        with self.assertRaises(RuntimeError):
            llm._extract_gemini_text({"status": "failed", "steps": []})

    def test_deprecated_gemini_model_maps_to_default(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaTestKey123456789012", "LLM_MODEL": "gemini-2.0-flash", "FORCE_RULES": "0"}):
            self.assertEqual(llm.MODEL(), "gemini-3.5-flash-lite")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaTestKey123456789012", "LLM_MODEL": "gemini-2.5-flash", "FORCE_RULES": "0"}):
            self.assertEqual(llm.MODEL(), "gemini-3.5-flash-lite")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaTestKey123456789012", "LLM_MODEL": "gemini-helium", "FORCE_RULES": "0"}):
            self.assertEqual(llm.MODEL(), "gemini-helium")

    def test_secret_scrubbing_redacts_api_keys(self):
        fake_key = "AIzaFakeSecretKey9876543210"
        with patch.dict(os.environ, {"GEMINI_API_KEY": fake_key}):
            scrubbed = llm._scrub_secret(f"Error calling API with {fake_key}")
            self.assertNotIn(fake_key, scrubbed)
            self.assertIn("[REDACTED]", scrubbed)

    def test_llm_parser_handles_json_null_values(self):
        from app.agents import request_parser as app_parser
        c = case_record.new_case("Request MRI lumbar spine", register=False)
        with patch.object(llm, "ask_json", return_value={"patient": None, "treatment": "MRI", "diagnosis": None, "provider": None, "plan": None}):
            asyncio.run(app_parser._llm(c))
        self.assertEqual(c["parsed"]["patient"], "")
        self.assertEqual(c["parsed"]["diagnosis"], "")
        self.assertEqual(c["parsed"]["provider"], "")
        self.assertEqual(c["parsed"]["plan"], "Gold-500")

    def test_pydantic_request_validation(self):
        with self.assertRaises(ValidationError):
            NewCase(request="   ")
        with self.assertRaises(ValidationError):
            Review(verdict="INVALID")
        self.assertEqual(NewCase(request="  valid  ").request, "valid")
        self.assertEqual(Review(verdict="UPHOLD").verdict, "UPHOLD")

    def test_health_route_registered(self):
        paths = {route.path for route in fastapi_app.routes}
        self.assertIn("/health", paths)
        self.assertIn("/api/health", paths)


class TestRootModules(unittest.TestCase):
    def test_root_rag_deterministic_without_chromadb(self):
        import rag as root_rag
        out = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "from rag import _stable_bucket; print(_stable_bucket('mri', 128), _stable_bucket('knee', 128))",
            ],
            env={**os.environ, "PYTHONHASHSEED": "1"},
            cwd=ROOT_DIR,
            text=True,
        ).strip()
        out2 = subprocess.check_output(
            [
                sys.executable,
                "-c",
                "from rag import _stable_bucket; print(_stable_bucket('mri', 128), _stable_bucket('knee', 128))",
            ],
            env={**os.environ, "PYTHONHASHSEED": "99999"},
            cwd=ROOT_DIR,
            text=True,
        ).strip()
        self.assertEqual(out, out2)
        hits = root_rag.retrieve("MRI lumbar spine", "plan_documents", k=2)
        self.assertTrue(hits)

    def test_root_request_parser_extracts_patient(self):
        from agents import request_parser as root_parser
        from case_record import CaseRecord
        c = CaseRecord("Request MRI lumbar spine for patient P-1001. Diagnosis: back pain. Provider: Dr. Rao. Plan: Gold-500.")
        parsed = asyncio.run(root_parser.run(c))
        self.assertEqual(parsed["patient"], "P-1001")
        self.assertEqual(parsed["plan"], "Gold-500")

    def test_root_llm_client_has_asyncio(self):
        import llm_client
        self.assertTrue(hasattr(llm_client, "asyncio"))

    def test_api_index_imports_fastapi_app(self):
        import api.index as api_index
        self.assertEqual(api_index.app.title, "AuthDesk: Treatment Pre-Authorisation Decision Desk")

    def test_static_eval_cache_matches_live_eval(self):
        cache_path = os.path.join(ROOT_DIR, "static", "eval_cache.json")
        with open(cache_path, encoding="utf-8") as f:
            cached = json.load(f)
        live = asyncio.run(evaluation.evaluate("test_requests.json"))
        self.assertEqual(cached["decision_accuracy"], live["decision_accuracy"])
        self.assertEqual(cached["clause_correctness"], live["clause_correctness"])
        self.assertEqual(len(cached["rows"]), len(live["rows"]))


if __name__ == "__main__":
    unittest.main()
