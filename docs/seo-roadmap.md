# Hoja de ruta SEO de SoplaX (Enfoque USA y Reino Unido)

Objetivo: maximizar el tráfico orgánico en inglés hacia `https://soplax.com/en/` con foco en audiencias de **Estados Unidos (US)** y **Reino Unido (UK)** en Google, **Bing**, **DuckDuckGo** y **Yandex**, respetando [System Design Rules](system-design-rules.md) y la arquitectura de [SEO Studio](seo-studio.md).

---

## Fase 1 — SEO Técnico Base (Completada en código)

Cambios implementados y verificados en esta entrega:

- **Enfoque 100% inglés para USA/UK en `/en/`:**
  - `SEOSettings.language_code` pasa a usar `"en"` por defecto (migración `app.0018_seo_default_language_en`).
  - Metadatos predeterminados de `/en/` optimizados para intención de búsqueda en inglés (`SoplaX · Free HD Adult Videos & Streaming` y descripción de ~112 caracteres, con traducción al español en `django.po`/`django.mo`).
  - `og:site_name`, `og:type` dinámico (`website`, `video.other` en videos, `profile` en actores) y `og:locale` (`en_US` + `og:locale:alternate` `en_GB` y `es_ES`).
  - `actor_detail` ahora resuelve metadatos vía `app.seo.metadata.resolve()` (Open Graph, Twitter Cards y canónica).
  - El crédito en español del pie de página se muestra únicamente en `/es/`, manteniendo `/en/` limpio para audiencias de USA y UK.
  - Mejorado el `<h1>` de portada y los atributos `alt` descriptivos en tarjetas de video, destacado y retrato de actor.
- **Datos estructurados JSON-LD (`app/seo/structured_data.py`):**
  - Portada: `WebSite` (con `SearchAction`) + `Organization`.
  - Video: `VideoObject` (`isFamilyFriendly: false`, duración ISO-8601, fecha, `WatchAction`, actores, palabras clave y soporte automático de `thumbnailUrl` público) + `BreadcrumbList`.
  - Actor: `Person` (con `alternateName` de alias aprobados) + `BreadcrumbList`.
  - Serialización segura contra ruptura de etiquetas `</script>` y sin consultas extra en la portada.
- **Sitemaps y `robots.txt` (`app/video_sitemaps.py`):**
  - `sitemap.xml` ahora indexa tanto `sitemap-videos-<page>.xml` como `sitemap-actors-<page>.xml` (solo actores aprobados).
  - Cada entrada incluye `<xhtml:link rel="alternate" hreflang="en|es|x-default">` y `<lastmod>` cuando hay fecha disponible.
  - Extensión de **Google Video Sitemap** (`<video:video>`, `<video:family_friendly>no</video:family_friendly>`, duración, título, descripción) lista para activarse automáticamente en cuanto exista `SOPLAX_PUBLIC_THUMBNAIL_BASE_URL` (nunca emite URLs firmadas que caduquen).
  - `robots.txt` bloquea rastreo de `/admin/`, `/api/`, `/healthz/`, `/ads/`, `/redirect/`, `/accounts/`, `/register/`, `/recover_password/`, `/logout/`, `/preferencias/` y búsquedas `/*?search=`, conservando abiertas las rutas heredadas (`/play/`, `/videos/`, `/watch/`) para que los bots sigan las redirecciones 301.
  - Todas las vistas basadas en `panel_base.html` (login, registro, recuperación, redirect) emiten `<meta name="robots" content="noindex, nofollow">`.
- **Cumplimiento adulto UK/USA y protección contra falsos bloqueos a bots:**
  - Añadida etiqueta `<meta name="RATING" content="RTA-5042-1996-1400-1577-RTA">` junto a `<meta name="rating" content="adult">`.
  - `static/js/access-check.js` evita que heurísticas de DevTools redirijan a navegadores headless de motores de búsqueda (`navigator.webdriver` o `outerWidth/outerHeight === 0`) fuera de `/watch/`.
- **Integración IndexNow (`app/seo/indexnow.py` y `enviar_indexnow`):**
  - Al definir `SOPLAX_INDEXNOW_KEY` en `.env.production`, SoplaX publica automáticamente `https://soplax.com/<clave>.txt`.
  - Comando `python manage.py enviar_indexnow` (solo lectura por defecto con `--dry-run`; requiere `--enviar` para enviar lotes a Bing/DuckDuckGo/Yandex).

### Despliegue en producción de Fase 1 (VPS)

1. Revisar plan con `--dry-run` antes de aplicar:
   ```sh
   docker compose --env-file .env.production --dry-run build web
   docker compose --env-file .env.production --dry-run run --rm --no-deps web python manage.py migrate app 0018 --plan
   docker compose --env-file .env.production --dry-run up -d --no-deps --wait web worker preview_worker
   ```
2. Opcional pero recomendado en `.env.production`: generar una clave hexadecimal de 32 caracteres y agregar `SOPLAX_INDEXNOW_KEY=<clave>` antes de recrear `web`.
3. En `/admin/seo/configuracion/`, si ya existe una fila guardada con `Idioma del texto SEO = es`, cambiarla a `en` (o configurar textos en inglés para `/en/`).
4. Validar IndexNow en modo simulación antes de enviar:
   ```sh
   docker compose --env-file .env.production exec -T web python manage.py enviar_indexnow --dry-run --idioma=en
   ```

---

## Fase 2 — Arquitectura de Tráfico Orgánico (Pendiente — Máximo impacto)

En nicho adulto para USA y UK, la mayoría de búsquedas orgánicas de alto volumen y baja/media competencia llegan por **categorías, performers, estudios y etiquetas**, no por títulos individuales de videos.

### Tareas pendientes de Fase 2

1. **Páginas públicas indexables de Categorías:**
   - Rutas localizadas: `/en/categories/` y `/en/categories/<slug>/` (con equivalentes `/es/categorias/`).
   - Añadir campo `slug` (o slug persistido + redirección 301 canónica) y descripción editorial corta opcional por categoría en `Categoria`.
   - Paginación con `rel="prev"/"next"`, canónica propia, `hreflang` y JSON-LD (`CollectionPage` + `ItemList` + `BreadcrumbList`).
   - Enlazar las chips de categorías en `play.html` (hoy son texto plano) y añadir acceso desde cabecera/navegación respetando `docs/system-design-rules.md`.
2. **Directorio público de Performers / Actores:**
   - Ruta `/en/actors/` (y `/es/actores/`) paginada, ordenada por cantidad de videos/popularidad, con buscador o filtro alfabético.
   - Enlazar desde la navegación principal para que Google/Bing descubran todos los perfiles aprobados sin depender solo del sitemap.
3. **Páginas públicas de Estudios y Redes (`Estudio`):**
   - Rutas `/en/studios/` y `/en/studios/<slug>-<id>/` para estudios con `estado=aprobado`.
   - Convertir el nombre del estudio en `play.html` en un enlace real hacia su hub.
4. **Páginas de Posiciones / Etiquetas (`Postura`) y feeds de descubrimiento:**
   - Rutas `/en/positions/<slug>/` (solo indexar etiquetas con un mínimo de videos publicados, por ejemplo ≥ 3, para evitar *thin content* / páginas vacías).
   - Evaluar vistas indexables de descubrimiento (`/en/popular/`, `/en/latest/`) con títulos y canónicas claras.
5. **Integración con Sitemaps y SEO Studio:**
   - Agregar `sitemap-categories.xml` y `sitemap-studios.xml` al índice `sitemap.xml`.
   - Incluir categorías y estudios en `enviar_indexnow` y permitir plantillas dedicadas en Studio SEO (`PageType.CATEGORY`, `PageType.ACTOR`, `PageType.STUDIO`) y soporte bilingüe real (`en` + `es` simultáneos en `SEOSettings` / `SEOTemplate` / `SEOOverride`).
6. **Jerarquía de contenido en `play.html`:**
   - Evaluar mover la descripción del video o un extracto arriba de los videos recomendados para dar más señal semántica en el bloque principal de la página.

---

## Fase 3 — Miniaturas Públicas en CDN, Video Sitemap y Velocidad USA/UK (Pendiente)

Decisión confirmada: **servir miniaturas públicas y cacheables en CDN (R2/S3), manteniendo los archivos de video privados con firma temporal**.

### Tareas pendientes de Fase 3

1. **Separar almacenamiento público de miniaturas (R2/S3):**
   - Configurar un bucket o prefijo público en Cloudflare R2 (o S3 + CloudFront) detrás de un subdominio propio (por ejemplo `https://thumbs.soplax.com`) con `Cache-Control: public, max-age=31536000, immutable` y formato WebP.
   - Crear un storage dedicado en Django (`thumbnail_storage`) para `Videos.miniatura` (y opcionalmente retratos aprobados), manteniendo `Videos.video` en el storage privado con `querystring_auth=True`.
   - Planificar comando de migración segura de miniaturas existentes al bucket público (validado con `--dry-run` antes de aplicar en VPS).
2. **Activar Video Sitemap y `VideoObject.thumbnailUrl` real:**
   - Configurar `SOPLAX_PUBLIC_THUMBNAIL_BASE_URL=https://thumbs.soplax.com` en `.env.production`.
   - Al definir esta variable, el código de Fase 1 **activa automáticamente**:
     - `<video:video>` con `<video:thumbnail_loc>` estable en `sitemap-videos-<page>.xml`.
     - `thumbnailUrl` real de cada video en el JSON-LD `VideoObject`.
   - Actualizar también `ContentSecurityPolicyMiddleware` (`img-src`) para permitir el subdominio público de miniaturas.
   - Reemplazar las URLs firmadas en `index.html`, `video_card.html` y `play.html` por la URL pública cacheable (resuelve también el pendiente #4 de `docs/rendimiento-web.md`).
3. **Caché HTTP / Edge CDN para bajar TTFB en USA y UK:**
   - Revisar `app/middleware.py` y `app/sfw.py`: actualmente todas las respuestas HTML emiten `Cache-Control: private, no-store` + `Vary: Cookie`.
   - Diseñar estrategia segura (por ejemplo, caché corta `s-maxage=60, stale-while-revalidate=300` en Cloudflare solo para visitantes anónimos sin cookies de sesión/SFW/staff, manteniendo `private, no-store` en usuarios autenticados y admin) para servir HTML desde nodos edge en USA y Reino Unido.
4. **Pendientes heredados de rendimiento (`docs/rendimiento-web.md`):**
   - Optimizar dimensiones/peso del logo (`soplax-logo.webp`) y revisar carga de Google Tag Manager con analítica aceptada.

---

## Fase 4 — Estrategia Operativa Fuera de Código (USA y Reino Unido)

1. **Google Search Console (`soplax.com`):**
   - Verificar propiedad de dominio por registro DNS TXT.
   - Enviar `https://soplax.com/sitemap.xml` y comprobar cobertura de `/en/`, `/en/watch/...` y `/en/actors/...`.
   - Solicitar inspección/indexación de `https://soplax.com/en/` para refrescar metadatos y favicon en resultados de Google.
   - Validar al menos una URL de video y una de actor con la herramienta oficial de **Prueba de resultados enriquecidos (Rich Results Test)** para confirmar `VideoObject`, `Person` y `BreadcrumbList` sin errores.
2. **Bing Webmaster Tools (Prioridad alta para USA/UK):**
   - Bing alimenta resultados de **Bing, DuckDuckGo, Yahoo y Ecosia**, que en tráfico adulto de USA y UK generan una cuota muy superior a la habitual frente a Google SafeSearch.
   - Verificar dominio, enviar `https://soplax.com/sitemap.xml` y ejecutar `enviar_indexnow --enviar` tras publicar nuevos lotes de videos (o automatizarlo mediante cron diario en la VPS con `--horas=24`).
3. **Yandex Webmaster (Opcional / tráfico adicional):**
   - Registrar `soplax.com` y enviar `sitemap.xml`; también consume pings de IndexNow.
4. **Estrategia editorial y de palabras clave en inglés (US/UK):**
   - Redactar títulos en inglés natural enfocados a intención real de búsqueda (combinando performer + nicho/categoría + atributo visual, evitando títulos genéricos de 2 palabras o copiados literalmente de otros sitios).
   - Completar descripciones únicas en inglés (120–300 caracteres) para cada video y biografías reales para actores aprobados.
   - Normalizar nombres de categorías y etiquetas en inglés estándar de USA/UK (evitando mezcla de idiomas en el catálogo `/en/`).
   - Revisar periódicamente `/admin/seo/registros/` para eliminar títulos/descripciones duplicados o vacíos.
5. **Cumplimiento legal y filtros en UK/USA:**
   - Etiqueta RTA ya desplegada en Fase 1 (`RTA-5042-1996-1400-1577-RTA`).
   - Revisar la regulación del **UK Online Safety Act** (Ofcom) sobre verificación robusta de edad (*age assurance*) para usuarios del Reino Unido a medida que escale el tráfico UK.
6. **Autoridad de dominio y enlaces externos (Off-page seguro):**
   - Alta en directorios y reseñadores legítimos del sector adulto con buena reputación (evitando granjas de enlaces o redes PBN que generan penalizaciones manuales).
   - Distribución orgánica en plataformas compatibles con contenido adulto (X / Twitter, comunidades NSFW de Reddit enfocadas por nicho), enlazando a páginas específicas de actores o categorías (cuando esté Fase 2) y no solo al Home.
