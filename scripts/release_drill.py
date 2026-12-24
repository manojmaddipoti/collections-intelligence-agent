"""Exercise the real MCP handlers against a disposable synthetic database."""
import json
import os
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from mcp_server import server
from scripts import seed_data


def check(ok: bool, label: str) -> None:
    """Fail even under python -O."""
    if not ok:
        raise RuntimeError(label)


def rehearse() -> dict:
    """Switch local handlers, not cloud traffic. Discard all state after review."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("collections.release")
    gates = {}
    with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {
        "DRAFT_DATABASE_URL": "", "APPROVER_CREDENTIALS_JSON": "{}"
    }):
        db = Path(temp) / "synthetic.db"
        with patch.object(seed_data, "DB_PATH", db), patch.object(server, "DB_PATH", db), \
                patch.object(server, "_TRACER", tracer), tracer.start_as_current_span("release"):
            seed_data.main()
            customer = server.get_customer_summary("CUST-0001")["customer"]
            gates["masked"] = all(customer[k] == "***MASKED***"
                                  for k in ("tax_id", "bank_account_number"))
            for number, status in enumerate(("open", "active", "broken"), 1):
                context = server.get_collection_context(f"CUST-{number:04d}")
                gates[status] = context["cases"][0]["status"] == status
            check(all(gates.values()), "preflight failed")
            payload = dict(customer_id="CUST-0003", subject="Follow up", body="Review payment.",
                           tone="direct", request_key="rehearsal-1")

            def green() -> dict:
                """Simulate a transport fault AFTER the candidate commits."""
                server.save_draft_communication(**payload)
                raise TimeoutError("reply lost")

            def blue() -> dict:
                """Retry on the stable handler with the original intent key."""
                return server.save_draft_communication(**payload)

            active = green
            try:
                with tracer.start_as_current_span("green.canary"):
                    active()
            except TimeoutError:
                active = blue
            with tracer.start_as_current_span("blue.recovery"):
                replay = active()
                gates["same_intent"] = replay.get("replayed") is True
                gates["pending"] = replay["status"] == "pending_review"
                conflict = server.save_draft_communication(**{**payload, "body": "Different"})
                gates["conflict_rejected"] = "error" in conflict
                rejected = server.approve_communication(replay["draft_id"], "unknown", secrets.token_hex())
                gates["unauthorized_rejected"] = "error" in rejected
                drafts = server.list_draft_communications()
                gates["single_pending"] = (drafts["count"] == 1 and
                                           drafts["drafts"][0]["status"] == "pending_review")
    spans = [{"name": s.name, "id": format(s.context.span_id, "016x"),
              "parent": format(s.parent.span_id, "016x") if s.parent else None,
              "trace": format(s.context.trace_id, "032x"),
              "ms": round((s.end_time - s.start_time) / 1e6, 2),
              "outcome": s.attributes.get("mcp.outcome", s.status.status_code.name)}
             for s in exporter.get_finished_spans()]
    provider.shutdown()
    gates["observed_fault"] = any(s["name"] == "green.canary" and s["outcome"] == "ERROR"
                                  for s in spans)
    return {"gates": gates, "spans": spans}


if __name__ == "__main__":
    report = rehearse()
    print(json.dumps(report["gates"]))
    Path("artifacts").mkdir(exist_ok=True)
    Path("artifacts/drill.json").write_text(json.dumps(report, indent=2))
    check(all(report["gates"].values()), "release blocked")
