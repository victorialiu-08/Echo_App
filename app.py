from flask import Flask, render_template, request, redirect, url_for, jsonify, session, abort
from datetime import datetime, date
import json
import os
import uuid
import random

from dotenv import load_dotenv
from openai import OpenAI

# --- Robust .env loading (loads .env from the same folder as this app.py) ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
load_dotenv(dotenv_path=ENV_PATH)

print("DEBUG BASE_DIR:", BASE_DIR)
print("DEBUG ENV_PATH:", ENV_PATH)
print("DEBUG .env exists?:", os.path.exists(ENV_PATH))
print("DEBUG OPENAI_API_KEY loaded?:", bool(os.environ.get("OPENAI_API_KEY")))
if os.environ.get("OPENAI_API_KEY"):
    print("DEBUG key starts with:", os.environ.get("OPENAI_API_KEY")[:7])

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-me")

CHECKINS_FILE = os.path.join(BASE_DIR, "checkins.jsonl")
RESPONSES_FILE = os.path.join(BASE_DIR, "responses.jsonl")

# --- Read key safely ---
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

# --- Support content database ---
quotes = {
    "stress": [
        "You’re doing what you can, and that’s enough for now.",
        "Pause for a moment — small resets help.",
        "One step at a time still moves you forward."
    ],
    "lonely": [
        "Connection takes time — you matter.",
        "Someone out there understands this feeling.",
        "You are worthy of support."
    ],
    "anxious": [
        "You are safe in this moment.",
        "Breathe slowly — this will pass.",
        "Ground yourself in what’s around you."
    ],
    "tired": [
        "Rest is productive too.",
        "It’s okay to slow down.",
        "Energy comes back when you give yourself space."
    ],
    "overwhelmed": [
        "Focus on just the next small thing.",
        "You don’t have to do everything at once.",
        "Progress can be gentle."
    ],
    "happy": [
        "Hold onto this good moment.",
        "Celebrate the small wins.",
        "Joy deserves attention."
    ]
}

micro_actions = [
    "Take 3 slow breaths.",
    "Stretch your shoulders.",
    "Name 3 things you can see.",
    "Drink some water.",
    "Stand up and move for 30 seconds."
]

def normalize_feeling(feeling: str | None) -> str:
    """Map user feeling text into one of our categories."""
    if not feeling:
        return "stress"
    f = feeling.strip().lower()

    if f in quotes:
        return f

    mapping = {
        "anxiety": "anxious",
        "anxious": "anxious",
        "panic": "anxious",
        "worried": "anxious",
        "nervous": "anxious",

        "lonely": "lonely",
        "alone": "lonely",
        "isolated": "lonely",

        "tired": "tired",
        "exhausted": "tired",
        "sleepy": "tired",
        "burnt out": "tired",
        "burned out": "tired",

        "overwhelmed": "overwhelmed",
        "stressed": "stress",
        "stress": "stress",

        "happy": "happy",
        "good": "happy",
        "great": "happy",
        "excited": "happy",
    }
    return mapping.get(f, "stress")

def get_support_quote(category: str) -> str:
    return random.choice(quotes.get(category, quotes["stress"]))

def get_micro_action() -> str:
    return random.choice(micro_actions)

# -----------------------------
# JSONL helpers
# -----------------------------
def append_jsonl(path: str, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

def read_jsonl(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out

def load_checkins() -> list[dict]:
    return sorted(read_jsonl(CHECKINS_FILE), key=lambda x: x.get("timestamp", ""), reverse=True)

def load_responses_for(checkin_id: str) -> list[dict]:
    responses = read_jsonl(RESPONSES_FILE)
    responses = [r for r in responses if r.get("checkin_id") == checkin_id]
    return sorted(responses, key=lambda x: x.get("timestamp", ""))

# -----------------------------
# Identity (lightweight, session-based)
# -----------------------------
def get_viewer_id() -> str:
    """
    Returns a stable anonymous ID stored in session so we can:
    - show "my posts" vs "others"
    - prevent replying to your own post
    """
    vid = session.get("viewer_id")
    if not vid:
        vid = str(uuid.uuid4())
        session["viewer_id"] = vid
    return vid

# -----------------------------
# Routes
# -----------------------------
@app.get("/")
def home():
    # ensure viewer id exists early
    get_viewer_id()
    return render_template("home.html")

@app.get("/checkin")
def checkin():
    get_viewer_id()
    return render_template("index.html")

@app.post("/submit_checkin")
def submit_checkin():
    viewer_id = get_viewer_id()

    mood = request.form.get("mood")
    feeling = request.form.get("feeling")
    need = request.form.get("need")
    support_type = request.form.get("support_type")  # "peer" or "ai"

    checkin_id = str(uuid.uuid4())

    record = {
        "id": checkin_id,
        "timestamp": datetime.utcnow().isoformat(),
        "mood": mood,
        "feeling": feeling,
        "need": need,
        "support_type": support_type,
        "share_to_board": True if support_type == "peer" else False,
        "owner_id": viewer_id,  # <-- NEW: who posted it (anonymous)
    }
    append_jsonl(CHECKINS_FILE, record)

    # Store last check-in info so chatbot can start with it
    session["last_checkin"] = {
        "id": checkin_id,
        "mood": mood,
        "feeling": feeling,
        "need": need,
        "support_type": support_type,
        "timestamp": record["timestamp"],
    }
    session["start_new_chat"] = True

    # PEER: go to "My Support board" (your posts only)
    if support_type == "peer":
        return redirect(url_for("my_board", posted="1"))

    # AI: generate moral support + micro action, then show thanks page
    feeling_category = normalize_feeling(feeling)
    session["ai_quote"] = get_support_quote(feeling_category)
    session["ai_action"] = get_micro_action()

    return redirect(url_for("thanks", support_type="ai", posted="0"))

# -----------------------------
# 1) My board (only my posts + view replies)
# -----------------------------
@app.get("/board/my")
def my_board():
    viewer_id = get_viewer_id()
    posted = request.args.get("posted") == "1"

    all_checkins = load_checkins()
    my_checkins = [c for c in all_checkins if c.get("share_to_board") and c.get("owner_id") == viewer_id]

    # Stats for MY posts today
    today = date.today()
    my_today = [c for c in my_checkins if (c.get("timestamp") or "").startswith(today.isoformat())]

    responded_ids = set(r.get("checkin_id") for r in read_jsonl(RESPONSES_FILE))
    my_with_response_today = sum(1 for c in my_today if c.get("id") in responded_ids)

    my_total_today = len(my_today)
    my_pct_answered = round((my_with_response_today / my_total_today * 100), 1) if my_total_today else 0.0

    return render_template(
        "my_board.html",
        posted=posted,
        my_checkins=my_checkins,
        my_total_today=my_total_today,
        my_pct_answered=my_pct_answered,
    )

@app.get("/board/my/<checkin_id>")
def my_post_detail(checkin_id):
    viewer_id = get_viewer_id()
    item = next((c for c in load_checkins() if c.get("id") == checkin_id), None)
    if not item:
        return "Request not found", 404

    # Only allow viewing YOUR OWN post here
    if item.get("owner_id") != viewer_id:
        return "Forbidden", 403

    responses = load_responses_for(checkin_id)
    return render_template("my_post_detail.html", checkin=item, responses=responses)

# -----------------------------
# 2) Peer board (other people's posts + respond)
# -----------------------------
@app.get("/board/peer")
def peer_board():
    viewer_id = get_viewer_id()
    checkins = [c for c in load_checkins() if c.get("share_to_board")]

    # Only show OTHER people's posts
    peer_checkins = [c for c in checkins if c.get("owner_id") != viewer_id]

    # optional: show only the newest 50 so it doesn't get huge
    peer_checkins = peer_checkins[:50]

    return render_template("peer_board.html", peer_checkins=peer_checkins)

@app.get("/board/peer/<checkin_id>")
def peer_post_detail(checkin_id):
    viewer_id = get_viewer_id()
    item = next((c for c in load_checkins() if c.get("id") == checkin_id), None)
    if not item:
        return "Request not found", 404

    # Prevent opening your own post here
    if item.get("owner_id") == viewer_id:
        return "Forbidden", 403

    responses = load_responses_for(checkin_id)
    return render_template("peer_post_detail.html", checkin=item, responses=responses)

@app.post("/board/peer/<checkin_id>/respond")
def respond_to_peer(checkin_id):
    viewer_id = get_viewer_id()
    item = next((c for c in load_checkins() if c.get("id") == checkin_id), None)
    if not item:
        return "Request not found", 404

    # Prevent responding to your own post
    if item.get("owner_id") == viewer_id:
        return "Forbidden", 403

    text = (request.form.get("text") or "").strip()
    if not text:
        return redirect(url_for("peer_post_detail", checkin_id=checkin_id))
    
    # Enforce <= 200 words server-side
    words = [w for w in text.split() if w]
    if len(words) > 200:
        # trim to first 200 words
        text = " ".join(words[:200])
    
    record = {
        "id": str(uuid.uuid4()),
        "checkin_id": checkin_id,
        "timestamp": datetime.utcnow().isoformat(),
        "text": text,
        "responder_id": viewer_id,  # <-- optional metadata
    }
    append_jsonl(RESPONSES_FILE, record)
    return redirect(url_for("peer_post_detail", checkin_id=checkin_id))

# -----------------------------
# Keep old routes for compatibility (optional)
# If you want, you can remove these once templates stop linking to them.
# -----------------------------
@app.get("/board")
def board():
    # redirect old /board to new /board/my
    return redirect(url_for("my_board"))

@app.get("/request/<checkin_id>")
def request_detail(checkin_id):
    # redirect old detail to the safe one:
    # if it's yours -> my detail, else -> peer detail
    viewer_id = get_viewer_id()
    item = next((c for c in load_checkins() if c.get("id") == checkin_id), None)
    if not item:
        return "Request not found", 404
    if item.get("owner_id") == viewer_id:
        return redirect(url_for("my_post_detail", checkin_id=checkin_id))
    return redirect(url_for("peer_post_detail", checkin_id=checkin_id))

@app.post("/respond/<checkin_id>")
def respond(checkin_id):
    # redirect old respond endpoint to the new peer respond endpoint
    return redirect(url_for("respond_to_peer", checkin_id=checkin_id), code=307)

# -----------------------------
# Thanks + Chat (unchanged)
# -----------------------------
@app.get("/thanks")
def thanks():
    support_type = request.args.get("support_type", "ai")
    posted = request.args.get("posted") == "1"

    ai_quote = session.get("ai_quote")
    ai_action = session.get("ai_action")

    return render_template(
        "thanks.html",
        support_type=support_type,
        posted=posted,
        ai_quote=ai_quote,
        ai_action=ai_action
    )

@app.get("/chat")
def chat_page():
    if session.pop("start_new_chat", False):
        session["chat_messages"] = []
        session["previous_response_id"] = None

    session.setdefault("chat_messages", [])
    session.setdefault("previous_response_id", None)

    last = session.get("last_checkin") or {}
    if not session["chat_messages"]:
        mood = last.get("mood") or "something"
        feeling = last.get("feeling") or "a lot"
        need = last.get("need") or "support"

        starter = (
            f"Thanks for sharing 💛\n"
            f"I’m hearing your mood is {mood}, you’re feeling {feeling}, and you need {need}.\n\n"
            "If you’re up for it: what happened — or where in your body do you feel it most right now? 🌿"
        )

        session["chat_messages"].append({"role": "assistant", "content": starter})

    return render_template("chat.html", messages=session["chat_messages"])

def local_echo_reply(user_msg: str, last: dict) -> str:
    """
    Free offline fallback response (no OpenAI).
    Uses last check-in + your quotes/micro actions.
    """
    feeling_category = normalize_feeling(last.get("feeling"))
    quote = get_support_quote(feeling_category)
    action = get_micro_action()

    need = (last.get("need") or "").lower()
    msg = user_msg.lower()

    # Simple intent routing (optional but makes it feel smarter)
    if "what should i do" in msg or "next step" in msg or "what now" in msg:
        question = "What’s one tiny, doable step you could take in the next 10 minutes?"
    elif "vent" in msg or "listen" in msg:
        question = "I’m listening 💛 What part of this feels the most painful right now?"
    elif "feel" in msg or "emotion" in msg or "why" in msg:
        question = "If you had to name it in one word, what emotion is loudest right now?"
    elif "practical" in need:
        question = "Do you want something practical (a plan) or emotional (to be heard) right now?"
    else:
        question = "What happened just before you started feeling this way?"

    return (
        f"{quote}\n\n"
        f"One small thing you can try right now: **{action}**\n\n"
        f"{question}"
    )

@app.post("/api/chat")
def api_chat():
    # Be flexible: allow JSON OR form posts
    data = request.get_json(force=True, silent=True) or {}
    if not data:
        data = request.form.to_dict()

    user_msg = (data.get("message") or "").strip()
    if not user_msg:
        return jsonify({"error": "Empty message"}), 400

    # Store user message
    messages = session.get("chat_messages", [])
    messages.append({"role": "user", "content": user_msg})
    session["chat_messages"] = messages

    last = session.get("last_checkin") or {}

    # --- OFFLINE MODE ---
    # If no API key OR you want it always free, use local replies.
    if client is None:
        reply = local_echo_reply(user_msg, last)
        messages.append({"role": "assistant", "content": reply})
        session["chat_messages"] = messages
        session.modified = True
        return jsonify({"reply": reply}), 200

    # --- ONLINE MODE (tries OpenAI, falls back if quota/network fails) ---
    checkin_context = (
        f"User last check-in context: mood={last.get('mood')}, "
        f"feeling={last.get('feeling')}, need={last.get('need')}, "
        f"support_type={last.get('support_type')}."
    )

    system_instruction = (
        "You are Echo, a supportive, empathetic chat companion inside the Echo app. "
        "Help the user vent safely and feel heard. "
        "Keep responses concise, warm, and non-judgmental. "
        "Use 0–2 gentle emojis occasionally (e.g., 💛🌿✨). "
        "Ask one gentle question at a time. "
        "Do not provide medical/legal advice. "
        "If the user indicates self-harm intent, encourage reaching out to local emergency services or crisis support. "
        + checkin_context
    )

    prev_id = session.get("previous_response_id")

    try:
        resp = client.responses.create(
            model="gpt-4.1-mini",
            instructions=system_instruction,
            input=user_msg,
            previous_response_id=prev_id
        )

        assistant_text = (resp.output_text or "").strip()
        if not assistant_text:
            assistant_text = local_echo_reply(user_msg, last)

        session["previous_response_id"] = resp.id

        messages.append({"role": "assistant", "content": assistant_text})
        session["chat_messages"] = messages
        session.modified = True

        return jsonify({"reply": assistant_text}), 200

    except Exception as e:
        # Any OpenAI failure (including insufficient_quota) -> local fallback
        print("OPENAI ERROR:", repr(e))
        reply = local_echo_reply(user_msg, last)
        messages.append({"role": "assistant", "content": reply})
        session["chat_messages"] = messages
        session.modified = True
        return jsonify({"reply": reply}), 200

if __name__ == "__main__":
    print("OPENAI_API_KEY loaded:", bool(OPENAI_API_KEY))
    print("Looking for .env at:", ENV_PATH)
    app.run(debug=True)