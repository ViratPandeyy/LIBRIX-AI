# LIBRIX AI — free cloud deployment preparation

This package is prepared for Render (free web service) + Neon PostgreSQL (free database) + a private GitHub repository.

## Important limits

- Render's free web service can sleep when idle, so the first request after inactivity may be slow.
- The application uses Neon PostgreSQL for persistent records. Do not store the live database on Render's temporary filesystem.
- Free-plan limits and availability can change. This setup is appropriate for evaluation and early use, not a guarantee of uninterrupted school production service.
- Keep the local Mac project and its database as a backup until the online deployment has passed every test.

## 1. Protect the current database

The source database is intentionally not included in this code-only deployment package. Keep your separate `librix.db` backup private and do not commit it to GitHub. Check it with:

```bash
sqlite3 /path/to/librix.db 'PRAGMA integrity_check;'
```

It should print `ok`.

## 2. Create a Neon PostgreSQL database

1. Create a Neon account and a new project.
2. Create a database for LIBRIX.
3. Copy its PostgreSQL connection string. Keep it private; it contains a password.
4. The connection string can begin with `postgresql://` or `postgres://`; this project normalizes it for psycopg 3.

## 3. Confirm the ISBN quantity model

This deployment version uses one catalogue row per ISBN. `books.total_quantity` and `books.available_quantity` store stock totals; each issue/return is a loan row linked to a book and student. Shelf assignments store available quantities per ISBN and shelf. No `book_copies`, accession numbers, or individual copy QR codes are created.

The migration script converts the older Phase 5 `book_copies` table into book quantities and converts each old loan from `copy_id` to `book_id`, preserving loan history and user IDs. It aggregates available copies by shelf where shelf assignments existed.

## 4. Migrate the existing SQLite data BEFORE deploying the app

On your Mac, extract `LIBRIX_AI_OptionA_Aligned.zip` into `~/Downloads/LIBRIX_AI_OptionA_Aligned`. Do not move or overwrite your working Phase 5 folder.

```bash
cd ~/Downloads/LIBRIX_AI_OptionA_Aligned
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Set the Neon connection string in the current Terminal session (replace the placeholder; do not paste it into a public chat or repository):

```bash
export LIBRIX_DATABASE_URL='postgresql://USER:PASSWORD@HOST/DBNAME?sslmode=require'
```

Run the migration using the latest local database file:

```bash
python scripts/migrate_sqlite_to_postgres.py --source '/absolute/path/to/librix.db'
```

The script opens SQLite read-only, checks integrity and foreign-key relationships, refuses to write into a target that already has records, converts old physical-copy rows into total/available quantities, preserves IDs and loan relationships, and verifies book/user/loan/reservation counts and quantity totals. If it reports that the target is not empty, STOP; do not add `--replace` or manually delete records. Investigate first.

Run the migration only once. Save the successful output with your backup notes.

## 5. Push application code to a private GitHub repository

1. Create a **private** repository on GitHub.
2. Upload the contents of this code-only project folder.
3. Do not upload `librix.db`, `.env`, passwords, connection strings, `.venv`, or database backups. `.gitignore` excludes these by default.
4. Confirm the repository is private before pushing.

## 6. Create the Render web service

1. In Render, choose **New → Blueprint** and connect the private GitHub repository containing `render.yaml`.
2. Review the service. The blueprint selects the free web service plan.
3. Add the Neon connection string as `LIBRIX_DATABASE_URL` when Render asks for the unsynced value.
4. Render generates `LIBRIX_SECRET_KEY` from the blueprint. Keep it secret.
5. Set `LIBRIX_ADMIN_USERNAME` to the username of your existing administrator. Set `LIBRIX_ADMIN_PASSWORD` to a strong unique value. If the migrated database already has an administrator, the app preserves that account and does not create another one.
6. Deploy. Render supplies the `$PORT` value and checks `/health`.

Your website will receive a free `*.onrender.com` address. The exact name is selected/confirmed in Render and may not be `librix-ai` if that name is already taken.

## 7. Test before relying on the cloud copy

- Open `/health` and confirm it returns `{"status":"ok", ...}`.
- Sign in using the existing admin, librarian and student accounts.
- Check the catalogue and verify the book count.
- Check users, active loans, reservations and shelf records.
- Add a temporary test book, refresh, and confirm it remains.
- Test ISBN issue and return with a test student.
- Test the camera from Android using the Render HTTPS address.
- Confirm a new deployment does not remove the test book or other records.

Only after all checks pass should you begin using the cloud version as the primary system. Keep the local database backup.

## 8. Future design changes

The main colour and font choices begin in `app/static/style.css` under `:root` theme tokens (`--primary`, `--navy`, `--bg`, `--font-body`, `--font-heading`). Visual changes can be committed to GitHub and redeployed without changing the database. Avoid changing model/schema files unless a database migration is planned.

## Local development remains unchanged

If `LIBRIX_DATABASE_URL` is not set, the app continues to use the local `librix.db` SQLite file. Set `LIBRIX_ENV=development` locally. Do not copy the production Neon URL into a shared `.env` file.


## Inventory model

LIBRIX uses one catalogue record per ISBN with `total_quantity` and `available_quantity`. Each loan is linked to a book title and student; the app does not create individual physical-copy IDs, accession numbers, or QR labels. Shelf stock is aggregated by ISBN and shelf.
