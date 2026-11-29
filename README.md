# Adult Content Platform (SoplaX)

A lightweight adult content platform built with **Django** and native CSS.
The platform delivers videos hosted on **AWS S3**, with configurable advertising and public browser access checks.

---

## 🚀 Features

- **Django Backend** for content management and routing.  
- **Responsive UI** with shared Django templates, cascade layers, CSS design tokens, and native controls.
- **Video Hosting with AWS S3** for scalable and secure storage.  
- **Email verification and password recovery** with expiring links.
- **Lightweight Architecture** designed for easy deployment and maintenance.  
- **Public access checks** for ad blockers and a configurable DevTools deterrent. These checks do not replace private storage and expiring media URLs.

---

## 🛠️ Tech Stack

- **Backend**: Django (Python)  
- **Frontend**: Django Templates, HTML, CSS, and native JavaScript
- **Storage**: AWS S3  
- **Database**: SQLite (development) / PostgreSQL (production)

Read the [SoplaX design rules](docs/system-design-rules.md) before working on the frontend.

---

## 📦 Installation (Basic Setup)

Use Python 3.14.

```bash
# Clone the repository
git clone https://github.com/Danny7w7/SoplaX.git
cd SoplaX

# Create and activate virtual environment
python -m venv venv
source venv/bin/activate  # Linux/macOS
```

On Windows, activate it with `.\venv\Scripts\Activate.ps1` in PowerShell.

```bash
pip install -r requirements.txt
```

Set `DJANGO_ENV=development` in your untracked `.env` and generate a value for `DJANGO_SECRET_KEY`.

```bash
python -c "from secrets import token_urlsafe; print(token_urlsafe(64))"
```

```bash
python manage.py migrate
python manage.py test
python manage.py runserver 127.0.0.1:8000
```

The development profile uses SQLite, local media files by default and console email. Check the terminal running Django for registration and recovery links. `DJANGO_SQLITE_PATH` can point to a separate SQLite database when validating changes.

Install FFmpeg and make `ffprobe` available on `PATH` to upload or replace videos in local development. The Docker image includes it.

Set `DJANGO_USE_S3=1`, `AWS_STORAGE_BUCKET_NAME`, and `AWS_S3_REGION_NAME` in `.env` to serve videos and thumbnails from S3 during development. If you authenticate with AWS keys, also set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. Temporary credentials also need `AWS_SESSION_TOKEN`.

See [Deploying SoplaX with Docker](DEPLOYMENT.md) for production configuration and how to prepare an existing database for PostgreSQL.

To test ad-block restrictions on the local development server, set `SOPLAX_ACCESS_GATE_ENABLED=1` in the untracked `.env` and restart Django. The development default is disabled. Use a signed-out browser window; active staff accounts are exempt. Set `SOPLAX_DEVTOOLS_GUARD_ENABLED=1` separately to test the playback deterrent.

See [Vistas previas de las miniaturas](docs/README-vistas-previas.md) for how the hover previews are generated and how to create them for videos already in the catalog.
