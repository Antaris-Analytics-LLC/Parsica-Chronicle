"""The real-machine check's tool counts (tools/real_machine_check.py).

The check itself runs only on a machine made for it. These tests load the script and try its two tool-count checks,
the direct MCP one and the bridge's, with made-up replies: nothing here starts a service or touches a home folder.
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "real_machine_check.py"
_spec = importlib.util.spec_from_file_location("real_machine_check", SCRIPT)
rmc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rmc)

TOOL = {"name": "memory_open"}


def direct(count, tools):
    """A /health reply and a direct tools/list reply."""
    return {"tools": count}, {"jsonrpc": "2.0", "id": 2, "result": {"tools": tools}}


def bridged(count, tools):
    """A /health reply and the bridge's two answers: initialize, then the tool list."""
    return {"tools": count}, [{"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "chronicle"}}},
                              {"jsonrpc": "2.0", "id": 2, "result": {"tools": tools}}]


class ToolCounts(unittest.TestCase):
    def both(self, count, tools) -> tuple[bool, bool]:
        """What the direct check and the bridge's check say about the same count and list."""
        return (rmc.direct_lists_every_tool(*direct(count, tools)),
                rmc.bridge_passes_the_tool_list(*bridged(count, tools)))

    def test_a_count_the_list_matches_passes_both_paths(self):
        for n in (1, 8, 10, 13):
            self.assertEqual(self.both(n, [TOOL] * n), (True, True), n)

    def test_a_count_of_zero_fails_both_paths(self):
        self.assertEqual(self.both(0, []), (False, False))

    def test_a_json_boolean_is_never_a_count(self):
        self.assertEqual(self.both(True, [TOOL]), (False, False))
        self.assertEqual(self.both(False, []), (False, False))

    def test_a_list_short_of_the_count_fails_both_paths(self):
        self.assertEqual(self.both(10, [TOOL] * 9), (False, False))

    def test_a_count_that_is_not_a_whole_number_above_zero_fails_both_paths(self):
        for count in (None, "10", 10.0, -10):
            self.assertEqual(self.both(count, [TOOL] * 10), (False, False), repr(count))

    def test_no_list_fails_both_paths(self):
        self.assertEqual(self.both(3, None), (False, False))

    def test_the_bridge_needs_both_answers_and_chronicle_answering(self):
        health, answers = bridged(2, [TOOL] * 2)
        self.assertFalse(rmc.bridge_passes_the_tool_list(health, answers[1:]))
        answers[0]["result"]["serverInfo"]["name"] = "something else"
        self.assertFalse(rmc.bridge_passes_the_tool_list(health, answers))


if __name__ == "__main__":
    unittest.main()
