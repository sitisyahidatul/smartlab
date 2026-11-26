"""SmartLab - Intelligent Computer Lab Management (working prototype).
Reserve. Check In. Work Smart.
Flask + SQLite. Run:  python3 smartlab.py   then open http://127.0.0.1:5056
"""
import os, sqlite3, secrets, io, datetime as dt
from flask import (Flask, request, session, redirect, render_template_string,
                   g, Response)
from werkzeug.security import generate_password_hash, check_password_hash

try:
    import segno
except Exception:  # QR image is optional; the token text is always shown
    segno = None

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("SMARTLAB_DB", os.path.join(BASE, "smartlab.db"))
OPEN_H, CLOSE_H = 8, 18            # slots 08:00 ... 17:00 (one hour each)
MAX_PER_DAY = 2                    # a student may hold 2 active seats per day
ADVANCE_DAYS = 7
CHECKIN_EARLY_MIN = 15

app = Flask(__name__)
app.secret_key = os.environ.get("SMARTLAB_SECRET", "dev-only-change-me")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
  pw_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('student','admin')));
CREATE TABLE IF NOT EXISTS workstations(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, token TEXT NOT NULL UNIQUE,
  row_no INTEGER NOT NULL, col_no INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK(status IN ('AVAILABLE','MAINTENANCE')));
CREATE TABLE IF NOT EXISTS reservations(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  ws_id INTEGER NOT NULL REFERENCES workstations(id),
  start_ts TEXT NOT NULL, end_ts TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN
    ('RESERVED','CHECKED_IN','COMPLETED','CANCELLED','NO_SHOW')),
  checked_in_at TEXT, checked_out_at TEXT, created_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_seat ON reservations(ws_id,start_ts)
  WHERE status IN ('RESERVED','CHECKED_IN');
CREATE TABLE IF NOT EXISTS faults(
  id INTEGER PRIMARY KEY, ws_id INTEGER NOT NULL REFERENCES workstations(id),
  user_id INTEGER NOT NULL REFERENCES users(id), description TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','IN_REPAIR','RESOLVED')),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  message TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, user_id INTEGER, action TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '');
"""


# ----------------------------------------------------------------- database
_FAKE = os.environ.get("SMARTLAB_FAKE_NOW")  # testing only, e.g. "2026-11-27 10:05"
_OFFSET = (dt.datetime.strptime(_FAKE, "%Y-%m-%d %H:%M") - dt.datetime.now()) if _FAKE else dt.timedelta(0)

def now():
    return (dt.datetime.now() + _OFFSET).replace(microsecond=0)

def ts(d):
    return d.strftime("%Y-%m-%d %H:%M")

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=10, isolation_level=None)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db

@app.teardown_appcontext
def close_db(_):
    c = g.pop("db", None)
    if c:
        c.close()

def audit(user_id, action, detail=""):
    db().execute("INSERT INTO audit_log(at,user_id,action,detail) VALUES(?,?,?,?)",
                 (ts(now()), user_id, action, detail))

def notify(user_id, msg):
    db().execute("INSERT INTO notifications(user_id,message,created_at) VALUES(?,?,?)",
                 (user_id, msg, ts(now())))

def init_db():
    if os.environ.get("SMARTLAB_RESET") and os.path.exists(DB):
        os.remove(DB)
    c = sqlite3.connect(DB)
    c.executescript(SCHEMA)
    if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        for n, e, p, r in [("Aina Student", "student@smartlab.edu", "student123", "student"),
                           ("Ben Student", "student2@smartlab.edu", "student123", "student"),
                           ("Lab Administrator", "admin@smartlab.edu", "admin123", "admin")]:
            c.execute("INSERT INTO users(name,email,pw_hash,role) VALUES(?,?,?,?)",
                      (n, e, generate_password_hash(p), r))
        for r in range(4):
            for col in range(6):
                code = f"WS-{'ABCD'[r]}{col + 1}"
                c.execute("INSERT INTO workstations(code,token,row_no,col_no,status) VALUES(?,?,?,?,?)",
                          (code, secrets.token_urlsafe(12), r, col,
                           "MAINTENANCE" if code == "WS-D6" else "AVAILABLE"))
        c.execute("INSERT INTO faults(ws_id,user_id,description,status,created_at,updated_at)"
                  " SELECT id,1,'Screen flickers and keyboard keys stick','IN_REPAIR',?,? "
                  "FROM workstations WHERE code='WS-D6'", (ts(now()), ts(now())))
    c.commit()
    c.close()


def expire_old():
    """Reservations that ended: unattended -> NO_SHOW, still checked in -> COMPLETED."""
    t = ts(now())
    d = db()
    d.execute("UPDATE reservations SET status='NO_SHOW' WHERE status='RESERVED' AND end_ts<=?", (t,))
    d.execute("UPDATE reservations SET status='COMPLETED',checked_out_at=end_ts "
              "WHERE status='CHECKED_IN' AND end_ts<=?", (t,))


# -------------------------------------------------------------- auth helpers
def cur_user():
    uid = session.get("uid")
    if not uid:
        return None
    return db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]

def csrf_ok():
    sent = request.form.get("csrf", "")
    return bool(sent) and secrets.compare_digest(sent, session.get("csrf", ""))

@app.before_request
def before():
    if request.endpoint != "static":
        expire_old()

# ---------------------------------------------------------------- templating
LAYOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ title }} - SmartLab</title><style>
:root{--bg:#0b1220;--card:#131c2e;--line:#243049;--tx:#e8eefc;--mut:#9fb0d0;--acc:#38bdf8;
--ok:#22c55e;--rs:#f59e0b;--ci:#3b82f6;--oos:#ef4444}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);
font:16px/1.5 system-ui,Segoe UI,Arial,sans-serif}
a{color:var(--acc)}header{background:#0e1628;border-bottom:1px solid var(--line)}
.bar{max-width:1050px;margin:auto;padding:12px 16px;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
.brand{font-weight:800;color:var(--tx);text-decoration:none;font-size:20px}.brand span{color:var(--acc)}
nav{display:flex;gap:6px;flex-wrap:wrap;margin-left:auto;align-items:center}
nav a,nav button{color:var(--tx);text-decoration:none;padding:7px 11px;border-radius:8px;background:none;
border:0;font:inherit;cursor:pointer}nav a:hover,nav button:hover{background:#1b2742}
#menu-toggle{display:none;margin-left:auto;border:1px solid var(--line);background:none;color:var(--tx);
padding:7px 12px;border-radius:8px;font:inherit}
main{max-width:1050px;margin:auto;padding:20px 16px 50px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin-bottom:16px}
h1{margin:.2em 0 .4em;font-size:28px}h2{font-size:20px;margin:0 0 10px}
.btn{display:inline-block;background:var(--acc);color:#04202e;border:0;border-radius:9px;padding:9px 15px;
font:inherit;font-weight:700;cursor:pointer;text-decoration:none}
.btn.sec{background:#1b2742;color:var(--tx)}.btn.red{background:var(--oos);color:#fff}.btn.sm{padding:5px 10px;font-size:14px}
input,select,textarea{width:100%;background:#0e1628;color:var(--tx);border:1px solid var(--line);
border-radius:9px;padding:10px;font:inherit}label{display:block;margin:10px 0 4px;color:var(--mut);font-size:14px}
.row{display:flex;gap:12px;flex-wrap:wrap}.row>*{flex:1;min-width:130px}
.msg{padding:10px 14px;border-radius:9px;margin-bottom:14px}.msg.ok{background:#12351f;border:1px solid #1f6b3a}
.msg.err{background:#3b1518;border:1px solid #8a2b32}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:9px 8px;border-bottom:1px solid var(--line);font-size:15px}
th{color:var(--mut);font-weight:600}.tag{padding:2px 9px;border-radius:99px;font-size:13px;font-weight:700;color:#04101a}
.s-RESERVED,.s-OPEN{background:var(--rs)}.s-CHECKED_IN,.s-IN_REPAIR{background:var(--ci);color:#fff}
.s-COMPLETED,.s-RESOLVED{background:var(--ok)}.s-CANCELLED,.s-NO_SHOW{background:#64748b;color:#fff}
.grid{display:grid;grid-template-columns:repeat(6,1fr);gap:10px}
.seat{border-radius:11px;padding:10px 4px;text-align:center;font-weight:700;border:2px solid transparent;
min-height:64px;display:flex;flex-direction:column;justify-content:center;gap:2px;font-size:15px}
.seat small{font-weight:500;font-size:11px}
.seat.av{background:#0f3a24;border-color:var(--ok);color:#d7ffe6;cursor:pointer;font:inherit;font-weight:700}
.seat.rs{background:#4a3410;border-color:var(--rs)}.seat.ci{background:#10305e;border-color:var(--ci)}
.seat.oos{background:#431518;border-color:var(--oos)}.seat.mine{outline:3px solid var(--acc)}
.legend{display:flex;gap:14px;flex-wrap:wrap;color:var(--mut);font-size:14px;margin:8px 0}
.dot{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:5px}
.hero{padding:46px 0 24px}.hero h1{font-size:44px}.hero p{color:var(--mut);max-width:620px}
.feat{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
.bar-row{display:flex;align-items:center;gap:8px;margin:4px 0}.bar-row i{display:block;height:14px;background:var(--acc);border-radius:4px}
.badge{background:var(--oos);color:#fff;border-radius:99px;padding:0 7px;font-size:12px;margin-left:3px}
footer{text-align:center;color:var(--mut);padding:20px;font-size:14px}
@media(max-width:600px){ #menu-toggle{display:block}nav{display:none;width:100%;flex-direction:column;align-items:stretch}
nav.open{display:flex}.grid{grid-template-columns:repeat(3,1fr)}.hero h1{font-size:32px}
th.hide-m,td.hide-m{display:none}}
</style></head><body>
<header><div class="bar"><a class="brand" href="/">Smart<span>Lab</span></a>
<button id="menu-toggle" type="button" aria-label="Menu" onclick="document.getElementById('nav').classList.toggle('open')">Menu</button>
<nav id="nav" aria-label="Main navigation">
{% if user %}
 {% if user.role=='student' %}<a href="/floor">Floor Map</a><a href="/my">My Reservations</a><a href="/fault">Report Fault</a>
 {% else %}<a href="/admin">Dashboard</a><a href="/admin/faults">Faults</a><a href="/admin/desks">Desk QR</a><a href="/admin/audit">Audit Log</a>{% endif %}
 <a href="/notifications">Notifications{% if unread %}<span class="badge">{{ unread }}</span>{% endif %}</a>
 <form method="post" action="/logout" style="margin:0"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Sign out ({{ user.name.split()[0] }})</button></form>
{% else %}<a href="/login">Sign In</a>{% endif %}
</nav></div></header>
<main>{% if flash %}<div class="msg {{ flash[0] }}" role="alert">{{ flash[1] }}</div>{% endif %}{{ body|safe }}</main>
<footer>&copy; 2026 SmartLab - Intelligent Computer Lab Management (prototype, fake data only)</footer>
</body></html>"""


def page(title, body, status=200, flash=None, **ctx):
    user = cur_user()
    html_body = render_template_string(body, user=user, csrf=csrf_token(), **ctx)
    unread = 0
    if user:
        unread = db().execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
                              (user["id"],)).fetchone()[0]
    out = render_template_string(LAYOUT, title=title, body=html_body, user=user,
                                 csrf=csrf_token(), flash=flash, unread=unread)
    return Response(out, status=status, mimetype="text/html")

def flash_next(kind, text):
    session["flash"] = [kind, text]

def take_flash():
    return session.pop("flash", None)

ERR_BODY = """<div class="card"><h1>{{ code }}</h1><p>{{ msg }}</p>
<p><a class="btn sec" href="/">Back to home</a></p></div>"""

def error_page(code, msg, status):
    return page(f"Error {status}", ERR_BODY, status=status, code=code, msg=msg)

@app.errorhandler(404)
def e404(_):
    return error_page("NOT_FOUND", "That page or item does not exist.", 404)

@app.errorhandler(405)
def e405(_):
    return error_page("METHOD_NOT_ALLOWED", "That action is not allowed here.", 405)

@app.errorhandler(500)
def e500(_):
    return error_page("SERVICE_UNAVAILABLE", "Something went wrong. Please try again.", 500)

def need_login(role=None):
    """Return an error/redirect response when access is not allowed, else None."""
    u = cur_user()
    if not u:
        flash_next("err", "Please sign in first.")
        return redirect("/login")
    if role and u["role"] != role:
        return error_page("FORBIDDEN", "You do not have permission to open this page.", 403)
    return None

def bad_csrf():
    return error_page("FORBIDDEN", "Your session form expired. Go back and try again.", 403)


# ------------------------------------------------------------------- pages
HOME = """
<section class="hero"><h1>Reserve. Check In. Work Smart.</h1>
<p>Real-time lab occupancy, QR check-in and fault reporting for university computer labs.</p>
<p><a class="btn" href="{{ '/floor' if user and user.role=='student' else '/admin' if user else '/login' }}">Get Started</a>
<a class="btn sec" href="#features">Explore Features</a></p></section>
<div class="card"><h2>Lab Floor Live View</h2>
<div class="legend"><span><i class="dot" style="background:var(--ok)"></i>Available</span>
<span><i class="dot" style="background:var(--rs)"></i>Reserved</span>
<span><i class="dot" style="background:var(--ci)"></i>Checked In</span>
<span><i class="dot" style="background:var(--oos)"></i>Out of Service</span></div>
<div class="grid" aria-label="Preview of the lab floor">{% for s in seats %}
<div class="seat {{ s.cls }}">{{ s.code }}<small>{{ s.label }}</small></div>{% endfor %}</div></div>
<h2 id="features">Features that keep the lab running</h2><div class="feat">
<div class="card"><h2>Interactive Floor Map</h2>Colour-coded workstation grid. See which seats are available, reserved, occupied or under maintenance.</div>
<div class="card"><h2>QR Check-In / Check-Out</h2>Scan the desk QR code to verify your identity and reservation in one step.</div>
<div class="card"><h2>Fault &amp; Maintenance</h2>Report hardware issues on the spot. Admins track, repair and return workstations to service.</div>
<div class="card"><h2>Usage Analytics</h2>Admin dashboard shows utilisation, peak hours and fault frequency.</div>
<div class="card"><h2>Smart Notifications</h2>Alerts for confirmations, check-in reminders and maintenance completions.</div>
<div class="card"><h2>Audit &amp; Compliance</h2>Every login, booking, check-in and fault report is logged.</div></div>
<div class="card" style="text-align:center"><h2>Ready to take your seat?</h2><a class="btn" href="/login">Sign In Now</a>
<p style="color:var(--mut)"><a href="/login?role=student">Student Login</a> &middot; <a href="/login?role=admin">Admin Login</a></p></div>
"""

def seat_state(ws, taken):
    r = taken.get(ws["id"])
    if ws["status"] == "MAINTENANCE":
        return "oos", "Out of Service"
    if r and r["status"] == "CHECKED_IN":
        return "ci", "Checked In"
    if r:
        return "rs", "Reserved"
    return "av", "Available"

def slot_map(start):
    rows = db().execute("SELECT * FROM reservations WHERE start_ts=? AND status IN ('RESERVED','CHECKED_IN')",
                        (ts(start),)).fetchall()
    return {r["ws_id"]: r for r in rows}

@app.route("/")
def home():
    n = now()
    start = n.replace(minute=0, second=0)
    taken = slot_map(start)
    seats = []
    for ws in db().execute("SELECT * FROM workstations ORDER BY row_no,col_no"):
        cls, label = seat_state(ws, taken)
        seats.append({"code": ws["code"], "cls": cls if cls != "av" else "av", "label": label})
    return page("Home", HOME, flash=take_flash(), seats=seats)


LOGIN = """<div class="card" style="max-width:460px;margin:auto"><h1>Sign In</h1>
<form method="post" action="/login" novalidate>
<input type="hidden" name="csrf" value="{{ csrf }}">
<label>Role</label><div class="row">
<label style="margin:0"><input type="radio" name="role" value="student" style="width:auto" {{ 'checked' if role!='admin' }}> Student</label>
<label style="margin:0"><input type="radio" name="role" value="admin" style="width:auto" {{ 'checked' if role=='admin' }}> Administrator</label></div>
<label for="email">Email Address</label><input id="email" name="email" type="email" autocomplete="username" value="{{ email }}">
<label for="password">Password</label><input id="password" name="password" type="password" autocomplete="current-password">
<p><button class="btn" type="submit">Sign In</button></p></form>
<p style="color:var(--mut);font-size:14px">Demo (fake data): student@smartlab.edu / student123 &middot; admin@smartlab.edu / admin123</p>
<a href="/">&larr; Back to homepage</a></div>"""

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return page("Sign In", LOGIN, flash=take_flash(), role=request.args.get("role", "student"), email="")
    if not csrf_ok():
        return bad_csrf()
    email = request.form.get("email", "").strip().lower()
    pw = request.form.get("password", "")
    role = request.form.get("role", "student")
    if not email or not pw:
        return page("Sign In", LOGIN, 400, ("err", "Enter your email address and password."), role=role, email=email)
    u = db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not u or not check_password_hash(u["pw_hash"], pw) or u["role"] != role:
        audit(None, "LOGIN_FAILED", email[:80])
        return page("Sign In", LOGIN, 401, ("err", "Invalid email, password or role."), role=role, email=email)
    session.clear()
    session["uid"] = u["id"]
    csrf_token()
    audit(u["id"], "LOGIN", u["role"])
    return redirect("/floor" if u["role"] == "student" else "/admin")

@app.route("/logout", methods=["POST"])
def logout():
    if not csrf_ok():
        return bad_csrf()
    u = cur_user()
    if u:
        audit(u["id"], "LOGOUT")
    session.clear()
    return redirect("/")


FLOOR = """<h1>Floor Map</h1>
<form method="get" action="/floor" class="card"><div class="row">
<div><label for="date">Date</label><select id="date" name="date">{% for d in dates %}
<option value="{{ d }}" {{ 'selected' if d==date }}>{{ d }}</option>{% endfor %}</select></div>
<div><label for="hour">Time slot</label><select id="hour" name="hour">{% for h in hours %}
<option value="{{ h }}" {{ 'selected' if h==hour }}>{{ '%02d:00'|format(h) }} - {{ '%02d:00'|format(h+1) }}</option>{% endfor %}</select></div>
<div style="align-self:end"><button class="btn" type="submit">Show seats</button></div></div></form>
<div class="card"><h2>{{ date }}, {{ '%02d:00'|format(hour) }} - {{ '%02d:00'|format(hour+1) }}</h2>
<div class="legend"><span><i class="dot" style="background:var(--ok)"></i>Available (tap to reserve)</span>
<span><i class="dot" style="background:var(--rs)"></i>Reserved</span><span><i class="dot" style="background:var(--ci)"></i>Checked In</span>
<span><i class="dot" style="background:var(--oos)"></i>Out of Service</span></div>
<div class="grid" id="floor-grid">{% for s in seats %}
{% if s.cls=='av' and not past %}<form method="post" action="/reserve" style="margin:0" onsubmit="return confirm('Reserve {{ s.code }} for {{ date }} {{ '%02d:00'|format(hour) }}?')">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="ws_id" value="{{ s.id }}">
<input type="hidden" name="date" value="{{ date }}"><input type="hidden" name="hour" value="{{ hour }}">
<button class="seat av" style="width:100%" data-seat="{{ s.code }}">{{ s.code }}<small>Available</small></button></form>
{% else %}<div class="seat {{ s.cls }} {{ 'mine' if s.mine }}" data-seat="{{ s.code }}">{{ s.code }}<small>{{ 'Yours' if s.mine else s.label }}</small></div>{% endif %}
{% endfor %}</div></div>"""

def valid_slot(date_s, hour_s):
    """Return (start_datetime, None) or (None, reason)."""
    try:
        d = dt.datetime.strptime(date_s, "%Y-%m-%d")
        h = int(hour_s)
    except (TypeError, ValueError):
        return None, "That date or time is not valid."
    if not (OPEN_H <= h < CLOSE_H):
        return None, f"The lab is open {OPEN_H:02d}:00 to {CLOSE_H:02d}:00 only."
    start = d.replace(hour=h)
    n = now()
    if start + dt.timedelta(hours=1) <= n:
        return None, "That time slot has already finished."
    if start.date() > (n + dt.timedelta(days=ADVANCE_DAYS)).date():
        return None, f"You can only book up to {ADVANCE_DAYS} days ahead."
    return start, None

@app.route("/floor")
def floor():
    r = need_login("student")
    if r:
        return r
    n = now()
    dates = [(n + dt.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(ADVANCE_DAYS + 1)]
    date_s = request.args.get("date", dates[0])
    default_h = min(max(n.hour, OPEN_H), CLOSE_H - 1) if date_s == dates[0] else OPEN_H
    hour_s = request.args.get("hour", str(default_h))
    start, why = valid_slot(date_s, hour_s)
    if why:
        return error_page("INVALID_SLOT", why, 400)
    taken = slot_map(start)
    uid = cur_user()["id"]
    seats = []
    for ws in db().execute("SELECT * FROM workstations ORDER BY row_no,col_no"):
        cls, label = seat_state(ws, taken)
        seats.append({"id": ws["id"], "code": ws["code"], "cls": cls, "label": label,
                      "mine": bool(taken.get(ws["id"]) and taken[ws["id"]]["user_id"] == uid)})
    return page("Floor Map", FLOOR, flash=take_flash(), dates=dates, date=date_s, hour=start.hour,
                hours=range(OPEN_H, CLOSE_H), seats=seats, past=False)


@app.route("/reserve", methods=["POST"])
def reserve():
    r = need_login("student")
    if r:
        return r
    if not csrf_ok():
        return bad_csrf()
    u = cur_user()
    date_s, hour_s = request.form.get("date"), request.form.get("hour")
    back = f"/floor?date={date_s}&hour={hour_s}"
    start, why = valid_slot(date_s, hour_s)
    if why:
        return error_page("INVALID_SLOT", why, 400)
    try:
        ws = db().execute("SELECT * FROM workstations WHERE id=?", (int(request.form.get("ws_id", "")),)).fetchone()
    except ValueError:
        ws = None
    if not ws:
        return error_page("NOT_FOUND", "That workstation does not exist.", 404)
    if ws["status"] != "AVAILABLE":
        flash_next("err", f"{ws['code']} is out of service and cannot be reserved.")
        return redirect(back)
    d = db()
    day = start.strftime("%Y-%m-%d")
    active_day = d.execute("SELECT COUNT(*) FROM reservations WHERE user_id=? AND status IN ('RESERVED','CHECKED_IN') "
                           "AND substr(start_ts,1,10)=?", (u["id"], day)).fetchone()[0]
    if active_day >= MAX_PER_DAY:
        flash_next("err", f"Limit reached: you can hold at most {MAX_PER_DAY} active reservations per day.")
        return redirect(back)
    if d.execute("SELECT 1 FROM reservations WHERE user_id=? AND start_ts=? AND status IN ('RESERVED','CHECKED_IN')",
                 (u["id"], ts(start))).fetchone():
        flash_next("err", "You already have a seat in that time slot.")
        return redirect(back)
    try:
        d.execute("BEGIN IMMEDIATE")
        d.execute("INSERT INTO reservations(user_id,ws_id,start_ts,end_ts,status,created_at) VALUES(?,?,?,?,?,?)",
                  (u["id"], ws["id"], ts(start), ts(start + dt.timedelta(hours=1)), "RESERVED", ts(now())))
        audit(u["id"], "RESERVE", f"{ws['code']} {ts(start)}")
        notify(u["id"], f"Reservation confirmed: {ws['code']} on {ts(start)}. Check in from 15 minutes before.")
        d.execute("COMMIT")
    except sqlite3.IntegrityError:
        d.execute("ROLLBACK")
        flash_next("err", "SLOT_TAKEN: someone has just reserved that seat. Please choose another seat.")
        return redirect(back)
    flash_next("ok", f"Reserved {ws['code']} for {ts(start)}.")
    return redirect("/my")


MY = """<h1>My Reservations</h1><div class="card">
{% if rows %}<table id="my-table"><thead><tr><th>Seat</th><th>Start</th><th class="hide-m">End</th><th>Status</th><th>Action</th></tr></thead><tbody>
{% for r in rows %}<tr><td>{{ r.code }}</td><td>{{ r.start_ts }}</td><td class="hide-m">{{ r.end_ts[11:] }}</td>
<td><span class="tag s-{{ r.status }}">{{ r.status.replace('_',' ') }}</span></td><td>
{% if r.status=='RESERVED' %}
<form method="post" action="/reservations/{{ r.id }}/checkin" style="display:inline"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn sm">Check in</button></form>
<form method="post" action="/reservations/{{ r.id }}/cancel" style="display:inline" onsubmit="return confirm('Cancel this reservation?')"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn sm red">Cancel</button></form>
{% elif r.status=='CHECKED_IN' %}
<form method="post" action="/reservations/{{ r.id }}/checkout" style="display:inline"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn sm">Check out</button></form>
{% else %}-{% endif %}</td></tr>{% endfor %}</tbody></table>
{% else %}<p>You have no reservations yet. <a href="/floor">Open the floor map</a> to reserve a seat.</p>{% endif %}</div>
<div class="card"><h2>Check in with a desk code</h2><p style="color:var(--mut)">Scanning the QR code on a desk opens this automatically. You can also type the desk token printed under the QR code.</p>
<form method="post" action="/scan" class="row"><input type="hidden" name="csrf" value="{{ csrf }}">
<div><label for="token">Desk token</label><input id="token" name="token" maxlength="40"></div>
<div style="align-self:end"><button class="btn">Check in</button></div></form></div>"""

@app.route("/my")
def my():
    r = need_login("student")
    if r:
        return r
    rows = db().execute("SELECT r.*,w.code FROM reservations r JOIN workstations w ON w.id=r.ws_id "
                        "WHERE r.user_id=? ORDER BY r.start_ts DESC", (cur_user()["id"],)).fetchall()
    return page("My Reservations", MY, flash=take_flash(), rows=rows)

def own_reservation(rid):
    u = cur_user()
    row = db().execute("SELECT r.*,w.code FROM reservations r JOIN workstations w ON w.id=r.ws_id WHERE r.id=?",
                       (rid,)).fetchone()
    if not row:
        return None, error_page("NOT_FOUND", "That reservation does not exist.", 404)
    if row["user_id"] != u["id"]:
        audit(u["id"], "ACCESS_DENIED", f"reservation {rid}")
        return None, error_page("FORBIDDEN", "You do not have permission to change that reservation.", 403)
    return row, None

@app.route("/reservations/<int:rid>/cancel", methods=["POST"])
def cancel(rid):
    r = need_login("student")
    if r:
        return r
    if not csrf_ok():
        return bad_csrf()
    row, err = own_reservation(rid)
    if err:
        return err
    if row["status"] != "RESERVED":
        return error_page("INVALID_STATE", f"A {row['status'].lower().replace('_',' ')} reservation cannot be cancelled.", 409)
    u = cur_user()
    db().execute("UPDATE reservations SET status='CANCELLED' WHERE id=?", (rid,))
    audit(u["id"], "CANCEL", f"{row['code']} {row['start_ts']}")
    notify(u["id"], f"Reservation cancelled: {row['code']} on {row['start_ts']}.")
    flash_next("ok", "Reservation cancelled.")
    return redirect("/my")

def do_checkin(row):
    n = now()
    start = dt.datetime.strptime(row["start_ts"], "%Y-%m-%d %H:%M")
    end = dt.datetime.strptime(row["end_ts"], "%Y-%m-%d %H:%M")
    u = cur_user()
    if row["status"] != "RESERVED":
        return error_page("INVALID_STATE", "This reservation cannot be checked in.", 409)
    if n < start - dt.timedelta(minutes=CHECKIN_EARLY_MIN):
        flash_next("err", f"Too early: check-in opens at {ts(start - dt.timedelta(minutes=CHECKIN_EARLY_MIN))[11:]}.")
        return redirect("/my")
    if n >= end:
        flash_next("err", "Too late: that time slot has finished.")
        return redirect("/my")
    ws = db().execute("SELECT status FROM workstations WHERE id=?", (row["ws_id"],)).fetchone()
    if ws["status"] != "AVAILABLE":
        flash_next("err", "That workstation is out of service.")
        return redirect("/my")
    db().execute("UPDATE reservations SET status='CHECKED_IN',checked_in_at=? WHERE id=?", (ts(n), row["id"]))
    audit(u["id"], "CHECK_IN", f"{row['code']} {row['start_ts']}")
    notify(u["id"], f"Checked in at {row['code']}. Remember to check out when you leave.")
    flash_next("ok", f"Checked in at {row['code']}.")
    return redirect("/my")

@app.route("/reservations/<int:rid>/checkin", methods=["POST"])
def checkin(rid):
    r = need_login("student")
    if r:
        return r
    if not csrf_ok():
        return bad_csrf()
    row, err = own_reservation(rid)
    return err or do_checkin(row)

@app.route("/reservations/<int:rid>/checkout", methods=["POST"])
def checkout(rid):
    r = need_login("student")
    if r:
        return r
    if not csrf_ok():
        return bad_csrf()
    row, err = own_reservation(rid)
    if err:
        return err
    if row["status"] != "CHECKED_IN":
        return error_page("INVALID_STATE", "Only a checked-in reservation can be checked out.", 409)
    u = cur_user()
    db().execute("UPDATE reservations SET status='COMPLETED',checked_out_at=? WHERE id=?", (ts(now()), rid))
    audit(u["id"], "CHECK_OUT", f"{row['code']} {row['start_ts']}")
    flash_next("ok", "Checked out. Thank you!")
    return redirect("/my")

def checkin_by_token(token):
    u = cur_user()
    ws = db().execute("SELECT * FROM workstations WHERE token=?", (token,)).fetchone()
    if not ws:
        return error_page("NOT_FOUND", "That desk code is not recognised.", 404)
    n = now()
    row = db().execute(
        "SELECT r.*,w.code FROM reservations r JOIN workstations w ON w.id=r.ws_id "
        "WHERE r.user_id=? AND r.ws_id=? AND r.status='RESERVED' AND r.end_ts>? ORDER BY r.start_ts LIMIT 1",
        (u["id"], ws["id"], ts(n))).fetchone()
    if not row:
        audit(u["id"], "CHECK_IN_REFUSED", f"{ws['code']} no reservation")
        flash_next("err", f"You have no active reservation for {ws['code']}.")
        return redirect("/my")
    return do_checkin(row)

@app.route("/scan/<token>")
def scan_get(token):
    r = need_login("student")
    return r or checkin_by_token(token)

@app.route("/scan", methods=["POST"])
def scan_post():
    r = need_login("student")
    if r:
        return r
    if not csrf_ok():
        return bad_csrf()
    token = request.form.get("token", "").strip()
    if not token:
        flash_next("err", "Enter the desk token first.")
        return redirect("/my")
    return checkin_by_token(token)


FAULT = """<h1>Report a Fault</h1><div class="card">
<form method="post" action="/fault" novalidate><input type="hidden" name="csrf" value="{{ csrf }}">
<label for="ws_id">Workstation</label><select id="ws_id" name="ws_id">{% for w in wss %}<option value="{{ w.id }}">{{ w.code }}</option>{% endfor %}</select>
<label for="description">What is wrong? (max 300 characters)</label><textarea id="description" name="description" rows="4" maxlength="300"></textarea>
<p><button class="btn">Submit report</button></p></form></div>
<div class="card"><h2>My reports</h2>{% if mine %}<table><thead><tr><th>Seat</th><th>Problem</th><th>Status</th></tr></thead><tbody>
{% for f in mine %}<tr><td>{{ f.code }}</td><td>{{ f.description }}</td><td><span class="tag s-{{ f.status }}">{{ f.status.replace('_',' ') }}</span></td></tr>{% endfor %}</tbody></table>
{% else %}<p>No reports yet.</p>{% endif %}</div>"""

def fault_page(flash=None, status=200):
    u = cur_user()
    wss = db().execute("SELECT id,code FROM workstations ORDER BY row_no,col_no").fetchall()
    mine = db().execute("SELECT f.*,w.code FROM faults f JOIN workstations w ON w.id=f.ws_id WHERE f.user_id=? "
                        "ORDER BY f.id DESC", (u["id"],)).fetchall()
    return page("Report Fault", FAULT, status=status, flash=flash or take_flash(), wss=wss, mine=mine)

@app.route("/fault", methods=["GET", "POST"])
def fault():
    r = need_login("student")
    if r:
        return r
    if request.method == "GET":
        return fault_page()
    if not csrf_ok():
        return bad_csrf()
    u = cur_user()
    desc = request.form.get("description", "").strip()
    if not desc:
        return fault_page(("err", "Please describe the problem."), 400)
    if len(desc) > 300:
        return fault_page(("err", "The description is too long (maximum 300 characters)."), 400)
    try:
        ws = db().execute("SELECT * FROM workstations WHERE id=?", (int(request.form.get("ws_id", "")),)).fetchone()
    except ValueError:
        ws = None
    if not ws:
        return error_page("NOT_FOUND", "That workstation does not exist.", 404)
    d = db()
    d.execute("INSERT INTO faults(ws_id,user_id,description,created_at,updated_at) VALUES(?,?,?,?,?)",
              (ws["id"], u["id"], desc, ts(now()), ts(now())))
    audit(u["id"], "FAULT_REPORTED", ws["code"])
    for a in d.execute("SELECT id FROM users WHERE role='admin'").fetchall():
        notify(a["id"], f"New fault report for {ws['code']}.")
    flash_next("ok", "Fault report sent to the lab admin.")
    return redirect("/fault")


NOTES = """<h1>Notifications</h1><div class="card">{% if rows %}<table><tbody>{% for n in rows %}
<tr><td>{{ n.message }}</td><td style="color:var(--mut);white-space:nowrap">{{ n.created_at }}</td></tr>{% endfor %}</tbody></table>
{% else %}<p>No notifications.</p>{% endif %}</div>"""

@app.route("/notifications")
def notifications():
    r = need_login()
    if r:
        return r
    u = cur_user()
    rows = db().execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],)).fetchall()
    db().execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (u["id"],))
    return page("Notifications", NOTES, rows=rows, unread_shown=True)


# --------------------------------------------------------------------- admin
DASH = """<h1>Usage Dashboard</h1><div class="feat">
<div class="card"><h2>{{ total }}</h2>Reservations (all time)</div>
<div class="card"><h2>{{ used }}</h2>Attended (checked in or completed)</div>
<div class="card"><h2>{{ noshow }}</h2>No-shows</div>
<div class="card"><h2>{{ util }}%</h2>Utilisation today ({{ today_used }} of {{ capacity }} seat-hours)</div>
<div class="card"><h2>{{ open_faults }}</h2>Open or in-repair faults</div></div>
<div class="card"><h2>Peak hours (all reservations)</h2>{% for h,c,w in peak %}
<div class="bar-row"><span style="width:60px">{{ '%02d:00'|format(h) }}</span><i style="width:{{ w }}%"></i><span>{{ c }}</span></div>{% endfor %}</div>
<div class="card"><h2>Fault frequency by workstation</h2>{% if fl %}{% for code,c,w in fl %}
<div class="bar-row"><span style="width:60px">{{ code }}</span><i style="width:{{ w }}%"></i><span>{{ c }}</span></div>{% endfor %}{% else %}<p>No faults yet.</p>{% endif %}</div>"""

@app.route("/admin")
def admin():
    r = need_login("admin")
    if r:
        return r
    d = db()
    q = lambda s, *a: d.execute(s, a).fetchone()[0]
    total = q("SELECT COUNT(*) FROM reservations")
    used = q("SELECT COUNT(*) FROM reservations WHERE status IN ('CHECKED_IN','COMPLETED')")
    noshow = q("SELECT COUNT(*) FROM reservations WHERE status='NO_SHOW'")
    today = now().strftime("%Y-%m-%d")
    cap_ws = q("SELECT COUNT(*) FROM workstations WHERE status='AVAILABLE'")
    capacity = cap_ws * (CLOSE_H - OPEN_H)
    today_used = q("SELECT COUNT(*) FROM reservations WHERE substr(start_ts,1,10)=? AND status IN ('RESERVED','CHECKED_IN','COMPLETED')", today)
    util = round(100 * today_used / capacity, 1) if capacity else 0
    open_faults = q("SELECT COUNT(*) FROM faults WHERE status!='RESOLVED'")
    hrs = {int(r[0]): r[1] for r in d.execute("SELECT substr(start_ts,12,2),COUNT(*) FROM reservations "
                                             "WHERE status!='CANCELLED' GROUP BY 1")}
    mx = max(hrs.values(), default=1)
    peak = [(h, hrs.get(h, 0), round(100 * hrs.get(h, 0) / mx)) for h in range(OPEN_H, CLOSE_H)]
    fr = d.execute("SELECT w.code,COUNT(*) c FROM faults f JOIN workstations w ON w.id=f.ws_id GROUP BY w.code ORDER BY c DESC").fetchall()
    fm = max([x["c"] for x in fr], default=1)
    fl = [(x["code"], x["c"], round(100 * x["c"] / fm)) for x in fr]
    return page("Dashboard", DASH, total=total, used=used, noshow=noshow, util=util, today_used=today_used,
                capacity=capacity, open_faults=open_faults, peak=peak, fl=fl, flash=take_flash())


AFAULTS = """<h1>Fault &amp; Maintenance</h1><div class="card"><table id="fault-table"><thead><tr><th>Seat</th><th class="hide-m">Reported by</th><th>Problem</th><th>Status</th><th>Action</th></tr></thead><tbody>
{% for f in rows %}<tr><td>{{ f.code }}</td><td class="hide-m">{{ f.name }}</td><td>{{ f.description }}</td>
<td><span class="tag s-{{ f.status }}">{{ f.status.replace('_',' ') }}</span></td><td>
{% if f.status=='OPEN' %}<form method="post" action="/admin/faults/{{ f.id }}/status"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="to" value="IN_REPAIR"><button class="btn sm">Start repair</button></form>
{% elif f.status=='IN_REPAIR' %}<form method="post" action="/admin/faults/{{ f.id }}/status"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="to" value="RESOLVED"><button class="btn sm">Mark repaired</button></form>
{% else %}-{% endif %}</td></tr>{% else %}<tr><td colspan="5">No fault reports.</td></tr>{% endfor %}</tbody></table></div>"""

@app.route("/admin/faults")
def admin_faults():
    r = need_login("admin")
    if r:
        return r
    rows = db().execute("SELECT f.*,w.code,u.name FROM faults f JOIN workstations w ON w.id=f.ws_id "
                        "JOIN users u ON u.id=f.user_id ORDER BY (f.status='RESOLVED'),f.id DESC").fetchall()
    return page("Faults", AFAULTS, rows=rows, flash=take_flash())

@app.route("/admin/faults/<int:fid>/status", methods=["POST"])
def fault_status(fid):
    r = need_login("admin")
    if r:
        return r
    if not csrf_ok():
        return bad_csrf()
    d = db()
    f = d.execute("SELECT f.*,w.code FROM faults f JOIN workstations w ON w.id=f.ws_id WHERE f.id=?", (fid,)).fetchone()
    if not f:
        return error_page("NOT_FOUND", "That fault report does not exist.", 404)
    to = request.form.get("to")
    allowed = {"OPEN": {"IN_REPAIR"}, "IN_REPAIR": {"RESOLVED"}}
    if to not in allowed.get(f["status"], set()):
        return error_page("INVALID_STATE", "That status change is not allowed.", 409)
    a = cur_user()
    d.execute("UPDATE faults SET status=?,updated_at=? WHERE id=?", (to, ts(now()), fid))
    if to == "IN_REPAIR":
        d.execute("UPDATE workstations SET status='MAINTENANCE' WHERE id=?", (f["ws_id"],))
        for res in d.execute("SELECT * FROM reservations WHERE ws_id=? AND status='RESERVED' AND start_ts>?",
                             (f["ws_id"], ts(now()))).fetchall():
            d.execute("UPDATE reservations SET status='CANCELLED' WHERE id=?", (res["id"],))
            notify(res["user_id"], f"Your reservation for {f['code']} on {res['start_ts']} was cancelled because the workstation is under repair.")
        notify(f["user_id"], f"{f['code']} is now being repaired.")
    else:
        if d.execute("SELECT COUNT(*) FROM faults WHERE ws_id=? AND status!='RESOLVED' AND id!=?", (f["ws_id"], fid)).fetchone()[0] == 0:
            d.execute("UPDATE workstations SET status='AVAILABLE' WHERE id=?", (f["ws_id"],))
        notify(f["user_id"], f"Maintenance completed: {f['code']} is back in service.")
    audit(a["id"], "FAULT_" + to, f["code"])
    flash_next("ok", f"Fault for {f['code']} is now {to.replace('_', ' ').lower()}.")
    return redirect("/admin/faults")


AUDIT = """<h1>Audit Log</h1><div class="card"><table id="audit-table"><thead><tr><th>Time</th><th>User</th><th>Action</th><th class="hide-m">Detail</th></tr></thead><tbody>
{% for a in rows %}<tr><td style="white-space:nowrap">{{ a.at }}</td><td>{{ a.name or '-' }}</td><td>{{ a.action }}</td><td class="hide-m">{{ a.detail }}</td></tr>{% endfor %}</tbody></table>
<p style="color:var(--mut)">Showing the latest 200 entries. The log can only be read here, never edited.</p></div>"""

@app.route("/admin/audit")
def admin_audit():
    r = need_login("admin")
    if r:
        return r
    rows = db().execute("SELECT a.*,u.name FROM audit_log a LEFT JOIN users u ON u.id=a.user_id ORDER BY a.id DESC LIMIT 200").fetchall()
    return page("Audit Log", AUDIT, rows=rows)


DESKS = """<h1>Desk QR Codes</h1><p style="color:var(--mut)">Print these and stick one on each desk. Scanning opens the check-in page for the signed-in student.</p>
<div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(150px,1fr))">{% for w in wss %}
<div class="card" style="text-align:center"><b>{{ w.code }}</b><br>{% if qr %}<img alt="QR code for {{ w.code }}" src="/admin/qr/{{ w.id }}.svg" width="120" height="120">{% endif %}
<br><small style="color:var(--mut);word-break:break-all">{{ w.token }}</small></div>{% endfor %}</div>"""

@app.route("/admin/desks")
def admin_desks():
    r = need_login("admin")
    if r:
        return r
    wss = db().execute("SELECT * FROM workstations ORDER BY row_no,col_no").fetchall()
    return page("Desk QR", DESKS, wss=wss, qr=segno is not None)

@app.route("/admin/qr/<int:wid>.svg")
def admin_qr(wid):
    r = need_login("admin")
    if r:
        return r
    ws = db().execute("SELECT * FROM workstations WHERE id=?", (wid,)).fetchone()
    if not ws or segno is None:
        return error_page("NOT_FOUND", "No QR code available.", 404)
    buf = io.BytesIO()
    segno.make(request.host_url.rstrip("/") + "/scan/" + ws["token"], error="m").save(buf, kind="svg", scale=4, border=2)
    return Response(buf.getvalue(), mimetype="image/svg+xml")


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5056")), debug=False, threaded=True)
