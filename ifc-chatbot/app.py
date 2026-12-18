import os, tempfile, uuid
import requests
from flask import Flask, request, jsonify
from ifc_reader import load_ifc, relevant_facts

# Any OpenAI-compatible server works. Default: Ollama on this laptop.
URL = os.getenv("MODEL_URL", "http://localhost:11434/v1/chat/completions")
MODEL = os.getenv("MODEL_NAME", "qwen2.5:3b")
SYSTEM = ("You answer questions about a building model using only the facts given. "
          "Include units. If the facts do not contain the answer, say so. Reply in English.")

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
    history = [{"role": m["role"], "content": m["content"][:500]} for m in body["history"][-4:]]
    facts = relevant_facts(data, body["question"])
    messages = [{"role": "system", "content": SYSTEM}, *history,
                {"role": "user", "content": f"FACTS:\n{facts}\n\nQUESTION: {body['question']}"}]
    try:
        r = requests.post(URL, json={"model": MODEL, "messages": messages, "temperature": 0.1}, timeout=600)
        r.raise_for_status()
        return jsonify(answer=r.json()["choices"][0]["message"]["content"])
    except Exception as e:
        return jsonify(error=f"Model server problem: {e}"), 502


if __name__ == "__main__":
    app.run(port=5000)
