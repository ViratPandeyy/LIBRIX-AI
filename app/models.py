from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey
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
    copies = relationship("BookCopy", back_populates="shelf")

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
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    copies = relationship("BookCopy", back_populates="book", cascade="all, delete-orphan")

class BookCopy(Base):
    __tablename__ = "book_copies"
    id = Column(Integer, primary_key=True, index=True)
    book_id = Column(Integer, ForeignKey("books.id"), nullable=False, index=True)
    accession_number = Column(String(80), unique=True, nullable=False, index=True)
    qr_code = Column(String(100), unique=True, nullable=False, index=True)
    shelf_id = Column(Integer, ForeignKey("shelves.id"), nullable=True)
    status = Column(String(20), nullable=False, default="Available", index=True)
    notes = Column(String(250), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    book = relationship("Book", back_populates="copies")
    shelf = relationship("Shelf", back_populates="copies")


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
    copy_id = Column(Integer, ForeignKey("book_copies.id"), nullable=False, index=True)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    issued_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    issued_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    due_at = Column(DateTime(timezone=True), nullable=False)
    returned_at = Column(DateTime(timezone=True), nullable=True)
    returned_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    status = Column(String(20), nullable=False, default="Active", index=True)
    copy = relationship("BookCopy")
    student = relationship("User", foreign_keys=[student_id])
    issued_by = relationship("User", foreign_keys=[issued_by_id])
    returned_by = relationship("User", foreign_keys=[returned_by_id])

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
