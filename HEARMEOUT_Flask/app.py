"""HEAR ME OUT: local Flask/SQLite demonstration."""
from __future__ import annotations
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from flask import Flask, g, jsonify, request, session, send_from_directory, Response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import RequestEntityTooLarge
from insights import VALID_DAYS, VALID_TYPES, build_insights, insights_csv

BASE = Path(__file__).resolve().parent
ROLES = {"student", "faculty", "staff"}
CATEGORIES = {
    "common": {"Bus", "Hostel", "Roads", "Canteen", "Hygiene", "Leave Approval", "Food", "Ragging", "Harassment", "Other"},
    "department": {"Harassment", "Ragging", "Lab", "Staffs", "Other"},
}
PRIORITIES = {"Low": 120, "Medium": 72, "High": 24, "Urgent": 4}
STATUSES = ["Submitted", "Under Review", "Action Taken", "Resolved"]
QUEUES = ["Transport", "Residential services", "Facilities", "Canteen services", "Student services",
          "Department coordinator", "Independent grievance office", "Safeguarding office", "Administration"]
ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".mp4", ".webm", ".doc", ".docx", ".txt"}
MAIL_PATTERN = re.compile(r"^[^\s@]+@ksrce\.ac\.in$", re.I)
REF_PATTERN = re.compile(r"^GRV-[0-9A-F]{16}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 mail TEXT NOT NULL UNIQUE COLLATE NOCASE,
 name TEXT NOT NULL,
 category TEXT NOT NULL CHECK(category IN ('student','faculty','staff')),
 password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS complaints (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 ref_no TEXT NOT NULL UNIQUE,
 type TEXT NOT NULL,
 category TEXT NOT NULL,
 reporting_mode TEXT NOT NULL CHECK(reporting_mode IN ('identified','anonymous')),
 title TEXT NOT NULL,
 description TEXT NOT NULL,
 name TEXT,
 reg_no TEXT,
 dept TEXT,
 year TEXT,
 proof_path TEXT,
 status TEXT NOT NULL DEFAULT 'Submitted',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 owner_id INTEGER REFERENCES users(id),
 priority TEXT NOT NULL DEFAULT 'Medium',
 route TEXT NOT NULL,
 due_at TEXT NOT NULL,
 escalated INTEGER NOT NULL DEFAULT 0,
 withdrawn INTEGER NOT NULL DEFAULT 0,
 history_json TEXT NOT NULL DEFAULT '[]',
 messages_json TEXT NOT NULL DEFAULT '[]',
 feedback_json TEXT,
 CHECK(reporting_mode <> 'anonymous' OR (name IS NULL AND reg_no IS NULL AND owner_id IS NULL))
);
CREATE INDEX IF NOT EXISTS complaint_owner ON complaints(owner_id);
"""

def now():
    return datetime.now(timezone.utc)

def stamp():
    return now().isoformat()

def clean(value, limit):
    return str(value or "").strip()[:limit]

def error(message, status=400):
    return jsonify(error=message), status

def route_for(kind, category):
    if category in {"Harassment", "Ragging"}:
        return "Safeguarding office"
    if category == "Staffs":
        return "Independent grievance office"
    if kind == "department":
        return "Department coordinator"
    return {"Bus": "Transport", "Hostel": "Residential services", "Roads": "Facilities",
            "Hygiene": "Facilities", "Canteen": "Canteen services", "Food": "Canteen services",
            "Leave Approval": "Student services"}.get(category, "Administration")

def create_app(test_config=None):
    app = Flask(__name__, static_folder=None, instance_relative_config=True)
    instance = Path(app.instance_path)
    instance.mkdir(parents=True, exist_ok=True)
    app.config.update(
        DATABASE=str(instance / "hearmeout.db"),
        UPLOAD_FOLDER=str(BASE / "uploads"),
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("HEARMEOUT_HTTPS") == "1",
        SECRET_KEY=os.environ.get("HEARMEOUT_SECRET_KEY"),
    )
    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"]:
        key_file = instance / ".session_key"
        if not key_file.exists():
            try:
                with key_file.open("x", encoding="utf-8") as f:
                    f.write(secrets.token_hex(32))
                try:
                    os.chmod(key_file, 0o600)
                except OSError:
                    pass
            except FileExistsError:
                pass
        app.config["SECRET_KEY"] = key_file.read_text(encoding="utf-8").strip()
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DATABASE"], timeout=15)
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
        return g.db

    @app.teardown_appcontext
    def close_db(_err):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    with app.app_context():
        db().executescript(SCHEMA)
        db().commit()

    @app.before_request
    def same_origin():
        if request.path.startswith("/api/") and request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                return error("Cross-origin requests are not allowed.", 403)

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_err):
        return error("Proof upload must be smaller than 10 MB.", 413)

    def require_login(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user_id = session.get("user_id")
            g.user = db().execute("SELECT id,mail,name,category FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
            if g.user is None:
                return error("Please log in first.", 401)
            return fn(*args, **kwargs)
        return wrapper

    def remember_ref(ref):
        refs = list(session.get("anonymous_refs", []))
        if ref not in refs:
            refs.append(ref)
        # Bound cookie size; a user can always look up an older reference again.
        session["anonymous_refs"] = refs[-25:]

    def accessible(row, by_reference=False):
        if row is None:
            return False
        if row["reporting_mode"] == "identified":
            return row["owner_id"] == g.user["id"]
        return by_reference or row["ref_no"] in session.get("anonymous_refs", [])

    def get_row(ref, by_reference=False):
        ref = clean(ref, 40).upper()
        if not REF_PATTERN.fullmatch(ref):
            return None
        row = db().execute("SELECT * FROM complaints WHERE ref_no=?", (ref,)).fetchone()
        return row if accessible(row, by_reference) else None

    def row_event(row, kind, text, actor="System"):
        history = json.loads(row["history_json"])
        history.append({"kind": kind, "text": text, "actor": actor, "at": stamp()})
        return json.dumps(history)

    def maybe_escalate(row):
        if not row["escalated"] and not row["withdrawn"] and row["status"] == "Submitted":
            if datetime.fromisoformat(row["due_at"]) <= now():
                route = "Safeguarding office" if row["category"] in {"Harassment", "Ragging"} else "Independent grievance office"
                db().execute(
                    "UPDATE complaints SET escalated=1, route=?, history_json=? WHERE id=? AND status='Submitted' AND escalated=0",
                    (route, row_event(row, "escalation", "Review deadline passed; escalated for independent review."), row["id"])
                )
                db().commit()
                return db().execute("SELECT * FROM complaints WHERE id=?", (row["id"],)).fetchone()
        return row

    def public_ticket(row):
        ticket = {
            "id": row["ref_no"], "ref_no": row["ref_no"], "type": row["type"],
            "category": row["category"], "mode": row["reporting_mode"], "reporting_mode": row["reporting_mode"],
            "title": row["title"], "description": row["description"], "status": row["status"],
            "date": row["created_at"], "created_at": row["created_at"],
            "department": row["dept"], "year": row["year"], "proof": bool(row["proof_path"]),
            "priority": row["priority"], "route": row["route"], "dueAt": row["due_at"],
            "escalated": bool(row["escalated"]), "withdrawn": bool(row["withdrawn"]),
            "history": json.loads(row["history_json"]), "messages": json.loads(row["messages_json"]),
            "feedback": json.loads(row["feedback_json"]) if row["feedback_json"] else None,
        }
        if row["reporting_mode"] == "identified":
            ticket.update(name=row["name"], register=row["reg_no"], owner=g.user["mail"])
        return ticket

    def workspace():
        refs = session.get("anonymous_refs", [])
        rows = db().execute("SELECT * FROM complaints WHERE owner_id=? ORDER BY id", (g.user["id"],)).fetchall()
        if refs:
            placeholders = ",".join("?" for _ in refs)
            rows += db().execute(
                f"SELECT * FROM complaints WHERE reporting_mode='anonymous' AND ref_no IN ({placeholders})",
                tuple(refs)
            ).fetchall()
        return [public_ticket(maybe_escalate(r)) for r in rows]

    @app.get("/")
    def home():
        return send_from_directory(BASE / "web", "index.html")

    @app.get("/<path:filename>")
    def assets(filename):
        # Serve only known public frontend assets, never the upload directory/database.
        if filename not in {"index.html", "app.js", "style.css", "campus-story.mp4", "campus-story-poster.jpg"}:
            return error("Not found.", 404)
        return send_from_directory(BASE / "web", filename, conditional=True)

    @app.post("/api/signup")
    def signup():
        data = request.get_json(silent=True) or {}
        mail = clean(data.get("mail"), 160).lower()
        name = clean(data.get("name"), 80)
        category = clean(data.get("category"), 30).lower()
        password = data.get("password")
        if not MAIL_PATTERN.fullmatch(mail):
            return error("Use an institutional @ksrce.ac.in email address.")
        if not name or category not in ROLES or not isinstance(password, str) or not 8 <= len(password) <= 128:
            return error("Enter a name, category and password of 8–128 characters.")
        try:
            db().execute("INSERT INTO users(mail,name,category,password_hash) VALUES (?,?,?,?)",
                         (mail, name, category, generate_password_hash(password)))
            db().commit()
        except sqlite3.IntegrityError:
            return error("An account with this email already exists.", 409)
        return jsonify(message="Account created successfully. Please log in."), 201

    @app.post("/api/login")
    def login():
        data = request.get_json(silent=True) or {}
        mail, category, password = clean(data.get("mail"), 160).lower(), clean(data.get("category"), 30).lower(), data.get("password")
        row = db().execute("SELECT * FROM users WHERE mail=?", (mail,)).fetchone()
        if not row or row["category"] != category or not isinstance(password, str) or not 8 <= len(password) <= 128 or not check_password_hash(row["password_hash"], password):
            return error("Incorrect email, category or password.", 401)
        session.clear()
        session["user_id"] = row["id"]
        return jsonify(user={"name": row["name"], "email": row["mail"], "role": row["category"]})

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(message="Signed out.")

    @app.get("/api/workspace")
    @require_login
    def get_workspace():
        return jsonify(records=workspace(), queues=QUEUES)

    @app.get("/api/insights")
    @app.get("/api/insights/export")
    @require_login
    def get_insights():
        days = request.args.get("days", "all")
        complaint_type = request.args.get("type", "all")
        if days not in VALID_DAYS or complaint_type not in VALID_TYPES:
            return error("Choose a valid reporting period and complaint type.")
        report = build_insights(workspace(), days, complaint_type, now())
        if request.path.endswith("/export"):
            return Response(insights_csv(report), mimetype="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="hearmeout-insights.csv"'})
        return jsonify(report)

    @app.post("/api/complaints")
    @require_login
    def create_complaint():
        form = request.form
        kind, category = clean(form.get("type"), 30), clean(form.get("category"), 80)
        mode = clean(form.get("reporting_mode"), 30)
        if mode == "mail":
            mode = "identified"
        title, description = clean(form.get("title"), 120), clean(form.get("description"), 3000)
        if kind not in CATEGORIES or category not in CATEGORIES[kind] or mode not in {"identified", "anonymous"} or not title or not description:
            return error("Choose a valid complaint category, reporting preference, title and description.")
        sensitive = category in {"Harassment", "Ragging"}
        priority = clean(form.get("priority"), 20)
        priority = "Urgent" if sensitive else (priority if priority in PRIORITIES else "Medium")
        if mode == "anonymous":
            name = reg_no = owner_id = None
            dept, year = clean(form.get("dept"), 80), clean(form.get("year"), 30)
            if not dept or not year:
                return error("Department and year are required for anonymous complaints.")
        else:
            # Use account identity, not an arbitrary other person's name.
            name, reg_no, owner_id = g.user["name"], clean(form.get("reg_no"), 40), g.user["id"]
            dept = year = None
            if not reg_no:
                return error("Register number is required.")
        proof = request.files.get("proof")
        proof_path = None
        stored_file = None
        if mode == "anonymous" and not sensitive and not (proof and proof.filename):
            return error("Proof is required for anonymous reports outside sensitive categories.")
        if proof and proof.filename:
            extension = Path(proof.filename).suffix.lower()
            if extension not in ALLOWED_EXT:
                return error("Unsupported proof file type.")
            # Random server filename; never store the user's original filename.
            # Private uploads are not served by any public route.
            proof_path = secrets.token_hex(20) + extension
            stored_file = Path(app.config["UPLOAD_FOLDER"]) / proof_path
            proof.save(stored_file)
        route = route_for(kind, category)
        created_at = stamp()
        due_at = (now() + timedelta(hours=PRIORITIES[priority])).isoformat()
        history = json.dumps([{"kind":"submitted", "text":f"Complaint recorded for {route}.", "actor":"Reporter", "at":created_at}])
        try:
            while True:
                ref = "GRV-" + secrets.token_hex(8).upper()
                if db().execute("SELECT 1 FROM complaints WHERE ref_no=?", (ref,)).fetchone() is None:
                    break
            db().execute("""
                INSERT INTO complaints
                (ref_no,type,category,reporting_mode,title,description,name,reg_no,dept,year,proof_path,
                 status,created_at,owner_id,priority,route,due_at,history_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,'Submitted',?,?,?,?,?,?)
            """, (ref,kind,category,mode,title,description,name,reg_no,dept,year,proof_path,
                  created_at,owner_id,priority,route,due_at,history))
            db().commit()
        except Exception:
            if stored_file:
                stored_file.unlink(missing_ok=True)
            raise
        if mode == "anonymous":
            remember_ref(ref)
        row = get_row(ref)
        return jsonify(ref_no=ref, created=public_ticket(row), records=workspace(), queues=QUEUES), 201

    @app.get("/api/complaints/<ref_no>")
    @require_login
    def track(ref_no):
        row = get_row(ref_no, by_reference=True)
        if row is None:
            return error("Complaint not found.", 404)
        if row["reporting_mode"] == "anonymous":
            remember_ref(row["ref_no"])
        ticket = public_ticket(maybe_escalate(row))
        return jsonify(**ticket, complaint=ticket)

    @app.post("/api/tickets/action")
    @require_login
    def action():
        # Legacy UI management endpoints are simulation only, restricted to tickets
        # in this signed-in user's workspace (never a global staff inbox).
        body = request.get_json(silent=True) or {}
        row = get_row(body.get("id"))
        if row is None:
            return error("Complaint not found.", 404)
        row = maybe_escalate(row)
        if row["withdrawn"]:
            return error("Complaint has been withdrawn.")
        verb = body.get("action")
        changes = {}
        if verb == "delete":
            if row["status"] != "Submitted":
                return error("Acknowledged complaints can only be withdrawn.")
            db().execute("DELETE FROM complaints WHERE id=?", (row["id"],))
            db().commit()
            if row["proof_path"]:
                (Path(app.config["UPLOAD_FOLDER"]) / row["proof_path"]).unlink(missing_ok=True)
            return jsonify(records=workspace(), queues=QUEUES)
        if verb == "withdraw":
            changes = {"withdrawn": 1, "history_json": row_event(row, "withdrawal", "Reporter withdrew the concern.", "Reporter")}
        elif verb == "reopen":
            if row["status"] != "Resolved":
                return error("Only resolved reports can be reopened.")
            changes = {"status": "Under Review", "feedback_json": None, "history_json": row_event(row, "reopen", "Reporter requested a further review.", "Reporter")}
        elif verb == "feedback":
            rating = body.get("rating")
            if row["status"] != "Resolved" or not isinstance(rating, int) or isinstance(rating, bool) or not 1 <= rating <= 5:
                return error("A resolved report and a rating of 1–5 are required.")
            changes = {"feedback_json": json.dumps({"rating":rating,"comment":clean(body.get("comment"),1000),"at":stamp()}),
                       "history_json": row_event(row, "feedback", "Reporter submitted resolution feedback.", "Reporter")}
        elif verb == "message":
            text = clean(body.get("message"), 1200)
            actor = "Reviewer" if body.get("actor") == "Reviewer" else "Reporter"
            if not text or (actor == "Reviewer" and body.get("queue") != row["route"]):
                return error("Enter a message in the assigned queue.")
            messages = json.loads(row["messages_json"])
            messages.append({"actor":actor,"message":text,"at":stamp()})
            changes = {"messages_json": json.dumps(messages), "history_json": row_event(row, "message", f"{actor} sent a demo message.", actor)}
        elif verb in {"advance", "escalate"}:
            if body.get("queue") != row["route"] or row["status"] == "Resolved":
                return error("Only the assigned simulated queue may update this complaint.")
            if verb == "advance":
                note = clean(body.get("note"), 1200)
                if not note:
                    return error("Enter a review action note.")
                changes = {"status": STATUSES[STATUSES.index(row["status"]) + 1],
                           "history_json": row_event(row, "status", note, "Reviewer simulation")}
            else:
                route = "Safeguarding office" if row["category"] in {"Harassment", "Ragging"} else "Independent grievance office"
                changes = {"escalated":1, "route":route,
                           "history_json":row_event(row, "escalation", "Escalated for independent review.", "Reviewer simulation")}
        else:
            return error("Unknown action.")
        sql = ", ".join(f"{key}=?" for key in changes)
        db().execute(f"UPDATE complaints SET {sql} WHERE id=?", (*changes.values(), row["id"]))
        db().commit()
        return jsonify(records=workspace(), queues=QUEUES)

    return app

if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=False)
