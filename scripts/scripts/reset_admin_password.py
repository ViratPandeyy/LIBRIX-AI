"""Safely reset a LIBRIX administrator password for the database configured in .env."""
from getpass import getpass

from app.database import SessionLocal
from app.models import User
from app.security import hash_password


def main():
    username = input("Admin username [admin]: ").strip().lower() or "admin"
    password = getpass("New password (minimum 12 characters): ")
    confirmation = getpass("Confirm new password: ")
    if len(password) < 12:
        raise SystemExit("Password must contain at least 12 characters.")
    if password != confirmation:
        raise SystemExit("Passwords do not match.")

    db = SessionLocal()
    try:
        admin = db.query(User).filter(
            User.username == username,
            User.role == "admin",
        ).first()
        if not admin:
            raise SystemExit(f"No administrator account found for username: {username}")
        admin.password_hash = hash_password(password)
        db.commit()
        print(f"Password reset successfully for admin account: {username}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
