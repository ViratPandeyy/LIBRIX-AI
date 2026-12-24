"""Safe preparation and confirmation helpers for librarian book issuing."""
import re
from datetime import datetime, timedelta, timezone
from sqlalchemy import or_
from ..models import Book, BookLocation, User, Loan, Notification, Reservation


def prepare_issue(db, book_query: str, student_query: str, loan_days: int = 14):
    book_query = (book_query or "").strip()
    student_query = (student_query or "").strip()
    try:
        loan_days = int(loan_days)
    except (TypeError, ValueError):
        return {"error": "Loan duration must be a whole number of days."}
    if not 1 <= loan_days <= 60:
        return {"error": "Loan duration must be between 1 and 60 days."}
    if len(book_query) < 2 or len(student_query) < 2:
        return {"error": "I need both a book title and a student's name."}

    book_term = f"%{book_query[:120]}%"
    books = db.query(Book).filter(Book.title.ilike(book_term)).order_by(Book.title).limit(6).all()
    if len(books) != 1:
        return {"error": "I couldn't identify one exact book. Please provide a more specific title.",
                "matches": [{"title": b.title, "author": b.author, "available": b.available_quantity} for b in books]}
    book = books[0]

    student_term = f"%{student_query[:120]}%"
    students = db.query(User).filter(
        User.role == "student", User.is_active == 1,
        or_(User.full_name.ilike(student_term), User.username.ilike(student_term))
    ).order_by(User.full_name).limit(6).all()
    if len(students) != 1:
        return {"error": "I couldn't identify one exact active student. Please provide the student's full name or username.",
                "matches": [{"full_name": s.full_name, "username": s.username} for s in students]}
    student = students[0]
    if book.available_quantity <= 0:
        return {"error": f'"{book.title}" has no available copies right now.'}

    due = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=loan_days)
    return {
        "pending_action": {
            "action": "issue_book", "book_id": book.id, "student_id": student.id,
            "loan_days": loan_days, "book_title": book.title, "student_name": student.full_name,
            "due_at": due.isoformat()
        }
    }


def confirm_issue(db, action, librarian):
    if not isinstance(action, dict) or action.get("action") != "issue_book":
        raise ValueError("No valid pending issue action was found. Please prepare it again.")
    book = db.query(Book).filter(Book.id == action.get("book_id")).with_for_update().first()
    student = db.query(User).filter_by(id=action.get("student_id"), role="student", is_active=1).first()
    days = int(action.get("loan_days", 0))
    if not book or not student:
        raise ValueError("The selected book or active student account no longer exists.")
    if not 1 <= days <= 60:
        raise ValueError("The loan duration is invalid. Please prepare the issue again.")
    if book.available_quantity <= 0:
        raise ValueError("No copies are currently available. The issue was not recorded.")

    location = db.query(BookLocation).filter(
        BookLocation.book_id == book.id, BookLocation.quantity > 0
    ).order_by(BookLocation.id).with_for_update().first()
    if location:
        location.quantity -= 1
        shelf_id = location.shelf_id
    else:
        shelf_id = None

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    loan = Loan(book_id=book.id, student_id=student.id, issued_by_id=librarian.id,
                issued_from_shelf_id=shelf_id, issued_at=now,
                due_at=now + timedelta(days=days), status="Active")
    book.available_quantity -= 1
    db.add(loan)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"book": book.title, "student": student.full_name, "due_at": loan.due_at.isoformat()}



def prepare_notification(db, title: str, message: str, audience: str, student_ids):
    """Validate and stage an in-app notification; sending requires librarian confirmation."""
    title = (title or "").strip()[:160]
    message = (message or "").strip()
    audience = (audience or "").strip().lower()
    if not title or not message:
        return {"error": "A notification title and message are required."}
    if len(message) > 5000:
        return {"error": "The notification message must be 5,000 characters or fewer."}
    if audience not in ("one", "selected", "all"):
        return {"error": "Choose one student, selected students, or all students."}
    if not isinstance(student_ids, list):
        return {"error": "Student recipients must be a list."}
    ids = []
    for value in student_ids:
        try:
            number = int(value)
        except (TypeError, ValueError):
            return {"error": "One or more student selections are invalid."}
        if number not in ids:
            ids.append(number)
    if audience == "one" and len(ids) != 1:
        return {"error": "A personal notification must identify exactly one student."}
    if audience == "selected" and not ids:
        return {"error": "Select at least one student for this notification."}
    query = db.query(User).filter(User.role == "student", User.is_active == 1)
    if audience == "all":
        targets = query.order_by(User.full_name).all()
    else:
        targets = query.filter(User.id.in_(ids)).order_by(User.full_name).all()
        if len(targets) != len(ids):
            return {"error": "One or more selected students are unavailable or inactive. Please identify the recipients again."}
    if not targets:
        return {"error": "There are no active student accounts to notify."}
    return {"pending_action": {
        "action": "send_notification",
        "title": title,
        "message": message,
        "audience": audience,
        "student_ids": [student.id for student in targets],
        "student_names": [student.full_name for student in targets],
        "recipient_count": len(targets)
    }}


def confirm_notification(db, action, librarian):
    """Send a previously prepared in-app notification after explicit confirmation."""
    if not isinstance(action, dict) or action.get("action") != "send_notification":
        raise ValueError("No valid pending notification was found. Please prepare it again.")
    title = str(action.get("title", "")).strip()[:160]
    message = str(action.get("message", "")).strip()
    audience = action.get("audience")
    ids = action.get("student_ids")
    if not title or not message or len(message) > 5000 or not isinstance(ids, list) or not ids:
        raise ValueError("The pending notification is invalid. Please prepare it again.")
    query = db.query(User).filter(User.role == "student", User.is_active == 1)
    if audience == "all":
        targets = query.all()
    elif audience in ("one", "selected"):
        unique_ids = list(dict.fromkeys(int(value) for value in ids))
        if audience == "one" and len(unique_ids) != 1:
            raise ValueError("The personal recipient selection is invalid.")
        targets = query.filter(User.id.in_(unique_ids)).all()
        if len(targets) != len(unique_ids):
            raise ValueError("One or more recipients are no longer active. Nothing was sent.")
    else:
        raise ValueError("The notification audience is invalid.")
    if not targets:
        raise ValueError("There are no active students to notify.")
    db.add_all([
        Notification(recipient_id=student.id, sender_id=librarian.id,
                     title=title, message=message, kind="info")
        for student in targets
    ])
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"title": title, "recipient_count": len(targets),
            "audience": audience, "student_names": [student.full_name for student in targets]}


def prepare_reservation(db, book_query: str, student_query: str):
    """Validate and stage a reservation; librarian confirmation is required."""
    book_query = (book_query or "").strip()
    student_query = (student_query or "").strip()
    if len(book_query) < 2 or len(student_query) < 2:
        return {"error": "I need both a book title and the student's name."}
    term = f"%{book_query[:120]}%"
    books = db.query(Book).filter(Book.title.ilike(term)).order_by(Book.title).limit(6).all()
    if len(books) != 1:
        return {"error": "I couldn't identify one exact book. Please provide a more specific title.",
                "matches": [{"title": b.title, "author": b.author, "available": b.available_quantity} for b in books]}
    student_term = f"%{student_query[:120]}%"
    students = db.query(User).filter(
        User.role == "student", User.is_active == 1,
        or_(User.full_name.ilike(student_term), User.username.ilike(student_term))
    ).order_by(User.full_name).limit(6).all()
    if len(students) != 1:
        return {"error": "I couldn't identify one exact active student. Please provide the student's full name or username.",
                "matches": [{"full_name": s.full_name, "username": s.username} for s in students]}
    book, student = books[0], students[0]
    if book.available_quantity <= 0:
        return {"error": f'"{book.title}" has no available copies, so a reservation cannot be placed.'}
    existing = db.query(Reservation).filter(
        Reservation.book_id == book.id, Reservation.student_id == student.id,
        Reservation.status == "Pending"
    ).first()
    if existing:
        return {"error": f'{student.full_name} already has a pending reservation for "{book.title}".'}
    return {"pending_action": {
        "action": "create_reservation", "book_id": book.id, "student_id": student.id,
        "book_title": book.title, "student_name": student.full_name
    }}


def confirm_reservation(db, action, librarian):
    """Create a prepared reservation after explicit librarian confirmation."""
    if not isinstance(action, dict) or action.get("action") != "create_reservation":
        raise ValueError("No valid pending reservation was found. Please prepare it again.")
    book = db.query(Book).filter(Book.id == action.get("book_id")).with_for_update().first()
    student = db.query(User).filter_by(id=action.get("student_id"), role="student", is_active=1).first()
    if not book or not student:
        raise ValueError("The selected book or active student account no longer exists.")
    if book.available_quantity <= 0:
        raise ValueError("No copies are currently available. The reservation was not created.")
    existing = db.query(Reservation).filter(
        Reservation.book_id == book.id, Reservation.student_id == student.id,
        Reservation.status == "Pending"
    ).first()
    if existing:
        raise ValueError("This student already has a pending reservation for this book.")
    reservation = Reservation(book_id=book.id, student_id=student.id, status="Pending")
    db.add(reservation)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"book": book.title, "student": student.full_name, "reservation_id": reservation.id}



def prepare_shelf_audit_apply(db, shelf_code: str, isbns):
    """Stage a reviewed shelf audit; no inventory changes occur until confirmation."""
    from .database_tools import compare_shelf_audit
    if not isinstance(isbns, list) or not isbns or len(isbns) > 5000:
        return {"error": "Provide the reviewed ISBN scan list (up to 5,000 entries)."}
    code = (shelf_code or "").strip()
    shelf = db.query(__import__("app.models", fromlist=["Shelf"]).Shelf).filter_by(code=code).first()
    if not shelf:
        return {"error": f'No shelf named "{code}" was found.'}
    audit = compare_shelf_audit(db, code, isbns)
    if "error" in audit:
        return audit
    if not any(item["isbn"] for item in audit.get("results", [])):
        return {"error": "No scanned ISBNs matched catalogue records. Nothing can be applied."}
    return {"pending_action": {
        "action": "apply_shelf_audit",
        "shelf_id": shelf.id,
        "shelf_code": shelf.code,
        "isbns": [str(value).strip() for value in isbns if str(value or "").strip()],
        "summary": {
            "scanned_units": audit["scanned_units"],
            "expected_units": audit["expected_units"],
            "issue_count": audit["issue_count"]
        }
    }}


def confirm_shelf_audit_apply(db, action):
    """Apply a confirmed audit count while preserving total and available book inventory."""
    from .database_tools import compare_shelf_audit
    from ..models import Shelf
    from sqlalchemy import func
    if not isinstance(action, dict) or action.get("action") != "apply_shelf_audit":
        raise ValueError("No valid shelf audit is awaiting confirmation.")
    shelf = db.query(Shelf).filter_by(id=action.get("shelf_id")).with_for_update().first()
    if not shelf or shelf.code != action.get("shelf_code"):
        raise ValueError("The selected shelf no longer exists. Prepare the audit again.")
    isbns = action.get("isbns")
    if not isinstance(isbns, list) or not isbns or len(isbns) > 5000:
        raise ValueError("The saved audit scan list is invalid.")
    audit = compare_shelf_audit(db, shelf.code, isbns)
    scanned = {}
    for value in isbns:
        raw = str(value or "").strip()
        if not raw:
            continue
        digits = "".join(ch for ch in raw if ch.isdigit())
        book = db.query(Book).filter(Book.isbn == raw).first()
        if not book and digits:
            book = db.query(Book).filter(Book.isbn == digits).first()
        if book:
            scanned[book.id] = scanned.get(book.id, 0) + 1
    if not scanned:
        raise ValueError("No scanned ISBNs match catalogue records. No shelf changes were made.")
    existing = db.query(BookLocation).filter_by(shelf_id=shelf.id).with_for_update().all()
    old = {loc.book_id: loc for loc in existing}
    affected = set(old) | set(scanned)
    for book_id in affected:
        book = db.query(Book).filter_by(id=book_id).with_for_update().first()
        if not book:
            continue
        other_total = db.query(func.coalesce(func.sum(BookLocation.quantity), 0)).filter(
            BookLocation.book_id == book_id, BookLocation.shelf_id != shelf.id
        ).scalar() or 0
        if other_total + scanned.get(book_id, 0) > book.available_quantity:
            raise ValueError("Approved shelf count would exceed available inventory for " + book.title)
    for book_id in affected:
        quantity = scanned.get(book_id, 0)
        location = old.get(book_id)
        if quantity > 0:
            if location:
                location.quantity = quantity
            else:
                db.add(BookLocation(book_id=book_id, shelf_id=shelf.id, quantity=quantity))
        elif location:
            db.delete(location)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"shelf": shelf.code, "updated": len(affected),
            "message": "Approved shelf quantities were saved. Total book inventory was not changed."}
