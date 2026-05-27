from flask import Flask, render_template, request, jsonify, redirect, session, url_for
from functools import wraps
import os
import json
import psycopg2
import psycopg2.extras
import re
import secrets
from threading import Lock
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import requests
import google.generativeai as genai
from dotenv import load_dotenv
from werkzeug.security import check_password_hash, generate_password_hash

# Load env
load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
_db_initialized = False
_db_init_lock = Lock()

# Gemini API Key
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "").strip()
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM").strip()
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
ADMIN_EMAILS = {
    email.strip().lower()
    for email in os.getenv("ADMIN_EMAILS", "").split(",")
    if email.strip()
}
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

# Configure Gemini only when a key is available.
model = None
if GEMINI_API_KEY:
    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel(GEMINI_MODEL)


def get_database_dsn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL missing. Add your Supabase Postgres connection string to .env.")
    parts = urlsplit(DATABASE_URL)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.setdefault("sslmode", "require")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _connect_db():
    return psycopg2.connect(
        get_database_dsn(),
        connect_timeout=10,
        cursor_factory=psycopg2.extras.RealDictCursor
    )


def get_db():
    ensure_db_initialized()
    return Database(_connect_db())


class Database:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type:
            self.conn.rollback()
        else:
            self.conn.commit()
        self.conn.close()

    def execute(self, query, params=None):
        cursor = self.conn.cursor()
        cursor.execute(query.replace("?", "%s"), params or ())
        return cursor

    def commit(self):
        self.conn.commit()


def init_db():
    with Database(_connect_db()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                google_id TEXT,
                auth_provider TEXT DEFAULT 'password',
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS google_id TEXT")
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS auth_provider TEXT DEFAULT 'password'")
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_id
            ON users (google_id)
            WHERE google_id IS NOT NULL
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS skill_reports (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                transcript TEXT NOT NULL,
                report_json TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS resumes (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                resume_text TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS mentor_sessions (
                id BIGSERIAL PRIMARY KEY,
                user_id BIGINT NOT NULL,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                FOREIGN KEY (user_id) REFERENCES users (id)
            )
        """)


def ensure_db_initialized():
    global _db_initialized
    if _db_initialized:
        return
    with _db_init_lock:
        if _db_initialized:
            return
        init_db()
        _db_initialized = True


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            if request.path.startswith("/analyze-skills"):
                return jsonify({"error": "Please log in before analyzing your skills."}), 401
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped_view


def admin_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        if ADMIN_EMAILS and session.get("user_email", "").lower() not in ADMIN_EMAILS:
            return "You do not have access to this dashboard.", 403
        return view(*args, **kwargs)
    return wrapped_view


@app.context_processor
def inject_user():
    return {"current_user": session.get("user_name")}


@app.after_request
def add_no_cache_headers(response):
    if request.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


def extract_json(text):
    match = re.search(r'\{.*\}', text, re.DOTALL)
    if not match:
        raise ValueError("No JSON object found in AI response")
    return json.loads(match.group())


def ask_gemini(prompt):
    if not GEMINI_API_KEY or model is None:
        raise RuntimeError("Gemini API key missing. Add GEMINI_API_KEY to your .env file, then restart Flask.")
    response = model.generate_content(prompt)
    text = getattr(response, "text", "").strip()
    if not text:
        raise RuntimeError("Gemini returned an empty response. Check model access, API quota, or safety filters.")
    return text


def get_latest_report(user_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM skill_reports WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (user_id,)
        ).fetchone()
    if not row:
        return None
    report = json.loads(row["report_json"])
    report["_created_at"] = row["created_at"]
    return report


def get_latest_resume(user_id):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM resumes WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
            (user_id,)
        ).fetchone()
    return row["resume_text"] if row else ""


def google_login_enabled():
    return bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)


def set_login_session(user):
    session.clear()
    session["user_id"] = user["id"]
    session["user_name"] = user["name"]
    session["user_email"] = user["email"]


def get_google_redirect_uri():
    if GOOGLE_REDIRECT_URI:
        return GOOGLE_REDIRECT_URI
    return url_for("google_callback", _external=True)


def get_google_auth_url():
    state = secrets.token_urlsafe(24)
    session["google_oauth_state"] = state
    params = {
        "client_id": GOOGLE_CLIENT_ID,
        "redirect_uri": get_google_redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def find_or_create_google_user(profile):
    google_id = profile.get("sub", "").strip()
    email = profile.get("email", "").strip().lower()
    name = profile.get("name", "").strip() or email.split("@")[0]

    if not google_id or not email:
        raise ValueError("Google did not return the required profile details.")

    with get_db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE google_id = ?",
            (google_id,)
        ).fetchone()
        if user:
            return user

        user = conn.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()
        if user:
            conn.execute(
                "UPDATE users SET google_id = ?, auth_provider = ? WHERE id = ?",
                (google_id, "google", user["id"])
            )
            conn.commit()
            return conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()

        cursor = conn.execute(
            """
            INSERT INTO users (name, email, password_hash, google_id, auth_provider)
            VALUES (?, ?, ?, ?, ?)
            RETURNING id
            """,
            (name, email, generate_password_hash(secrets.token_urlsafe(32)), google_id, "google")
        )
        conn.commit()
        user_id = cursor.fetchone()["id"]
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()

# ---------------- ROUTES ---------------- #

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html', report=get_latest_report(session["user_id"]))


@app.route('/resume')
@login_required
def resume():
    return render_template(
        'resume.html',
        report=get_latest_report(session["user_id"]),
        resume_text=get_latest_resume(session["user_id"])
    )


@app.route('/mentor')
@login_required
def mentor():
    with get_db() as conn:
        sessions = conn.execute(
            "SELECT question, answer, created_at FROM mentor_sessions WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT 6",
            (session["user_id"],)
        ).fetchall()
    return render_template('mentor.html', report=get_latest_report(session["user_id"]), sessions=sessions)


@app.route('/institution')
@admin_required
def institution():
    with get_db() as conn:
        users = conn.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"]
        reports = conn.execute("SELECT report_json FROM skill_reports").fetchall()
        student_rows = conn.execute("""
            SELECT
                u.id,
                u.name,
                u.email,
                u.created_at,
                COALESCE(u.auth_provider, 'password') AS auth_provider,
                (SELECT COUNT(*) FROM skill_reports WHERE user_id = u.id) AS report_count,
                (SELECT COUNT(*) FROM resumes WHERE user_id = u.id) AS resume_count,
                (SELECT COUNT(*) FROM mentor_sessions WHERE user_id = u.id) AS mentor_count,
                (
                    SELECT MAX(created_at)
                    FROM (
                        SELECT created_at FROM skill_reports WHERE user_id = u.id
                        UNION ALL
                        SELECT created_at FROM resumes WHERE user_id = u.id
                        UNION ALL
                        SELECT created_at FROM mentor_sessions WHERE user_id = u.id
                    ) AS user_activity
                ) AS last_activity
            FROM users u
            ORDER BY u.created_at DESC, u.id DESC
            LIMIT 100
        """).fetchall()
        recent_activity = conn.execute("""
            SELECT *
            FROM (
                SELECT u.name, u.email, 'Skill report' AS activity_type, sr.transcript AS detail, sr.created_at AS activity_at
                FROM skill_reports sr
                JOIN users u ON u.id = sr.user_id
                UNION ALL
                SELECT u.name, u.email, 'Resume generated' AS activity_type, r.resume_text AS detail, r.created_at AS activity_at
                FROM resumes r
                JOIN users u ON u.id = r.user_id
                UNION ALL
                SELECT u.name, u.email, 'Mentor question' AS activity_type, ms.question AS detail, ms.created_at AS activity_at
                FROM mentor_sessions ms
                JOIN users u ON u.id = ms.user_id
            ) AS activity
            ORDER BY activity_at DESC
            LIMIT 30
        """).fetchall()

    parsed_reports = [json.loads(row["report_json"]) for row in reports]
    scores = [int(report.get("skill_score", 50)) for report in parsed_reports]
    avg_score = round(sum(scores) / len(scores)) if scores else 0
    at_risk = sum(1 for score in scores if score < 50)

    skill_counts = {}
    gap_counts = {}
    for report in parsed_reports:
        for skill in report.get("skills", []):
            skill_counts[skill] = skill_counts.get(skill, 0) + 1
        for gap in report.get("gaps", []):
            gap_counts[gap] = gap_counts.get(gap, 0) + 1

    top_skills = sorted(skill_counts.items(), key=lambda item: item[1], reverse=True)[:8]
    top_gaps = sorted(gap_counts.items(), key=lambda item: item[1], reverse=True)[:8]

    return render_template(
        'institution.html',
        total_users=users,
        total_reports=len(parsed_reports),
        avg_score=avg_score,
        at_risk=at_risk,
        top_skills=top_skills,
        top_gaps=top_gaps,
        students=student_rows,
        recent_activity=recent_activity,
        admin_restricted=bool(ADMIN_EMAILS)
    )


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    error = session.pop("auth_error", None)

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not name or not email or not password:
            error = "Please fill in all fields."
        elif len(password) < 6:
            error = "Password must be at least 6 characters."
        else:
            try:
                password_hash = generate_password_hash(password)
                with get_db() as conn:
                    cursor = conn.execute(
                        "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?) RETURNING id",
                        (name, email, password_hash)
                    )
                    user_id = cursor.fetchone()["id"]
                    conn.commit()

                session.clear()
                session["user_id"] = user_id
                session["user_name"] = name
                session["user_email"] = email
                return redirect(url_for("index"))
            except psycopg2.IntegrityError:
                error = "An account with this email already exists."

    return render_template('signup.html', error=error)


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = session.pop("auth_error", None)

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        with get_db() as conn:
            user = conn.execute(
                "SELECT * FROM users WHERE email = ?",
                (email,)
            ).fetchone()

        if user is None or not check_password_hash(user["password_hash"], password):
            error = "Invalid email or password."
        else:
            set_login_session(user)
            return redirect(url_for("index"))

    return render_template('login.html', error=error)


@app.route('/auth/google')
def google_login():
    if not google_login_enabled():
        session["auth_error"] = "Google login is not configured yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env, then restart Flask."
        return redirect(url_for("login"))
    return redirect(get_google_auth_url())


@app.route('/auth/google/callback')
def google_callback():
    if not google_login_enabled():
        session["auth_error"] = "Google login is not configured yet."
        return redirect(url_for("login"))

    expected_state = session.pop("google_oauth_state", None)
    if not expected_state or request.args.get("state") != expected_state:
        session["auth_error"] = "Google login could not be verified. Please try again."
        return redirect(url_for("login"))

    if request.args.get("error"):
        session["auth_error"] = "Google login was cancelled or denied."
        return redirect(url_for("login"))

    code = request.args.get("code", "")
    if not code:
        session["auth_error"] = "Google did not return an authorization code."
        return redirect(url_for("login"))

    try:
        token_response = requests.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "redirect_uri": get_google_redirect_uri(),
                "grant_type": "authorization_code",
            },
            timeout=20
        )
        token_response.raise_for_status()
        access_token = token_response.json().get("access_token")
        if not access_token:
            raise ValueError("Google did not return an access token.")

        profile_response = requests.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=20
        )
        profile_response.raise_for_status()

        user = find_or_create_google_user(profile_response.json())
        set_login_session(user)
        return redirect(url_for("index"))
    except Exception as e:
        session["auth_error"] = f"Google login failed: {e}"
        return redirect(url_for("login"))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for("index"))

# ---------------- AI SKILL ANALYZER ---------------- #

@app.route('/analyze-skills', methods=['POST'])
@login_required
def analyze_skills():
    data = request.get_json(silent=True) or {}
    transcript = data.get('transcript', '').strip()

    if not transcript:
        return jsonify({"error": "Empty input!"})

    prompt = f"""
Return ONLY valid JSON. No explanation.

Format:
{{
  "name": "{session.get('user_name', 'Student')}",
  "skills": [],
  "interests": [],
  "goal": "",
  "gaps": [],
  "weekly_goals": [],
  "skill_score": 50,
  "recommended_projects": [],
  "recommended_courses": []
}}

User input:
{transcript}

Rules:
- skill_score must be an integer from 0 to 100.
- weekly_goals must contain exactly 5 practical weekly tasks.
- recommended_projects must contain 2 portfolio projects.
- recommended_courses must contain 3 short course/topic recommendations.
"""

    try:
        clean_json = extract_json(ask_gemini(prompt))

        with get_db() as conn:
            conn.execute(
                "INSERT INTO skill_reports (user_id, transcript, report_json) VALUES (?, ?, ?)",
                (session["user_id"], transcript, json.dumps(clean_json))
            )
            conn.commit()

        return jsonify({"result": clean_json})

    except Exception as e:
        return jsonify({
            "error": "Server error",
            "details": str(e)
        }), 500


@app.route('/transcribe-audio', methods=['POST'])
@login_required
def transcribe_audio():
    if not ELEVENLABS_API_KEY:
        return jsonify({
            "error": "ElevenLabs API key missing. Add ELEVENLABS_API_KEY to your .env file, then restart Flask."
        }), 400

    audio = request.files.get("audio")
    if audio is None:
        return jsonify({"error": "No audio file received."}), 400

    try:
        response = requests.post(
            "https://api.elevenlabs.io/v1/speech-to-text",
            headers={"xi-api-key": ELEVENLABS_API_KEY},
            data={
                "model_id": "scribe_v2",
                "language_code": "en",
                "tag_audio_events": "false"
            },
            files={
                "file": (
                    audio.filename or "onboarding.webm",
                    audio.stream,
                    audio.mimetype or "audio/webm"
                )
            },
            timeout=60
        )

        if response.status_code >= 400:
            try:
                details = response.json()
            except ValueError:
                details = response.text

            return jsonify({
                "error": "ElevenLabs transcription failed.",
                "details": details
            }), response.status_code

        result = response.json()
        return jsonify({"transcript": result.get("text", "").strip()})
    except Exception as e:
        return jsonify({"error": "Transcription server error", "details": str(e)}), 500


@app.route('/generate-resume', methods=['POST'])
@login_required
def generate_resume():
    report = get_latest_report(session["user_id"])
    if not report:
        return jsonify({"error": "Create your Skill DNA report first."}), 400

    prompt = f"""
Create an ATS-friendly resume for this student.
Return plain text only.

Student name: {session.get('user_name', 'Student')}
Career goal: {report.get('goal', '')}
Current skills: {', '.join(report.get('skills', []))}
Skill gaps being improved: {', '.join(report.get('gaps', []))}
Recommended projects: {', '.join(report.get('recommended_projects', []))}

Sections:
PROFESSIONAL SUMMARY
TECHNICAL SKILLS
PROJECTS
EDUCATION
CERTIFICATIONS TO ADD
"""

    try:
        resume_text = ask_gemini(prompt)
        with get_db() as conn:
            conn.execute(
                "INSERT INTO resumes (user_id, resume_text) VALUES (?, ?)",
                (session["user_id"], resume_text)
            )
            conn.commit()
        return jsonify({"resume": resume_text})
    except Exception as e:
        return jsonify({"error": "Resume generation failed", "details": str(e)}), 500


@app.route('/mentor-chat', methods=['POST'])
@login_required
def mentor_chat():
    data = request.get_json(silent=True) or {}
    question = data.get("question", "").strip()
    if not question:
        return jsonify({"error": "Please ask a question."}), 400

    report = get_latest_report(session["user_id"]) or {}
    prompt = f"""
You are SkillPath AI, a friendly career mentor for students.

Student context:
Name: {session.get('user_name', 'Student')}
Goal: {report.get('goal', 'Not known yet')}
Skills: {', '.join(report.get('skills', []))}
Gaps: {', '.join(report.get('gaps', []))}
Weekly goals: {', '.join(report.get('weekly_goals', []))}

Question: {question}

Reply in 4-6 short sentences. Be practical, specific, and encouraging.
"""

    try:
        answer = ask_gemini(prompt)
        with get_db() as conn:
            conn.execute(
                "INSERT INTO mentor_sessions (user_id, question, answer) VALUES (?, ?, ?)",
                (session["user_id"], question, answer)
            )
            conn.commit()
        return jsonify({"reply": answer})
    except Exception as e:
        return jsonify({
            "error": "Mentor failed to respond",
            "details": str(e)
        }), 500


@app.route('/speak-text', methods=['POST'])
@login_required
def speak_text():
    if not ELEVENLABS_API_KEY:
        return jsonify({
            "error": "ElevenLabs API key missing. Add ELEVENLABS_API_KEY to your .env file, then restart Flask."
        }), 400

    data = request.get_json(silent=True) or {}
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"error": "No text provided for speech."}), 400

    try:
        response = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE_ID}",
            headers={
                "xi-api-key": ELEVENLABS_API_KEY,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg"
            },
            json={
                "text": text,
                "model_id": "eleven_flash_v2_5",
                "voice_settings": {
                    "stability": 0.5,
                    "similarity_boost": 0.75
                }
            },
            timeout=60
        )

        if response.status_code >= 400:
            try:
                details = response.json()
            except ValueError:
                details = response.text
            return jsonify({
                "error": "ElevenLabs voice reply failed.",
                "details": details
            }), response.status_code

        return response.content, 200, {"Content-Type": "audio/mpeg"}
    except Exception as e:
        return jsonify({"error": "Voice reply server error", "details": str(e)}), 500

# ---------------- RUN APP ---------------- #

if __name__ == '__main__':
    init_db()
    app.run(debug=True)
