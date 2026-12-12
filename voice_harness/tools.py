"""Bridge GPT-Live delegations to the runtime's serialized admission loop."""

import json
from queue import Empty, Queue
from uuid import uuid4

from contracts.action_schema import fields, validate


class LampTools:
    def __init__(self, parameters):
        if parameters:
            intent = {"type": "boolean", "description": "Use true for a requested action and for each step needed "
                      "to fulfill the request. Use false for a gesture you volunteer."}
            parameters = {**parameters, "properties": {**parameters["properties"], "user_requested": intent}}
        self.definitions = {"run_behavior": {
            "type": "function", "name": "run_behavior", "strict": False, "parameters": parameters,
            "description": "Run one available lamp behavior per call. Submit a newly requested behavior or target "
                           "directly, even if another run is active. The controller resolves conflicts.",
        }} if parameters is not None else {}
        if parameters and "follow_object" in parameters["properties"]["name"]["enum"]:
            self.definitions["cancel_run"] = {
                "type": "function", "name": "cancel_run", "strict": False,
                "parameters": fields({"run_id": {"type": "string"}}, required=("run_id",)),
                "description": "When the person asks to stop following, pass the run_id of the active "
                               "follow_object run started in this conversation.",
            }
        self.pending = {}
        self.seen = set()
        self.requests = Queue(maxsize=32)
        self.replies = Queue(maxsize=256)
        self.watching = {}

    def observe(self, envelope):
        # Only a completed delegation can actuate the robot. Partial and failed
        # delegations may already have streamed a complete-looking function call.
        event = envelope["event"]
        key = envelope["delegation_id"]
        kind = event["type"]
        if kind == "response.output_item.done" and event["item"]["type"] == "function_call":
            item = event["item"]
            if (key not in self.pending and len(self.pending) >= 32) or len(self.pending.get(key, ())) >= 16:
                raise RuntimeError("Too many outstanding GPT-Live calls")
            if (not isinstance(item.get("call_id"), str) or not 0 < len(item["call_id"]) <= 256
                    or not isinstance(item.get("name"), str) or len(item["name"]) > 64
                    or not isinstance(item.get("arguments"), str)):
                raise ValueError("Malformed GPT-Live function call")
            self.pending.setdefault(key, []).append({
                "call_id": item["call_id"], "name": item["name"],
                "arguments": item["arguments"] if len(item["arguments"]) <= 4096 else "",
            })
        elif kind == "response.completed":
            batch = []
            for call in self.pending.pop(key, []):
                call_id = call["call_id"]
                if call_id not in self.seen:
                    if len(self.seen) >= 4096:
                        raise RuntimeError("GPT-Live session tool call limit reached")
                    self.seen.add(call_id)
                    batch.append(call)
            if batch:
                self.requests.put_nowait(batch)
        elif kind in ("response.failed", "response.incomplete", "response.cancelled"):
            self.pending.pop(key, None)

    @staticmethod
    def receipt(run):
        receipt = {key: run[key] for key in ("run_id", "action", "arguments", "status", "message", "error")}
        if run["arguments"].get("name") == "locate_face" and "result" in run:
            receipt["target"] = run["result"]
        if run["arguments"].get("name") == "follow_object" and "result" in run:
            receipt["result"] = run["result"]
        return receipt

    @staticmethod
    def tool_output(run):
        receipt = LampTools.receipt(run)
        if run["arguments"].get("name") == "capture_frame" and run["status"] == "SUCCESS":
            frame = run["result"]
            return [{"type": "input_text", "text": json.dumps({**receipt, "aspect": frame["aspect"]})},
                    {"type": "input_image", "image_url": "data:image/png;base64," + frame["data_base64"]}]
        return json.dumps(receipt)

    def append_commentary(self, data):
        self.replies.put_nowait({"type": "session.commentary.append", "event_id": uuid4().hex,
                                 "delegation_id": None, "content": json.dumps(data)})

    def service(self, execute, lookup):
        # Called under the runtime lock. Both queues belong to this session only.
        for run_id in tuple(self.watching):
            run = lookup(run_id)
            if run["status"] != "RUNNING":
                receipt = self.receipt(run)
                receipt["call_id"] = self.watching.pop(run_id)
                self.append_commentary(receipt)
        try:
            calls = self.requests.get_nowait()
        except Empty:
            return
        for call in calls:
            try:
                if call["name"] not in self.definitions:
                    raise ValueError("Unknown lamp tool")
                values = json.loads(call["arguments"])
                validate(values, self.definitions[call["name"]]["parameters"])
                if call["name"] == "cancel_run":
                    run_id = values["run_id"]
                    if run_id not in self.watching or lookup(run_id)["arguments"].get("name") != "follow_object":
                        raise ValueError("Choose an active follow_object run from this conversation.")
                requested = values.pop("user_requested", False)
                run = execute(call["name"], values, call_id=call["call_id"], user_requested=requested)
                output = self.tool_output(run)
                if run["status"] == "RUNNING" and not run.get("reused"):
                    self.watching[run["run_id"]] = call["call_id"]
            except (ValueError, TypeError, RecursionError) as exc:
                output = json.dumps({"status": "FAILED", "message": str(exc)})
            self.replies.put_nowait({"type": "response.item.create", "item": {
                "type": "function_call_output", "call_id": call["call_id"], "output": output}})
        self.replies.put_nowait({"type": "response.create"})
