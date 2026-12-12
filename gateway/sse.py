"""Read vLLM SSE events and assemble ordinary OpenAI-style responses."""
import json


class Events:
    def __init__(self):
        self.tail = b""
        self.carry = b""
        self.data = []

    def feed(self, chunk):
        buf = self.carry + chunk
        self.carry = b""
        if buf.endswith(b"\r") and not buf.endswith(b"\r\r"):
            self.carry = b"\r"
            buf = buf[:-1]
        normalized = buf.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        lines = (self.tail + normalized).split(b"\n")
        self.tail = lines.pop()
        for line in lines:
            if not line and self.data:
                data = b"\n".join(self.data)
                self.data.clear()
                yield data
            elif line.startswith(b"data:"):
                self.data.append(line[5:].removeprefix(b" "))


def decode_event(data):
    event = json.loads(data)
    if not isinstance(event, dict):
        raise ValueError("Upstream SSE data must be an object")
    return event


def has_text(choice):
    delta = choice.get("delta") or {}
    return bool(choice.get("text") or delta.get("content")
                or delta.get("reasoning") or delta.get("reasoning_content"))


class Completion:
    def __init__(self, chat):
        self.chat = chat
        self.metadata = {}
        self.choices = {}

    def add(self, event):
        self.metadata.update({
            key: value for key, value in event.items()
            if key != "choices" and value is not None
        })
        for choice in event.get("choices", []):
            default = {"message": {"role": "assistant", "content": None}} if self.chat else {"text": ""}
            default.update(index=choice["index"], finish_reason=None, logprobs=None)
            result = self.choices.setdefault(choice["index"], default)
            for key in ("finish_reason", "stop_reason"):
                if choice.get(key) is not None:
                    result[key] = choice[key]
            if choice.get("token_ids") is not None:
                result.setdefault("token_ids", []).extend(choice["token_ids"])
            if choice.get("logprobs") is not None:
                if result["logprobs"] is None:
                    result["logprobs"] = {}
                for key, values in choice["logprobs"].items():
                    if values is not None:
                        result["logprobs"].setdefault(key, []).extend(values)
            if self.chat:
                self.add_message(result["message"], choice.get("delta") or {})
            else:
                result["text"] += choice.get("text") or ""

    @staticmethod
    def add_message(message, delta):
        if delta.get("role"):
            message["role"] = delta["role"]
        for key in ("content", "reasoning", "reasoning_content", "refusal"):
            if delta.get(key) is not None:
                message[key] = (message.get(key) or "") + delta[key]
        for call in delta.get("tool_calls") or []:
            tools = message.setdefault("tool_calls", {})
            tool = tools.setdefault(call["index"], {"function": {"arguments": ""}})
            for key in ("id", "type"):
                if call.get(key) is not None:
                    tool[key] = call[key]
            function = call.get("function") or {}
            if function.get("name") is not None:
                tool["function"]["name"] = function["name"]
            tool["function"]["arguments"] += function.get("arguments") or ""

    def response(self):
        if not self.choices:
            raise ValueError("Upstream returned no completion choices")
        choices = [self.choices[index] for index in sorted(self.choices)]
        if self.chat:
            for choice in choices:
                message = choice["message"]
                if "tool_calls" in message:
                    calls = message["tool_calls"]
                    message["tool_calls"] = [calls[index] for index in sorted(calls)]
        return dict(self.metadata, choices=choices,
                    object="chat.completion" if self.chat else "text_completion")
