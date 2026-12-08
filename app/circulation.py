from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Request, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session, joinedload
from .database import get_db
from .models import Book, BookLocation, User, Loan, Reservation
from .isbn_utils import isbn_variants

router = APIRouter()

def find_book_by_isbn(db: Session, value: str):
    variants = isbn_variants(value)
    if not variants: return None
    for book in db.query(Book).filter(Book.isbn.isnot(None)).all():
        if variants.intersection(isbn_variants(book.isbn)): return book
    return None

def now_utc_naive(): return datetime.now(timezone.utc).replace(tzinfo=None)

def require_roles(*roles):
    def dependency(request: Request, db: Session = Depends(get_db)):
        uid = request.session.get("user_id")
        user = db.get(User, uid) if uid else None
        if not user or not user.is_active:
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        if user.role not in roles:
            target = {"admin":"/admin", "librarian":"/librarian", "student":"/student"}.get(user.role,"/login")
            raise HTTPException(status_code=303, headers={"Location": target})
        return user
    return dependency

@router.get("/librarian/circulation")
def circulation_page(request: Request, db: Session = Depends(get_db), user: User = Depends(require_roles("admin","librarian"))):
    loans = (db.query(Loan).options(joinedload(Loan.book), joinedload(Loan.student))
             .filter(Loan.status == "Active").order_by(Loan.due_at.asc()).all())
    reservations = (db.query(Reservation).options(joinedload(Reservation.book), joinedload(Reservation.student))
                    .filter(Reservation.status == "Pending").order_by(Reservation.id.asc()).all())
    students = db.query(User).filter_by(role="student", is_active=1).order_by(User.full_name).all()
    return request.app.state.templates.TemplateResponse("circulation.html", {"request":request,"user":user,
        "active_loans":loans,"reservations":reservations,"students":students,"error":request.query_params.get("error"),
        "success":request.query_params.get("success"),"today":now_utc_naive().date()})

@router.post("/circulation/issue")
def issue_book(isbn: str = Form(""), student_id: int = Form(...), loan_days: int = Form(14),
               db: Session = Depends(get_db), user: User = Depends(require_roles("admin","librarian"))):
    student = db.query(User).filter_by(id=student_id, role="student", is_active=1).first()
    if not student: return RedirectResponse("/librarian/circulation?error=student", status_code=303)
    if not 1 <= loan_days <= 60: return RedirectResponse("/librarian/circulation?error=days", status_code=303)
    book = find_book_by_isbn(db, isbn)
    if not book: return RedirectResponse("/librarian/circulation?error=isbn", status_code=303)
    if book.available_quantity <= 0: return RedirectResponse("/librarian/circulation?error=noinventory", status_code=303)
    location = db.query(BookLocation).filter(BookLocation.book_id==book.id, BookLocation.quantity>0).order_by(BookLocation.id).first()
    if location:
        location.quantity -= 1
        shelf_id = location.shelf_id
    else:
        shelf_id = None  # inventory may be recorded without a shelf assignment
    book.available_quantity -= 1
    now = now_utc_naive()
    db.add(Loan(book_id=book.id, student_id=student.id, issued_by_id=user.id,
                issued_from_shelf_id=shelf_id, due_at=now+timedelta(days=loan_days), status="Active"))
    db.commit()
    return RedirectResponse("/librarian/circulation?success=issued", status_code=303)

@router.post("/circulation/return")
def return_book(isbn: str = Form(""), student_id: int = Form(...), db: Session = Depends(get_db),
                user: User = Depends(require_roles("admin","librarian"))):
    book = find_book_by_isbn(db, isbn)
    if not book: return RedirectResponse("/librarian/circulation?error=isbn", status_code=303)
    loan = (db.query(Loan).filter_by(book_id=book.id, student_id=student_id, status="Active")
            .order_by(Loan.issued_at.asc()).first())
    if not loan: return RedirectResponse("/librarian/circulation?error=noactive", status_code=303)
    loan.status="Returned"; loan.returned_at=now_utc_naive(); loan.returned_by_id=user.id
    book.available_quantity += 1
    if loan.issued_from_shelf_id:
        location = db.query(BookLocation).filter_by(book_id=book.id, shelf_id=loan.issued_from_shelf_id).first()
        if location: location.quantity += 1
        else: db.add(BookLocation(book_id=book.id, shelf_id=loan.issued_from_shelf_id, quantity=1))
    db.commit()
    return RedirectResponse("/librarian/circulation?success=returned", status_code=303)

@router.post("/student/reservations")
def reserve_book(book_id: int = Form(...), db: Session = Depends(get_db), user: User = Depends(require_roles("student"))):
    if not db.get(Book, book_id): raise HTTPException(404,"Book not found")
    existing=db.query(Reservation).filter_by(book_id=book_id,student_id=user.id,status="Pending").first()
    if existing: return RedirectResponse("/student?notice=already_reserved",status_code=303)
    db.add(Reservation(book_id=book_id,student_id=user.id,status="Pending")); db.commit()
    return RedirectResponse("/student?notice=reserved",status_code=303)

@router.post("/reservations/{reservation_id}/cancel")
def cancel_reservation(reservation_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("student"))):
    r=db.query(Reservation).filter_by(id=reservation_id,student_id=user.id,status="Pending").first()
    if not r: raise HTTPException(404,"Pending reservation not found")
    r.status="Cancelled"; db.commit(); return RedirectResponse("/student",status_code=303)

@router.post("/reservations/{reservation_id}/fulfil")
def fulfil_reservation(reservation_id:int,db:Session=Depends(get_db),user:User=Depends(require_roles("admin","librarian"))):
    r=db.query(Reservation).filter_by(id=reservation_id,status="Pending").first()
    if not r: raise HTTPException(404,"Pending reservation not found")
    r.status="Fulfilled"; r.fulfilled_at=now_utc_naive(); db.commit()
    return RedirectResponse("/librarian/circulation?success=reservation",status_code=303)
