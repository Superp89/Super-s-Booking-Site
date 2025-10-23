
from flask import Flask, render_template, request, redirect, url_for, flash, session, send_file, jsonify
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
from zoneinfo import ZoneInfo
import os, csv, io

TZ = ZoneInfo("America/Grand_Turk")
ADMIN_USER = os.getenv("ADMIN_USER", "superp")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "changeme")
STRIPE_PUBLIC_KEY = os.getenv("STRIPE_PUBLIC_KEY", "")
STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")
CURRENCY = os.getenv("CURRENCY", "usd")

stripe = None
if STRIPE_SECRET_KEY:
    try:
        import stripe as _stripe
        _stripe.api_key = STRIPE_SECRET_KEY
        stripe = _stripe
    except Exception:
        stripe = None

app = Flask(__name__, static_url_path="/static", static_folder="static", template_folder="templates")
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///booking.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db = SQLAlchemy(app)

class Booking(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(50), nullable=False)
    event_date = db.Column(db.Date, nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    location = db.Column(db.String(200), nullable=False)
    service = db.Column(db.String(100), nullable=False)
    audience_size = db.Column(db.Integer, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default="Pending")
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(TZ))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(TZ), onupdate=lambda: datetime.now(TZ))
    quoted_fee = db.Column(db.Integer, nullable=True)

    deposit_percentage = db.Column(db.Integer, default=20)
    deposit_paid = db.Column(db.Boolean, default=False)
    stripe_session_id = db.Column(db.String(120), nullable=True)

    def to_event_times(self):
        start_dt = datetime.combine(self.event_date, self.start_time).replace(tzinfo=TZ)
        end_dt = datetime.combine(self.event_date, self.end_time).replace(tzinfo=TZ)
        return start_dt, end_dt

    def deposit_amount_cents(self):
        if not self.quoted_fee:
            return None
        percentage = (self.deposit_percentage or 20) / 100.0
        amt = int(round(self.quoted_fee * percentage))
        if amt < 100:  # minimum $100
            amt = 100
        return amt * 100

def is_logged_in():
    return session.get("admin") is True

@app.context_processor
def inject_globals():
    return {"now": datetime.now(TZ), "tz": TZ, "STRIPE_PUBLIC_KEY": STRIPE_PUBLIC_KEY}

@app.get("/manifest.webmanifest")
def manifest():
    return app.response_class(
        response='''{
            "name": "Super-P Booking",
            "short_name": "Super-P",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0b0f14",
            "theme_color": "#f5b700",
            "icons": [
                {"src": "/static/pwa-192.png", "sizes":"192x192", "type":"image/png"},
                {"src": "/static/pwa-512.png", "sizes":"512x512", "type":"image/png"}
            ]
        }''',
        mimetype="application/manifest+json"
    )

@app.get("/service-worker.js")
def service_worker():
    js = '''self.addEventListener('install', e => { self.skipWaiting(); });
self.addEventListener('activate', e => { self.clients.claim(); });
const CACHE = 'superp-v1';
const ASSETS = ['/', '/static/style.css'];
self.addEventListener('fetch', event => {
  event.respondWith(
    caches.open(CACHE).then(cache =>
      cache.match(event.request).then(resp => resp || fetch(event.request).then(r => { 
        if (event.request.method === 'GET' && r.status===200) { cache.put(event.request, r.clone()); }
        return r;
      }))
    )
  );
});'''
    return app.response_class(js, mimetype="application/javascript")

@app.route("/")
def index():
    return render_template("booking_form.html")

@app.post("/submit")
def submit_booking():
    if request.form.get("company"):
        return redirect(url_for("index"))
    try:
        name = request.form["name"].strip()
        email = request.form["email"].strip()
        phone = request.form["phone"].strip()
        event_date = datetime.strptime(request.form["event_date"], "%Y-%m-%d").date()
        start_time = datetime.strptime(request.form["start_time"], "%H:%M").time()
        end_time = datetime.strptime(request.form["end_time"], "%H:%M").time()
        location = request.form["location"].strip()
        service = request.form["service"].strip()
        audience_size = int(request.form["audience_size"]) if request.form.get("audience_size") else None
        notes = request.form.get("notes", "").strip()
        quoted_fee = int(request.form["quoted_fee"]) if request.form.get("quoted_fee") else None

        if end_time <= start_time:
            flash("End time must be after start time.", "error")
            return redirect(url_for("index"))

        b = Booking(
            name=name, email=email, phone=phone, event_date=event_date,
            start_time=start_time, end_time=end_time, location=location,
            service=service, audience_size=audience_size, notes=notes,
            quoted_fee=quoted_fee
        )
        db.session.add(b)
        db.session.commit()
        return render_template("success.html", booking=b)
    except Exception as e:
        print("Error:", e)
        flash("There was a problem with your submission. Please check all fields.", "error")
        return redirect(url_for("index"))

@app.get("/admin/login")
def admin_login():
    return render_template("admin_login.html")

@app.post("/admin/login")
def admin_login_post():
    user = request.form.get("username", "")
    pw = request.form.get("password", "")
    if user == ADMIN_USER and pw == ADMIN_PASSWORD:
        session["admin"] = True
        return redirect(url_for("admin_dashboard"))
    flash("Invalid credentials", "error")
    return redirect(url_for("admin_login"))

@app.get("/admin/logout")
def admin_logout():
    session.clear()
    flash("Logged out.", "info")
    return redirect(url_for("admin_login"))

@app.get("/admin")
def admin_dashboard():
    if not is_logged_in():
        return redirect(url_for("admin_login"))
    status = request.args.get("status")
    q = Booking.query
    if status:
        q = q.filter_by(status=status)
    q = q.order_by(Booking.event_date.asc(), Booking.start_time.asc())
    bookings = q.all()
    return render_template("admin_dashboard.html", bookings=bookings, filter_status=status or "")

@app.get("/admin/booking/<int:booking_id>")
def admin_view_booking(booking_id):
    if not is_logged_in():
        return redirect(url_for("admin_login"))
    b = Booking.query.get_or_404(booking_id)
    return render_template("booking_detail.html", booking=b)

@app.post("/admin/booking/<int:booking_id>/update")
def admin_update_booking(booking_id):
    if not is_logged_in():
        return redirect(url_for("admin_login"))
    b = Booking.query.get_or_404(booking_id)
    b.status = request.form.get("status", b.status)
    fee = request.form.get("quoted_fee")
    b.quoted_fee = int(fee) if fee else b.quoted_fee
    perc = request.form.get("deposit_percentage")
    b.deposit_percentage = int(perc) if perc else b.deposit_percentage
    db.session.commit()
    flash("Booking updated.", "success")
    return redirect(url_for("admin_view_booking", booking_id=booking_id))

@app.post("/admin/booking/<int:booking_id>/paylink")
def create_paylink(booking_id):
    if not is_logged_in():
        return redirect(url_for("admin_login"))
    if not stripe:
        flash("Stripe keys not configured.", "error")
        return redirect(url_for("admin_view_booking", booking_id=booking_id))
    b = Booking.query.get_or_404(booking_id)
    cents = b.deposit_amount_cents()
    if not cents:
        flash("Set a quoted fee first before creating a deposit link.", "error")
        return redirect(url_for("admin_view_booking", booking_id=booking_id))
    session_obj = stripe.checkout.Session.create(
        mode="payment",
        payment_method_types=["card"],
        line_items=[{
            "quantity": 1,
            "price_data": {
                "currency": CURRENCY,
                "unit_amount": cents,
                "product_data": {
                    "name": f"Deposit for {b.service} — {b.event_date.strftime('%b %d, %Y')}",
                    "description": f"{b.location} | Client: {b.name}"
                },
            },
        }],
        client_reference_id=str(b.id),
        customer_email=b.email,
        success_url=url_for("payment_success", booking_id=b.id, _external=True),
        cancel_url=url_for("payment_cancel", booking_id=b.id, _external=True),
    )
    b.stripe_session_id = session_obj.id
    db.session.commit()
    flash("Payment link created. Send this to client: " + session_obj.url, "success")
    return redirect(url_for("admin_view_booking", booking_id=booking_id))

@app.get("/pay/<int:booking_id>")
def pay_now(booking_id):
    if not stripe:
        flash("Stripe keys not configured.", "error")
        return redirect(url_for("index"))
    b = Booking.query.get_or_404(booking_id)
    if b.stripe_session_id:
        try:
            session_obj = stripe.checkout.Session.retrieve(b.stripe_session_id)
            return redirect(session_obj.url, code=303)
        except Exception:
            pass
    return redirect(url_for('create_paylink', booking_id=booking_id))

@app.get("/payment/success/<int:booking_id>")
def payment_success(booking_id):
    b = Booking.query.get_or_404(booking_id)
    b.deposit_paid = True
    db.session.commit()
    return render_template("payment_success.html", booking=b)

@app.get("/payment/cancel/<int:booking_id>")
def payment_cancel(booking_id):
    b = Booking.query.get_or_404(booking_id)
    return render_template("payment_cancel.html", booking=b)

@app.get("/admin/export.csv")
def admin_export_csv():
    if not is_logged_in():
        return redirect(url_for("admin_login"))
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID","Name","Email","Phone","Event Date","Start","End","Location","Service","Audience","Status","Quoted Fee","Deposit %","Deposit Paid","Created At"])
    for b in Booking.query.order_by(Booking.created_at.desc()).all():
        cw.writerow([b.id,b.name,b.email,b.phone,b.event_date,b.start_time,b.end_time,b.location,b.service,b.audience_size,b.status,b.quoted_fee,b.deposit_percentage,b.deposit_paid,b.created_at])
    out = io.BytesIO(si.getvalue().encode("utf-8"))
    return send_file(out, mimetype="text/csv", as_attachment=True, download_name="superp_bookings.csv")

@app.get("/feed.ics")
def ics_feed():
    events = Booking.query.filter_by(status="Approved").all()
    lines = ["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//Super-P Booking//EN"]
    from datetime import datetime as dt
    for b in events:
        start_dt, end_dt = b.to_event_times()
        def fmt(x): return x.strftime("%Y%m%dT%H%M%S")
        lines += [
            "BEGIN:VEVENT",
            f"UID:booking-{b.id}@superp",
            f"DTSTAMP:{fmt(dt.now(TZ))}",
            f"DTSTART;TZID=America/Grand_Turk:{fmt(start_dt)}",
            f"DTEND;TZID=America/Grand_Turk:{fmt(end_dt)}",
            f"SUMMARY:Super-P — {b.service} ({b.name})",
            f"LOCATION:{b.location}",
            f"DESCRIPTION:Audience ~ {b.audience_size or 'N/A'} | Fee ~ ${b.quoted_fee or 'TBD'} | Notes: {b.notes or ''}",
            "END:VEVENT"
        ]
    lines.append("END:VCALENDAR")
    return app.response_class("\r\n".join(lines), mimetype="text/calendar")

@app.get("/health")
def health():
    return jsonify({"status":"ok"})

@app.cli.command("init-db")
def init_db():
    db.create_all()
    print("Database initialized.")

if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=True)
