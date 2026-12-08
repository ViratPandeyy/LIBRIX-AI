import io
import os
import secrets
from pathlib import Path
from urllib.parse import quote

import qrcode
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Depends, Form, HTTPException, Body
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, func
from sqlalchemy.orm import Session, joinedload
from starlette.middleware.sessions import SessionMiddleware
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

from .database import Base, engine, get_db, SessionLocal
from .models import Book, BookCopy, Shelf, User, Loan, Reservation
from .security import hash_password, verify_password
from .isbn_utils import isbn_variants
from .circulation import router as circulation_router

load_dotenv()
BASE_DIR = Path(__file__).resolve().parent.parent
Base.metadata.create_all(bind=engine)

app = FastAPI(title="LIBRIX AI", version="0.6.0")
IS_PRODUCTION = os.getenv("LIBRIX_ENV", "").lower() == "production"
SESSION_SECRET = os.getenv("LIBRIX_SECRET_KEY", "development-only-change-me")
if IS_PRODUCTION and SESSION_SECRET == "development-only-change-me":
    raise RuntimeError("Set a unique LIBRIX_SECRET_KEY in production environment variables.")

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    same_site="lax",
    https_only=IS_PRODUCTION,
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")
app.state.templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
app.include_router(circulation_router)
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))

STATUSES = ["Available", "Issued", "Missing", "Damaged"]
ROLES = ["admin", "librarian", "student"]

def find_book_by_isbn(db: Session, scanned_isbn: str):
    variants = isbn_variants(scanned_isbn)
    if not variants:
        return None
    for candidate in db.query(Book).filter(Book.isbn.isnot(None)).all():
        if variants.intersection(isbn_variants(candidate.isbn)):
            return candidate
    return None

def create_inventory_copies(db: Session, book: Book, quantity: int, shelf_id=None):
    for _ in range(quantity):
        db.add(BookCopy(
            book_id=book.id,
            accession_number=f"BK{book.id:04d}-{secrets.token_hex(4).upper()}",
            qr_code=f"LIBRIX-{secrets.token_hex(8).upper()}",
            shelf_id=shelf_id,
            status="Available",
        ))

def seed_admin():
    db = SessionLocal()
    try:
        # A migrated library may already have an administrator with a
        # different username. Never create a surprise second admin account.
        existing_admin = db.query(User).filter_by(role="admin").first()
        if existing_admin:
            return

        username = os.getenv("LIBRIX_ADMIN_USERNAME", "admin").strip().lower()
        password = os.getenv("LIBRIX_ADMIN_PASSWORD", "change-this-password")
        is_production = os.getenv("LIBRIX_ENV", "").lower() == "production"
        if is_production and (not password or password == "change-this-password"):
            raise RuntimeError(
                "Set a strong LIBRIX_ADMIN_PASSWORD before starting an empty production database."
            )
        db.add(User(username=username, full_name="LIBRIX Administrator",
                    password_hash=hash_password(password), role="admin", is_active=1))
        db.commit()
    finally:
        db.close()

seed_admin()

def current_user(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = db.get(User, user_id)
    if not user or not user.is_active:
        request.session.clear()
        return None
    return user

def require_user(user: User = Depends(current_user)):
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user

def require_roles(*roles):
    def checker(user: User = Depends(require_user)):
        if user.role not in roles:
            raise HTTPException(status_code=303, headers={"Location": role_home(user.role)})
        return user
    return checker

def role_home(role):
    return {"admin": "/admin", "librarian": "/librarian", "student": "/student"}.get(role, "/login")

def page(request, name, **context):
    return templates.TemplateResponse(name, {"request": request, **context})

@app.get("/", response_class=HTMLResponse)
def root(request: Request, user: User = Depends(current_user)):
    if not user:
        return RedirectResponse("/login", status_code=303)
    return RedirectResponse(role_home(user.role), status_code=303)

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse("/", status_code=303)
    return page(request, "login.html", error=None)

@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...),
          db: Session = Depends(get_db)):
    user = db.query(User).filter(func.lower(User.username) == username.strip().lower()).first()
    if user and user.is_active and verify_password(password, user.password_hash):
        request.session.clear()
        request.session["user_id"] = user.id
        return RedirectResponse(role_home(user.role), status_code=303)
    return page(request, "login.html", error="Invalid username or password.")

@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)

@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_roles("admin"))):
    users_count = db.query(func.count(User.id)).scalar() or 0
    students = db.query(func.count(User.id)).filter(User.role == "student").scalar() or 0
    librarians = db.query(func.count(User.id)).filter(User.role == "librarian").scalar() or 0
    books_count = db.query(func.count(Book.id)).scalar() or 0
    copies_count = db.query(func.count(BookCopy.id)).scalar() or 0
    return page(request, "admin.html", user=user, users_count=users_count,
                students=students, librarians=librarians,
                books_count=books_count, copies_count=copies_count)

@app.get("/admin/users", response_class=HTMLResponse)
def users_page(request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_roles("admin"))):
    users = db.query(User).order_by(User.created_at.desc()).all()
    return page(request, "users.html", user=user, users=users, error=None)

@app.post("/admin/users")
def create_user(request: Request, username: str = Form(...), full_name: str = Form(...),
                password: str = Form(...), role: str = Form(...), email: str = Form(""),
                db: Session = Depends(get_db), user: User = Depends(require_roles("admin"))):
    username_clean = username.strip().lower()
    if role not in ("student", "librarian", "admin"):
        raise HTTPException(400, "Invalid role")
    if len(password) < 8:
        return page(request, "users.html", user=user,
                    users=db.query(User).order_by(User.created_at.desc()).all(),
                    error="Password must contain at least 8 characters.")
    if db.query(User).filter_by(username=username_clean).first():
        return page(request, "users.html", user=user,
                    users=db.query(User).order_by(User.created_at.desc()).all(),
                    error="That username is already in use.")
    db.add(User(username=username_clean, full_name=full_name.strip(),
                password_hash=hash_password(password), role=role,
                email=email.strip() or None, is_active=1))
    db.commit()
    return RedirectResponse("/admin/users?created=1", status_code=303)

@app.post("/admin/users/{user_id}/toggle")
def toggle_user(user_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_roles("admin"))):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == user.id:
        raise HTTPException(400, "You cannot deactivate your own account.")
    target.is_active = 0 if target.is_active else 1
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)

@app.get("/student", response_class=HTMLResponse)
def student_portal(request: Request, q: str = "", db: Session = Depends(get_db),
                   user: User = Depends(require_roles("student"))):
    query = db.query(Book).options(joinedload(Book.copies))
    if q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(or_(Book.title.ilike(term), Book.author.ilike(term),
                                 Book.isbn.ilike(term), Book.category.ilike(term)))
    books = query.order_by(Book.title.asc()).limit(100).all()
    my_loans = (db.query(Loan).options(joinedload(Loan.copy).joinedload(BookCopy.book))
                .filter(Loan.student_id == user.id).order_by(Loan.id.desc()).limit(12).all())
    my_reservations = (db.query(Reservation).options(joinedload(Reservation.book))
                       .filter(Reservation.student_id == user.id).order_by(Reservation.id.desc()).limit(12).all())
    return page(request, "student.html", user=user, books=books, q=q,
                my_loans=my_loans, my_reservations=my_reservations)

@app.get("/librarian", response_class=HTMLResponse)
def librarian_portal(request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_roles("librarian", "admin"))):
    title_count = db.query(func.count(Book.id)).scalar() or 0
    copy_count = db.query(func.count(BookCopy.id)).scalar() or 0
    available = db.query(func.count(BookCopy.id)).filter(BookCopy.status == "Available").scalar() or 0
    issued = db.query(func.count(BookCopy.id)).filter(BookCopy.status == "Issued").scalar() or 0
    missing = db.query(func.count(BookCopy.id)).filter(BookCopy.status == "Missing").scalar() or 0
    recent = (db.query(Book).options(joinedload(Book.copies))
              .order_by(Book.id.desc()).limit(6).all())
    return page(request, "dashboard.html", user=user, title_count=title_count, copy_count=copy_count,
                available=available, issued=issued, missing=missing, recent=recent)

@app.get("/books", response_class=HTMLResponse)
def books_page(request: Request, q: str = "", db: Session = Depends(get_db),
               user: User = Depends(require_roles("admin", "librarian"))):
    query = db.query(Book).options(joinedload(Book.copies))
    if q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(or_(Book.title.ilike(term), Book.author.ilike(term),
                                 Book.isbn.ilike(term), Book.category.ilike(term)))
    books = query.order_by(Book.title.asc()).all()
    return page(request, "books.html", user=user, books=books, q=q)

@app.get("/books/new", response_class=HTMLResponse)
def new_book_page(request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_roles("admin", "librarian"))):
    shelves = db.query(Shelf).order_by(Shelf.code).all()
    return page(request, "book_form.html", user=user, book=None, shelves=shelves, error=None)

@app.post("/books/new")
def create_book(request: Request, title: str = Form(...), author: str = Form("Unknown"),
                isbn: str = Form(""), publisher: str = Form(""), category: str = Form(""),
                publication_year: str = Form(""), language: str = Form("English"),
                description: str = Form(""), total_copies: int = Form(1),
                shelf_id: str = Form(""), db: Session = Depends(get_db),
                user: User = Depends(require_roles("admin", "librarian"))):
    if not 1 <= total_copies <= 500:
        shelves = db.query(Shelf).order_by(Shelf.code).all()
        return page(request, "book_form.html", user=user, book=None, shelves=shelves,
                    error="Number of copies must be between 1 and 500.")
    year = int(publication_year) if publication_year.strip().isdigit() else None
    shelf = int(shelf_id) if shelf_id.strip().isdigit() else None
    clean_isbn = isbn.strip() or None
    existing = find_book_by_isbn(db, clean_isbn) if clean_isbn else None
    if existing:
        create_inventory_copies(db, existing, total_copies, shelf)
        db.commit()
        return RedirectResponse(f"/books/{existing.id}?added={total_copies}", status_code=303)
    book = Book(title=title.strip(), author=author.strip() or "Unknown",
                isbn=clean_isbn, publisher=publisher.strip() or None,
                category=category.strip() or None, publication_year=year,
                language=language.strip() or "English", description=description.strip() or None)
    db.add(book)
    db.flush()
    create_inventory_copies(db, book, total_copies, shelf)
    db.commit()
    return RedirectResponse(f"/books/{book.id}", status_code=303)

@app.get("/books/{book_id}", response_class=HTMLResponse)
def book_detail(request: Request, book_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_roles("admin", "librarian"))):
    book = db.query(Book).options(joinedload(Book.copies).joinedload(BookCopy.shelf)).filter(Book.id == book_id).first()
    if not book: raise HTTPException(404, "Book not found")
    shelves = db.query(Shelf).order_by(Shelf.code).all()
    return page(request, "book_detail.html", user=user, book=book, shelves=shelves, statuses=STATUSES, error=None)

@app.post("/books/{book_id}/edit")
def edit_book(book_id: int, title: str = Form(...), author: str = Form("Unknown"),
              isbn: str = Form(""), publisher: str = Form(""), category: str = Form(""),
              publication_year: str = Form(""), language: str = Form("English"),
              description: str = Form(""), db: Session = Depends(get_db),
              user: User = Depends(require_roles("admin", "librarian"))):
    book = db.get(Book, book_id)
    if not book: raise HTTPException(404, "Book not found")
    book.title, book.author = title.strip(), author.strip() or "Unknown"
    book.isbn, book.publisher = isbn.strip() or None, publisher.strip() or None
    book.category = category.strip() or None
    book.publication_year = int(publication_year) if publication_year.strip().isdigit() else None
    book.language, book.description = language.strip() or "English", description.strip() or None
    db.commit()
    return RedirectResponse(f"/books/{book_id}", status_code=303)

@app.post("/books/{book_id}/copies")
def add_copy(book_id: int, quantity: int = Form(1), shelf_id: str = Form(""),
             db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "librarian"))):
    book = db.get(Book, book_id)
    if not book:
        raise HTTPException(404, "Book not found")
    if not 1 <= quantity <= 500:
        return RedirectResponse(f"/books/{book_id}?error=quantity", status_code=303)
    shelf = int(shelf_id) if shelf_id.strip().isdigit() else None
    create_inventory_copies(db, book, quantity, shelf)
    db.commit()
    return RedirectResponse(f"/books/{book_id}?added={quantity}", status_code=303)

@app.post("/copies/{copy_id}/update")
def update_copy(copy_id: int, status: str = Form(...), shelf_id: str = Form(""),
                notes: str = Form(""), db: Session = Depends(get_db),
                user: User = Depends(require_roles("admin", "librarian"))):
    copy = db.get(BookCopy, copy_id)
    if not copy: raise HTTPException(404, "Copy not found")
    if status not in STATUSES: raise HTTPException(400, "Invalid status")
    active_loan = db.query(Loan).filter_by(copy_id=copy_id, status="Active").first()
    if active_loan and status != "Issued":
        raise HTTPException(400, "This copy has an active loan. Process its return first.")
    copy.status = status
    copy.shelf_id = int(shelf_id) if shelf_id.strip().isdigit() else None
    copy.notes = notes.strip() or None
    db.commit()
    return RedirectResponse(f"/books/{copy.book_id}", status_code=303)

@app.get("/shelves", response_class=HTMLResponse)
def shelves_page(request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_roles("admin", "librarian"))):
    shelves = db.query(Shelf).options(joinedload(Shelf.copies)).order_by(Shelf.code).all()
    return page(request, "shelves.html", user=user, shelves=shelves, error=None)

@app.post("/shelves")
def create_shelf(code: str = Form(...), area: str = Form(""), description: str = Form(""),
                 db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "librarian"))):
    code = code.strip().upper()
    if not code or db.query(Shelf).filter_by(code=code).first():
        return RedirectResponse("/shelves?error=duplicate", status_code=303)
    db.add(Shelf(code=code, area=area.strip() or None, description=description.strip() or None))
    db.commit()
    return RedirectResponse("/shelves", status_code=303)

@app.get("/shelf-audit", response_class=HTMLResponse)
def shelf_audit_page(request: Request, db: Session = Depends(get_db),
                     user: User = Depends(require_roles("admin", "librarian"))):
    shelves = db.query(Shelf).order_by(Shelf.code).all()
    return page(request, "shelf_audit.html", user=user, shelves=shelves)

@app.post("/shelf-audit/compare")
def compare_shelf_audit(payload: dict = Body(...), db: Session = Depends(get_db),
                        user: User = Depends(require_roles("admin", "librarian"))):
    try:
        shelf_id = int(payload.get("shelf_id", 0))
    except (TypeError, ValueError):
        raise HTTPException(400, "Choose a valid shelf.")
    shelf = db.get(Shelf, shelf_id)
    if not shelf:
        raise HTTPException(404, "Shelf not found.")

    raw_isbns = payload.get("isbns", [])
    if not isinstance(raw_isbns, list) or len(raw_isbns) > 5000:
        raise HTTPException(400, "Invalid scan list.")

    scanned_counts = {}
    unknown_counts = {}
    for raw in raw_isbns:
        value = str(raw or "").strip()
        if not value:
            continue
        book = find_book_by_isbn(db, value)
        if book:
            scanned_counts[book.id] = scanned_counts.get(book.id, 0) + 1
        else:
            digits = "".join(ch for ch in value if ch.isdigit())
            unknown_counts[digits or value] = unknown_counts.get(digits or value, 0) + 1

    # Issued books are not expected to be physically on a shelf. Missing items
    # are also excluded from the expected physical count until they are found.
    expected_rows = (db.query(BookCopy.book_id, func.count(BookCopy.id))
                     .filter(BookCopy.shelf_id == shelf.id,
                             BookCopy.status.in_(["Available", "Damaged"]))
                     .group_by(BookCopy.book_id).all())
    expected_counts = {book_id: count for book_id, count in expected_rows}
    all_book_ids = sorted(set(expected_counts) | set(scanned_counts))
    results = []
    for book_id in all_book_ids:
        book = db.get(Book, book_id)
        expected = expected_counts.get(book_id, 0)
        scanned = scanned_counts.get(book_id, 0)
        other_rows = (db.query(Shelf.code, func.count(BookCopy.id))
                      .join(BookCopy, BookCopy.shelf_id == Shelf.id)
                      .filter(BookCopy.book_id == book_id, Shelf.id != shelf.id,
                              BookCopy.status.in_(["Available", "Damaged"]))
                      .group_by(Shelf.code).all())
        other_locations = [f"{code} ({count})" for code, count in other_rows]

        if expected == scanned:
            status = "Matched"
            detail = "Scanned quantity matches the shelf record."
        elif expected == 0 and scanned > 0:
            status = "Possibly misplaced" if other_locations else "Unassigned location"
            detail = ("Expected at " + ", ".join(other_locations)) if other_locations else "No expected shelf location is assigned."
        elif scanned < expected:
            status = "Short on shelf"
            detail = f"{expected - scanned} expected copy/copies were not scanned."
        else:
            status = "Extra scanned"
            detail = f"{scanned - expected} more copy/copies scanned than expected."
            if other_locations:
                detail += " Other assigned locations: " + ", ".join(other_locations)

        results.append({"title": book.title if book else "Unknown book", "isbn": book.isbn if book else "",
                        "expected": expected, "scanned": scanned, "status": status, "detail": detail})

    unknown = [{"isbn": isbn, "count": count} for isbn, count in sorted(unknown_counts.items())]
    return {
        "shelf": shelf.code,
        "expected_units": sum(expected_counts.values()),
        "scanned_units": sum(scanned_counts.values()) + sum(unknown_counts.values()),
        "matched_titles": sum(item["status"] == "Matched" for item in results),
        "issue_count": sum(item["status"] != "Matched" for item in results) + len(unknown),
        "results": results,
        "unknown": unknown,
        "note": "Audit only: inventory quantities and shelf assignments were not changed. Review discrepancies before updating a book's location."
    }

@app.get("/copies/{copy_id}/qr")
def qr_label(copy_id: int, db: Session = Depends(get_db),
             user: User = Depends(require_roles("admin", "librarian"))):
    copy = db.query(BookCopy).options(joinedload(BookCopy.book)).filter(BookCopy.id == copy_id).first()
    if not copy: raise HTTPException(404, "Copy not found")
    img = qrcode.make(copy.qr_code); buf = io.BytesIO(); img.save(buf, format="PNG"); buf.seek(0)
    filename = f"LIBRIX-{copy.accession_number}-QR.png"
    return StreamingResponse(buf, media_type="image/png",
                             headers={"Content-Disposition": f'inline; filename="{quote(filename)}"'})

@app.get("/export.xlsx")
def export_excel(db: Session = Depends(get_db),
                 user: User = Depends(require_roles("admin", "librarian"))):
    books = db.query(Book).options(joinedload(Book.copies)).order_by(Book.title.asc()).all()
    wb = Workbook(); ws = wb.active; ws.title = "LIBRIX Catalogue"
    ws.append(["Title", "Author", "ISBN", "Category", "Publisher", "Year", "Language",
               "Total Copies", "Available", "Issued", "Missing / Damaged"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="172554")
        c.alignment = Alignment(vertical="center")
    for book in books:
        copies = book.copies
        ws.append([book.title, book.author, book.isbn or "", book.category or "",
                   book.publisher or "", book.publication_year or "", book.language or "",
                   len(copies), sum(cp.status == "Available" for cp in copies),
                   sum(cp.status == "Issued" for cp in copies),
                   sum(cp.status in ("Missing", "Damaged") for cp in copies)])
    ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions
    for col in ws.columns:
        letter = col[0].column_letter
        ws.column_dimensions[letter].width = min(max(max(len(str(c.value or "")) for c in col)+2,12),42)
    out=io.BytesIO(); wb.save(out); out.seek(0)
    return StreamingResponse(out, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="LIBRIX_Catalogue.xlsx"'})

@app.get("/health")
def health():
    return {"status": "ok", "app": "LIBRIX AI", "phase": 5}
