import json, os, tempfile, uuid
import requests
from flask import Flask, Response, request, jsonify, stream_with_context
from ifc_reader import load_ifc, relevant_facts

# Any OpenAI-compatible server works. Default: Ollama on this laptop.
URL = os.getenv("MODEL_URL", "http://localhost:11434/api/chat")
MODEL = os.getenv("MODEL_NAME", "qwen2.5:1.5b")
SYSTEM = "Answer about the building model using only FACTS. Include units. Be concise; if missing, say so."

app = Flask(__name__, static_folder="static")
files = {}


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.post("/upload")
def upload():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "model.ifc")
        request.files["file"].save(path)
        try:
            data = load_ifc(path)
        except Exception as e:
            return jsonify(error=f"Could not read the IFC file: {e}"), 400
    key = uuid.uuid4().hex
    files[key] = data
    return jsonify(id=key)


@app.post("/chat")
def chat():
    body = request.get_json()
    data = files.get(body["id"])
    if not data:
        return jsonify(error="File not found. Start a new chat and attach it again."), 404
    history = [{"role": m["role"], "content": m["content"][-600:] if m["role"] == "assistant" else m["content"][:400]}
               for m in body["history"][-2:]]
    facts = relevant_facts(data, body["question"])
    messages = [{"role": "system", "content": SYSTEM}, *history,
                {"role": "user", "content": f"FACTS:\n{facts}\n\nQUESTION: {body['question']}"}]
    max_tok = int(os.getenv("MAX_TOKENS", "280"))
    is_ollama = URL.rstrip("/").endswith("/api/chat")
    stream = bool(body.get("stream", False))
    if is_ollama:
        payload = {
            "model": MODEL,
            "messages": messages,
            "stream": stream,
            "keep_alive": "30m",
            "options": {"temperature": 0.1, "num_ctx": 2048, "num_predict": max_tok},
        }
    else:
        payload = {"model": MODEL, "messages": messages, "temperature": 0.1,
                   "max_tokens": max_tok, "stream": stream}

    if not stream:
        try:
            r = requests.post(URL, json=payload, timeout=600)
            r.raise_for_status()
            j = r.json()
            ans = j["message"]["content"] if is_ollama else j["choices"][0]["message"]["content"]
            trunc = (j.get("done_reason") == "length") if is_ollama else (j["choices"][0].get("finish_reason") == "length")
            return jsonify(answer=ans, truncated=trunc)
        except Exception as e:
            return jsonify(error=f"Model server problem: {e}"), 502

    def generate():
        try:
            with requests.post(URL, json=payload, stream=True, timeout=600) as r:
                r.raise_for_status()
                for raw in r.iter_lines(decode_unicode=True):
                    if not raw:
                        continue
                    if is_ollama:
                        try:
                            j = json.loads(raw)
                        except Exception:
                            continue
                        delta = (j.get("message") or {}).get("content")
                        if delta:
                            yield f"data: {json.dumps({'token': delta})}\n\n"
                        if j.get("done"):
                            if j.get("done_reason") == "length":
                                yield f"data: {json.dumps({'truncated': True})}\n\n"
                            break
                    elif raw.startswith("data: "):
                        chunk = raw[6:].strip()
                        if chunk == "[DONE]":
                            break
                        try:
                            ch = json.loads(chunk)["choices"][0]
                            delta = ch["delta"].get("content")
                            if delta:
                                yield f"data: {json.dumps({'token': delta})}\n\n"
                            if ch.get("finish_reason") == "length":
                                yield f"data: {json.dumps({'truncated': True})}\n\n"
                        except Exception:
                            continue
        except Exception as e:
            yield f"data: {json.dumps({'error': f'Model server problem: {e}'})}\n\n"
        yield "data: [DONE]\n\n"

    return Response(stream_with_context(generate()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    app.run(port=5000)
