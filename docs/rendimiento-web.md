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

1. **Adelantar la descarga de la imagen principal. Implementado y validado localmente; pendiente de medir en producción.** El LCP corresponde a la miniatura usada como fondo del destacado. Se revisaron el tamaño y la prioridad existentes y se adelantó el descubrimiento de la imagen, reutilizando una única URL firmada en sus apariciones.
2. **Reducir los recursos que bloquean el renderizado. Pendiente.** El informe señala 15 hojas CSS y un script, con un ahorro estimado de 300 ms en móvil. Evaluar agrupación y minificación para la entrega y carga de estilos según página, conservando las fuentes modulares.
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
