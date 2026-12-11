"""A stdio Codex substitute that writes its requests into a scratch evidence log."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent
THREAD = "fixture-thread"
TURN = "fixture-turn"
USAGE = {"inputTokens": 1000, "cachedInputTokens": 600, "outputTokens": 0}


def send(**event: Any) -> None:
    print(json.dumps(event), flush=True)


def notify(method: str, **params: Any) -> None:
    send(method=method, params={"threadId": THREAD, "turnId": TURN, **params})


def reply(request: dict[str, Any], **result: Any) -> None:
    send(id=request["id"], result=result)


def tool(
    request_id: int, call_id: str, name: str = "Write", before: str | None = None, **args: str
) -> None:
    raw_call(call_id, name, args)
    if before is not None:
        raw(before, **USAGE)
    dispatch(request_id, call_id, name, args)


def raw_call(call_id: str, name: str, args: dict[str, str]) -> None:
    notify(
        "rawResponseItem/completed",
        item={
            "type": "function_call",
            "call_id": call_id,
            "name": name,
            "arguments": json.dumps(args),
        },
    )


def dispatch(request_id: int, call_id: str, name: str, args: dict[str, str]) -> None:
    send(
        id=request_id,
        method="item/tool/call",
        params={
            "threadId": THREAD,
            "turnId": TURN,
            "callId": call_id,
            "tool": name,
            "arguments": args,
        },
    )


def raw(response_id: str, **usage: int) -> None:
    notify("rawResponse/completed", responseId=response_id, usage=usage)


def receipt(call_id: str, output: str = "written") -> None:
    notify(
        "rawResponseItem/completed",
        item={"type": "function_call_output", "call_id": call_id, "output": output},
    )


def completed(
    status: str = "completed", error: dict[str, Any] | None = None, *items: dict[str, Any]
) -> None:
    notify("turn/completed", turn={"id": TURN, "status": status, "error": error, "items": items})


def start(request: dict[str, Any], scenario: str) -> None:
    params = request["params"]
    assert not params["environments"]
    assert not params["selectedCapabilityRoots"]
    assert "private work prompt" not in json.dumps(params)
    reply(
        request,
        thread={"id": THREAD, "ephemeral": True},
        model={"model-mismatch": "other"}.get(scenario, params["model"]),
        reasoningEffort=params["config"]["model_reasoning_effort"],
        modelProvider=params["modelProvider"],
        serviceTier=params["serviceTier"],
        approvalPolicy=params["approvalPolicy"],
        sandbox={"type": "readOnly", "networkAccess": False},
        cwd=params["cwd"],
        instructionSources=["ambient"] if scenario == "bad-controls" else [],
    )


def start_turn(request: dict[str, Any], scenario: str) -> None:
    args = {"path": "output.txt", "text": "staged"}
    prompt = request["params"]["input"][0]["text"]
    if prompt.startswith("What is your knowledge cutoff:"):
        reply(request, turn={"id": TURN, "status": "inProgress", "items": []})
        answer = (ROOT / "claim-answer").read_text(encoding="utf-8")
        if answer == "usage-limit":
            completed("failed", {"codexErrorInfo": "usageLimitExceeded"})
        else:
            finish(answer=answer)
        return
    if scenario == "picker":
        reply(request, turn={"id": TURN, "status": "inProgress", "items": []})
        picker_turn(prompt)
        return
    if scenario == "stale-followup":
        raw_call("write-first", "Write", args)
        raw("first", **USAGE)
        raw("unrelated", **USAGE)
        dispatch(2, "write-first", "Write", args)
    elif scenario == "mismatched-dispatch":
        raw_call("write-first", "Write", args)
        dispatch(2, "write-first", "Write", {**args, "text": "different"})
    elif scenario != "claim":
        # Before the acknowledgement, using the same ID as account/read.
        first = "first" if scenario in {"cap-before", "over-cap-before"} else None
        tool(2, "write-first", before=first, **args)
    reply(request, turn={"id": TURN, "status": "inProgress", "items": []})
    if scenario == "claim":
        finish()


class ResearchTurn:
    """Dispatch a scripted group's calls together, then acknowledge them in reverse."""

    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.active = scenario == "research"
        self.pending: dict[int, str] = {}
        self.receipts: dict[str, str] = {}

    def thread_started(self, request: dict[str, Any]) -> None:
        if self.scenario == "mixed":
            self.active = any(
                tool["name"] == "WebFetch" for tool in request["params"]["dynamicTools"]
            )

    def start(self, request: dict[str, Any]) -> None:
        if not self.active:
            start_turn(request, "picker" if self.scenario == "mixed" else self.scenario)
            return
        prompt = request["params"]["input"][0]["text"]
        if prompt.startswith("What is your knowledge cutoff:"):
            start_turn(request, "claim")
            return
        reply(request, turn={"id": TURN, "status": "inProgress", "items": []})
        script = self._script(prompt)
        if script in ("limit", "crash", "partial-usage-crash"):
            error = {"codexErrorInfo": "usageLimitExceeded"} if script == "limit" else None
            if script == "partial-usage-crash":
                raw("before-crash", inputTokens=100, cachedInputTokens=10, cacheWriteInputTokens=5)
                raw("incomplete", outputTokens=0)
            completed("failed", error)
            return
        for number, (name, args) in enumerate(script, 100):
            call_id = str(number)
            self.pending[number] = call_id
            tool(number, call_id, name, **args)
        raw("research", **USAGE)
        raw("research", **USAGE)
        if script:
            name, args = script[0]
            self.pending[50] = "100"
            tool(50, "100", name, **args)
        else:
            finish(answer=self._answer())

    def result(self, request: dict[str, Any]) -> None:
        call_id = self.pending.pop(request["id"])
        result = request["result"]["contentItems"][0]["text"]
        assert self.receipts.setdefault(call_id, result) == result
        if not self.pending:
            for key, value in reversed(self.receipts.items()):
                receipt(key, value)
                receipt(key, value)
            finish(answer=self._answer())

    @staticmethod
    def _script(prompt: str) -> Any:
        if "\nProduct: " in prompt:
            role, header = "review", prompt.split("\nProduct: ", 1)[1]
        else:
            role, header = "research", prompt.split("Template:\n\n# ", 1)[1]
        title = header.splitlines()[0]
        track = ROOT / (role + "-" + title)
        with track.open("a+", encoding="utf-8") as log:
            log.seek(0)
            number = len(log.readlines())
            log.write("started\n")
        plan = json.loads((ROOT / "research-plan.json").read_text(encoding="utf-8"))
        scripts = plan[f"{role}: {title}"]
        return scripts[min(number, len(scripts) - 1)]

    @staticmethod
    def _answer() -> str:
        return json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "101",
                            "content": "Model-written text purporting to show a source.",
                        }
                    ]
                },
            }
        )


def finish(*, after_read: bool = False, answer: str = "assistant text") -> None:
    if after_read:
        raw("second", inputTokens=150, cachedInputTokens=60, outputTokens=4)
        receipt("read-back", "staged")
        raw("final", inputTokens=50, cachedInputTokens=30, outputTokens=8)
    else:
        raw("final", inputTokens=200, cachedInputTokens=90, outputTokens=12)
    notify(
        "thread/tokenUsage/updated",
        tokenUsage={"total": {"inputTokens": 1200, "cachedInputTokens": 690, "outputTokens": 12}},
    )
    item = {"id": "message", "type": "agentMessage", "text": answer}
    notify("item/completed", item=item)
    completed("completed", None, item)


def picker_turn(prompt: str) -> None:
    counter = ROOT / "picker-count"
    attempt = int(counter.read_text(encoding="utf-8")) if counter.exists() else 0
    counter.write_text(str(attempt + 1), encoding="utf-8")
    scenario = (ROOT / "picker-plan").read_text(encoding="utf-8").split(",")[attempt]
    if scenario == "early-crash":
        malformed("malformed")
        return
    paths = ["briefing.json", "prices/summary.csv", "research/contents.md", "notes.md"]
    if "## Fix your orders" in prompt:
        paths.append("orders.json")
    tools = [("Read", {"path": path}) for path in paths]
    tools.append(("Write", {"path": "notes.md", "text": f"{scenario} notes\n"}))
    orders = {
        "orders": [
            {
                "symbol": "AAPL",
                "weight": "0.9" if scenario == "invalid" else "0.1",
                "reason": "test",
            }
        ]
    }
    text = "malformed" if scenario == "bad-shape" else json.dumps(orders)
    if scenario != "no-orders":
        tools.append(("Write", {"path": "orders.json", "text": text}))
    for request_id, (name, args) in enumerate(tools, start=100):
        raw_call(f"picker-{request_id}", name, args)
    raw("first", **USAGE)
    for request_id, (name, args) in enumerate(tools, start=100):
        picker_tool(request_id, name, args)
    if scenario == "crash":
        malformed("malformed")
    elif scenario == "timeout":
        spawn_child(wait=True)
    elif scenario == "turn-limit":
        for turn in range(33):
            raw(f"over-the-limit-{turn}", **USAGE)
    elif scenario in {"limit", "refuse"}:
        on_write({"result": {"success": True}}, "limit" if scenario == "limit" else "reroute")
    else:
        finish()


def picker_tool(request_id: int, name: str, args: dict[str, str]) -> None:
    call_id = f"picker-{request_id}"
    dispatch(request_id, call_id, name, args)
    reply = json.loads(sys.stdin.readline())
    assert reply["id"] == request_id
    assert reply["result"]["success"]
    receipt(call_id, reply["result"]["contentItems"][0]["text"])


def on_write(request: dict[str, Any], scenario: str) -> None:
    assert request["result"]["success"]
    if scenario in {"malformed", "truncated", "missing-items", "unfinished-item", "bad-text"}:
        malformed(scenario)
    elif scenario == "limit":
        completed("failed", {"codexErrorInfo": "usageLimitExceeded"})
    elif scenario == "reroute":
        notify("model/rerouted", toModel="other")
    elif scenario == "timeout":
        spawn_child(wait=True)
    elif scenario == "no-followup":
        raw("first", **USAGE)
        receipt("write-first")
        completed()
    elif scenario == "stale-followup":
        receipt("write-first")
        completed()
    elif scenario == "missing-receipt":
        raw("first", **USAGE)
        finish()
    elif scenario == "missing-receipt-text":
        raw("first", **USAGE)
        notify(
            "rawResponseItem/completed",
            item={"type": "function_call_output", "call_id": "write-first"},
        )
        finish()
    elif scenario == "mismatched-receipt":
        raw("first", **USAGE)
        receipt("write-first", "other response")
        finish()
    elif scenario == "unscoped-response":
        send(method="rawResponse/completed", params={"responseId": "fake", "usage": USAGE})
        completed()
    elif scenario == "missing-dispatch":
        raw("first", **USAGE)
        receipt("write-first")
        raw_call("undispatched", "Read", {"path": "output.txt"})
        raw("second", **USAGE)
        finish()
    elif scenario == "forbidden-tools":
        tool(10, "shell", "exec_command", cmd="echo fixture")
        tool(11, "web", "WebSearch", query="fixture")
        tool(12, "invalid", "Read", file="output.txt")
    else:
        raw("first", **USAGE)
        raw("first", **USAGE)
        receipt("write-first")
        notify("thread/tokenUsage/updated", tokenUsage={"total": USAGE, "last": USAGE})
        if scenario in {"cap-before", "cap-after"}:
            finish()
        else:
            second = "second" if scenario == "over-cap-before" else None
            tool(42, "read-back", "Read", before=second, path="output.txt")


def malformed(scenario: str) -> None:
    if scenario == "malformed":
        print('{"malformed": }', flush=True)
    elif scenario == "truncated":
        sys.stdout.write('{"truncated"')
        sys.stdout.flush()
        sys.exit(0)
    elif scenario == "missing-items":
        raw("first", **USAGE)
        notify("turn/completed", turn={"id": TURN, "status": "completed"})
    elif scenario == "unfinished-item":
        raw("first", **USAGE)
        notify("item/started", item={"id": "unfinished", "type": "agentMessage", "text": ""})
        completed()
    elif scenario == "bad-text":
        raw("first", **USAGE)
        completed("completed", None, {"id": "fake-answer", "type": "agentMessage"})


def spawn_child(*, wait: bool) -> None:
    child_code = """
import fcntl
import os
import time
from pathlib import Path
with Path('child.lock').open('w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    print(os.getpid(), flush=True)
    time.sleep(600)
"""
    child = subprocess.Popen(
        [sys.executable, "-c", child_code],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert child.stdout is not None
    (ROOT / "child.pid").write_text(child.stdout.readline(), encoding="utf-8")
    if wait:
        time.sleep(600)


def server(scenario: str) -> None:
    assert "OPENAI_API_KEY" not in os.environ
    research = ResearchTurn(scenario)
    for line in sys.stdin:
        request = json.loads(line)
        with (ROOT / "requests.jsonl").open("a", encoding="utf-8") as log:
            log.write(line)
        method = request.get("method")
        if method == "initialize":
            reply(request)
        elif method == "account/read":
            if scenario == "private-truncated":
                sys.stdout.write('{"account": "private account marker"')
                sys.stdout.flush()
                return
            reply(request, account={"type": "chatgpt", "secret": "private account marker"})
        elif method == "account/rateLimits/read":
            reply(request, ordinaryUsageAllowed=scenario != "no-quota")
        elif method == "thread/start":
            research.thread_started(request)
            start(request, scenario)
        elif method == "mcpServerStatus/list":
            servers = [{"runtimeStatus": "ready", "tools": {"planted": {}}}]
            reply(request, data=servers if scenario == "bad-inventory" else [], nextCursor=None)
        elif method == "turn/start":
            research.start(request)
        elif research.active and "result" in request:
            research.result(request)
        elif request.get("id") == 2:
            on_write(request, scenario)
        elif request.get("id") == 42:
            assert request["result"]["contentItems"][0]["text"] == "staged"
            finish(after_read=True)
        elif request.get("id") in (10, 11, 12):
            assert request["result"]["success"] is False
            if request["id"] == 12:
                raw("first", **USAGE)
                receipt("write-first")
                receipt("shell", "tool unavailable for this role")
                receipt("web", "tool unavailable for this role")
                receipt("invalid", "invalid tool arguments")
                finish()


def main() -> None:
    scenario = (ROOT / "scenario").read_text(encoding="utf-8")
    if sys.argv[1:4] == ["debug", "models", "--bundled"]:
        if scenario == "setup-child":
            spawn_child(wait=False)
        send(
            models=[
                {"slug": model, "supported_reasoning_levels": [{"effort": "low"}]}
                for model in ("fixture", "gpt-6-luna")
            ]
        )
    elif sys.argv[1:4] == ["mcp", "list", "--json"]:
        print("[]", flush=True)
    elif sys.argv[1] == "app-server":
        if scenario == "startup":
            sys.exit(2)
        server(scenario)
    else:
        sys.exit(3)


if __name__ == "__main__":
    main()
