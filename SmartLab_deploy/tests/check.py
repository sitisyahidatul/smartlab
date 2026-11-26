"""Automated checks for the SmartLab prototype (app must run with SMARTLAB_RESET=1 SMARTLAB_FAKE_NOW='2026-11-27 10:05')."""
import requests, re, sqlite3, threading, sys, os
B = os.environ.get("BASE", "http://127.0.0.1:5056"); DB = os.environ.get("DB", "/home/claude/a3/app/smartlab.db")
D = "2026-11-27"
res = []
def tok(r): return re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
def msg(r): return " ".join(re.findall(r'class="msg[^>]*>([^<]+)', r.text)) or " ".join(re.findall(r'<h1>([^<]+)</h1>\s*<p>([^<]+)', r.text)[0]) if re.search(r'<h1>[A-Z_]+</h1>', r.text) else " ".join(re.findall(r'class="msg[^>]*>([^<]+)', r.text))
def login(email, pw, role="student"):
    s = requests.Session(); r = s.post(B+"/login", data=dict(csrf=tok(s.get(B+"/login")), role=role, email=email, password=pw)); return s, r
def post(s, path, **d):
    r = s.get(B+"/floor") if "csrf" not in d else None
    if "csrf" not in d: d["csrf"] = tok(r)
    return s.post(B+path, data=d)
def rec(i, name, expected, actual, ok): res.append((i, name, expected, actual, "PASS" if ok else "FAIL")); print(("PASS" if ok else "FAIL"), i, name, "->", actual)
def seat(code): return sqlite3.connect(DB).execute("select id from workstations where code=?", (code,)).fetchone()[0]
def rows(sql, *a): return sqlite3.connect(DB).execute(sql, a).fetchall()

# TC01 login valid / invalid / empty / wrong role
s, r = login("student@smartlab.edu", "student123"); rec("TC01", "Student login", "Floor map opens", r.url.split("/")[-1], r.url.endswith("/floor"))
_, r = login("student@smartlab.edu", "wrong"); rec("TC02", "Wrong password", "401 + error, no login", f"{r.status_code} {msg(r)}", r.status_code == 401 and "Invalid" in r.text)
_, r = login("", ""); rec("TC03", "Empty login form", "400 + message", f"{r.status_code} {msg(r)}", r.status_code == 400 and "Enter your email" in r.text)
_, r = login("student@smartlab.edu", "student123", "admin"); rec("TC04", "Student account on Administrator role", "Refused", str(r.status_code), r.status_code == 401)
# TC05 reserve + DB row
r = post(s, "/reserve", ws_id=seat("WS-B2"), date=D, hour=11); ok = "Reserved WS-B2" in r.text
db = rows("select status from reservations where ws_id=? and start_ts=?", seat("WS-B2"), D+" 11:00"); au = rows("select 1 from audit_log where action='RESERVE'")
rec("TC05", "Reserve a free seat", "Saved as RESERVED + audit row", f"{db} audit={len(au)}", ok and db == [("RESERVED",)] and len(au) == 1)
# TC06 double booking by another student
s2, _ = login("student2@smartlab.edu", "student123"); r = post(s2, "/reserve", ws_id=seat("WS-B2"), date=D, hour=11)
rec("TC06", "Reserve a seat already taken", "Refused SLOT_TAKEN", msg(r)[:50], "SLOT_TAKEN" in r.text or "already" in r.text.lower())
# TC07 concurrency
ses = []
for i in range(10): ses.append(login("student2@smartlab.edu", "student123")[0])
out = []
def go(x):
    t = tok(x.get(B+"/floor")); out.append(x.post(B+"/reserve", data=dict(csrf=t, ws_id=seat("WS-C3"), date=D, hour=14), allow_redirects=True).text)
th = [threading.Thread(target=go, args=(x,)) for x in ses]; [t.start() for t in th]; [t.join() for t in th]
n = rows("select count(*) from reservations where ws_id=? and start_ts=? and status in('RESERVED','CHECKED_IN')", seat("WS-C3"), D+" 14:00")[0][0]
# student2 has the per-day limit 2 so only 2 sessions of the SAME user can succeed; use distinct seat check: exactly 1 active row for the seat
rec("TC07", "10 parallel requests for one seat", "Exactly 1 active reservation", f"active rows={n}", n == 1)
# TC08 out of service seat
r = post(s, "/reserve", ws_id=seat("WS-D6"), date=D, hour=12); rec("TC08", "Reserve out-of-service seat", "Refused", msg(r)[:50], "out of service" in r.text)
# TC09 per-day limit (student: has B2 11:00; add 12:00 then third)
post(s, "/reserve", ws_id=seat("WS-A4"), date=D, hour=12); r = post(s, "/reserve", ws_id=seat("WS-A5"), date=D, hour=13)
rec("TC09", "Third booking on one day", "Refused (limit 2)", msg(r)[:60], "Limit reached" in r.text)
# TC10 past / invalid slot
r = post(s, "/reserve", ws_id=seat("WS-A1"), date=D, hour=8); rec("TC10", "Book a finished slot (08:00 at 10:05)", "400 INVALID_SLOT", str(r.status_code), r.status_code == 400 and "INVALID_SLOT" in r.text)
r = s.get(B+"/floor?date=abc&hour=x"); rec("TC11", "Floor map with bad date", "400 not 500", str(r.status_code), r.status_code == 400)
# TC12 check-in too early, then valid, then out
rid = rows("select id from reservations where ws_id=? and start_ts=?", seat("WS-B2"), D+" 11:00")[0][0]
r = post(s, f"/reservations/{rid}/checkin"); rec("TC12", "Check in 55 min early", "Refused: too early", msg(r)[:40], "Too early" in r.text)
post(s, "/reserve", ws_id=seat("WS-A2"), date=D, hour=10) if False else None
# TC13 cancel by owner / by other user / twice
r = post(s2, f"/reservations/{rid}/cancel"); rec("TC13", "Other student cancels my reservation", "403 FORBIDDEN", str(r.status_code), r.status_code == 403)
r = post(s, f"/reservations/{rid}/cancel"); ok1 = "cancelled" in r.text.lower()
r = post(s, f"/reservations/{rid}/cancel"); rec("TC14", "Owner cancels, then cancels again", "1st ok, 2nd 409", f"{ok1}/{r.status_code}", ok1 and r.status_code == 409)
# TC15 QR check-in (current slot 10:00)
s3, _ = login("aina@none", "x") if False else (None, None)
sa, _ = login("student@smartlab.edu", "student123")
post(sa, "/reserve", ws_id=seat("WS-A3"), date=D, hour=10)
tk = rows("select token from workstations where code='WS-A3'")[0][0]
r = sa.get(B+"/scan/"+tk); rec("TC15", "QR scan of the reserved desk", "Checked in", msg(r)[:40], "Checked in at WS-A3" in r.text)
r = sa.get(B+"/scan/not-a-real-token"); rec("TC16", "Scan an unknown QR", "404", str(r.status_code), r.status_code == 404)
rid3 = rows("select id from reservations where ws_id=? and start_ts=?", seat("WS-A3"), D+" 10:00")[0][0]
r = post(sa, f"/reservations/{rid3}/checkout"); rec("TC17", "Check out", "COMPLETED", rows("select status from reservations where id=?", rid3)[0][0], rows("select status from reservations where id=?", rid3)[0][0] == "COMPLETED")
# TC18 fault flow
r = post(sa, "/fault", ws_id=seat("WS-C1"), description=""); rec("TC18", "Fault report with empty description", "400", str(r.status_code), r.status_code == 400)
r = post(sa, "/fault", ws_id=seat("WS-C1"), description="Mouse not working"); rec("TC19", "Valid fault report", "Saved OPEN", str(rows("select status from faults where description='Mouse not working'")), "sent to the lab admin" in r.text)
adm, r = login("admin@smartlab.edu", "admin123", "admin"); rec("TC20", "Admin login", "Dashboard", "Usage Dashboard" in r.text and "ok" or "no", "Usage Dashboard" in r.text)
post(sa, "/reserve", ws_id=seat("WS-C1"), date="2026-11-28", hour=9)
fid = rows("select id from faults where description='Mouse not working'")[0][0]
adm.get(B+"/admin/faults"); r = post(adm, f"/admin/faults/{fid}/status", csrf=tok(adm.get(B+"/admin/faults")), to="IN_REPAIR")
st = rows("select status from workstations where code='WS-C1'")[0][0]; cx = rows("select status from reservations where ws_id=? and start_ts=?", seat("WS-C1"), "2026-11-28 09:00")[0][0]
rec("TC21", "Start repair", "Seat MAINTENANCE + future booking cancelled", f"{st}/{cx}", st == "MAINTENANCE" and cx == "CANCELLED")
r = adm.post(B+f"/admin/faults/{fid}/status", data=dict(csrf=tok(adm.get(B+"/admin/faults")), to="RESOLVED"))
rec("TC22", "Mark repaired", "Seat AVAILABLE again + reporter notified", rows("select status from workstations where code='WS-C1'")[0][0], rows("select status from workstations where code='WS-C1'")[0][0] == "AVAILABLE" and bool(rows("select 1 from notifications where message like 'Maintenance completed%'")))
r = adm.post(B+f"/admin/faults/{fid}/status", data=dict(csrf=tok(adm.get(B+"/admin/faults")), to="IN_REPAIR")); rec("TC23", "Illegal fault status jump", "409", str(r.status_code), r.status_code == 409)
# Security
for path in ("/admin", "/admin/audit", "/admin/faults", "/admin/desks"):
    r = sa.get(B+path); rec("SEC-AC"+path, "Student opens "+path, "403", str(r.status_code), r.status_code == 403)
r = requests.get(B+"/my", allow_redirects=False); rec("SEC-AUTH", "Open /my without login", "Redirect to login", f"{r.status_code} {r.headers.get('Location')}", r.status_code == 302 and "/login" in r.headers.get("Location", ""))
r = requests.post(B+"/reserve", data=dict(ws_id=1, date=D, hour=15), allow_redirects=False); rec("SEC-CSRF0", "POST /reserve without session", "Not saved", str(r.status_code), r.status_code in (302, 403))
r = sa.post(B+"/reserve", data=dict(ws_id=1, date=D, hour=15)); rec("SEC-CSRF", "POST /reserve without CSRF token", "403", str(r.status_code), r.status_code == 403)
_, r = login("' OR '1'='1' --", "x"); rec("SEC-SQLI", "SQL text in email field", "No login", str(r.status_code), r.status_code in (400, 401))
_, r = login("student@smartlab.edu' --", "x"); rec("SEC-SQLI2", "Quote-dash in email", "No login", str(r.status_code), r.status_code in (400, 401))
post(sa, "/fault", ws_id=seat("WS-C2"), description="<script>alert(1)</script>")
page = adm.get(B+"/admin/faults").text; rec("SEC-XSS", "Script text in fault description", "Shown as text, not run", "escaped" if "&lt;script&gt;" in page and "<script>alert(1)" not in page else "RAW", "&lt;script&gt;" in page and "<script>alert(1)" not in page)
r = sa.get(B+"/reservations/1/cancel"); rec("SEC-METHOD", "GET on a cancel URL", "405", str(r.status_code), r.status_code == 405)
dup = rows("select count(*) from (select ws_id,start_ts from reservations where status in('RESERVED','CHECKED_IN') group by 1,2 having count(*)>1)")[0][0]; rec("DB-DUP", "Duplicate active seat-slots in DB", "0", str(dup), dup == 0)
ph = rows("select count(*) from users where pw_hash like 'scrypt:%' or pw_hash like 'pbkdf2:%'")[0][0]; rec("DB-HASH", "Passwords stored hashed", "3 of 3", f"{ph} of 3", ph == 3)
print("\n%d/%d passed" % (sum(1 for x in res if x[4] == "PASS"), len(res)))
import json; json.dump(res, open(os.path.join(os.path.dirname(__file__), "results.json"), "w"), indent=1)
