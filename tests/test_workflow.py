"""Data-boundary and real HTTP contract tests using an isolated synthetic server."""

import base64
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ticket_dashboard.analytics import COLUMNS, analyze, decode_object, encode, validate_analysis, validate_spec
from ticket_dashboard.dashboard import render
from ticket_dashboard.uhp import Client, ProtocolError, safe_id
from ticket_dashboard.workflow import SPEC, run

CSV = Path(__file__).resolve().parent.parent / "data" / "tickets.csv"


class AnalyticsTests(unittest.TestCase):
    def test_sample_metrics_are_independent(self):
        result = analyze(CSV.read_bytes())
        self.assertEqual(result["summary"], {"total": 24, "unresolved": 12, "resolved": 12, "average_resolution_hours": 7.583})
        self.assertEqual(result["by_category"], {"API": 6, "Access": 7, "Billing": 6, "Performance": 5})
        self.assertEqual(sum(result["by_team"].values()), 24)

    def test_duplicate_ticket_is_rejected(self):
        rows = CSV.read_bytes().splitlines()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            analyze(b"\n".join(rows + [rows[1]]))

    def test_bad_date_and_naive_time_rejected(self):
        for value in (b"not-a-date", b"2026-10-01T08:00:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                analyze(CSV.read_bytes().replace(b"2026-10-01T08:00:00Z", value))

    def test_resolution_invariants(self):
        raw = CSV.read_bytes()
        for changed in (raw.replace(b"2026-10-01T10:00:00Z", b""), raw.replace(b"2026-10-01T10:00:00Z", b"2026-09-01T10:00:00Z"), raw.replace(b",high,resolved,Identity", b",high,open,Identity", 1)):
            with self.subTest(), self.assertRaises(ValueError):
                analyze(changed)

    def test_empty_extra_columns_and_invalid_enums(self):
        for raw in (b"", (",".join(COLUMNS) + "\n").encode(), CSV.read_bytes().replace(b",urgent,", b",critical,", 1), CSV.read_bytes().replace(b"ticket_id,", b"id,", 1), CSV.read_bytes().replace(b",Identity\n", b",Identity,extra\n", 1)):
            with self.subTest(), self.assertRaises(ValueError):
                analyze(raw)

    def test_no_resolved_tickets_has_null_mean(self):
        raw = b"\n".join(CSV.read_bytes().splitlines()[0:1] + CSV.read_bytes().splitlines()[2:3])
        self.assertIsNone(analyze(raw)["summary"]["average_resolution_hours"])

    def test_json_rejects_duplicate_keys_and_nonfinite_numbers(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'[]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode_object(raw)

    def test_analysis_must_match_csv_including_types(self):
        expected = analyze(CSV.read_bytes())
        good = encode(expected)
        self.assertEqual(validate_analysis(good, expected), expected)
        for bad in (good.replace(b'"schema_version": 1', b'"schema_version": true'), good.replace(b'"total": 24', b'"total": 25')):
            with self.subTest(), self.assertRaises(ValueError):
                validate_analysis(bad, expected)

    def test_spec_is_bounded(self):
        self.assertEqual(validate_spec(encode(SPEC)), SPEC)
        for bad in ({**SPEC, "table": 1}, {**SPEC, "title": ""}, {**SPEC, "charts": ["unknown"]}, {**SPEC, "script": "alert(1)"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_spec(encode(bad))

    def test_html_escapes_title_and_script_terminators(self):
        analysis = analyze(CSV.read_bytes().replace(b",Access,", b",</script><script>alert(1)</script>,", 1))
        page = render(analysis, {**SPEC, "title": "<img src=x onerror=alert(1)>"}, "Offline")
        self.assertIn("&lt;img", page)
        self.assertNotIn("</script><script>alert(1)", page)
        self.assertIn(r"\u003c/script\u003e", page)

    def test_offline_pipeline_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            result = run(CSV, output)
            self.assertEqual(result["mode"], "offline")
            self.assertEqual(len(result["stages"]), 2)
            self.assertEqual(sorted(path.name for path in output.iterdir()), ["analysis.json", "dashboard.html", "dashboard.json", "run.json"])
            with self.assertRaisesRegex(ValueError, "already exist"):
                run(CSV, output)


@contextmanager
def server_fixture(*, failed=False, substitute=False, mismatch=False, redirect=False, ignored=False, pending=False, unsafe_url=False):
    state = {"requests": [], "artifacts": {}, "responses": {}, "cancelled": False}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, value, binary=False):
            raw = value if binary else encode(value)
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
            self.send_header("UHP-Version", "2026-10-19")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            state["requests"].append(("GET", self.path, dict(self.headers)))
            if self.path == "/v1/uhp":
                return self.send(200, {"protocol": "uhp", "versions": ["2026-10-19"], "capabilities": {"files_input": True, "files_output": True, "cancellation": True}})
            if self.path.startswith("/v1/containers/"):
                return self.send(200, state["artifacts"][self.path], binary=True)
            if self.path.startswith("/v1/responses/"):
                return self.send(200, state["responses"][self.path.split("/")[-1]])
            return self.send(404, {"error": {"code": "not_found"}})

        def do_POST(self):
            body = decode_object(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append(("POST", self.path, body, dict(self.headers)))
            if self.path.endswith("/cancel"):
                state["cancelled"] = True
                return self.send(200, {"status": "cancelled"})
            if redirect:
                self.send_response(302)
                self.send_header("Location", "https://example.invalid/steal")
                self.send_header("UHP-Version", "2026-10-19")
                self.end_headers()
                return
            index = len(state["responses"]) + 1
            response_id = f"resp_{index}"
            parts = body["input"][0]["content"]
            file_part = parts[1]
            data = base64.b64decode(file_part["file_data"].split(",", 1)[1])
            if index == 1:
                artifact = analyze(data)
                if mismatch:
                    artifact["summary"]["total"] += 1
                filename = "analysis.json"
            else:
                state["received_analysis"] = decode_object(data)
                artifact, filename = SPEC, "dashboard.json"
            container, file_id = f"cntr_{index}", f"file_{index}"
            state["artifacts"][f"/v1/containers/{container}/files/{file_id}/content"] = encode(artifact)
            result = {"id": response_id, "status": "in_progress" if pending else "failed" if failed else "completed", "model": "substituted" if substitute else body["model"], "metadata": {"session_id": f"session_{index}", "harness_id": body["metadata"]["harness_id"]}, "output": [{"type": "unknown_future_item"}, {"type": "message", "content": [{"type": "output_text", "text": "Artifact ready", "annotations": [{"type": "container_file_citation", "container_id": container, "file_id": file_id, "filename": filename, "download_url": "https://example.invalid/credential-theft" if unsafe_url else "unused"}]}]}]}
            if ignored:
                result["metadata"]["ignored_fields"] = ["background"]
            state["responses"][response_id] = result
            self.send(200, result)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(f"http://127.0.0.1:{server.server_port}", "synthetic-test-token", timeout=1), state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class UHPTests(unittest.TestCase):
    def test_live_wire_contract_two_sessions_and_artifact_handoff(self):
        with server_fixture(unsafe_url=True) as (client, state), tempfile.TemporaryDirectory() as temp:
            result = run(CSV, Path(temp) / "out", client, ("analyst", "model-a"), ("builder", "model-b"))
            self.assertEqual(result["mode"], "uhp")
            self.assertEqual(state["received_analysis"], analyze(CSV.read_bytes()))
            posts = [entry for entry in state["requests"] if entry[0] == "POST"]
            self.assertEqual(len(posts), 2)
            for entry in posts:
                self.assertTrue(entry[2]["background"])
                self.assertFalse(entry[2]["stream"])
                self.assertIn("Idempotency-Key", entry[3])
                self.assertEqual(entry[3]["Uhp-Version"], "2026-10-19")
                self.assertNotIn("previous_response_id", entry[2])
            self.assertNotEqual(result["stages"][0]["session_id"], result["stages"][1]["session_id"])

    def test_worker_failure_substitution_and_ignored_fields_rejected(self):
        for option in ("failed", "substitute", "ignored"):
            with self.subTest(option=option), server_fixture(**{option: True}) as (client, _), tempfile.TemporaryDirectory() as temp:
                with self.assertRaises(ProtocolError):
                    run(CSV, Path(temp) / "out", client, ("analyst", "model-a"), ("builder", "model-b"))
                self.assertEqual(list((Path(temp) / "out").iterdir()), [])

    def test_fabricated_analysis_stops_before_builder(self):
        with server_fixture(mismatch=True) as (client, state), tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, "independently"):
                run(CSV, Path(temp) / "out", client, ("analyst", "model-a"), ("builder", "model-b"))
            self.assertEqual(len([entry for entry in state["requests"] if entry[0] == "POST"]), 1)

    def test_redirect_is_rejected_without_leaking_token(self):
        with server_fixture(redirect=True) as (client, state):
            with self.assertRaisesRegex(ProtocolError, "HTTP 302"):
                client.run("analyst", "model-a", "test", "tickets.csv", CSV.read_bytes())
            self.assertEqual(len(state["requests"]), 1)

    def test_deadline_requests_cancellation(self):
        with server_fixture(pending=True) as (client, state):
            with self.assertRaisesRegex(ProtocolError, "deadline"):
                client.run("analyst", "model-a", "test", "tickets.csv", CSV.read_bytes())
            self.assertTrue(state["cancelled"])

    def test_endpoint_and_identifier_boundaries(self):
        for url in ("http://example.com", "ftp://localhost", "https://user:pass@example.com", "https://example.com/evil", "https://example.com?key=x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Client(url, "test-token")
        for identifier in ("../secret", "id/x", "bad?token", "", None):
            with self.subTest(identifier=identifier), self.assertRaises(ProtocolError):
                safe_id(identifier)

    def test_malformed_output_and_path_in_artifact_rejected(self):
        client = Client("https://example.invalid", "synthetic-test-token")
        for output in (None, [{"type": "message", "content": None}], [{"type": "message", "content": [{"annotations": "bad"}]}], [{"type": "message", "content": [{"annotations": [{"type": "container_file_citation", "filename": "analysis.json", "container_id": "../outside", "file_id": "file_1"}]}]}]):
            with self.subTest(output=output), self.assertRaises(ProtocolError):
                client.artifact({"output": output}, "analysis.json")


if __name__ == "__main__":
    unittest.main()
