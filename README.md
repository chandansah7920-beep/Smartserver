# SmartServer – Restaurant Management System

SmartServer is a web-based restaurant management platform built with Python and Flask. It includes role-based areas for customers, restaurant owners, chefs, delivery partners, NGOs/organizations, and platform administration. The project also contains reservation, billing, donation, and payment-related workflows.

## Tech stack
- Python
- Flask
- Flask-SQLAlchemy / SQLAlchemy
- SQLite by default (PostgreSQL can be configured)
- HTML, CSS, JavaScript
- Razorpay integration (configure credentials privately; DEMO mode is the safe default)

## Project structure
```text
Smartserver/
├── app.py
├── config.py
├── database.py
├── models.py
├── requirements.txt
├── .env.example
├── .gitignore
├── static/
│   ├── css/
│   ├── js/
│   └── uploads/       # Existing project images/assets
└── templates/         # Flask/Jinja HTML templates
```

## Run locally (Windows PowerShell)

1. Install Python 3.10+ and Git.
2. Open PowerShell in the `Smartserver` project folder.
3. Create and activate a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

4. Install dependencies:

   ```powershell
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

5. Create your private environment file:

   ```powershell
   Copy-Item .env.example .env
   ```

6. Open `.env` and set a strong, private `SECRET_KEY` and a private admin password. For a local demo, keep `PAYMENT_PROVIDER=DEMO`. Add real payment/email/maps credentials only if you actually need those integrations. Never commit `.env`.

7. Initialize the database:

   ```powershell
   python database.py
   ```

8. Start the app:

   ```powershell
   python app.py
   ```

9. Open `http://127.0.0.1:5000` in your browser.

> The first run creates the local database. Database files and the `instance/` directory are intentionally excluded from Git. Existing static images are included; user-uploaded/runtime data should not be committed.

## Configuration
See `.env.example` for the environment variable names used by the app. Common settings include:
- `SECRET_KEY`
- `DATABASE_URL`
- `ADMIN_EMAIL` and `ADMIN_PASSWORD`
- `PAYMENT_PROVIDER` (`DEMO` or a configured payment provider)
- Email/SMTP settings
- Google Maps API key, if the related features are used

Use test credentials for payment testing. Do not put API keys, passwords, tokens, private customer data, or production database files in this repository.

## GitHub
The repository should contain source code, templates, static assets, `requirements.txt`, `.env.example`, `.gitignore`, and this README. It should not contain `.env`, `.venv`, `__pycache__`, local databases, or private runtime uploads.

## Project status
This README documents the supplied project structure and its local startup path. Deployment to a public server requires separate production configuration, HTTPS, secure secrets, and a production database.
