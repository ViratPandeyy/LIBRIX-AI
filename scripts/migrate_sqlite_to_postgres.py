#!/usr/bin/env python3
"""One-time conversion of the legacy copy-based SQLite database to ISBN quantities.
Run only after backing up SQLite and setting LIBRIX_DATABASE_URL to an EMPTY Neon DB.
The source is read-only; target writes are transactional and row/quantity counts verified.
"""
import argparse, os, sqlite3, sys
from datetime import datetime
from pathlib import Path
from collections import defaultdict
from sqlalchemy import create_engine, select, func, text, inspect
from dotenv import load_dotenv
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT));load_dotenv(ROOT/'.env')

def parse_datetime(value):
    if value is None or isinstance(value, datetime): return value
    return datetime.fromisoformat(str(value).replace('Z', '+00:00'))

def parse_datetime_fields(row, fields):
    return {**row, **{field: parse_datetime(row.get(field)) for field in fields}}
from app.database import DATABASE_URL, Base
from app import models

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--source',required=True);args=parser.parse_args()
    source=Path(args.source).expanduser().resolve()
    if not source.is_file():parser.error('Source SQLite database does not exist.')
    if DATABASE_URL.startswith('sqlite'):parser.error('LIBRIX_DATABASE_URL must point to Neon PostgreSQL.')
    raw=sqlite3.connect(f'file:{source}?mode=ro',uri=True);raw.row_factory=sqlite3.Row
    integrity=raw.execute('PRAGMA integrity_check').fetchone()[0]
    if integrity!='ok':raise RuntimeError(f'Source integrity check failed: {integrity}')
    fk_issues=raw.execute('PRAGMA foreign_key_check').fetchall()
    if fk_issues:raise RuntimeError(f'Source has {len(fk_issues)} foreign-key violation(s); migration stopped.')
    required={'books','book_copies','users','loans','reservations','shelves'}
    present={r['name'] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if required-present:raise RuntimeError('Legacy source is missing: '+', '.join(sorted(required-present)))
    books=[dict(r) for r in raw.execute('SELECT * FROM books')]
    copies=[dict(r) for r in raw.execute('SELECT * FROM book_copies')]
    users=[dict(r) for r in raw.execute('SELECT * FROM users')]
    loans=[dict(r) for r in raw.execute('SELECT * FROM loans')]
    shelves=[dict(r) for r in raw.execute('SELECT * FROM shelves')]
    reservations=[dict(r) for r in raw.execute('SELECT * FROM reservations')]
    raw.close()
    copy_by_id={c['id']:c for c in copies}; total=defaultdict(int);available=defaultdict(int);locations=defaultdict(int)
    for c in copies:
        total[c['book_id']]+=1
        if c['status']=='Available':
            available[c['book_id']]+=1
            if c.get('shelf_id') is not None:locations[(c['book_id'],c['shelf_id'])]+=1
    # Check active loan rows correspond to issued legacy copies.
    active_by_book=defaultdict(int)
    for loan in loans:
        if loan['status']=='Active':
            cp=copy_by_id.get(loan['copy_id'])
            if not cp:raise RuntimeError(f"Loan {loan['id']} references missing legacy copy.")
            active_by_book[cp['book_id']]+=1
    for b in books:
        if active_by_book[b['id']]>total[b['id']]-available[b['id']]:
            raise RuntimeError(f"Inconsistent inventory for book id {b['id']}: active loans exceed non-available units.")
    target=create_engine(DATABASE_URL,pool_pre_ping=True,future=True)
    try:
        existing_tables=set(inspect(target).get_table_names())
        app_tables=set(Base.metadata.tables.keys())
        overlap=existing_tables & app_tables
        if overlap:
            raise RuntimeError('Neon already contains LIBRIX tables ('+', '.join(sorted(overlap))+'). Use a new empty Neon database/branch; migration stopped before changing it.')
        Base.metadata.create_all(target)
        with target.begin() as conn:
            counts={name:conn.execute(select(func.count()).select_from(Base.metadata.tables[name])).scalar_one() for name in Base.metadata.tables}
            populated={k:v for k,v in counts.items() if v}
            if populated:raise RuntimeError('Neon target is not empty; migration stopped. Existing rows: '+str(populated))
            # Insert parent records first, preserving IDs and password hashes.
            shelves=[parse_datetime_fields(r,['created_at']) for r in shelves]
            users=[parse_datetime_fields(r,['created_at']) for r in users]
            reservations=[parse_datetime_fields(r,['created_at','fulfilled_at']) for r in reservations]
            if shelves:conn.execute(Base.metadata.tables['shelves'].insert(),shelves)
            converted=[]
            for b in books:
                row={k:b.get(k) for k in ['id','title','author','isbn','publisher','category','publication_year','language','description','created_at']}
                row['created_at']=parse_datetime(b.get('created_at'))
                row['total_quantity']=total[b['id']];row['available_quantity']=available[b['id']];converted.append(row)
            if converted:conn.execute(Base.metadata.tables['books'].insert(),converted)
            if users:conn.execute(Base.metadata.tables['users'].insert(),users)
            loc_rows=[{'book_id':bid,'shelf_id':sid,'quantity':qty} for (bid,sid),qty in locations.items() if qty]
            if loc_rows:conn.execute(Base.metadata.tables['book_locations'].insert(),loc_rows)
            new_loans=[]
            for l in loans:
                cp=copy_by_id.get(l['copy_id'])
                if not cp:raise RuntimeError(f"Loan {l['id']} references missing copy {l['copy_id']}.")
                new_loans.append({'id':l['id'],'book_id':cp['book_id'],'student_id':l['student_id'],'issued_by_id':l['issued_by_id'],
                    'issued_at':parse_datetime(l['issued_at']),'due_at':parse_datetime(l['due_at']),'returned_at':parse_datetime(l['returned_at']),'returned_by_id':l['returned_by_id'],
                    'status':l['status'],'issued_from_shelf_id':cp.get('shelf_id')})
            if new_loans:conn.execute(Base.metadata.tables['loans'].insert(),new_loans)
            if reservations:conn.execute(Base.metadata.tables['reservations'].insert(),reservations)
            if target.dialect.name == 'postgresql':
                for name in Base.metadata.tables:
                    conn.execute(text(f"SELECT setval(pg_get_serial_sequence('{name}', 'id'), COALESCE((SELECT MAX(id) FROM {name}), 1), (SELECT MAX(id) IS NOT NULL FROM {name}))"))
        with target.connect() as conn:
            target_books=conn.execute(select(func.count()).select_from(Base.metadata.tables['books'])).scalar_one()
            target_users=conn.execute(select(func.count()).select_from(Base.metadata.tables['users'])).scalar_one()
            target_loans=conn.execute(select(func.count()).select_from(Base.metadata.tables['loans'])).scalar_one()
            target_res=conn.execute(select(func.count()).select_from(Base.metadata.tables['reservations'])).scalar_one()
            target_total=conn.execute(select(func.coalesce(func.sum(Base.metadata.tables['books'].c.total_quantity),0))).scalar_one()
            target_avail=conn.execute(select(func.coalesce(func.sum(Base.metadata.tables['books'].c.available_quantity),0))).scalar_one()
        expected=(len(books),len(users),len(loans),len(reservations),sum(total.values()),sum(available.values()))
        actual=(target_books,target_users,target_loans,target_res,target_total,target_avail)
        if expected!=actual:raise RuntimeError(f'Post-migration verification mismatch. expected={expected}; actual={actual}')
        print('Migration successful. Source SQLite integrity: ok.')
        print(f'Books: {target_books}; users: {target_users}; loans: {target_loans}; reservations: {target_res}.')
        print(f'Total quantity: {target_total}; available quantity: {target_avail}; issued loans: {sum(active_by_book.values())}.')
        print('ISBN quantity model verified. Source database was not modified.')
    finally:target.dispose()
if __name__=='__main__':main()
