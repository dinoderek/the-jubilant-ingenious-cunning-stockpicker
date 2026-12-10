"""Offline regressions for the live Codex stdio driver."""

import json
import subprocess
import sys
from pathlib import Path

from tests.live.codex_probe import AppServer
from tests.live.codex_tools import FixtureTools

EARLY_TOOL_REQUEST = """
import json
import sys

def send(message):
    print(json.dumps(message), flush=True)

for line in sys.stdin:
    request = json.loads(line)
    method = request.get('method')
    if method == 'account/read':
        send({'id': request['id'], 'result': {'account': 'private fixture'}})
    elif method == 'turn/start':
        send({'id': 1, 'method': 'item/tool/call', 'params': {
            'threadId': 'thread', 'turnId': 'turn', 'callId': 'call',
            'tool': 'write_fixture', 'arguments': {'path': 'result', 'text': 'written'},
        }})
        send({'id': request['id'], 'result': {'turn': {'id': 'turn'}}})
    else:
        assert request['id'] == 1 and request['result']['success']
        send({'method': 'turn/completed',
              'params': {'turn': {'id': 'turn', 'status': 'completed'}}})
        break
"""


def test_early_tool_request_can_reuse_a_private_client_rpc_id(tmp_path: Path) -> None:
    evidence = tmp_path / "events.jsonl"
    tools = FixtureTools(tmp_path)
    with subprocess.Popen(
        [sys.executable, "-c", EARLY_TOOL_REQUEST],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            client = AppServer(process, evidence)
            assert client.rpc("account/read", {})["account"] == "private fixture"
            assert client.turn("thread", "fixture", tools) == "completed"
        finally:
            process.kill()
    assert (tmp_path / "result").read_text(encoding="utf-8") == "written"
    trace = evidence.read_text(encoding="utf-8")
    assert "private fixture" not in trace
    events = [json.loads(line) for line in trace.splitlines()]
    assert events[0]["method"] == "item/tool/call"
    assert events[0]["id"] == 1
