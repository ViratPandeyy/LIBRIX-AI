"""Read-only database tools for the LIBRIX librarian assistant.

These functions deliberately return database facts only. An AI model may later
choose which tool to call, but it must never fabricate catalogue or circulation
records. Write operations are kept out of this module.
"""
from datetime import datetime
from sqlalchemy import or_, func
from sqlalchemy.orm import joinedload

from ..models import Book, BookLocation, Shelf, User, Loan, Reservation, Notification


def _date(value):
    return value.isoformat() if value else None


def _book_summary(book):
    return {
        "id": book.id,
        "title": book.title,
        "author": book.author,
        "isbn": book.isbn,
        "category": book.category,
        "total_quantity": book.total_quantity,
        "available_quantity": book.available_quantity,
    }


def search_books(db, query: str, limit: int = 10):
    query = (query or "").strip()
    if len(query) < 2:
        return {"error": "Enter at least two characters to search for a book."}
    term = f"%{query[:120]}%"
    books = db.query(Book).filter(or_(
        Book.title.ilike(term), Book.author.ilike(term), Book.isbn.ilike(term),
        Book.category.ilike(term), Book.description.ilike(term),
        Book.publisher.ilike(term)
    )).order_by(Book.title.asc()).limit(min(max(limit, 1), 20)).all()
    return {"count": len(books), "books": [_book_summary(book) for book in books]}


def shelf_contents(db, shelf_code: str):
    code = (shelf_code or "").strip()
    if not code:
        return {"error": "Provide a shelf code, for example A-01."}
    shelves = db.query(Shelf).filter(Shelf.code.ilike(code)).all()
    if not shelves:
        return {"count": 0, "shelves": []}
    result = []
    for shelf in shelves:
        rows = db.query(BookLocation).options(joinedload(BookLocation.book)).filter(
            BookLocation.shelf_id == shelf.id, BookLocation.quantity > 0
        ).order_by(BookLocation.id.asc()).all()
        result.append({
            "code": shelf.code,
            "area": shelf.area,
            "description": shelf.description,
            "total_units": sum(row.quantity for row in rows),
            "books": [{
                **_book_summary(row.book),
                "quantity_on_shelf": row.quantity,
            } for row in rows if row.book],
        })
    return {"count": len(result), "shelves": result}


def find_students(db, name: str, limit: int = 10):
    name = (name or "").strip()
    if len(name) < 2:
        return {"error": "Enter at least two characters of the student's name."}
    term = f"%{name[:120]}%"
    students = db.query(User).filter(
        User.role == "student", User.is_active == 1,
        or_(User.full_name.ilike(term), User.username.ilike(term))
    ).order_by(User.full_name.asc()).limit(min(max(limit, 1), 20)).all()
    return {
        "count": len(students),
        "students": [{"id": s.id, "full_name": s.full_name, "username": s.username}
                     for s in students],
    }


def student_record(db, student_id: int):
    student = db.query(User).filter(
        User.id == student_id, User.role == "student"
    ).first()
    if not student:
        return {"error": "Student record not found."}
    loans = db.query(Loan).options(joinedload(Loan.book)).filter(
        Loan.student_id == student.id
    ).order_by(Loan.issued_at.desc()).limit(50).all()
    reservations = db.query(Reservation).options(joinedload(Reservation.book)).filter(
        Reservation.student_id == student.id
    ).order_by(Reservation.created_at.desc()).limit(50).all()
    return {
        "student": {"id": student.id, "full_name": student.full_name,
                    "username": student.username, "active": bool(student.is_active)},
        "loans": [{
            "book": loan.book.title if loan.book else None,
            "author": loan.book.author if loan.book else None,
            "status": loan.status,
            "issued_at": _date(loan.issued_at),
            "due_at": _date(loan.due_at),
            "returned_at": _date(loan.returned_at),
            "overdue": bool(loan.status == "Active" and loan.due_at
                            and loan.due_at.date() < datetime.now().date()),
        } for loan in loans],
        "reservations": [{
            "book": item.book.title if item.book else None,
            "status": item.status,
            "created_at": _date(item.created_at),
        } for item in reservations],
    }


def active_loans(db, overdue_only: bool = False, limit: int = 50):
    query = db.query(Loan).options(
        joinedload(Loan.book), joinedload(Loan.student)
    ).filter(Loan.status == "Active")
    if overdue_only:
        query = query.filter(func.date(Loan.due_at) < datetime.now().date())
    loans = query.order_by(Loan.due_at.asc()).limit(min(max(limit, 1), 100)).all()
    return {
        "count": len(loans),
        "loans": [{
            "loan_id": loan.id,
            "book": loan.book.title if loan.book else None,
            "student": loan.student.full_name if loan.student else None,
            "username": loan.student.username if loan.student else None,
            "issued_at": _date(loan.issued_at),
            "due_at": _date(loan.due_at),
            "overdue": bool(loan.due_at and loan.due_at.date() < datetime.now().date()),
        } for loan in loans],
    }


def reservations(db, status: str = "Pending", limit: int = 50):
    allowed = {"pending", "fulfilled", "cancelled"}
    status_key = (status or "Pending").strip().lower()
    if status_key not in allowed:
        return {"error": "Status must be Pending, Fulfilled, or Cancelled."}
    rows = db.query(Reservation).options(
        joinedload(Reservation.book), joinedload(Reservation.student)
    ).filter(func.lower(Reservation.status) == status_key).order_by(
        Reservation.created_at.asc()
    ).limit(min(max(limit, 1), 100)).all()
    return {
        "count": len(rows),
        "reservations": [{
            "reservation_id": row.id,
            "book": row.book.title if row.book else None,
            "student": row.student.full_name if row.student else None,
            "username": row.student.username if row.student else None,
            "status": row.status,
            "created_at": _date(row.created_at),
        } for row in rows],
    }


def inventory_summary(db):
    books = db.query(func.count(Book.id)).scalar() or 0
    total = db.query(func.coalesce(func.sum(Book.total_quantity), 0)).scalar() or 0
    available = db.query(func.coalesce(func.sum(Book.available_quantity), 0)).scalar() or 0
    issued = db.query(func.count(Loan.id)).filter(Loan.status == "Active").scalar() or 0
    shelf_count = db.query(func.count(Shelf.id)).scalar() or 0
    return {
        "title_records": books,
        "total_copies": total,
        "available_copies": available,
        "active_loans": issued,
        "shelf_count": shelf_count,
        "unaccounted_copies": max(total - available - issued, 0),
        "note": "Shelf locations track available quantities by ISBN, not individual copy identities.",
    }



def view_notifications(db, student_name: str = "", unread_only: bool = False, limit: int = 30):
    """List recent in-app notifications, optionally for one student or unread only."""
    query = db.query(Notification).join(User, Notification.recipient_id == User.id).filter(
        User.role == "student"
    )
    name = (student_name or "").strip()
    if name:
        term = f"%{name[:120]}%"
        matches = db.query(User).filter(
            User.role == "student",
            or_(User.full_name.ilike(term), User.username.ilike(term))
        ).all()
        if not matches:
            return {"count": 0, "notifications": [], "message": "No matching student found."}
        if len(matches) > 1:
            return {"ambiguous_students": [
                {"full_name": item.full_name, "username": item.username} for item in matches[:10]
            ], "message": "More than one student matches. Ask the librarian to specify the student."}
        query = query.filter(Notification.recipient_id == matches[0].id)
    if unread_only:
        query = query.filter(Notification.read_at.is_(None))
    rows = query.order_by(Notification.created_at.desc()).limit(min(max(int(limit or 30), 1), 100)).all()
    return {
        "count": len(rows),
        "notifications": [{
            "notification_id": row.id,
            "student": row.recipient.full_name if row.recipient else "Unknown student",
            "username": row.recipient.username if row.recipient else None,
            "title": row.title,
            "message": row.message,
            "created_at": _date(row.created_at),
            "status": "Unread" if row.read_at is None else "Read",
        } for row in rows],
    }


def mark_notification_read(db, notification_id: int):
    """Mark one exact in-app notification as read."""
    try:
        notification_id = int(notification_id)
    except (TypeError, ValueError):
        return {"error": "A valid notification number is required."}
    row = db.query(Notification).filter(Notification.id == notification_id).first()
    if not row:
        return {"error": "Notification not found."}
    if row.read_at is None:
        row.read_at = datetime.now()
        db.commit()
    return {
        "success": True,
        "title": row.title,
        "student": row.recipient.full_name if row.recipient else "Unknown student",
        "message": "Notification marked as read.",
    }


def run_read_tool(db, tool_name: str, arguments: dict):
    """Dispatch only explicitly allowlisted read-only librarian tools."""
    args = arguments if isinstance(arguments, dict) else {}
    def _limit(value, default):
        try:
            return min(max(int(value), 1), 100)
        except (TypeError, ValueError):
            return default
    def _flag(value):
        return value is True or (isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"})
    if tool_name == "search_books":
        return search_books(db, args.get("query", ""), _limit(args.get("limit", 10), 10))
    if tool_name == "shelf_contents":
        return shelf_contents(db, args.get("shelf_code", ""))
    if tool_name == "list_shelves":
        return list_shelves(db)
    if tool_name == "compare_shelf_audit":
        return compare_shelf_audit(db, args.get("shelf_code", ""), args.get("isbns", []))
    if tool_name == "find_students":
        return find_students(db, args.get("name", ""), _limit(args.get("limit", 10), 10))
    if tool_name == "student_record":
        try:
            student_id = int(args.get("student_id"))
        except (TypeError, ValueError):
            return {"error": "A valid student ID is required."}
        return student_record(db, student_id)
    if tool_name == "active_loans":
        return active_loans(db, _flag(args.get("overdue_only", False)), _limit(args.get("limit", 50), 50))
    if tool_name == "reservations":
        return reservations(db, args.get("status", "Pending"), args.get("limit", 50))
    if tool_name == "inventory_summary":
        return inventory_summary(db)
    if tool_name == "view_notifications":
        return view_notifications(db, args.get("student_name", ""), _flag(args.get("unread_only", False)), _limit(args.get("limit", 30), 30))
    if tool_name == "mark_notification_read":
        return mark_notification_read(db, args.get("notification_id"))
    return {"error": "Unknown or unavailable tool."}



def list_shelves(db):
    """List shelf codes and their assigned available quantities."""
    shelves = db.query(Shelf).order_by(Shelf.code.asc()).all()
    result = []
    for shelf in shelves:
        rows = db.query(BookLocation).filter(
            BookLocation.shelf_id == shelf.id, BookLocation.quantity > 0
        ).all()
        result.append({
            "code": shelf.code,
            "area": shelf.area,
            "description": shelf.description,
            "book_titles": len(rows),
            "total_units": sum(row.quantity for row in rows),
        })
    return {"count": len(result), "shelves": result}


def compare_shelf_audit(db, shelf_code: str, isbns):
    """Read-only comparison using the same quantity rules as the web audit."""
    code = (shelf_code or "").strip()
    if not code:
        return {"error": "Provide a shelf code, for example A-01."}
    if not isinstance(isbns, list) or len(isbns) > 5000:
        return {"error": "Provide a scan list containing no more than 5,000 ISBN entries."}
    shelf = db.query(Shelf).filter(Shelf.code.ilike(code)).first()
    if not shelf:
        return {"error": f'No shelf named "{code}" was found. Use list_shelves to see registered shelves.'}
    scanned, unknown = {}, {}
    for raw in isbns:
        value = str(raw or "").strip()
        if not value:
            continue
        digits = "".join(ch for ch in value if ch.isdigit())
        normalized = digits or value
        book = db.query(Book).filter(Book.isbn == value).first()
        if not book and digits:
            book = db.query(Book).filter(Book.isbn == digits).first()
        if book:
            scanned[book.id] = scanned.get(book.id, 0) + 1
        else:
            unknown[normalized] = unknown.get(normalized, 0) + 1
    expected_rows = db.query(BookLocation.book_id, func.sum(BookLocation.quantity)).filter(
        BookLocation.shelf_id == shelf.id, BookLocation.quantity > 0
    ).group_by(BookLocation.book_id).all()
    expected = {book_id: int(qty) for book_id, qty in expected_rows}
    results = []
    for book_id in sorted(set(expected) | set(scanned)):
        book = db.get(Book, book_id)
        if not book:
            continue
        exp, got = expected.get(book_id, 0), scanned.get(book_id, 0)
        elsewhere = db.query(Shelf.code, func.sum(BookLocation.quantity)).join(
            BookLocation, Shelf.id == BookLocation.shelf_id
        ).filter(BookLocation.book_id == book_id, Shelf.id != shelf.id,
                 BookLocation.quantity > 0).group_by(Shelf.code).all()
        other = [f"{shelf_code} ({qty})" for shelf_code, qty in elsewhere]
        if exp == got:
            status, detail = "Matched", "Scanned quantity matches the shelf record."
        elif exp == 0 and got > 0:
            status = "Possibly misplaced" if other else "Unassigned location"
            detail = ("Expected at " + ", ".join(other)) if other else "No expected shelf location is assigned."
        elif got < exp:
            status, detail = "Short on shelf", f"{exp-got} expected copy/copies were not scanned."
        else:
            status = "Extra scanned"
            detail = f"{got-exp} more copy/copies scanned than expected." + (
                " Other assigned locations: " + ", ".join(other) if other else "")
        results.append({"title": book.title, "isbn": book.isbn or "", "expected": exp,
                        "scanned": got, "status": status, "detail": detail})
    unknown_rows = [{"isbn": isbn, "count": count} for isbn, count in sorted(unknown.items())]
    return {
        "shelf": shelf.code,
        "expected_units": sum(expected.values()),
        "scanned_units": sum(scanned.values()) + sum(unknown.values()),
        "matched_titles": sum(item["status"] == "Matched" for item in results),
        "issue_count": sum(item["status"] != "Matched" for item in results) + len(unknown_rows),
        "results": results,
        "unknown": unknown_rows,
        "note": "Read-only audit. No shelf quantities or inventory records were changed."
    }
