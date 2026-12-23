from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from .database import Base

class Shelf(Base):
    __tablename__ = "shelves"
    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(40), unique=True, nullable=False, index=True)
    area = Column(String(100), nullable=True)
    description = Column(String(250), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    stock = relationship("BookLocation", back_populates="shelf", cascade="all, delete-orphan")

class Book(Base):
    __tablename__ = "books"
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(250), nullable=False, index=True)
    author = Column(String(180), nullable=False, default="Unknown")
    isbn = Column(String(30), nullable=True, index=True)
    publisher = Column(String(180), nullable=True)
    category = Column(String(100), nullable=True, index=True)
    publication_year = Column(Integer, nullable=True)
    language = Column(String(60), nullable=True, default="English")
    description = Column(Text, nullable=True)
    cover_url = Column(Text, nullable=True)
    spine_image_url = Column(Text, nullable=True)
    total_quantity = Column(Integer, nullable=False, default=0)
    available_quantity = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    locations = relationship("BookLocation", back_populates="book", cascade="all, delete-orphan")
    loans = relationship("Loan", back_populates="book")

class BookLocation(Base):
    """Quantity of currently shelved/available ISBN units at one shelf; no per-copy identity."""
    __tablename__ = "book_locations"
    __table_args__ = (UniqueConstraint("book_id", "shelf_id", name="uq_book_shelf"),)
    id = Column(Integer, primary_key=True, index=True)
    book_id = Column(Integer, ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True)
    shelf_id = Column(Integer, ForeignKey("shelves.id", ondelete="CASCADE"), nullable=False, index=True)
    quantity = Column(Integer, nullable=False, default=0)
    book = relationship("Book", back_populates="locations")
    shelf = relationship("Shelf", back_populates="stock")

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(80), unique=True, nullable=False, index=True)
    full_name = Column(String(160), nullable=False)
    password_hash = Column(String(300), nullable=False)
    role = Column(String(20), nullable=False, default="student", index=True)
    email = Column(String(180), nullable=True)
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class Loan(Base):
    __tablename__ = "loans"
    id = Column(Integer, primary_key=True, index=True)
    book_id = Column(Integer, ForeignKey("books.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    issued_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    issued_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    due_at = Column(DateTime(timezone=True), nullable=False)
    returned_at = Column(DateTime(timezone=True), nullable=True)
    returned_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    status = Column(String(20), nullable=False, default="Active", index=True)
    issued_from_shelf_id = Column(Integer, ForeignKey("shelves.id"), nullable=True)
    book = relationship("Book", back_populates="loans")
    student = relationship("User", foreign_keys=[student_id])
    issued_by = relationship("User", foreign_keys=[issued_by_id])
    returned_by = relationship("User", foreign_keys=[returned_by_id])
    issued_from_shelf = relationship("Shelf", foreign_keys=[issued_from_shelf_id])

class Reservation(Base):
    __tablename__ = "reservations"
    id = Column(Integer, primary_key=True, index=True)
    book_id = Column(Integer, ForeignKey("books.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    status = Column(String(20), nullable=False, default="Pending", index=True)
    fulfilled_at = Column(DateTime(timezone=True), nullable=True)
    book = relationship("Book")
    student = relationship("User")

class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_notification_dedupe_key"),)
    id = Column(Integer, primary_key=True, index=True)
    recipient_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    sender_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    title = Column(String(160), nullable=False)
    message = Column(Text, nullable=False)
    kind = Column(String(20), nullable=False, default="info")
    dedupe_key = Column(String(220), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    read_at = Column(DateTime(timezone=True), nullable=True)
    recipient = relationship("User", foreign_keys=[recipient_id])
    sender = relationship("User", foreign_keys=[sender_id])
