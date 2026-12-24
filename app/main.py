import io, os, base64, re, logging
from difflib import SequenceMatcher
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Depends, Form, HTTPException, Body, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, func, inspect, text
from sqlalchemy.orm import Session, joinedload
from starlette.middleware.sessions import SessionMiddleware
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from .database import Base, engine, get_db, SessionLocal
from .models import Book, BookLocation, Shelf, User, Loan, Reservation, Notification
from .security import hash_password, verify_password
from .isbn_utils import isbn_variants
from .circulation import router as circulation_router
from .chatbot import process_chatbot_message
from .librarian_assistant.database_tools import run_read_tool
from .librarian_assistant.ai import process_librarian_message

load_dotenv(); BASE_DIR=Path(__file__).resolve().parent.parent
Base.metadata.create_all(bind=engine)
# Lightweight additive migration for existing SQLite/PostgreSQL installations.
try:
    inspector = inspect(engine)
    if "books" in inspector.get_table_names():
        book_columns = {c["name"]: c for c in inspector.get_columns("books")}
        if "cover_url" not in book_columns:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE books ADD COLUMN cover_url TEXT"))
        elif engine.dialect.name == "postgresql":
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE books ALTER COLUMN cover_url TYPE TEXT"))
        if "spine_image_url" not in book_columns:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE books ADD COLUMN spine_image_url TEXT"))
except Exception:
    # Startup should still expose the underlying migration error in deployment logs.
    raise
app=FastAPI(title="LIBRIX AI",version="0.7.0")
IS_PRODUCTION=os.getenv("LIBRIX_ENV","").lower()=="production"
SESSION_SECRET=os.getenv("LIBRIX_SECRET_KEY","development-only-change-me")
if IS_PRODUCTION and SESSION_SECRET=="development-only-change-me": raise RuntimeError("Set a unique LIBRIX_SECRET_KEY in production environment variables.")
app.add_middleware(SessionMiddleware,secret_key=SESSION_SECRET,same_site="lax",https_only=IS_PRODUCTION)
app.mount("/static",StaticFiles(directory=str(BASE_DIR/"app"/"static")),name="static")
app.state.templates=Jinja2Templates(directory=str(BASE_DIR/"app"/"templates")); templates=app.state.templates
app.include_router(circulation_router)

def find_book_by_isbn(db,value):
    variants=isbn_variants(value)
    if not variants:return None
    for b in db.query(Book).filter(Book.isbn.isnot(None)).all():
        if variants.intersection(isbn_variants(b.isbn)):return b
    return None

def current_user(request:Request,db:Session=Depends(get_db)):
    uid=request.session.get("user_id")
    if not uid:return None
    user=db.get(User,uid)
    if not user or not user.is_active:request.session.clear();return None
    return user

def require_user(user:User=Depends(current_user)):
    if not user:raise HTTPException(status_code=303,headers={"Location":"/login"})
    return user

def role_home(role):return {"admin":"/admin","librarian":"/librarian","student":"/student"}.get(role,"/login")
def require_roles(*roles):
    def checker(user:User=Depends(require_user)):
        if user.role not in roles:raise HTTPException(status_code=303,headers={"Location":role_home(user.role)})
        return user
    return checker
def ensure_student_auto_notifications(db, student):
    today = datetime.now().date()
    loans = db.query(Loan).options(joinedload(Loan.book)).filter(Loan.student_id == student.id, Loan.status == 'Active').all()
    for loan in loans:
        if not loan.due_at: continue
        days = (loan.due_at.date() - today).days
        if days < 0:
            title, message, kind, key = 'Book overdue', f'{loan.book.title} is overdue. Please return it to the library.', 'warning', f'loan:{loan.id}:overdue'
        elif days <= 2:
            title, message, kind, key = 'Return reminder', f"{loan.book.title} is due on {loan.due_at.strftime('%d %b %Y')}.", 'info', f'loan:{loan.id}:due-soon'
        else: continue
        exists = db.query(Notification.id).filter_by(recipient_id=student.id, dedupe_key=key).first()
        if not exists: db.add(Notification(recipient_id=student.id, title=title, message=message, kind=kind, dedupe_key=key))
    reservations = db.query(Reservation).options(joinedload(Reservation.book)).filter(Reservation.student_id == student.id, Reservation.status != 'Pending').all()
    for reservation in reservations:
        key = f'reservation:{reservation.id}:{reservation.status.lower()}'
        if not db.query(Notification.id).filter_by(recipient_id=student.id, dedupe_key=key).first():
            db.add(Notification(recipient_id=student.id, title='Reservation update', message=f'{reservation.book.title}: your reservation is {reservation.status.lower()}.', kind='info', dedupe_key=key))
    db.commit()

def page(request,name,**context):
    user=context.get('user')
    if user:
        notify_db=SessionLocal()
        try:
            if user.role == 'student': ensure_student_auto_notifications(notify_db, user)
            context['unread_notification_count']=notify_db.query(func.count(Notification.id)).filter(Notification.recipient_id==user.id, Notification.read_at.is_(None)).scalar() or 0
            context['recent_notifications']=notify_db.query(Notification).filter(Notification.recipient_id==user.id).order_by(Notification.created_at.desc()).limit(6).all()
        finally: notify_db.close()
    else: context['unread_notification_count']=0
    return templates.TemplateResponse(name,{'request':request,**context})
def seed_admin():
    db=SessionLocal()
    try:
        if db.query(User).filter_by(role="admin").first():return
        username=os.getenv("LIBRIX_ADMIN_USERNAME","admin").strip().lower(); password=os.getenv("LIBRIX_ADMIN_PASSWORD","change-this-password")
        if IS_PRODUCTION and (not password or password=="change-this-password"):raise RuntimeError("Set LIBRIX_ADMIN_PASSWORD before starting an empty production database.")
        db.add(User(username=username,full_name="LIBRIX Administrator",password_hash=hash_password(password),role="admin",is_active=1));db.commit()
    finally:db.close()
seed_admin()

@app.get("/",response_class=HTMLResponse)
def root(request:Request,user:User=Depends(current_user)):
    return RedirectResponse(role_home(user.role) if user else "/login",status_code=303)
@app.get("/login",response_class=HTMLResponse)
def login_page(request:Request):
    if request.session.get("user_id"):return RedirectResponse("/",status_code=303)
    return page(request,"login.html",error=None)
@app.post("/login")
def login(request:Request,username:str=Form(...),password:str=Form(...),db:Session=Depends(get_db)):
    user=db.query(User).filter(func.lower(User.username)==username.strip().lower()).first()
    if user and user.is_active and verify_password(password,user.password_hash):
        request.session.clear();request.session["user_id"]=user.id;return RedirectResponse(role_home(user.role),status_code=303)
    return page(request,"login.html",error="Invalid username or password.")
@app.post("/logout")
def logout(request:Request):request.session.clear();return RedirectResponse("/login",status_code=303)

@app.get("/admin",response_class=HTMLResponse)
def admin_dashboard(request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    users_count=db.query(func.count(User.id)).scalar() or 0; students=db.query(func.count(User.id)).filter(User.role=="student").scalar() or 0
    librarians=db.query(func.count(User.id)).filter(User.role=="librarian").scalar() or 0; books_count=db.query(func.count(Book.id)).scalar() or 0
    total=db.query(func.coalesce(func.sum(Book.total_quantity),0)).scalar() or 0
    return page(request,"admin.html",user=user,users_count=users_count,students=students,librarians=librarians,books_count=books_count,copies_count=total)
@app.get("/admin/users",response_class=HTMLResponse)
def users_page(request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    return page(request,"users.html",user=user,users=db.query(User).order_by(User.created_at.desc()).all(),error=None)
@app.post("/admin/users")
def create_user(request:Request,username:str=Form(...),full_name:str=Form(...),password:str=Form(...),role:str=Form(...),email:str=Form(""),db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    clean=username.strip().lower()
    if role not in ("student","librarian","admin"):raise HTTPException(400,"Invalid role")
    if len(password)<8:return page(request,"users.html",user=user,users=db.query(User).all(),error="Password must contain at least 8 characters.")
    if db.query(User).filter_by(username=clean).first():return page(request,"users.html",user=user,users=db.query(User).all(),error="That username is already in use.")
    db.add(User(username=clean,full_name=full_name.strip(),password_hash=hash_password(password),role=role,email=email.strip() or None,is_active=1));db.commit()
    return RedirectResponse("/admin/users?created=1",status_code=303)
@app.post("/admin/users/{user_id}/toggle")
def toggle_user(user_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    target=db.get(User,user_id)
    if not target:raise HTTPException(404,"User not found")
    if target.id==user.id:raise HTTPException(400,"You cannot deactivate your own account.")
    target.is_active=0 if target.is_active else 1;db.commit();return RedirectResponse("/admin/users",status_code=303)

@app.post("/admin/users/{user_id}/edit")
def edit_user(user_id:int,full_name:str=Form(...),username:str=Form(...),email:str=Form(""),role:str=Form(...),password:str=Form(""),db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    target=db.get(User,user_id)
    if not target: raise HTTPException(404,"User not found")
    clean=username.strip().lower()
    if not clean or role not in ("student","librarian","admin"): raise HTTPException(400,"Invalid account details")
    duplicate=db.query(User).filter(func.lower(User.username)==clean,User.id!=target.id).first()
    if duplicate: return RedirectResponse("/admin/users?error=username",status_code=303)
    target.username=clean; target.full_name=full_name.strip(); target.email=email.strip() or None; target.role=role
    if password.strip():
        if len(password)<8: return RedirectResponse("/admin/users?error=password",status_code=303)
        target.password_hash=hash_password(password)
    db.commit(); return RedirectResponse("/admin/users?updated=1",status_code=303)

@app.post("/admin/users/{user_id}/delete")
def delete_user(user_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    target=db.get(User,user_id)
    if not target: return RedirectResponse("/admin/users?error=notfound",status_code=303)
    if target.id==user.id: return RedirectResponse("/admin/users?error=self",status_code=303)
    if target.role=="admin" and db.query(User).filter(User.role=="admin",User.is_active==1).count()<=1:
        return RedirectResponse("/admin/users?error=lastadmin",status_code=303)
    has_loans=db.query(Loan.id).filter(or_(Loan.student_id==target.id,Loan.issued_by_id==target.id,Loan.returned_by_id==target.id)).first() is not None
    has_reservations=db.query(Reservation.id).filter(Reservation.student_id==target.id).first() is not None
    if has_loans or has_reservations:
        # Preserve circulation history: deactivate instead of breaking foreign-key history.
        target.is_active=0; db.commit()
        return RedirectResponse("/admin/users?deactivated=history",status_code=303)
    db.delete(target); db.commit(); return RedirectResponse("/admin/users?deleted=1",status_code=303)

@app.get("/student",response_class=HTMLResponse)
def student_portal(request:Request,q:str="",db:Session=Depends(get_db),user:User=Depends(require_roles("student"))):
    query=db.query(Book)
    if q.strip():
        term=f"%{q.strip()}%";query=query.filter(or_(Book.title.ilike(term),Book.author.ilike(term),Book.isbn.ilike(term),Book.category.ilike(term)))
    books=query.order_by(Book.title.asc()).limit(100).all()
    my_loans=db.query(Loan).options(joinedload(Loan.book)).filter(Loan.student_id==user.id).order_by(Loan.id.desc()).limit(12).all()
    my_reservations=db.query(Reservation).options(joinedload(Reservation.book)).filter(Reservation.student_id==user.id).order_by(Reservation.id.desc()).limit(12).all()
    for b in books:b.issued_quantity=db.query(func.count(Loan.id)).filter_by(book_id=b.id,status="Active").scalar() or 0
    return page(request,"student.html",user=user,books=books,q=q,my_loans=my_loans,my_reservations=my_reservations)

@app.get("/student/assistant",response_class=HTMLResponse)
def student_assistant_page(request:Request,user:User=Depends(require_roles("student"))):
    """Dedicated full-page assistant, restricted to authenticated students."""
    return page(request,"student_chatbot.html",user=user)

@app.get("/librarian",response_class=HTMLResponse)
def librarian_portal(request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("librarian","admin"))):
    title_count=db.query(func.count(Book.id)).scalar() or 0; total=db.query(func.coalesce(func.sum(Book.total_quantity),0)).scalar() or 0
    available=db.query(func.coalesce(func.sum(Book.available_quantity),0)).scalar() or 0
    issued=db.query(func.count(Loan.id)).filter(Loan.status=="Active").scalar() or 0
    unavailable=max(total-available-issued,0)
    recent=db.query(Book).order_by(Book.id.desc()).limit(6).all()
    for b in recent:b.issued_quantity=db.query(func.count(Loan.id)).filter_by(book_id=b.id,status="Active").scalar() or 0
    return page(request,"dashboard.html",user=user,title_count=title_count,copy_count=total,available=available,issued=issued,missing=unavailable,recent=recent)

@app.post("/api/librarian-assistant/tool")
def librarian_assistant_tool(payload: dict = Body(...), db: Session = Depends(get_db),
                             user: User = Depends(require_roles("librarian", "admin"))):
    """Execute one allowlisted read-only librarian assistant database query."""
    tool_name = str(payload.get("tool", "")).strip()
    arguments = payload.get("arguments", {})
    if not isinstance(arguments, dict):
        raise HTTPException(status_code=400, detail="Tool arguments must be an object.")
    result = run_read_tool(db, tool_name, arguments)
    return {"ok": "error" not in result, "tool": tool_name, "data": result}




@app.post("/api/librarian-assistant/chat")
def librarian_assistant_chat(request: Request, payload: dict = Body(...), db: Session = Depends(get_db),
                             user: User = Depends(require_roles("librarian", "admin"))):
    """Natural-language librarian assistant; database access remains read-only."""
    message = str(payload.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=400, detail="Enter a message.")
    if len(message) > 2000:
        raise HTTPException(status_code=400, detail="Message is too long. Keep it under 2,000 characters.")
    history = payload.get("history", [])
    if not isinstance(history, list):
        history = []
    try:
        result = process_librarian_message(db, message, history)
        if isinstance(result, dict):
            reply = str(result.get("reply", ""))
            pending = result.get("pending_action")
            if isinstance(pending, dict):
                request.session["librarian_pending_action"] = pending
            else:
                request.session.pop("librarian_pending_action", None)
        else:
            reply = str(result)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logging.exception("Librarian Assistant Groq request failed")
        raise HTTPException(status_code=503, detail="The AI service is temporarily unavailable. Please try again.")
    return {"ok": True, "reply": reply,
            "pending_action": request.session.get("librarian_pending_action")}


@app.post("/api/librarian-assistant/confirm")
def librarian_assistant_confirm(request: Request, db: Session = Depends(get_db),
                                user: User = Depends(require_roles("librarian", "admin"))):
    pending = request.session.pop("librarian_pending_action", None)
    if not pending:
        raise HTTPException(status_code=400, detail="This confirmation has expired. Please prepare the action again.")
    try:
        if pending.get("action") == "apply_shelf_audit":
            from .librarian_assistant.actions import confirm_shelf_audit_apply
            result = confirm_shelf_audit_apply(db, pending)
            return {"ok": True, "message": f"Applied the confirmed audit for shelf {result['shelf']}. Updated {result['updated']} shelf record(s). Total book inventory was not changed."}
        if pending.get("action") == "send_notification":
            from .librarian_assistant.actions import confirm_notification
            result = confirm_notification(db, pending, user)
            return {"ok": True, "message": f"Sent \"{result['title']}\" to {result['recipient_count']} student(s)."}
        if pending.get("action") == "create_reservation":
            from .librarian_assistant.actions import confirm_reservation
            result = confirm_reservation(db, pending, user)
            return {"ok": True, "message": f"Created a pending reservation for \"{result['book']}\" for {result['student']}. Reference: {result['reservation_id']}."}
        from .librarian_assistant.actions import confirm_issue
        result = confirm_issue(db, pending, user)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        db.rollback()
        logging.exception("Librarian Assistant action confirmation failed")
        raise HTTPException(status_code=500, detail="The requested action could not be completed. No success was reported.")
    return {"ok": True, "message": f"Issued \"{result['book']}\" to {result['student']}. Due date: {result['due_at'][:10]}."}


@app.post("/api/librarian-assistant/cancel")
def librarian_assistant_cancel(request: Request, user: User = Depends(require_roles("librarian", "admin"))):
    request.session.pop("librarian_pending_action", None)
    return {"ok": True, "message": "Pending action cancelled. No library record was changed."}


@app.get("/librarian/assistant", response_class=HTMLResponse)
def librarian_assistant_page(request: Request, user: User = Depends(require_roles("admin", "librarian"))):
    return page(request, "librarian_assistant.html", user=user)

@app.get("/books",response_class=HTMLResponse)
def books_page(request:Request,q:str="",db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    query=db.query(Book)
    if q.strip():
        term=f"%{q.strip()}%";query=query.filter(or_(Book.title.ilike(term),Book.author.ilike(term),Book.isbn.ilike(term),Book.category.ilike(term)))
    books=query.order_by(Book.title.asc()).all()
    for b in books:b.issued_quantity=db.query(func.count(Loan.id)).filter_by(book_id=b.id,status="Active").scalar() or 0
    return page(request,"books.html",user=user,books=books,q=q)
@app.get("/books/new",response_class=HTMLResponse)
def new_book_page(request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    return page(request,"book_form.html",user=user,book=None,shelves=db.query(Shelf).order_by(Shelf.code).all(),error=None)
async def store_book_cover(upload:UploadFile|None):
    if not upload or not upload.filename: return None
    data=await upload.read(3*1024*1024+1)
    if len(data)>3*1024*1024: raise HTTPException(400,"Cover image must be 3 MB or smaller.")
    signatures={"image/jpeg":data.startswith(b"\xff\xd8\xff"),"image/png":data.startswith(b"\x89PNG\r\n\x1a\n"),"image/webp":data.startswith(b"RIFF") and data[8:12]==b"WEBP"}
    mime=upload.content_type or ""
    if not signatures.get(mime,False): raise HTTPException(400,"Upload a valid JPG, PNG or WebP cover image.")

    # Production uploads go to Cloudinary so image bytes are not stored/transferred through Neon.
    try:
        import cloudinary
        import cloudinary.uploader
        cloudinary.config(secure=True)
        config=cloudinary.config()
        if config.cloud_name and config.api_key and config.api_secret:
            result=cloudinary.uploader.upload(
                io.BytesIO(data),
                folder="librix/books",
                resource_type="image",
                use_filename=False,
                unique_filename=True,
            )
            return result["secure_url"]
    except HTTPException:
        raise
    except Exception:
        logging.exception("Cloudinary book image upload failed")
        raise HTTPException(503,"Book image hosting is temporarily unavailable. Please try again.")

    if IS_PRODUCTION:
        raise HTTPException(503,"Cloudinary is not configured. Ask the administrator to add Cloudinary credentials in Render.")
    # Local development fallback only; production must use Cloudinary.
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")

@app.post("/books/new")
async def create_book(request:Request,title:str=Form(...),author:str=Form("Unknown"),isbn:str=Form(""),publisher:str=Form(""),category:str=Form(""),publication_year:str=Form(""),language:str=Form("English"),description:str=Form(""),total_copies:int=Form(1),shelf_id:str=Form(""),cover:UploadFile|None=File(None),spine:UploadFile|None=File(None),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    shelves=db.query(Shelf).order_by(Shelf.code).all()
    if not 1<=total_copies<=500:return page(request,"book_form.html",user=user,book=None,shelves=shelves,error="Quantity must be between 1 and 500.")
    cover_url=await store_book_cover(cover)
    spine_image_url=await store_book_cover(spine)
    clean_isbn=isbn.strip() or None; existing=find_book_by_isbn(db,clean_isbn) if clean_isbn else None
    if existing:
        existing.total_quantity+=total_copies;existing.available_quantity+=total_copies;book=existing
        if cover_url: existing.cover_url=cover_url
        if spine_image_url: existing.spine_image_url=spine_image_url
    else:
        book=Book(title=title.strip(),author=author.strip() or "Unknown",isbn=clean_isbn,publisher=publisher.strip() or None,category=category.strip() or None,publication_year=int(publication_year) if publication_year.strip().isdigit() else None,language=language.strip() or "English",description=description.strip() or None,cover_url=cover_url,spine_image_url=spine_image_url,total_quantity=total_copies,available_quantity=total_copies)
        db.add(book);db.flush()
    if shelf_id.strip().isdigit():
        sid=int(shelf_id);shelf=db.get(Shelf,sid)
        if shelf:
            loc=db.query(BookLocation).filter_by(book_id=book.id,shelf_id=sid).first()
            if loc:loc.quantity+=total_copies
            else:db.add(BookLocation(book_id=book.id,shelf_id=sid,quantity=total_copies))
    db.commit();return RedirectResponse(f"/books/{book.id}?added={total_copies}",status_code=303)
@app.get("/books/{book_id}",response_class=HTMLResponse)
def book_detail(request:Request,book_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    book=db.query(Book).options(joinedload(Book.locations).joinedload(BookLocation.shelf)).filter(Book.id==book_id).first()
    if not book:raise HTTPException(404,"Book not found")
    book.issued_quantity=db.query(func.count(Loan.id)).filter_by(book_id=book.id,status="Active").scalar() or 0
    book.unavailable_quantity=max(book.total_quantity-book.available_quantity-book.issued_quantity,0)
    return page(request,"book_detail.html",user=user,book=book,shelves=db.query(Shelf).order_by(Shelf.code).all())
@app.post("/books/{book_id}/edit")
async def edit_book(book_id:int,title:str=Form(...),author:str=Form("Unknown"),isbn:str=Form(""),publisher:str=Form(""),category:str=Form(""),publication_year:str=Form(""),language:str=Form("English"),description:str=Form(""),cover:UploadFile|None=File(None),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    b=db.get(Book,book_id)
    if not b:raise HTTPException(404,"Book not found")
    cover_url=await store_book_cover(cover)
    if cover_url: b.cover_url=cover_url
    b.title=title.strip();b.author=author.strip() or "Unknown";b.isbn=isbn.strip() or None;b.publisher=publisher.strip() or None;b.category=category.strip() or None;b.publication_year=int(publication_year) if publication_year.strip().isdigit() else None;b.language=language.strip() or "English";b.description=description.strip() or None
    db.commit();return RedirectResponse(f"/books/{book_id}",status_code=303)
@app.post("/books/{book_id}/copies")
def add_quantity(book_id:int,quantity:int=Form(1),shelf_id:str=Form(""),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    b=db.get(Book,book_id)
    if not b:raise HTTPException(404,"Book not found")
    if not 1<=quantity<=500:return RedirectResponse(f"/books/{book_id}?error=quantity",status_code=303)
    b.total_quantity+=quantity;b.available_quantity+=quantity
    if shelf_id.strip().isdigit():
        sid=int(shelf_id)
        if db.get(Shelf,sid):
            loc=db.query(BookLocation).filter_by(book_id=book_id,shelf_id=sid).first()
            if loc:loc.quantity+=quantity
            else:db.add(BookLocation(book_id=book_id,shelf_id=sid,quantity=quantity))
    db.commit();return RedirectResponse(f"/books/{book_id}?added={quantity}",status_code=303)

@app.post("/books/{book_id}/delete")
def delete_book(book_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    book=db.get(Book,book_id)
    if not book:
        return RedirectResponse("/books?delete=notfound",status_code=303)
    has_loans=db.query(Loan.id).filter(Loan.book_id==book_id).first() is not None
    has_reservations=db.query(Reservation.id).filter(Reservation.book_id==book_id).first() is not None
    if has_loans or has_reservations:
        return RedirectResponse(f"/books/{book_id}?error=history",status_code=303)
    db.delete(book)
    db.commit()
    return RedirectResponse("/books?deleted=1",status_code=303)

@app.get("/shelves",response_class=HTMLResponse)
def shelves_page(request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    shelves=db.query(Shelf).options(joinedload(Shelf.stock).joinedload(BookLocation.book)).order_by(Shelf.code).all()
    books=db.query(Book).order_by(Book.title).all()
    return page(request,"shelves.html",user=user,shelves=shelves,books=books)
@app.post("/shelves")
def create_shelf(code:str=Form(...),area:str=Form(""),description:str=Form(""),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    code=code.strip().upper()
    if not code or db.query(Shelf).filter_by(code=code).first():return RedirectResponse("/shelves?error=duplicate",status_code=303)
    db.add(Shelf(code=code,area=area.strip() or None,description=description.strip() or None));db.commit();return RedirectResponse("/shelves",status_code=303)
@app.post("/shelves/{shelf_id}/edit")
def edit_shelf(shelf_id:int,code:str=Form(...),area:str=Form(""),description:str=Form(""),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    shelf=db.get(Shelf,shelf_id)
    if not shelf: raise HTTPException(404,"Shelf not found")
    clean=code.strip().upper()
    if not clean: raise HTTPException(400,"Shelf code is required")
    if db.query(Shelf).filter(Shelf.code==clean,Shelf.id!=shelf_id).first(): return RedirectResponse("/shelves?error=duplicate",status_code=303)
    shelf.code=clean; shelf.area=area.strip() or None; shelf.description=description.strip() or None; db.commit()
    return RedirectResponse("/shelves?updated=1",status_code=303)

@app.post("/shelves/{shelf_id}/delete")
def delete_shelf(shelf_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    shelf=db.get(Shelf,shelf_id)
    if not shelf: raise HTTPException(404,"Shelf not found")
    if db.query(BookLocation.id).filter(BookLocation.shelf_id==shelf_id,BookLocation.quantity>0).first(): return RedirectResponse("/shelves?error=stock",status_code=303)
    db.delete(shelf); db.commit(); return RedirectResponse("/shelves?deleted=1",status_code=303)

@app.post("/shelves/move-stock")
def move_shelf_stock(book_id:int=Form(...),from_shelf_id:int=Form(...),to_shelf_id:int=Form(...),quantity:int=Form(...),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    if quantity<1 or quantity>500 or from_shelf_id==to_shelf_id: return RedirectResponse("/shelves?error=move",status_code=303)
    source=db.query(BookLocation).filter_by(book_id=book_id,shelf_id=from_shelf_id).with_for_update().first()
    if not source or not db.get(Shelf,to_shelf_id) or not db.get(Book,book_id) or source.quantity<quantity: return RedirectResponse("/shelves?error=move",status_code=303)
    target=db.query(BookLocation).filter_by(book_id=book_id,shelf_id=to_shelf_id).with_for_update().first()
    source.quantity-=quantity
    if target: target.quantity+=quantity
    else: db.add(BookLocation(book_id=book_id,shelf_id=to_shelf_id,quantity=quantity))
    if source.quantity==0: db.delete(source)
    db.commit(); return RedirectResponse("/shelves?moved=1",status_code=303)

@app.get("/notifications",response_class=HTMLResponse)
def notifications_page(request:Request,db:Session=Depends(get_db),user:User=Depends(require_user)):
    rows=db.query(Notification).filter(Notification.recipient_id==user.id).order_by(Notification.created_at.desc()).limit(200).all()
    students=db.query(User).filter(User.role=="student",User.is_active==1).order_by(User.full_name).all() if user.role in ("admin","librarian") else []
    return page(request,"notifications.html",user=user,notification_rows=rows,students=students)

@app.post("/notifications/send")
def send_notification(title:str=Form(...),message:str=Form(...),audience:str=Form("all"),student_id:str=Form(""),student_ids:list[int]=Form([]),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    title=title.strip()[:160]; message=message.strip()
    if not title or not message: raise HTTPException(400,"Title and message are required")
    if audience=="one":
        target=db.query(User).filter_by(id=int(student_id or 0),role="student",is_active=1).first()
        if not target: raise HTTPException(400,"Choose an active student")
        targets=[target]
    elif audience=="selected":
        if not student_ids: raise HTTPException(400,"Select at least one student")
        targets=db.query(User).filter(User.id.in_(student_ids),User.role=="student",User.is_active==1).all()
        if len(targets)!=len(set(student_ids)): raise HTTPException(400,"One or more selected students are unavailable")
    elif audience=="all": targets=db.query(User).filter_by(role="student",is_active=1).all()
    else: raise HTTPException(400,"Invalid audience")
    db.add_all([Notification(recipient_id=t.id,sender_id=user.id,title=title,message=message,kind="info") for t in targets]); db.commit()
    return RedirectResponse("/notifications?sent="+str(len(targets)),status_code=303)

@app.post("/notifications/{notification_id}/read")
def mark_notification_read(notification_id:int,db:Session=Depends(get_db),user:User=Depends(require_user)):
    item=db.query(Notification).filter_by(id=notification_id,recipient_id=user.id).first()
    if not item: raise HTTPException(404,"Notification not found")
    if not item.read_at: item.read_at=datetime.now(); db.commit()
    return RedirectResponse("/notifications",status_code=303)

@app.post("/notifications/read-all")
def mark_all_notifications_read(db:Session=Depends(get_db),user:User=Depends(require_user)):
    db.query(Notification).filter(Notification.recipient_id==user.id,Notification.read_at.is_(None)).update({Notification.read_at:datetime.now()},synchronize_session=False)
    db.commit(); return RedirectResponse("/notifications",status_code=303)

@app.get("/shelf-audit",response_class=HTMLResponse)
def shelf_audit_page(request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    return page(request,"shelf_audit.html",user=user,shelves=db.query(Shelf).order_by(Shelf.code).all())

@app.post("/shelf-audit/apply")
def apply_shelf_audit(payload:dict=Body(...),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    try: shelf_id=int(payload.get("shelf_id",0))
    except (TypeError,ValueError): raise HTTPException(400,"Choose a valid shelf.")
    shelf=db.get(Shelf,shelf_id)
    if not shelf: raise HTTPException(404,"Shelf not found.")
    raw=payload.get("isbns",[])
    if not isinstance(raw,list) or len(raw)>5000: raise HTTPException(400,"Invalid scan list.")
    scanned={}
    for value in raw:
        book=find_book_by_isbn(db,str(value or "").strip())
        if book: scanned[book.id]=scanned.get(book.id,0)+1
    if not scanned: raise HTTPException(400,"No scanned ISBNs matched the catalogue, so no shelf changes were made.")
    existing=db.query(BookLocation).filter_by(shelf_id=shelf.id).with_for_update().all()
    old={loc.book_id:loc for loc in existing}
    affected=set(old)|set(scanned)
    for book_id in affected:
        book=db.query(Book).filter_by(id=book_id).with_for_update().first()
        if not book: continue
        other_total=db.query(func.coalesce(func.sum(BookLocation.quantity),0)).filter(BookLocation.book_id==book_id,BookLocation.shelf_id!=shelf.id).scalar() or 0
        new_qty=scanned.get(book_id,0)
        if other_total+new_qty>book.available_quantity: raise HTTPException(409,"Approved shelf count would exceed available inventory for "+book.title)
    for book_id in affected:
        qty=scanned.get(book_id,0); loc=old.get(book_id)
        if qty>0:
            if loc: loc.quantity=qty
            else: db.add(BookLocation(book_id=book_id,shelf_id=shelf.id,quantity=qty))
        elif loc: db.delete(loc)
    db.commit()
    return {"updated":len(affected),"message":"Approved shelf quantities have been saved. Total book inventory was not changed."}

@app.post("/shelf-audit/vision")
def compare_shelf_vision(payload:dict=Body(...),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    """Match browser OCR text against catalogue titles; librarian confirms visual references."""
    try: shelf_id=int(payload.get("shelf_id",0))
    except (TypeError,ValueError): raise HTTPException(400,"Choose a valid shelf.")
    shelf=db.get(Shelf,shelf_id)
    if not shelf: raise HTTPException(404,"Shelf not found.")
    raw_text=str(payload.get("text",""))[:12000]
    if not raw_text.strip(): raise HTTPException(400,"No readable spine text was detected.")
    normalize=lambda value: re.sub(r"[^a-z0-9 ]"," ",str(value or "").lower()).strip()
    text_norm=normalize(raw_text)
    text_tokens=set(text_norm.split())
    books=db.query(Book).order_by(Book.title.asc()).all()
    matches=[]
    for book in books:
        title_norm=normalize(book.title)
        title_tokens=[t for t in title_norm.split() if len(t)>1]
        if not title_tokens: continue
        coverage=sum(1 for t in title_tokens if t in text_tokens)/len(title_tokens)
        ratio=SequenceMatcher(None,title_norm,text_norm).ratio()
        author_tokens=[t for t in normalize(book.author).split() if len(t)>2]
        author_bonus=0.08 if author_tokens and sum(1 for t in author_tokens if t in text_tokens)/len(author_tokens)>=0.5 else 0
        score=min(1.0,max(coverage,ratio)+author_bonus)
        if score>=0.48:
            matches.append({"book_id":book.id,"title":book.title,"author":book.author,"score":round(score,2),"spine_image_url":book.spine_image_url,"isbn":book.isbn or ""})
    matches.sort(key=lambda item:item["score"],reverse=True)
    expected_rows=(db.query(BookLocation.book_id,func.sum(BookLocation.quantity)).filter(BookLocation.shelf_id==shelf.id,BookLocation.quantity>0).group_by(BookLocation.book_id).all())
    expected=[{"book_id":bid,"title":db.get(Book,bid).title,"quantity":int(qty)} for bid,qty in expected_rows if db.get(Book,bid)]
    matched_ids={item["book_id"] for item in matches}
    not_detected=[item for item in expected if item["book_id"] not in matched_ids]
    return {"shelf":shelf.code,"matches":matches[:40],"expected":expected,"not_detected_review_only":not_detected,
            "note":"OCR and title matching are suggestions only. Compare each result with its saved spine photo and confirm manually; books not detected are not automatically marked missing."}

@app.post("/shelf-audit/compare")
def compare_shelf_audit(payload:dict=Body(...),db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    try:shelf_id=int(payload.get("shelf_id",0))
    except (TypeError,ValueError):raise HTTPException(400,"Choose a valid shelf.")
    shelf=db.get(Shelf,shelf_id)
    if not shelf:raise HTTPException(404,"Shelf not found.")
    raw=payload.get("isbns",[])
    if not isinstance(raw,list) or len(raw)>5000:raise HTTPException(400,"Invalid scan list.")
    scanned={};unknown={}
    for value in raw:
        value=str(value or "").strip()
        if not value:continue
        book=find_book_by_isbn(db,value)
        if book:scanned[book.id]=scanned.get(book.id,0)+1
        else:
            digits="".join(ch for ch in value if ch.isdigit());key=digits or value;unknown[key]=unknown.get(key,0)+1
    expected_rows=(db.query(BookLocation.book_id,func.sum(BookLocation.quantity)).filter(BookLocation.shelf_id==shelf.id,BookLocation.quantity>0).group_by(BookLocation.book_id).all())
    expected={bid:int(qty) for bid,qty in expected_rows};ids=sorted(set(expected)|set(scanned));results=[]
    for bid in ids:
        b=db.get(Book,bid);exp=expected.get(bid,0);got=scanned.get(bid,0)
        elsewhere=(db.query(Shelf.code,func.sum(BookLocation.quantity)).join(BookLocation,Shelf.id==BookLocation.shelf_id).filter(BookLocation.book_id==bid,Shelf.id!=shelf.id,BookLocation.quantity>0).group_by(Shelf.code).all())
        other=[f"{code} ({qty})" for code,qty in elsewhere]
        if exp==got:status="Matched";detail="Scanned quantity matches the shelf record."
        elif exp==0 and got>0:status="Possibly misplaced" if other else "Unassigned location";detail=("Expected at "+", ".join(other)) if other else "No expected shelf location is assigned."
        elif got<exp:status="Short on shelf";detail=f"{exp-got} expected copy/copies were not scanned."
        else:status="Extra scanned";detail=f"{got-exp} more copy/copies scanned than expected."+(" Other assigned locations: "+", ".join(other) if other else "")
        results.append({"title":b.title,"isbn":b.isbn or "","expected":exp,"scanned":got,"status":status,"detail":detail})
    unknown_rows=[{"isbn":k,"count":v} for k,v in sorted(unknown.items())]
    return {"shelf":shelf.code,"expected_units":sum(expected.values()),"scanned_units":sum(scanned.values())+sum(unknown.values()),"matched_titles":sum(x["status"]=="Matched" for x in results),"issue_count":sum(x["status"]!="Matched" for x in results)+len(unknown_rows),"results":results,"unknown":unknown_rows,"note":"Audit only: inventory quantities and shelf assignments were not changed."}

@app.get("/export.xlsx")
def export_excel(db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    books=db.query(Book).order_by(Book.title.asc()).all();wb=Workbook();ws=wb.active;ws.title="LIBRIX Catalogue"
    ws.append(["Title","Author","ISBN","Category","Publisher","Year","Language","Total Quantity","Available","Issued","Unassigned / unavailable"])
    for c in ws[1]:c.font=Font(bold=True,color="FFFFFF");c.fill=PatternFill("solid",fgColor="172554");c.alignment=Alignment(vertical="center")
    for b in books:
        issued=db.query(func.count(Loan.id)).filter_by(book_id=b.id,status="Active").scalar() or 0
        ws.append([b.title,b.author,b.isbn or "",b.category or "",b.publisher or "",b.publication_year or "",b.language or "",b.total_quantity,b.available_quantity,issued,max(b.total_quantity-b.available_quantity-issued,0)])
    ws.freeze_panes="A2";ws.auto_filter.ref=ws.dimensions
    for col in ws.columns:
        letter=col[0].column_letter;ws.column_dimensions[letter].width=min(max(max(len(str(c.value or "")) for c in col)+2,12),42)
    out=io.BytesIO();wb.save(out);out.seek(0)
    return StreamingResponse(out,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":'attachment; filename="LIBRIX_Catalogue.xlsx"'})
@app.get("/api/chatbot/notifications")
def chatbot_notifications(db:Session=Depends(get_db),user:User=Depends(require_roles("student"))):
    rows=db.query(Notification).filter(Notification.recipient_id==user.id).order_by(Notification.created_at.desc()).limit(50).all()
    return {"notifications":[{"id":n.id,"title":n.title,"message":n.message,"created_at":n.created_at.isoformat() if n.created_at else None,"is_read":n.read_at is not None} for n in rows]}

@app.post("/api/chatbot/notifications/{notification_id}/read")
def chatbot_mark_notification_read(notification_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("student"))):
    item=db.query(Notification).filter_by(id=notification_id,recipient_id=user.id).first()
    if not item: raise HTTPException(404,"Notification not found")
    if item.read_at is None:
        item.read_at=datetime.now()
        db.commit()
    return {"success":True,"message":"Notification marked as read."}

@app.post("/api/chatbot")
async def chatbot_endpoint(request: Request, message: str = Form(...), history: str = Form(""), user: User = Depends(require_roles("student"))):
    """Process chatbot message and return response. Only students can access it."""
    response = process_chatbot_message(message, user.id, history)
    return response


@app.get("/api/chatbot/history")
def chatbot_history(user: User = Depends(require_roles("student"))):
    """Get chatbot conversation history (placeholder for future implementation)"""
    return {"messages": []}


@app.get("/health")
def health():return {"status":"ok","app":"LIBRIX AI","phase":5,"inventory_model":"isbn_quantity"}
