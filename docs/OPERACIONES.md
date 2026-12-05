# Tone Dashboard 1.2 · operación y recuperación

La interfaz y las operaciones siguen compartidas por web, iOS y macOS. Centinela se instala como LaunchAgent independiente para seguir vigilando aunque se reinicie el Dashboard. La versión pública se obtiene de `VERSION`, sin sufijo de compilación.

## Datos y actualización

Se mantienen las tablas y los historiales originales. Las tablas de órdenes, revisiones, reglas y actividad se crean de forma aditiva. El historial reciente tiene paginación por identificador y los trabajos activos se consultan independientemente del límite del historial.

El actualizador legado `server/scripts/update_macos.py` ya impedía actualizaciones parciales dentro del monorepositorio; conserva esa protección. Actualizar desde la raíz, instalar `requirements.txt` y ejecutar `bash scripts/install-macos-services.sh`, con las transferencias terminadas. Los archivos `.env` no se sustituyen.

## Centinela

`com.tone.bot-observer` consulta cada minuto Organizer, Price Tracker, el bot de descargas, los avisos Emby y Entradas Madrid. Vigila estado de launchd y errores recientes en sus registros. Considera recientes las líneas fechadas en los últimos 15 minutos; así los errores históricos no dejan una alerta roja después de recuperarse el proceso. Al iniciar crea una referencia del estado existente, sin enviar una notificación de prueba. Avisa una vez por cada cambio a error y una vez al recuperarse. Si Telegram no entrega un aviso, queda en una cola privada y se reintenta con espera creciente, hasta 15 minutos entre intentos. Registra los últimos 100 cambios para verlos en Agentes.

El observador no almacena mensajes ni líneas de logs en su historial. Escribe solo IDs de servicios, estados, marcas de tiempo y resultado del aviso en `~/Library/Application Support/ToneDashboard/bot-observer.json` con modo 0600. Para avisar usa `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` de `server/.env`, leídos al momento del envío; no se modifican las credenciales del bot de descargas. Tras renovar el token de este último, reinicia únicamente `com.tone.telegram-download-bot` para que ese servicio vuelva a leer su entorno.

`com.tone.bot-observer-watchdog` comprueba cada minuto que `checked_at` tenga menos de tres minutos y que la última revisión no registrara un error interno; al detectar una caída también consulta el estado de launchd para describirla. Envía por Telegram un único aviso al detectar la caída y otro al recuperarse; si Telegram no está disponible, conserva el aviso en una cola privada y reintenta. Este vigilante no depende del Dashboard ni reinicia o edita Centinela. Sus registros están en `~/Library/Logs/tone-bot-observer-watchdog.*.log`.

El bot de descargas mantiene un único proceso launchd y reintenta los cortes de `getUpdates` con espera progresiva (5 segundos hasta 5 minutos); ante HTTP 429 respeta `retry_after`. Registra una marca de conexión estable cada cinco minutos y al recuperar la conexión. Centinela borra el aviso de un corte de long polling cuando encuentra una marca de éxito posterior. Así, un reset de socket transitorio no aparece como una caída persistente si el bot ya se reconectó.

## Descargas

- Los controles de URL se guardan en SQLite y los ejecuta el bot existente. Un HTTP 202 indica una orden pendiente, no una transferencia detenida. La interfaz muestra la última orden y el estado confirmado.
- Pausar y cancelar conservan los parciales. Reanudar y reintentar verifican el estado actual, los destinos públicos, los redireccionamientos y la identidad remota. Los parciales antiguos sin validador se vuelven a descargar desde cero; no se unen bytes sin conocer su identidad.
- Los servidores sin ETag fuerte ni Last-Modified requieren empezar desde cero tras una interrupción. Un servidor que ignore Range también provoca reinicio del contenido.
- Se conserva un margen de 256 MiB de disco libre. Se comprueba el tamaño conocido antes de escribir y el espacio durante el streaming.
- Los controles aMule usan EC sobre loopback. «Detener» utiliza STOP, no DELETE: no elimina los parciales. Se valida el hash contra la cola actual y se vuelve a leer tras la respuesta del motor. La confirmación de la orden no significa que se haya completado la descarga.
- La cancelación de una lectura de red puede tardar hasta el timeout de la conexión.

## Revisar archivos

Más → Revisar archivos muestra la cuarentena existente y los archivos que Organizer no ha podido clasificar. La decisión incluye título, categoría y, para series/anime, temporada y episodio. Se comprueba que el archivo no haya cambiado, sigue dentro de cuarentena y no sea un enlace simbólico. Se conservan estabilidad, comprobación de destino y subida temporal. Un destino existente no se reemplaza.

Las reglas recordadas son fragmentos literales del nombre, sin expresiones regulares ni comandos. Conservan título/categoría/año; nunca reutilizan el episodio de un archivo anterior. La extracción de temporada y episodio sigue haciéndose por archivo. Las reglas se pueden eliminar en esta sección.

El historial de actividad permite abrir el recorrido de un archivo y conserva la relación al pasar a cuarentena. «Enviado a biblioteca Emby» confirma la transferencia al destino: no certifica que el servidor haya terminado de indexarlo. No se reconstruye retrospectivamente una etapa de la que no existía registro.

## Alertas

Cada seguimiento tiene un botón Alertas. Se configura precio máximo, bajada mínima, reposición y silencio. Una regla general se aplica a todos los destinatarios; una regla individual la sustituye para ese destinatario. Los filtros se combinan. Las preferencias por defecto conservan el comportamiento previo. No se envían ofertas antiguas al guardar. Silenciar retira avisos pendientes del producto/destinatario, conservando el historial publicado.

## Diagnóstico y copias

Más → Diagnóstico distingue procesos en ejecución de lecturas disponibles; consulta EC de aMule, antigüedad de lecturas Emby y resultado de las copias. No pretende certificar la entrega de un mensaje de Telegram sin enviarlo. La exportación no incluye contraseñas, tokens, cookies, enlaces privados, rutas locales ni logs completos. Las apps ofrecen guardar/compartir el JSON generado por el origen del Dashboard.

El proceso existente del Dashboard crea una copia diaria de cada SQLite mediante la API online de backup, incluyendo datos confirmados del WAL. Comprueba integridad y conserva las 14 últimas copias de cada base en `~/.local/share/emby_organizer/backups/`. Las carpetas se crean privadas y los archivos con modo 0600. Las copias permanecen en el mismo Mac: protegen frente a errores de datos, no frente a la pérdida de ese disco.

Restauración segura a una ruta **nueva**:

```sh
.venv/bin/python scripts/restore-backup.py /ruta/copia.sqlite3 /ruta/recuperada.sqlite3
```

La herramienta rechaza sobrescribir un archivo existente y comprueba integridad. Detener los servicios afectados antes de sustituir una base activa; conservar su copia anterior junto con sus archivos WAL/SHM. No copiar una base activa con `cp` ni sustituirla mientras se escribe.

## Verificación

`bash scripts/check.sh` usa una base temporal para las pruebas del servidor. Incluye seguridad, protocolo aMule, revisión, recuperación de descargas, copias y preferencias. Los tests de Swift verifican el aislamiento por autoridad HTTPS y la migración del llavero sin copiar una credencial heredada a otro servidor.

CI ejecuta también `npm ci`, instala Chromium y realiza recorridos de navegador contra `scripts/ui-fixture.py`, un servidor ficticio que nunca accede a `.env`, aMule, Telegram ni los archivos del usuario y rechaza escrituras. Guarda capturas de diferentes tamaños como artefactos de CI. La prueba visual no sustituye las comprobaciones de dispositivos físicos.



## Tareas programadas

Inicio → Tareas programadas (o acceso directo en escritorio) muestra las automatizaciones de Codex y los trabajos internos de copias/aMule. El horario y el último resultado documentado son datos separados. El catálogo descubre nuevas automatizaciones al actualizar; la integración de sus registros sigue [TAREAS-PROGRAMADAS.md](TAREAS-PROGRAMADAS.md). La lectura usa GET autenticado. «Ejecutar ahora» usa POST autenticado con protección de origen e IDs fijos; conserva el perfil limitado y la revisión de acciones sensibles descritos en TAREAS-PROGRAMADAS.md. Los mensajes se acotan y se ocultan credenciales, URLs y rutas privadas.

## Interfaz 1.2

Tema crema común a web, macOS e iOS; conserva navegación, formularios e información. Los accesos rápidos llevan a Anime y Tareas desde Inicio; Más agrupa biblioteca, sistema y preferencias. Logs permanece al final del menú de escritorio y en Más en iPhone. El calendario y la supervisión de tareas tienen módulos separados y utilizan el transporte JSON común con timeout y controles de origen existentes.
