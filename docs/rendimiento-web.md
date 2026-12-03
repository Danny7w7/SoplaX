# Rendimiento web de SoplaX

Mejoras acordadas a partir del [informe de PageSpeed Insights del 2 de diciembre de 2026](https://pagespeed.web.dev/analysis/https-soplax-com/bqx9f48v0aj5uktoyy0zqc?form_factor=mobile). El objetivo inicial es reducir el tiempo hasta mostrar el contenido principal en móvil.

## Medición de referencia

| Métrica | Móvil | Escritorio |
| --- | --- | --- |
| Rendimiento | 79 | 95 |
| First Contentful Paint | 2,8 s | 0,5 s |
| Largest Contentful Paint | 4,5 s | 1,3 s |
| Total Blocking Time | 60 ms | 30 ms |
| Cumulative Layout Shift | 0 | 0 |
| Speed Index | 3,3 s | 1,6 s |

La medición móvil usa un Moto G Power emulado y una red 4G lenta. El informe no dispone de datos de usuarios reales y su captura final muestra el aviso de mayoría de edad abierto.

## Pendientes por prioridad

1. **Adelantar la descarga de la imagen principal. Desplegado; precarga verificada en producción.** El LCP corresponde a la miniatura usada como fondo del destacado. Se revisaron el tamaño y la prioridad existentes y se adelantó el descubrimiento de la imagen, reutilizando una única URL firmada en sus apariciones. La nueva puntuación sigue pendiente por el error 429 de PageSpeed.
2. **Reducir los recursos que bloquean el renderizado. Implementado y validado localmente; pendiente de desplegar y medir.** Las 12 hojas CSS compartidas se agrupan y minifican en un solo archivo. Se conservan las fuentes modulares y los estilos condicionales y de cada página. El informe original estimaba un ahorro de 300 ms en móvil; la mejora de tiempo debe medirse después de desplegar.
3. **Revisar Google Tag Manager. Pendiente.** Aproximadamente 180 KiB transferidos y 77 KiB de JavaScript sin utilizar durante la prueba. Revisar etiquetas, disparadores y carga de integraciones que puedan esperar, respetando las preferencias de consentimiento.
4. **Mejorar la caché de las miniaturas. Pendiente.** Aproximadamente 209 KiB de imágenes de S3 aparecen sin duración de caché. Revisar cabeceras, reutilización de URLs firmadas y conveniencia de una CDN, conservando las restricciones de acceso a los medios.
5. **Optimizar la entrega del logo. Pendiente.** El archivo de 480 × 156 se muestra aproximadamente a 224 × 73. Evaluar versiones responsivas y compresión; el ahorro estimado en móvil es de 26,5 KiB.

## Trabajo de la prioridad 1

El póster ya tiene `fetchpriority="high"` y las cargas nuevas de miniaturas se optimizan a WebP de hasta 960 × 540 píxeles. La primera intervención adelanta su descubrimiento mediante una precarga de imagen en el `<head>`, antes de las hojas de estilo. La vista obtiene una sola URL para la precarga, el póster, el fondo y la primera tarjeta, evitando firmas distintas para el mismo recurso.

La precarga se limita a la primera página del catálogo sin búsqueda y con miniatura. Las búsquedas, páginas posteriores, catálogos vacíos y destacados sin miniatura no deben solicitar una imagen que no presentan como destacado.

### Validación local

- Las 14 pruebas de `app.test_home_performance`, `app.test_catalog_pagination`, `app.test_video_duration_display` y `app.test_video_urls` pasan, junto con las comprobaciones de Django. La validación usa SQLite temporal, medios sintéticos y servicios externos desactivados.
- Chrome DevTools MCP, mediante su CLI instalada, verificó la portada a 390 × 844 y 1366 × 900, el aviso de edad, el enlace Reproducir, el formulario de búsqueda y la paginación.
- En las recargas sin caché, la solicitud de la imagen destacada aparece inmediatamente después del HTML y antes de las hojas CSS. Resource Timing identifica `link` como iniciador y una sola solicitud para esa URL. No aparecen avisos de precarga desaprovechada, errores de consola, imágenes rotas ni desbordamiento horizontal en la portada.
- La búsqueda y la segunda página no incluyen la precarga del destacado. Las pruebas también cubren el catálogo vacío y la ausencia de miniatura, y comprueban que la firma se genera una sola vez para el destacado.

Después del despliegue se debe repetir PageSpeed en móvil y escritorio y contrastar el LCP con la referencia. La validación local comprueba el comportamiento de carga; no cuantifica la mejora contra S3 ni reproduce las condiciones del informe de producción.

## Revisión tras desplegar la prioridad 1

El 2 de diciembre de 2026 se comprobó con Chromium MCP que la portada de producción responde y contiene la precarga de imagen con `fetchpriority="high"`. Sus scripts clásicos usan `defer`; el script de popunder es un módulo. La portada seguía cargando 16 hojas CSS, incluidas las de cookies, anuncios y comprobaciones de acceso.

PageSpeed respondió HTTP 429 en su propio endpoint de análisis y mostró «No se pudo cargar». No se obtuvo una nueva puntuación móvil o de escritorio. Los valores 79 y 95 de la tabla siguen siendo únicamente la referencia anterior al despliegue.

## Trabajo de la prioridad 2

`scripts/build_css.py` concatena las 12 hojas compartidas en el orden original y minifica con `rcssmin`. El resultado, `static/css/site.min.css`, se incluye en Git para que el desarrollo no necesite un paso de compilación inicial. Los cambios posteriores en las fuentes requieren regenerarlo; `python scripts/build_css.py --check` y las pruebas detectan resultados desactualizados. Docker lo regenera antes de `collectstatic`, sin iniciar Django ni acceder a datos o medios.

| CSS compartido | Antes | Después |
| --- | --- | --- |
| Solicitudes | 12 | 1 |
| Tamaño sin compresión HTTP | 41.305 bytes | 30.672 bytes |
| Tamaño gzip en la validación | 12.545 bytes sumados | 6.371 bytes |

La portada local sin servicios externos pasa de 14 solicitudes CSS a 3. Con las mismas condiciones observadas en producción, serían 16 a 5: archivo compartido, cookies, anuncios, portada y comprobaciones de acceso. Estos estilos condicionales se mantienen separados y el CSS necesario para dibujar la interfaz sigue cargándose antes del primer renderizado.

Las 29 pruebas seleccionadas pasan en SQLite temporal. Incluyen las páginas del sistema de diseño, portada, navegación, consentimiento, vigencia del archivo generado y actualización de su hash al cambiar el contenido. También se ejecutó `collectstatic` con el almacenamiento real de WhiteNoise: generó `css/site.min.f5e849cc8334.css` y su gzip, cuyo contenido se verificó al descomprimirlo, con las conexiones de base de datos bloqueadas durante esa comprobación. La imagen Docker completa no se construyó en esta validación.

Chromium MCP confirmó que el CSS agrupado conserva las mismas 14 reglas superiores y el mismo orden de cascada que las fuentes interpretadas por el navegador. Se inspeccionaron capturas de portada y acceso a 390 × 844 y 1366 × 900, el aviso de edad, la elección de cookies y el formulario de búsqueda. Se comprobaron el botón de mostrar contraseña y la validación nativa de campos obligatorios. No se detectaron imágenes rotas, desbordamiento horizontal ni errores de consola relacionados; las solicitudes CSS verificadas respondieron 200. Las capturas de formularios se completaron en una sesión headless con la pestaña enfocada después de que una sesión de ventana se bloqueara al capturar una pestaña en segundo plano.
