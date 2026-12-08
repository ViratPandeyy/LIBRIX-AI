from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Request, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session, joinedload
from .database import get_db
from .models import Book, BookCopy, User, Loan, Reservation
from .isbn_utils import isbn_variants

router = APIRouter()

def find_book_by_isbn(db: Session, value: str):
    variants = isbn_variants(value)
    if not variants:
        return None
    for book in db.query(Book).filter(Book.isbn.isnot(None)).all():
        if variants.intersection(isbn_variants(book.isbn)):
            return book
    return None

def now_utc_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def require_roles(*roles):
    def dependency(request: Request, db: Session = Depends(get_db)):
        uid = request.session.get("user_id")
        user = db.get(User, uid) if uid else None
        if not user or not user.is_active:
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        if user.role not in roles:
            target = {"admin": "/admin", "librarian": "/librarian", "student": "/student"}.get(user.role, "/login")
            raise HTTPException(status_code=303, headers={"Location": target})
        return user
    return dependency

@router.get("/librarian/circulation")
def circulation_page(request: Request, db: Session = Depends(get_db),
                     user: User = Depends(require_roles("admin", "librarian"))):
    loans = (db.query(Loan).options(joinedload(Loan.copy).joinedload(BookCopy.book),
                                    joinedload(Loan.student))
             .filter(Loan.status == "Active").order_by(Loan.due_at.asc()).all())
    reservations = (db.query(Reservation).options(joinedload(Reservation.book),
                                                  joinedload(Reservation.student))
                    .filter(Reservation.status == "Pending").order_by(Reservation.id.asc()).all())
    students = db.query(User).filter_by(role="student", is_active=1).order_by(User.full_name).all()
    return request.app.state.templates.TemplateResponse(
        "circulation.html",
        {"request": request, "user": user, "active_loans": loans, "reservations": reservations,
         "students": students, "error": request.query_params.get("error"),
         "success": request.query_params.get("success"), "today": now_utc_naive().date()}
    )

@router.post("/circulation/issue")
def issue_book(isbn: str = Form(""), qr_code: str = Form(""), student_id: int = Form(...),
               loan_days: int = Form(14), db: Session = Depends(get_db),
               user: User = Depends(require_roles("admin", "librarian"))):
    student = db.query(User).filter_by(id=student_id, role="student", is_active=1).first()
    if not student:
        return RedirectResponse("/librarian/circulation?error=student", status_code=303)
    if not 1 <= loan_days <= 60:
        return RedirectResponse("/librarian/circulation?error=days", status_code=303)

    # New workflow: scan the ISBN barcode printed on the book. LIBRIX selects
    # any available inventory unit internally; no extra sticker is required.
    if isbn.strip():
        book = find_book_by_isbn(db, isbn)
        if not book:
            return RedirectResponse("/librarian/circulation?error=isbn", status_code=303)
        copy = (db.query(BookCopy).filter_by(book_id=book.id, status="Available")
                .order_by(BookCopy.id.asc()).first())
        if not copy:
            return RedirectResponse("/librarian/circulation?error=noinventory", status_code=303)
    else:
        # Backward compatibility with LIBRIX QR labels already issued.
        copy = db.query(BookCopy).filter_by(qr_code=qr_code.strip()).first()
        if not copy:
            return RedirectResponse("/librarian/circulation?error=qr", status_code=303)

    if copy.status != "Available" or db.query(Loan).filter_by(copy_id=copy.id, status="Active").first():
        return RedirectResponse("/librarian/circulation?error=unavailable", status_code=303)
    now = now_utc_naive()
    db.add(Loan(copy_id=copy.id, student_id=student.id, issued_by_id=user.id,
                due_at=now + timedelta(days=loan_days), status="Active"))
    copy.status = "Issued"
    db.commit()
    return RedirectResponse("/librarian/circulation?success=issued", status_code=303)

@router.post("/circulation/return")
def return_book(isbn: str = Form(""), qr_code: str = Form(""), student_id: int = Form(0),
                db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "librarian"))):
    if isbn.strip():
        book = find_book_by_isbn(db, isbn)
        if not book:
            return RedirectResponse("/librarian/circulation?error=isbn", status_code=303)
        query = (db.query(Loan).join(BookCopy, Loan.copy_id == BookCopy.id)
                 .filter(BookCopy.book_id == book.id, Loan.status == "Active"))
        if student_id:
            query = query.filter(Loan.student_id == student_id)
        loan = query.order_by(Loan.issued_at.asc()).first()
        if not loan:
            return RedirectResponse("/librarian/circulation?error=noactive", status_code=303)
        copy = db.get(BookCopy, loan.copy_id)
    else:
        copy = db.query(BookCopy).filter_by(qr_code=qr_code.strip()).first()
        if not copy:
            return RedirectResponse("/librarian/circulation?error=qr", status_code=303)
        loan = db.query(Loan).filter_by(copy_id=copy.id, status="Active").first()
        if not loan:
            return RedirectResponse("/librarian/circulation?error=noactive", status_code=303)
    loan.status = "Returned"
    loan.returned_at = now_utc_naive()
    loan.returned_by_id = user.id
    copy.status = "Available"
    db.commit()
    return RedirectResponse("/librarian/circulation?success=returned", status_code=303)

@router.post("/student/reservations")
def reserve_book(book_id: int = Form(...), db: Session = Depends(get_db),
                 user: User = Depends(require_roles("student"))):
    if not db.get(Book, book_id):
        raise HTTPException(404, "Book not found")
    existing = db.query(Reservation).filter_by(book_id=book_id, student_id=user.id, status="Pending").first()
    if existing:
        return RedirectResponse("/student?notice=already_reserved", status_code=303)
    db.add(Reservation(book_id=book_id, student_id=user.id, status="Pending"))
    db.commit()
    return RedirectResponse("/student?notice=reserved", status_code=303)

@router.post("/reservations/{reservation_id}/cancel")
def cancel_reservation(reservation_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_roles("student"))):
    r = db.query(Reservation).filter_by(id=reservation_id, student_id=user.id, status="Pending").first()
    if not r:
        raise HTTPException(404, "Pending reservation not found")
    r.status = "Cancelled"
    db.commit()
    return RedirectResponse("/student", status_code=303)

@router.post("/reservations/{reservation_id}/fulfil")
def fulfil_reservation(reservation_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_roles("admin", "librarian"))):
    r = db.query(Reservation).filter_by(id=reservation_id, status="Pending").first()
    if not r:
        raise HTTPException(404, "Pending reservation not found")
    r.status = "Fulfilled"
    r.fulfilled_at = now_utc_naive()
    db.commit()
    return RedirectResponse("/librarian/circulation?success=reservation", status_code=303)
