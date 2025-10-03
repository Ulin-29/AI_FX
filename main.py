import os
import shutil
import time
import random
import re
import uuid
import smtplib
import requests
import urllib.parse
import json
import asyncio
from datetime import datetime, timedelta
from io import BytesIO
from typing import List
from user_agents import parse
from openpyxl import Workbook
from dotenv import load_dotenv

from email_utils import send_notification_email, send_register_email, send_password_changed_email, send_email_otp
from models import init_db, SessionLocal, User, Dokumen

from fastapi import FastAPI, Request, Form, Depends, UploadFile, File, HTTPException, Body
from sqlalchemy import func
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from werkzeug.utils import secure_filename
from sqlalchemy.orm import Session
from passlib.context import CryptContext
from captcha.image import ImageCaptcha


load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Konfigurasi direktori upload
UPLOAD_DIR_FOTO = os.path.join(BASE_DIR, "dashboard/assets/uploads")
UPLOAD_DIR_DOKUMEN = os.path.join(BASE_DIR, "dashboard/assets/dokumen")
TEMP_UPLOADS_DIR = os.path.join(BASE_DIR, "dashboard/assets/temp_uploads")
os.makedirs(UPLOAD_DIR_FOTO, exist_ok=True)
os.makedirs(UPLOAD_DIR_DOKUMEN, exist_ok=True)
os.makedirs(TEMP_UPLOADS_DIR, exist_ok=True)

# Setup FastAPI
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
app = FastAPI()
app.add_middleware(SessionMiddleware, secret_key="rahasia123")
app.mount("/assets", StaticFiles(directory="dashboard/assets"), name="assets")
templates = Jinja2Templates(directory="dashboard/templates")

init_db()

# Buat admin default awalan
def create_admin():
    db = SessionLocal()
    if not db.query(User).filter(User.email == "admin@mail.com").first():
        user = User(email="admin@mail.com", password=pwd_context.hash("admin123"))
        db.add(user)
        db.commit()
    db.close()

create_admin()

# Dependency untuk DB session
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# Ambil user dari session
def get_current_user(request: Request, db: Session = Depends(get_db)):
    email = request.session.get("user_email")
    if not email:
        return None
    return db.query(User).filter(User.email == email).first()

def secure_filename_simple(filename: str) -> str:
    import re
    base = os.path.basename(filename)
    base = re.sub(r'[^A-Za-z0-9._-]', '_', base)
    return base

# attempt to import werkzeug's secure_filename, else use fallback
try:
    from werkzeug.utils import secure_filename as _wf
    def secure_filename(filename): return _wf(filename)
except Exception:
    secure_filename = secure_filename_simple
        
# ================== Update lokasi dari browser ==================
@app.post("/update-location")
async def update_location(request: Request, data: dict = Body(...)):
    lat = data.get("latitude")
    lon = data.get("longitude")
    if lat and lon:
        request.session["latitude"] = lat
        request.session["longitude"] = lon
    return {"status": "ok"}

# ======================== ROUTE LOGIN ========================
@app.get("/", response_class=HTMLResponse)
def login_form(request: Request):
    message = request.session.pop("message", "")
    request.session.pop("captcha_error", None)
    request.session.pop("email_error", None)
    request.session.pop("password_error", None)

    captcha_text = ''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=5))
    request.session["captcha"] = captcha_text

    return templates.TemplateResponse("login.html", {
        "request": request,
        "message": message,
        "captcha_text": captcha_text,
        "captcha_error": "",
        "email_error": "",
        "password_error": "",
        "email": ""
    })

@app.get("/captcha.png")
def get_captcha(request: Request):
    # Selalu buat captcha baru setiap request
    captcha_text = ''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=5))
    request.session["captcha"] = captcha_text

    image = ImageCaptcha()
    data = image.generate(captcha_text)
    return StreamingResponse(data, media_type="image/png")

@app.post("/login", response_class=HTMLResponse)
async def login_post(
    request: Request,
    identifier: str = Form(...),
    password: str = Form(...),
    captcha_input: str = Form(...),
    db: Session = Depends(get_db)
):
    
    identifier = identifier.strip().lower()
    
    # Default error
    email_error = ""
    password_error = ""
    captcha_error = ""

    # Ambil captcha di session
    captcha_session = request.session.get("captcha", "")
    captcha_input_clean = captcha_input.strip().upper()

    # Validasi captcha
    if captcha_input_clean != captcha_session:
        captcha_error = "Kode CAPTCHA salah. Coba lagi."

    user = None
    # Validasi email/phone
    if "@" in identifier:
        user = db.query(User).filter(func.lower(User.email) == identifier).first()
        if not user:
            email_error = "Email tidak ditemukan."
    elif identifier.isdigit():
        user = db.query(User).filter(User.phone == identifier).first()
        if not user:
            email_error = "Nomor HP tidak ditemukan."
    else:
        email_error = "Format email atau nomor HP tidak valid."

    # Validasi password (hanya kalau user ditemukan)
    if user and not pwd_context.verify(password, user.password):
        password_error = "Password salah."

    # Jika ada error, tampilkan semua
    if email_error or password_error or captcha_error:
        new_captcha_text = ''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=5))
        request.session["captcha"] = new_captcha_text
        return templates.TemplateResponse("login.html", {
            "request": request,
            "email": identifier,
            "email_error": email_error,
            "password_error": password_error,
            "captcha_error": captcha_error,
            "captcha_text": new_captcha_text
        })

    # ===== LOGIN BERHASIL =====
    request.session["user_id"] = user.id
    request.session["user_email"] = user.email
    request.session["username"] = user.username
    request.session["photo"] = user.photo


    # Device info
    ua_string = request.headers.get("user-agent")
    user_agent = parse(ua_string)
    device_name = f"{user_agent.os.family} - {user_agent.browser.family}"

    # IP & lokasi
    ip_address = request.client.host
    lat = request.session.get("latitude")
    lon = request.session.get("longitude")
    lokasi = "Lokasi tidak diketahui"
    koordinat = ""

    if lat and lon: 
        koordinat = f"{lat},{lon}"
        try:
            url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lon}&zoom=16&addressdetails=1"
            res = requests.get(url, headers={"User-Agent": "LoginApp"}).json()
            address = res.get("address", {})
            city = address.get("city") or ""
            state = address.get("state") or ""
            country = address.get("country") or ""
            lokasi = ", ".join(filter(None, [city, state, country]))
        except:
            lokasi = "Lokasi tidak diketahui"
    else:
        if ip_address.startswith(("127.", "192.168.", "10.")):
            lokasi = "Jakarta, DKI Jakarta, Indonesia"
            koordinat = "-6.2088,106.8456"
        else:
            try:
                res = requests.get(f"https://ipinfo.io/{ip_address}/json").json()
                city = res.get("city", "")
                region = res.get("region", "")
                country = res.get("country", "")
                lokasi = ", ".join(filter(None, [city, region, country])) or "Lokasi tidak diketahui"
                koordinat = res.get("loc", "")
            except:
                lokasi = "Lokasi tidak diketahui"
                koordinat = ""

    # Waktu login (Bahasa Indonesia)
    waktu_login = datetime.now().strftime("%A, %d %B %Y, %H:%M:%S")
    
    # Kirim email notifikasi login
    send_notification_email(
        to_email=user.email,
        subject="Notifikasi Login Berhasil",
        title=f"Halo {user.username},",
        message="Akun kamu baru saja berhasil login melalui perangkat berikut:",
        device_name=device_name,
        waktu_login=waktu_login,
        lokasi=lokasi,
        ip_address=ip_address,
        koordinat=koordinat
    )

    return RedirectResponse("/dashboard", status_code=303)

# ======================== REGISTER ========================
@app.get("/register", response_class=HTMLResponse)
def register_form(request: Request):
    return templates.TemplateResponse("register.html", {"request": request})

@app.post("/register", response_class=HTMLResponse)
def register_user(request: Request, email: str = Form(...), phone_number: str = Form(...), username: str = Form(...), password: str = Form(...), confirm_password: str = Form(...)):

    email = email.strip().lower()
    phone_number = phone_number.strip()

    # Validasi domain email
    if not email.endswith("@gmail.com"):
        return templates.TemplateResponse("register.html", {"request": request, "message": "Email harus menggunakan domain @gmail.com"})

    # Validasi password
    if len(password) < 6:
        return templates.TemplateResponse("register.html", {"request": request, "message": "Password harus minimal 6 karakter"})
    if password != confirm_password:
        return templates.TemplateResponse("register.html", {"request": request, "message": "Konfirmasi password tidak cocok"})

    # Validasi username kapital
    if not username[0].isupper():
        return templates.TemplateResponse("register.html", {"request": request, "message": "Huruf pertama username harus kapital"})

    db = SessionLocal()
    existing_user = db.query(User).filter((User.email == email) | (User.phone == phone_number) | (User.username == username)).first()
    if existing_user:
        db.close()
        return templates.TemplateResponse("register.html", {"request": request, "message": "Email, username, atau nomor HP sudah terdaftar"})

    hashed_pw = pwd_context.hash(password)
    new_user = User(email=email, phone=phone_number, username=username, password=hashed_pw)
    db.add(new_user)
    db.commit()
    
    send_register_email(email, username)
    
    db.close()
    
    request.session["message"] = "Akun berhasil dibuat. Silakan login."
    return RedirectResponse("/", status_code=302)

# ======================== FORGOT PASSWORD & OTP ========================
@app.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_form(request: Request):
    return templates.TemplateResponse("forgotpw.html", {"request": request})

@app.post("/forgot-password")
async def process_forgot_password_email(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    
    email = email.strip().lower()   
    
    user = db.query(User).filter(User.email == email).first()
    if not user:
        # kembalikan template yang sama dengan pesan error (frontend tidak perlu diubah)
        return templates.TemplateResponse("forgotpw.html", {"request": request, "error": "Email tidak ditemukan"})

    # generate OTP dan expiry
    otp_code = str(random.randint(100000, 999999))
    expiry = datetime.utcnow() + timedelta(minutes=5)

    # simpan di DB
    user.otp_code = otp_code
    user.otp_expiry = expiry
    db.commit()

    # kirim OTP ke email user (ambil dari DB user.email)
    send_email_otp(user.email, otp_code)

    # simpan user id ke session agar bisa diverifikasi di halaman verify
    request.session["otp_user_id"] = user.id

    return RedirectResponse(url="/verify-otp", status_code=302)


@app.get("/verify-otp", response_class=HTMLResponse)
async def show_verify_otp(request: Request):
    return templates.TemplateResponse("verifyotp.html", {"request": request})

@app.post("/verify-otp")
async def process_verify_otp(request: Request, otp_code: str = Form(...), db: Session = Depends(get_db)):
    user_id = request.session.get("otp_user_id")
    if not user_id:
        return RedirectResponse(url="/forgot-password", status_code=302)

    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.otp_code:
        return templates.TemplateResponse("verifyotp.html", {"request": request, "error": "Kode OTP tidak ditemukan. Silakan minta ulang."})

    # cek expiry
    if user.otp_expiry and datetime.utcnow() > user.otp_expiry:
        # hapus OTP di DB
        user.otp_code = None
        user.otp_expiry = None
        db.commit()
        return templates.TemplateResponse("verifyotp.html", {"request": request, "error": "Kode OTP sudah kadaluarsa. Silakan minta kode baru."})

    if otp_code.strip() != user.otp_code:
        return templates.TemplateResponse("verifyotp.html", {"request": request, "error": "Kode OTP salah. Silakan coba lagi."})

    # OTP valid: tandai verified dan bersihkan OTP di DB
    request.session["otp_verified"] = True
    request.session["user_id_for_reset"] = user.id

    user.otp_code = None
    user.otp_expiry = None
    db.commit()

    return RedirectResponse(url="/reset-password", status_code=302)

@app.get("/resend-otp")
async def resend_otp(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("otp_user_id")
    if not user_id:
        # Kalau tidak ada user di session, balik ke halaman lupa password
        return RedirectResponse("/forgot-password", status_code=302)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return RedirectResponse("/forgot-password", status_code=302)

    # Generate kode OTP baru
    otp_code = str(random.randint(100000, 999999))
    expiry = datetime.utcnow() + timedelta(minutes=5)

    # Update di database
    user.otp_code = otp_code
    user.otp_expiry = expiry
    db.commit()

    # Kirim email OTP baru
    send_email_otp(user.email, otp_code)

    # Redirect ke halaman verifikasi OTP
    return RedirectResponse("/verify-otp", status_code=302)

# ======================== RESET PASSWORD ========================
@app.get("/reset-password", response_class=HTMLResponse)
async def show_reset_password(request: Request):
    if not (request.session.get("otp_verified") or request.session.get("password_verified")):
        return RedirectResponse("/forgot-password", status_code=302)
    return templates.TemplateResponse("resetpw.html", {"request": request})

@app.post("/reset-password")
async def process_reset_password(request: Request, new_password: str = Form(...), confirm_password: str = Form(...), db: Session = Depends(get_db)):
    if not request.session.get("otp_verified") and not request.session.get("password_verified"):
        return RedirectResponse(url="/forgot-password", status_code=302)
    
    if len(new_password) < 6:
        return templates.TemplateResponse("resetpw.html", {"request": request, "message": "Password harus minimal 6 karakter."})

    if new_password != confirm_password:
        return templates.TemplateResponse("resetpw.html", {"request": request, "message": "Password konfirmasi tidak cocok."})

    user_id = request.session.get("user_id_for_reset") or request.session.get("user_id")
    if not user_id:
        return RedirectResponse(url="/forgot-password", status_code=302)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return RedirectResponse(url="/forgot-password", status_code=302)

    # update password 
    from passlib.context import CryptContext
    pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
    user.password = pwd_context.hash(new_password)
    db.commit()
    
    send_password_changed_email(user.email, user.username)

    # clear session terkait
    request.session.pop("otp_verified", None)
    request.session.pop("user_id_for_reset", None)

    return templates.TemplateResponse("resetpw.html", {"request": request, "success_message": "Password berhasil diubah!"})

# ======================== DASHBOARD ========================
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/", status_code=302)

    dokumen_list = []
    return templates.TemplateResponse("home.html", {
        "request": request,
        "user": user,
        "dokumen_list": dokumen_list,
        "now": datetime.now()
    })

# ======================== UPLOAD & VERIFIKASI ========================
@app.get("/verifikasi", response_class=HTMLResponse)
def verifikasi_page(request: Request, user: User = Depends(get_current_user)):
    if not user:
        return RedirectResponse(url="/", status_code=302)
    return templates.TemplateResponse("verifikasi.html", {"request": request, "user": user})

@app.post("/upload-dokumen")
async def upload_dokumen(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    if not user:
        return RedirectResponse(url="/", status_code=302)

    # ✅ Validasi file upload
    if not file or not file.filename:
        return templates.TemplateResponse(
            "verifikasi.html",
            {"request": request, "user": user, "error": "File tidak ditemukan."}
        )

    ext = os.path.splitext(file.filename)[1].lower()
    if ext != ".pdf":
        return templates.TemplateResponse(
            "verifikasi.html",
            {"request": request, "user": user, "error": "Hanya file PDF yang didukung."}
        )

    # ✅ Buat nama unik
    filename = f"{uuid.uuid4().hex}{ext}"
    save_path = os.path.join(UPLOAD_DIR_DOKUMEN, filename)

    try:
        with open(save_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        print(f"❌ Gagal menyimpan file: {e}")
        return templates.TemplateResponse(
            "verifikasi.html",
            {"request": request, "user": user, "error": f"Gagal menyimpan file: {e}"}
        )

    # ✅ Jalankan verifikasi AI
    try:
        hasil_status, detail_hasil, ringkasan, skor = verifikasi_dokumen_fuzzy(save_path)
        status_dokumen = "DITERIMA" if skor >= 70 else "DITOLAK"

        # Simpan ke DB
        dokumen_baru = Dokumen(
            nama_dokumen=filename,
            status=status_dokumen,
            skor=int(skor),
            user_id=user.id
        )
        db.add(dokumen_baru)
        db.commit()
        db.refresh(dokumen_baru)

        context = {
            "request": request,
            "user": user,
            "dokumen_terverifikasi": {
                "nama_dokumen": dokumen_baru.nama_dokumen,
                "status": dokumen_baru.status
            },
            "hasil_verifikasi": {"skor": skor, "ringkasan": ringkasan},
            "detail_hasil": detail_hasil
        }

        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            return templates.TemplateResponse("verifikasi.html", context)
        else:
            return JSONResponse(content=context)

    except Exception as e:
        import traceback
        print("❌ Error saat verifikasi AI:\n", traceback.format_exc())
        return templates.TemplateResponse(
            "verifikasi.html",
            {"request": request, "user": user, "error": f"Gagal memproses dokumen: {str(e)}"}
        )

# ======================== STREAMING ========================
@app.post("/verify-stream")
async def verify_document_stream_endpoint(doc_type: str = Form(...), file: UploadFile = File(...)):
    # Gunakan nama file yang unik untuk menghindari konflik
    unique_filename = f"{uuid.uuid4()}_{file.filename}"
    temp_pdf_path = os.path.join(TEMP_UPLOADS_DIR, unique_filename)

    with open(temp_pdf_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    async def event_generator():
        try:
            # Panggil generator dari logika AI Anda
            gen = process_verification_stream(temp_pdf_path, doc_type)
            for update in gen:
                yield f"data: {json.dumps(update)}\n\n"
                await asyncio.sleep(0.02)
        finally:
            # Selalu hapus file sementara setelah selesai
            if os.path.exists(temp_pdf_path):
                os.remove(temp_pdf_path)
    
    return StreamingResponse(event_generator(), media_type="text/event-stream")

# ======================== DOWNLOAD ========================
@app.post("/download-excel")
async def download_excel(results: List[dict] = Body(...)):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Laporan Verifikasi"

    headers = ["NO", "ITEM YANG DI PERIKSA", "STATUS OK", "STATUS NOK", "KETERANGAN"]
    sheet.append(headers)
    sheet.column_dimensions['B'].width = 50
    sheet.column_dimensions['C'].width = 15
    sheet.column_dimensions['D'].width = 15
    sheet.column_dimensions['E'].width = 25

    for index, item in enumerate(results):
        no = index + 1
        item_name = item.get("item", "") # Sesuaikan dengan key 'item' dari hasil verifikasi
        status = item.get("status", "Tidak Lolos")
        keterangan = item.get("keterangan", "")
        
        ok_tick = "✔" if status == "Lolos" else ""
        nok_tick = "✔" if status != "Lolos" else ""
        
        sheet.append([no, item_name, ok_tick, nok_tick, keterangan])

    buffer = BytesIO()
    workbook.save(buffer)
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=laporan_verifikasi.xlsx"}
    )
    
# ======================== RIWAYAT ========================
@app.get("/riwayat", response_class=HTMLResponse)
def riwayat_page(request: Request, user: User = Depends(get_current_user)):
    if not user:
        return RedirectResponse(url="/", status_code=302)
    return templates.TemplateResponse("riwayat.html", {"request": request, "user": user})

# ======================== PROFILE ========================
@app.get("/profile")
def profile_page(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/login", status_code=302)
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return RedirectResponse("/login", status_code=302)
    return templates.TemplateResponse("profile.html", {
        "request": request,
        "user": user,
        "username": user.username,
        "email": user.email,
        "phone": user.phone
    })

@app.get("/edit-profile", response_class=HTMLResponse)
def edit_profile_page(request: Request, db: Session = Depends(get_db)):
    email = request.session.get("user_email")
    if not email:
        return RedirectResponse(url="/", status_code=302)
    user = db.query(User).filter(User.email == email).first()
    return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user})

@app.post("/update-profile", response_class=HTMLResponse)
async def update_profile(request: Request, username: str = Form(...), email: str = Form(...), photo: UploadFile = File(None)):
    
    email = email.strip().lower()
    
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/login", status_code=302)

    db = SessionLocal()
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        db.close()
        return RedirectResponse("/login", status_code=302)

    if not username[0].isupper():
        db.close()
        return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": "Huruf pertama username harus kapital"})

    if db.query(User).filter(User.username == username, User.id != user_id).first():
        db.close()
        return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": "Username sudah digunakan oleh pengguna lain."})
    if db.query(User).filter(User.email == email, User.id != user_id).first():
        db.close()
        return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": "Email sudah digunakan oleh pengguna lain."})

    user.username = username
    user.email = email
    user.name = username  # Update nama sesuai username

    if photo and photo.filename:
        allowed_ext = ['.jpg', '.jpeg', '.png', '.gif']
        ext = os.path.splitext(photo.filename)[1].lower()
        if ext not in allowed_ext:
            db.close()
            return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": "Format file tidak didukung."})
        content = await photo.read()
        if len(content) > 5 * 1024 * 1024:
            db.close()
            return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": "Ukuran file terlalu besar."})
        if user.photo and user.photo != "default.png":
            old_path = os.path.join(UPLOAD_DIR_FOTO, user.photo)
            if os.path.exists(old_path):
                try:
                    os.remove(old_path)
                except Exception as e:
                    db.close()
                    return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": f"Gagal menghapus foto lama: {str(e)}"})
        new_filename = f"user_{user.id}_{int(time.time())}{ext}"
        save_path = os.path.join(UPLOAD_DIR_FOTO, new_filename)
        try:
            with open(save_path, "wb") as f:
                f.write(content)
            user.photo = new_filename
        except Exception as e:
            db.close()
            return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": f"Gagal menyimpan foto: {str(e)}"})

    db.commit()
    db.refresh(user)
    request.session["user_email"] = user.email
    db.close()

    return templates.TemplateResponse("profile.html", {"request": request, "user": user, "message": "Profil berhasil diperbarui"})

@app.post("/delete-photo")
async def delete_profile_photo(request: Request, db: Session = Depends(get_db)):
    email = request.session.get("user_email")
    if not email:
        return RedirectResponse(url="/", status_code=302)
    user = db.query(User).filter(User.email == email).first()
    if not user:
        return RedirectResponse(url="/", status_code=302)

    if user.photo:
        file_path = os.path.join(UPLOAD_DIR_FOTO, user.photo)
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception as e:
                return templates.TemplateResponse("edit-profile.html", {"request": request, "user": user, "message": f"Gagal menghapus foto: {str(e)}"})
        user.photo = ""
        db.commit()
        request.session["temp_message"] = "Foto profil berhasil dihapus"
    else:
        request.session["temp_message"] = "Tidak ada foto profil yang dapat dihapus"

    return RedirectResponse(url="/edit-profile", status_code=302)

# ======================== VERIFY PASSWORD ========================
@app.get("/verifypw", response_class=HTMLResponse)
async def show_verify_password(request: Request):
    return templates.TemplateResponse("verifypw.html", {"request": request})

@app.post("/verifypw", response_class=HTMLResponse)
async def verify_password(request: Request, current_password: str = Form(...), db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    if not user_id:
        return RedirectResponse("/", status_code=302)
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not pwd_context.verify(current_password, user.password):
        return templates.TemplateResponse("verifypw.html", {"request": request, "error_message": "Password salah. Silakan coba lagi."})
    request.session["password_verified"] = True
    return RedirectResponse("/reset-password", status_code=302) 
# ======================== LOGOUT ========================
@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/", status_code=302)