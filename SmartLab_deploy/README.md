# SmartLab - Intelligent Computer Lab Management (working prototype)

Needs Python 3.10+.
    pip install flask segno          (segno only draws the QR images; the app runs without it)
    cd app
    python3 smartlab.py              (Windows: python smartlab.py)
Open http://127.0.0.1:5056

Fake accounts
    Student  student@smartlab.edu  / student123   (also student2@smartlab.edu / student123)
    Admin    admin@smartlab.edu    / admin123     (choose "Administrator" on the login page)

What works
    Student: floor map (date + hour), reserve a seat (max 2 per day, 7 days ahead, 08:00-18:00),
             My Reservations (check in from 15 min before the hour, check out, cancel),
             QR / desk-token check-in, report a fault, notifications.
    Admin:   usage dashboard (utilisation, peak hours, fault frequency), fault tracking
             (Open -> In repair -> Repaired; seat goes out of service and back), desk QR codes, audit log.

Run the automated checks (36 checks) with a fixed clock so check-in can be tested at any time of day:
    cd app
    SMARTLAB_RESET=1 SMARTLAB_FAKE_NOW="2026-11-27 10:05" python3 smartlab.py      (PowerShell: set the variables first)
    python3 ../tests/check.py        (needs: pip install requests)
Reset the data any time with SMARTLAB_RESET=1.
