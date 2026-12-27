"""A stand-in for the model API, so the real Agent SDK can be tested without a key. `script(body, last)` returns blocks."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread


def last_text(body):
    c = [m for m in body["messages"] if m["role"] == "user"][-1]["content"]
    return c if isinstance(c, str) else "\n".join(
        b.get("text") or json.dumps(b.get("content", "")) for b in c)


def say(text):
    return {"type": "text", "text": text}


def use(name, **args):
    return {"type": "tool_use", "id": f"toolu_{abs(hash((name, str(args)))) % 10**12}", "name": f"mcp__chess__{name}", "input": args}


class FakeAPI:
    def __init__(self, script, port=0):
        self.bodies, self.heads, outer = [], [], self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def reply(self, data, kind="application/json", code=200):
                self.send_response(code)
                self.send_header("content-type", kind); self.send_header("content-length", str(len(data)))
                self.end_headers(); self.wfile.write(data)

            def do_GET(self):
                self.reply(json.dumps({"data": {"usage_monthly": 1.5}}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if "count_tokens" in self.path:
                    return self.reply(b'{"input_tokens": 10}')
                outer.bodies.append(body); outer.heads.append(dict(self.headers))
                blocks = script(body, last_text(body))
                if isinstance(blocks, int):
                    return self.reply(b'{"type":"error","error":{"type":"authentication_error","message":"bad key"}}', code=blocks)
                stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
                usage = {"input_tokens": 1000, "output_tokens": 50}
                msg = {"id": f"msg_{len(outer.bodies)}", "type": "message", "role": "assistant", "model": body["model"], "content": blocks,
                       "stop_reason": stop, "stop_sequence": None, "usage": usage}
                if not body.get("stream"):
                    return self.reply(json.dumps(msg).encode())
                ev = [("message_start", {"message": {**msg, "content": [], "stop_reason": None}})]
                for i, b in enumerate(blocks):
                    if b["type"] == "text":
                        ev += [("content_block_start", {"index": i, "content_block": {"type": "text", "text": ""}}),
                               ("content_block_delta", {"index": i, "delta": {"type": "text_delta", "text": b["text"]}})]
                    else:
                        ev += [("content_block_start", {"index": i, "content_block": {**b, "input": {}}}),
                               ("content_block_delta", {"index": i, "delta": {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}})]
                    ev.append(("content_block_stop", {"index": i}))
                ev += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage}), ("message_stop", {})]
                self.reply("".join(f"event: {k}\ndata: {json.dumps({'type': k, **v})}\n\n" for k, v in ev).encode(), "text/event-stream")
        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        Thread(target=self.srv.serve_forever, daemon=True).start()
