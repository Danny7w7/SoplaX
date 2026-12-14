# Adult Content Platform (SoplaX)

A lightweight adult content platform built with **Django** and native CSS.
The platform delivers videos hosted on **AWS S3 or Cloudflare R2**, with configurable advertising and public browser access checks.

---

## 🚀 Features

- **Django Backend** for content management and routing.  
- **Responsive UI** with shared Django templates, cascade layers, CSS design tokens, and native controls.
- **Private video hosting with AWS S3 or Cloudflare R2**, using expiring signed URLs.
- **Email verification and password recovery** with expiring links.
- **Lightweight Architecture** designed for easy deployment and maintenance.  
- **Upload monitoring** in Studio and Django Admin, with measured transfer progress, speed, file sizes and estimated time.
- **Public access checks** for ad blockers and a configurable DevTools deterrent. These checks do not replace private storage and expiring media URLs.

---

## 🛠️ Tech Stack

- **Backend**: Django (Python)  
- **Frontend**: Django Templates, HTML, CSS, and native JavaScript
- **Storage**: AWS S3 / Cloudflare R2
- **Database**: SQLite (development) / PostgreSQL (production)

Read the [SoplaX design rules](docs/system-design-rules.md) before working on the frontend.

See the [web performance backlog](docs/rendimiento-web.md) for the PageSpeed baseline, planned improvements and local validation.

Shared styles are maintained in the modular files listed in `scripts/build_css.py`. After editing one of these files, run `python scripts/build_css.py` and commit the regenerated `static/css/site.min.css` with the sources. `python scripts/build_css.py --check` checks that they match without writing files. Docker regenerates the bundle before `collectstatic`; WhiteNoise provides versioned, compressed delivery. Keep page-specific and conditional styles in their existing files.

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

The public site opens at `/en/` by default. `/es/` serves the Spanish interface and shares the same catalog. Use the language link in the header to switch between them. Update `app/locale/es/LC_MESSAGES/django.po` when changing public copy and regenerate `django.mo` with `python manage.py compilemessages -l es` and GNU gettext installed. Keep both files together so translations also work in the Docker image.

Install FFmpeg and make `ffprobe` available on `PATH` to upload or replace videos in local development. The Docker image includes it.

For local development with Docker and FFmpeg, create the ignored `.env.docker.local` with a generated `DJANGO_SECRET_KEY` (at least 50 characters), then run:

```sh
docker compose -f compose.local.yaml build web
docker compose -f compose.local.yaml run --rm web python manage.py migrate --noinput
docker compose -f compose.local.yaml run --rm web python manage.py createsuperuser
docker compose -f compose.local.yaml up -d --wait
```

Open `http://localhost:8081/admin/videos/nuevo/`. This separate development environment stores SQLite and media in the ignored `.local/docker/` directory and uses local storage and console email. By default it enables SFW and disables public access checks and external advertising; the switches below can override those defaults. It does not load `.env.production`. Its session cookies are separate from the native development server. The source directories are mounted for live updates. To stop it, run `docker compose -f compose.local.yaml stop`; to restart it, run `docker compose -f compose.local.yaml up -d --wait`. Create the administrator only for a new database; an existing local snapshot retains its accounts.

### Modo SFW y switches de entorno

SFW empieza activado en desarrollo local, incluso sin sesión, y para administradores activos (`is_staff`) en producción. El botón **SFW** de la cabecera permite cambiarlo y recuerda la preferencia durante un año en ese navegador. Protege las miniaturas, las imágenes de Studio y SEO y las vistas previas de subida; bloquea previews, reproducción y publicidad. Los textos y formularios siguen disponibles. Para revelar contenido, desactiva SFW explícitamente: pasar el cursor no lo revela. El cambio recarga la página y avisa si hay cambios de formulario sin guardar.

Configura estos valores en `.env` para Django nativo, `.env.docker.local` para Docker local o `.env.production` para producción. `1` enciende y `0` apaga:

| Variable | Función | Local por defecto | Producción por defecto |
| --- | --- | --- | --- |
| `SOPLAX_SFW_ENABLED` | Habilita SFW automático y el botón para local/administradores; `0` elimina ambos | `1` | `1` |
| `SOPLAX_ADS_ENABLED` | Interruptor general de banners, native, pre-roll, pausa y popunder | `0` | `1` |
| `SOPLAX_ACCESS_GATE_ENABLED` | Comprobación de bloqueadores; staff sigue exento | `0` | `1` |
| `SOPLAX_DEVTOOLS_GUARD_ENABLED` | Disuasión de DevTools en reproducción; staff sigue exento | `0` | `1` |
| `SOPLAX_GOOGLE_TAG_MANAGER_ENABLED` | Analytics sujeto al consentimiento y exclusiones existentes | `0` | `1` |
| `SOPLAX_POPUNDER_ENABLED` | Habilita popunders, sujetos al switch general y restricciones existentes | `1` | `1` |
| `SOPLAX_PLAY_AD_PREVIEW` | Vistas publicitarias de prueba en desarrollo; desactiva pre-roll y pausa | `0` | No aplica |
| `SOPLAX_POPUNDER_PREVIEW` | Impide popunders reales en desarrollo | Hereda `SOPLAX_PLAY_AD_PREVIEW` | No aplica |

**SFW activo bloquea los anuncios aunque `SOPLAX_ADS_ENABLED=1`.** Los visitantes normales en producción no tienen SFW ni su botón, independientemente de la cookie. La preferencia del navegador prevalece sobre la activación inicial; `SOPLAX_SFW_ENABLED=0` deshabilita la función por completo.

Ejemplo para trabajar en público en local:

```dotenv
SOPLAX_SFW_ENABLED=1
SOPLAX_ADS_ENABLED=0
SOPLAX_ACCESS_GATE_ENABLED=0
SOPLAX_DEVTOOLS_GUARD_ENABLED=0
SOPLAX_GOOGLE_TAG_MANAGER_ENABLED=0
```

Para probar publicidad local, pon `SOPLAX_ADS_ENABLED=1` y desactiva SFW con el botón. Se conservan las configuraciones específicas: `SOPLAX_HOME_ADS={}` y `SOPLAX_PLAY_ADS={}` desactivan sus posiciones; `SOPLAX_PREROLL_VAST_URL=` y `SOPLAX_PAUSE_AD_VAST_URL=` desactivan esos anuncios. Si ya tenías esos valores vacíos en tu archivo local, tendrás que retirarlos o configurar URLs de prueba para verlos. `SOPLAX_PLAY_AD_PREVIEW=1` puede seguir cargando anuncios reales en el catálogo cuando sus URLs son válidas; usa URLs de prueba para evitar impresiones reales.

Reinicia Django después de cambiar el entorno. En Docker local, recarga `.env.docker.local` recreando el servicio:

```sh
docker compose -f compose.local.yaml up -d --force-recreate web
```

Docker local mantiene fijos su entorno de desarrollo, almacenamiento local y base aislada, pero ya no sobrescribe los switches de publicidad o bloqueos. No transfieras archivos privados `.env` a Git.

Set `DJANGO_USE_S3=1`, `AWS_STORAGE_BUCKET_NAME`, and `AWS_S3_REGION_NAME` in `.env` to serve videos and thumbnails from S3 during development. If you authenticate with AWS keys, also set `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. Temporary credentials also need `AWS_SESSION_TOKEN`.

For R2, set `SOPLAX_MEDIA_STORAGE=r2`, `R2_BUCKET_NAME`, `R2_ENDPOINT_URL` (without the bucket path), `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY` in the private environment file. R2 uses its own credentials, region `auto`, private objects and one-hour signed URLs. The default remains S3 in production and local files in development. See the migration procedure in [DEPLOYMENT.md](DEPLOYMENT.md#copiar-los-medios-de-s3-a-cloudflare-r2).

See [Deploying SoplaX with Docker](DEPLOYMENT.md) for production configuration and how to prepare an existing database for PostgreSQL.

To test ad-block restrictions on the local development server, set `SOPLAX_ACCESS_GATE_ENABLED=1` in the untracked `.env` and restart Django. The development default is disabled. Use a signed-out browser window; active staff accounts are exempt. Set `SOPLAX_DEVTOOLS_GUARD_ENABLED=1` separately to test the playback deterrent.

See [Vistas previas de las miniaturas](docs/README-vistas-previas.md) for how the hover previews are generated and how to create them for videos already in the catalog.
