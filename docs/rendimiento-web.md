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

## Medición tras desplegar las prioridades 1 y 2

El informe del 2 de diciembre de 2026 a las 22:42 GMT-5 se revisó con Chromium MCP: [móvil](https://pagespeed.web.dev/analysis/https-soplax-com/acbkk7ra6pmjuvzcgr8qmp?form_factor=mobile) y [escritorio](https://pagespeed.web.dev/analysis/https-soplax-com/acbkk7ra6pmjuvzcgr8qmp?form_factor=desktop).

| Métrica | Móvil inicial | Móvil actual | Escritorio inicial | Escritorio actual |
| --- | --- | --- | --- | --- |
| Rendimiento | 79 | 98 | 95 | 99 |
| First Contentful Paint | 2,8 s | 1,2 s | 0,5 s | 0,3 s |
| Largest Contentful Paint | 4,5 s | 2,4 s | 1,3 s | 0,8 s |
| Total Blocking Time | 60 ms | 0 ms | 30 ms | 0 ms |
| Cumulative Layout Shift | 0 | 0 | 0 | 0 |
| Speed Index | 3,3 s | 2,0 s | 1,6 s | 0,9 s |

Accesibilidad y recomendaciones se mantienen en 100 en ambos dispositivos. SEO pasa de 100 a 91 por un enlace de texto genérico hacia `/privacidad/`. El informe sigue sin datos de usuarios reales. La comparación corresponde a dos ejecuciones de laboratorio y al conjunto de cambios desplegados; no permite atribuir la mejora a una sola modificación.

La portada de producción entrega cinco hojas CSS y conserva la precarga de imagen con prioridad alta. La auditoría móvil lista esas cinco hojas, con 13,4 KiB de transferencia en total, y todavía estima 470 ms por bloqueo del renderizado. La agrupación prevista en la prioridad 2 está desplegada; cualquier ajuste adicional del CSS crítico debe evaluarse como una nueva mejora.

## Pendientes por prioridad

1. **Adelantar la descarga de la imagen principal. Desplegado y medido en producción.** Se conservan la prioridad alta y una única URL firmada para las apariciones del destacado. El LCP móvil del conjunto desplegado baja de 4,5 a 2,4 s.
2. **Reducir los recursos que bloquean el renderizado. Agrupación y minificación desplegadas y medidas.** Las 12 hojas compartidas se entregan como un solo archivo, conservando las fuentes modulares y los estilos condicionales. La portada completa pasa de 16 a 5 solicitudes CSS. El aviso residual de bloqueo de renderizado sigue presente y requiere una evaluación posterior si se decide continuar con el CSS crítico.
3. **Revisar Google Tag Manager. Pendiente con analítica aceptada.** El informe inicial mostraba aproximadamente 180 KiB transferidos y 77 KiB sin utilizar. Ese aviso de JavaScript sin usar ya no aparece en el informe actual; falta revisar etiquetas, disparadores y carga con el consentimiento de analítica activado.
4. **Mejorar la caché de las miniaturas. Pendiente.** Aproximadamente 209 KiB de imágenes de S3 aparecen sin duración de caché. Revisar cabeceras, reutilización de URLs firmadas y conveniencia de una CDN, conservando las restricciones de acceso a los medios.
5. **Optimizar la entrega del logo. Pendiente.** El archivo de 480 × 156 se muestra aproximadamente a 224 × 73. Evaluar versiones responsivas y compresión; el ahorro estimado en móvil es de 26,5 KiB.
6. **Corregir el texto del enlace de privacidad. Corregido y validado localmente; pendiente de desplegar.** Se sustituyó «Más información» por «Política de privacidad y cookies» en el banner. Lighthouse mediante Chromium MCP dio SEO 100 en la copia aislada; falta repetir PageSpeed tras desplegar.

## Favicon en Google y corrección del enlace de privacidad

La captura de Google muestra el antiguo logo rojo. La portada de producción ya declara `soplax-favicon.03ed3d55b877.ico`, con el símbolo SX violeta y tamaños de 16, 32 y 48 píxeles. El recurso responde 200 como `image/x-icon`; su SHA-256 coincide con el archivo actual del repositorio. `robots.txt` permite el rastreo. Esta comprobación apunta a una copia anterior conservada por Google, no a que el sitio siga anunciando el icono rojo.

[Google indica que necesita volver a rastrear y procesar la portada para actualizar el favicon](https://developers.google.com/search/docs/appearance/favicon-in-search), lo que puede tardar de días a semanas. Se puede solicitar indexación de `https://soplax.com/` desde la inspección de URLs de Search Console. Se mantiene la URL del favicon actual, sin generar otra versión ni cambiar el diseño.

La corrección del enlace solo cambia el texto visible del banner; conserva su destino `/privacidad/`. Las 29 pruebas existentes pasan en SQLite temporal y se comprobó el banner a 320 × 800 y 1366 × 900, sin desbordamiento horizontal ni errores de consola. La auditoría móvil de Lighthouse sobre la copia aislada dio SEO 100 y mejores prácticas 100. También señaló avisos de accesibilidad en los controles de paginación y los nombres de enlaces con duración de video de los datos sintéticos, fuera del enlace corregido. Ese resultado local no sustituye una nueva medición en producción.

## Trabajo de la prioridad 1

El póster ya tiene `fetchpriority="high"` y las cargas nuevas de miniaturas se optimizan a WebP de hasta 960 × 540 píxeles. La primera intervención adelanta su descubrimiento mediante una precarga de imagen en el `<head>`, antes de las hojas de estilo. La vista obtiene una sola URL para la precarga, el póster, el fondo y la primera tarjeta, evitando firmas distintas para el mismo recurso.

La precarga se limita a la primera página del catálogo sin búsqueda y con miniatura. Las búsquedas, páginas posteriores, catálogos vacíos y destacados sin miniatura no deben solicitar una imagen que no presentan como destacado.

### Validación local

- Las 14 pruebas de `app.tests.test_home_performance`, `app.tests.test_catalog_pagination`, `app.tests.test_video_duration_display` y `app.tests.test_video_urls` pasan, junto con las comprobaciones de Django. La validación usa SQLite temporal, medios sintéticos y servicios externos desactivados.
- Chrome DevTools MCP, mediante su CLI instalada, verificó la portada a 390 × 844 y 1366 × 900, el aviso de edad, el enlace Reproducir, el formulario de búsqueda y la paginación.
- En las recargas sin caché, la solicitud de la imagen destacada aparece inmediatamente después del HTML y antes de las hojas CSS. Resource Timing identifica `link` como iniciador y una sola solicitud para esa URL. No aparecen avisos de precarga desaprovechada, errores de consola, imágenes rotas ni desbordamiento horizontal en la portada.
- La búsqueda y la segunda página no incluyen la precarga del destacado. Las pruebas también cubren el catálogo vacío y la ausencia de miniatura, y comprueban que la firma se genera una sola vez para el destacado.

Después del despliegue se debe repetir PageSpeed en móvil y escritorio y contrastar el LCP con la referencia. La validación local comprueba el comportamiento de carga; no cuantifica la mejora contra S3 ni reproduce las condiciones del informe de producción.

## Revisión tras desplegar la prioridad 1

El 2 de diciembre de 2026 se comprobó con Chromium MCP que la portada de producción responde y contiene la precarga de imagen con `fetchpriority="high"`. Sus scripts clásicos usan `defer`; el script de popunder es un módulo. La portada seguía cargando 16 hojas CSS, incluidas las de cookies, anuncios y comprobaciones de acceso.

En el primer intento PageSpeed respondió HTTP 429 en su propio endpoint y mostró «No se pudo cargar». Ese intento no produjo puntuaciones. Posteriormente se pudo revisar el informe de las 22:42 con ambas prioridades desplegadas, registrado en la comparación anterior.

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
