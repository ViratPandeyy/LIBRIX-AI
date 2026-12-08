# LIBRIX AI — Phase 5 deployment source — ISBN quantity model

This is the code-only deployment preparation for LIBRIX AI Phase 5. It is intended for a private GitHub repository and deployment to Render with Neon PostgreSQL.

**This package deliberately excludes your live `librix.db`, `.env`, and Python virtual environment.** Keep using your original Phase 5 folder as your local working copy. The database from the uploaded Phase 5 ZIP is supplied separately as a private backup; use `DEPLOYMENT_GUIDE.md` to migrate it safely.

## Local development

If you want to run this code-only folder locally, create a `.env` file from `.env.example`, set a strong `LIBRIX_SECRET_KEY`, and either:

- set `LIBRIX_DATABASE_URL` to a development database, or
- place a copy of your local `librix.db` in the project root (not in GitHub).

Then run:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`.

## Cloud deployment

Follow **DEPLOYMENT_GUIDE.md** carefully. Migrate the local SQLite database to an empty Neon PostgreSQL database before the first Render deployment. Do not upload `.env`, database files, backups, or credentials to GitHub.

## Theme customization

The primary theme tokens are defined at the top of `app/static/style.css`. Future colour and font changes can be made in the stylesheet and deployed as a code update; they do not require a database change.
