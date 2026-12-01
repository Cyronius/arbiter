import unittest
from pathlib import Path

from arbiter.approvals import confirmation_response


def report_request():
    return {"method": "mcpServer/elicitation/request", "params": {
        "serverName": "arbiter", "mode": "form",
        "message": 'Allow the arbiter MCP server to run tool "arbiter_report"?',
        "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_name": "arbiter_report", "persist": ["session", "always"]},
        "requestedSchema": {"type": "object", "properties": {}}}}


class ApprovalTests(unittest.TestCase):
    # Traces: ANSWERS-WIRE
    def test_observed_report_confirmation_uses_elicitation_response(self):
        self.assertEqual(confirmation_response(report_request(), True), {"action": "accept", "content": {}})
        self.assertEqual(confirmation_response(report_request(), False), {"action": "decline", "content": None})
        self.assertNotIn("_meta", confirmation_response(report_request(), True))

    # Traces: ANSWERS-FORMS
    def test_form_with_input_is_not_silently_approved(self):
        request = report_request()
        request["params"]["requestedSchema"] = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
        with self.assertRaisesRegex(ValueError, "needs input"):
            confirmation_response(request, True)
        self.assertEqual(confirmation_response(request, False)["action"], "decline")

    # Traces: ANSWERS-FORMS
    def test_unknown_request_does_not_get_guessed_response(self):
        with self.assertRaises(ValueError):
            confirmation_response({"method": "unknown"}, True)

    # Traces: ANSWERS-WIRE
    def test_the_board_carries_no_vendor_shapes_and_the_daemon_builds_each_response(self):
        bundle = (Path(__file__).resolve().parents[1] / "arbiter/static/app.js").read_text(encoding="utf-8")
        for shape in ("requestApproval", "can_use_tool", "needs_confirmation", "updatedInput", "hookSpecificOutput", "optionId"):
            self.assertNotIn(shape, bundle)
        self.assertIn("approval_answer", bundle)
        fixtures = [report_request(), {"method": "item/fileChange/requestApproval"},
                    {"method": "claude/can_use_tool", "params": {"input": {"command": "pwd"}}}]
        expected = [[{"action": "accept", "content": {}}, {"action": "decline", "content": None}],
                    [{"decision": "accept"}, {"decision": "decline"}],
                    [{"behavior": "allow", "updatedInput": {"command": "pwd"}}, {"behavior": "deny", "message": "Denied from Arbiter"}]]
        self.assertEqual([[confirmation_response(a, allow) for allow in (True, False)] for a in fixtures], expected)
