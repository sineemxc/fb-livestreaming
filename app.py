import os, secrets, urllib.parse, shlex
from typing import Optional
from flask import Flask, redirect, request, session, url_for, jsonify, render_template, flash
import requests
from dotenv import load_dotenv

load_dotenv()

APP_ID = os.getenv("FB_APP_ID")
APP_SECRET = os.getenv("FB_APP_SECRET")
API_VER = os.getenv("FB_API_VERSION", "v23.0")
REDIRECT_URI = os.getenv("REDIRECT_URI", "http://localhost:5000/callback")

FB_AUTH_URL = f"https://www.facebook.com/{API_VER}/dialog/oauth"
FB_TOKEN_URL = f"https://graph.facebook.com/{API_VER}/oauth/access_token"
GRAPH_BASE  = f"https://graph.facebook.com/{API_VER}"

SCOPES = [
    "email",
    "pages_show_list",
    "pages_read_engagement",
    "pages_manage_posts",
    "publish_video",
    "pages_manage_metadata",
]

app = Flask(__name__, template_folder="templates")
app.secret_key = os.getenv("FLASK_SECRET", secrets.token_hex(16))

# Store basic session-scoped info: live_id -> { token, target, page_id, ingest_url }
STREAMS: dict[str, dict] = {}

# ---------- OAuth helpers ----------
def build_login_url():
    state = secrets.token_urlsafe(24)
    session["oauth_state"] = state
    params = {
        "client_id": APP_ID,
        "redirect_uri": REDIRECT_URI,
        "state": state,
        "response_type": "code",
        "scope": ",".join(SCOPES),
    }
    return f"{FB_AUTH_URL}?{urllib.parse.urlencode(params)}"

def exchange_code_for_user_token(code: str) -> dict:
    r = requests.get(FB_TOKEN_URL, params={
        "client_id": APP_ID,
        "redirect_uri": REDIRECT_URI,
        "client_secret": APP_SECRET,
        "code": code,
    }, timeout=30)
    r.raise_for_status()
    return r.json()

def extend_user_token(short_token: str) -> dict:
    r = requests.get(FB_TOKEN_URL, params={
        "grant_type": "fb_exchange_token",
        "client_id": APP_ID,
        "client_secret": APP_SECRET,
        "fb_exchange_token": short_token,
    }, timeout=30)
    r.raise_for_status()
    return r.json()

# ---------- Graph helpers ----------
def get_pages_with_tokens(user_token: str) -> list[dict]:
    r = requests.get(f"{GRAPH_BASE}/me/accounts",
                     params={"fields": "id,name,access_token", "access_token": user_token},
                     timeout=30)
    r.raise_for_status()
    return r.json().get("data", [])

def _extract_ingest_streams(details: dict) -> list:
    """ingest_streams may be a list or {'data': [...]}; always return a list."""
    obj = details.get("ingest_streams")
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        return obj.get("data") or []
    return []

def _pick_ingest_url_robust(details: dict) -> Optional[str]:
    """Prefer top-level secure URL; otherwise take first secure stream from ingest_streams."""
    url = details.get("secure_stream_url") or details.get("stream_url")
    if url:
        return url
    for s in _extract_ingest_streams(details):
        if isinstance(s, dict) and s.get("secure_stream_url"):
            return s["secure_stream_url"]
    return None

def create_live_video_page(page_id: str, page_token: str, title: str | None, description: str | None) -> dict:
    payload = {"status": "LIVE_NOW", "access_token": page_token}
    if title: payload["title"] = title
    if description: payload["description"] = description

    r = requests.post(f"{GRAPH_BASE}/{page_id}/live_videos", data=payload, timeout=30)
    r.raise_for_status()
    live_id = r.json().get("id")

    fields = "secure_stream_url,stream_url,ingest_streams{id,secure_stream_url,is_master}"
    r2 = requests.get(f"{GRAPH_BASE}/{live_id}",
                      params={"fields": fields, "access_token": page_token},
                      timeout=30)
    r2.raise_for_status()
    body = r2.json()
    details = body if isinstance(body, dict) else (body[0] if body else {})
    details["id"] = live_id
    return details

def create_live_video_user(user_token: str, title: str | None, description: str | None) -> dict:
    payload = {"status": "LIVE_NOW", "access_token": user_token}
    if title: payload["title"] = title
    if description: payload["description"] = description

    r = requests.post(f"{GRAPH_BASE}/me/live_videos", data=payload, timeout=30)
    r.raise_for_status()
    live_id = r.json().get("id")

    fields = "secure_stream_url,stream_url,ingest_streams{id,secure_stream_url,is_master}"
    r2 = requests.get(f"{GRAPH_BASE}/{live_id}",
                      params={"fields": fields, "access_token": user_token},
                      timeout=30)
    r2.raise_for_status()
    body = r2.json()
    details = body if isinstance(body, dict) else (body[0] if body else {})
    details["id"] = live_id
    return details

def end_live_video(live_id: str, token: str) -> bool:
    try:
        r = requests.post(f"{GRAPH_BASE}/{live_id}",
                          data={"end_live_video": "true", "access_token": token},
                          timeout=30)
        return r.ok
    except Exception:
        return False

# ---------- FFmpeg (local) helpers ----------
def _cmd_string(argv: list[str], shell: str = "bash") -> str:
    """
    Convert argv to a one-liner for macOS/Linux bash or Windows PowerShell/CMD.
    """
    if shell.lower() in ("powershell", "cmd"):
        def q(x: str) -> str:
            specials = ' ()&^!%\'"`'
            return f'"{x}"' if any(c in x for c in specials) else x
        return " ".join(q(x) for x in argv)
    # bash/zsh
    return " ".join(shlex.quote(x) for x in argv)

def build_ffmpeg_cmd_1080(
    details: dict,
    input_path: str,
    *,
    fps: int = 30,
    v_bitrate: str = "6000k",     # 1080p typical; adjust as needed
    a_bitrate: str = "160k",
    encoder: str = "libx264",     # e.g. "h264_nvenc" if NVIDIA
    preset: str = "veryfast",
    live_input: bool = False      # True for webcam/capture; False for files (adds -re)
) -> dict:
    """
    Returns a dict with:
      - 'argv': list[str]  (subprocess-ready)
      - 'bash': str        (copy for macOS/Linux)
      - 'powershell': str  (copy for Windows)
    """
    ingest_url = _pick_ingest_url_robust(details)
    if not ingest_url:
        raise ValueError("No ingest URL found in LiveVideo details.")

    gop = str(int(max(fps, 1) * 2))  # ~2s keyframe interval

    argv: list[str] = ["ffmpeg"]
    if not live_input:
        argv += ["-re"]
    argv += [
        "-i", input_path,
        "-vf", "scale=1920:1080",
        "-c:v", encoder, "-preset", preset,
        "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
        "-pix_fmt", "yuv420p",
        "-b:v", v_bitrate, "-maxrate", v_bitrate, "-bufsize", "4M",
        "-r", str(fps),
        "-c:a", "aac", "-b:a", a_bitrate, "-ar", "44100", "-ac", "2",
        "-f", "flv", ingest_url,
    ]
    return {
        "argv": argv,
        "bash": _cmd_string(argv, "bash"),
        "powershell": _cmd_string(argv, "powershell"),
    }

# ---------- routes ----------
@app.get("/")
def home():
    user_token = session.get("user_token")
    pages = []
    if user_token:
        try:
            pages = get_pages_with_tokens(user_token)
        except Exception as e:
            flash(f"Failed to load pages: {e}", "error")
    return render_template("index.html", logged_in=bool(user_token), pages=pages, streams=STREAMS)

@app.get("/login")
def login():
    if not APP_ID or not APP_SECRET:
        return "Set FB_APP_ID and FB_APP_SECRET in .env", 500
    return redirect(build_login_url())

@app.get("/callback")
def callback():
    if request.args.get("error"):
        return f"OAuth error: {request.args.get('error')}", 400
    if request.args.get("state") != session.get("oauth_state"):
        return "Bad state", 400
    code = request.args.get("code")
    try:
        short = exchange_code_for_user_token(code)
        longtok = extend_user_token(short["access_token"])
        session["user_token"] = longtok["access_token"]
    except Exception as e:
        return f"Token exchange failed: {e}", 400
    return redirect(url_for("home"))

@app.get("/logout")
def logout():
    STREAMS.clear()
    session.clear()
    return redirect(url_for("home"))

@app.get("/pages")
def list_pages():
    user_token = session.get("user_token")
    if not user_token:
        return redirect(url_for("login"))
    try:
        return jsonify(get_pages_with_tokens(user_token))
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.post("/create_live")
def create_live():
    user_token = session.get("user_token")
    if not user_token:
        return jsonify({"error": "not_logged_in"}), 401

    target = (request.form.get("target") or request.args.get("target") or "").lower()
    page_id = request.form.get("page_id") or request.args.get("page_id")
    title = request.form.get("title") or request.args.get("title")
    description = request.form.get("description") or request.args.get("description")

    try:
        if target == "page":
            if not page_id:
                return jsonify({"error": "page_id is required for target=page"}), 400
            pages = get_pages_with_tokens(user_token)
            page = next((p for p in pages if p["id"] == page_id), None)
            if not page:
                return jsonify({"error": f"Page {page_id} not found"}), 404
            token_used = page["access_token"]
            details = create_live_video_page(page_id, token_used, title, description)

        elif target == "user":
            token_used = user_token
            details = create_live_video_user(user_token, title, description)

        else:
            return jsonify({"error": "target must be 'user' or 'page'"}), 400

        ingest_url = _pick_ingest_url_robust(details) or ""
        live_id = details.get("id")

        # Persist minimal info for this session (for ending live)
        STREAMS[live_id] = {
            "token": token_used,
            "target": target,
            "page_id": page_id,
            "ingest_url": ingest_url,
        }

        # Build copy-ready local commands (1080p)
        # Default input example path; change on the page before running locally
        cmds = build_ffmpeg_cmd_1080(details, "/path/to/video.mp4")

        return jsonify({
            "target": target,
            "live_video_id": live_id,
            "secure_stream_url": details.get("secure_stream_url"),
            "stream_url": details.get("stream_url"),
            "ingest_streams": _extract_ingest_streams(details),
            "chosen_ingest_url": ingest_url,
            "ffmpeg_1080": {
                "bash": cmds["bash"],
                "powershell": cmds["powershell"],
            }
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.post("/end_live")
def end_live():
    live_id = request.form.get("live_id") or request.args.get("live_id")
    if not live_id:
        return jsonify({"error": "live_id is required"}), 400
    info = STREAMS.get(live_id)
    if not info:
        return jsonify({"error": "unknown_live_id"}), 404

    ok = end_live_video(live_id, info["token"])
    STREAMS.pop(live_id, None)
    return jsonify({"ok": ok})

@app.get("/streams")
def streams_status():
    return jsonify(STREAMS)

if __name__ == "__main__":
    app.run(host="localhost", port=5000, debug=True)
