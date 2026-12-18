# Instalar el backend

## Requisitos

Git, Python 3.12, uv y un servidor PostgreSQL 17 con las herramientas `psql` y `createdb`. Los ejemplos usan PowerShell. Ejecutar desde la raíz del repositorio.

```powershell
git clone https://github.com/SalvaBolsa-UFRO/SalvaBolsa.git
cd SalvaBolsa
git switch develop
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
```

Para revisar una rama de trabajo, seleccionar esa rama antes de instalar.

## Preparar una base vacía

El administrador crea una base vacía y asigna como propietario el rol de desarrollo. Configurar la conexión para esa base. El archivo de contraseñas de libpq se guarda fuera del repositorio.

```powershell
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '5432'
$env:PGUSER = Read-Host 'Rol propietario'
$env:PGDATABASE = Read-Host 'Nombre de la base vacía'
$env:PGPASSFILE = Read-Host 'Ruta del archivo de contraseñas PostgreSQL'
psql -X -Atc 'SELECT current_database(), current_user'
```

Desde la raíz del repositorio, aplicar el esquema inicial y luego las migraciones en orden. Cada archivo se aplica una vez a esa base.

```powershell
psql -X -v ON_ERROR_STOP=1 -f db/SalvaBolsa_PostgreSQL.sql
if ($LASTEXITCODE -ne 0) { throw "Falló el esquema inicial" }
.venv/Scripts/python.exe -m app.migraciones plan
.venv/Scripts/python.exe -m app.migraciones aplicar
```

Si se restaura una copia, comprobar qué migraciones contiene antes de aplicar las pendientes. [Detalle de las migraciones](../migrations/README.md).

## Iniciar la API

La API firma los tokens RS256 con `SALVABOLSA_JWT_PRIVATE_KEY` y verifica su firma con `SALVABOLSA_JWT_PUBLIC_KEY`. Ambas variables contienen el PEM completo. Para preparar las claves de desarrollo, desde la raíz del repositorio:

```powershell
.\.venv\Scripts\python.exe scripts/claves_dev.py
```

Ejecutar en la terminal que iniciará la API las asignaciones PowerShell que imprime el script. También prepara un par EC para las credenciales QR, su identificador y una clave para cifrar el código de retiro. Por defecto guarda los archivos en `%LOCALAPPDATA%\SalvaBolsa\claves`. Para otra carpeta, usar `--dir` con una ruta externa al repositorio. En los siguientes arranques, cargar las mismas claves con las asignaciones anteriores. El script protege las claves existentes frente a sobrescrituras.

### Correo y enlaces de verificación

| Variable | Uso |
| --- | --- |
| `SALVABOLSA_WEB_URL` | URL pública que la API utiliza para construir los enlaces del correo. |
| `SALVABOLSA_SMTP_HOST` | Servidor SMTP para enviar los mensajes. |
| `SALVABOLSA_SMTP_PORT` | Puerto SMTP. Por defecto, `587`. |
| `SALVABOLSA_SMTP_TLS` | STARTTLS está activo por defecto. El valor `0` lo desactiva. |
| `SALVABOLSA_SMTP_USER` y `SALVABOLSA_SMTP_PASSWORD` | Credenciales para servidores que requieren autenticación. |
| `SALVABOLSA_SMTP_FROM` | Dirección del remitente. Si se omite, se usa `SALVABOLSA_SMTP_USER`. |
| `SALVABOLSA_CORREO_CONSOLA` | Con valor `1` y sin host SMTP, muestra el mensaje y su enlace en la consola local. |

### Arranque

Configura `SALVABOLSA_WEB_ORIGINS` con los orígenes que admite CORS, separados por comas. En desarrollo, `SALVABOLSA_GEOCODIFICACION=simulador` y `SALVABOLSA_PASARELA=simulador` seleccionan las integraciones simuladas. Para pagar con Webpay Plus, ver [Webpay Plus](#webpay-plus).

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

La documentación interactiva de la API está en `/docs`.

### Webpay Plus

Con `SALVABOLSA_PASARELA=transbank`, los pagos y los reembolsos usan Webpay Plus de Transbank. Las transferencias a los comercios siguen simuladas, porque Webpay Plus no paga a cuentas de terceros.

| Variable | Uso |
| --- | --- |
| `SALVABOLSA_PASARELA` | `transbank` usa Webpay Plus para pagos y reembolsos; `simulador`, la pasarela simulada. |
| `SALVABOLSA_API_URL` | URL de la API sin `/api/v1`, por ejemplo `http://127.0.0.1:8000`. Webpay devuelve el navegador a `/api/v1/pagos/webpay/retorno`. |
| `SALVABOLSA_TRANSBANK_AMBIENTE` | `integracion` (por defecto) o `produccion`. |
| `SALVABOLSA_TRANSBANK_CODIGO` y `SALVABOLSA_TRANSBANK_API_KEY` | Código de comercio y llave secreta. En integración, si faltan las dos, se usan las credenciales públicas de prueba de Transbank. En producción son obligatorias. |

Cómo funciona:

- `iniciarPago` devuelve como `urlPago` una página de la API que envía el formulario a Webpay, porque Webpay exige un `POST` con `token_ws`. El token dura 5 minutos; después, un nuevo `iniciarPago` crea otra transacción.
- Al terminar, Webpay devuelve el navegador a la API. La API confirma la transacción y redirige a la `urlRetorno` del último dispositivo que inició el pago, solo si pertenece a un origen de `SALVABOLSA_WEB_ORIGINS`. Si es `salvabolsa://`, muestra un enlace para volver a la app.
- Si el vecino anula, el pago queda rechazado y puede reintentar. Si se agota el tiempo del formulario, el pago vence.
- Webpay devuelve el navegador apenas termina el pago. Si el vecino lo cierra justo antes de volver, la transacción queda sin confirmar y Transbank la anula sin cobrar. El planificador la consulta 11 minutos después de creada y vence el pago. Si Transbank no responde, reintenta con una espera creciente, de 1 minuto a 6 horas.
- El reembolso de un pago tardío o duplicado anula la transacción en Webpay y queda confirmado en la misma llamada.

Para probar en integración, usar estas tarjetas en el formulario de Webpay, con CVV `123` y cualquier fecha de vencimiento. Cuando pida autenticarse, usar RUT `11.111.111-1` y clave `123`.

| Tarjeta | Número | Resultado |
| --- | --- | --- |
| VISA crédito | `4051 8856 0044 6623` | Aprobada |
| Mastercard crédito | `5186 0595 5959 0568` | Rechazada |

En el teléfono, con la app apuntando a `http://127.0.0.1:8000`, ejecutar `adb reverse tcp:8000 tcp:8000`. Así el navegador del teléfono también abre la página de pago y la vuelta desde Webpay.

En otra terminal con las mismas variables de conexión, claves e integraciones, inicia el planificador desde la raíz del repositorio:

    .\.venv\Scripts\python.exe -m app.jobs.planificador

Cada diez segundos revisa retenciones, pagos de Webpay que no volvieron, bolsas, liquidaciones, reembolsos y transferencias. Un bloqueo de sesión en PostgreSQL permite que una sola instancia ejecute estas tareas. Las llamadas HTTP manuales a los procesos internos requieren `X-Scheduler-Key` con el valor de `SALVABOLSA_SCHEDULER_KEY`.

## Pruebas

El contrato versionado está en `docs/openapi.yaml`. Para ejecutar también las verificaciones de la exportación anterior, solicitar la exportación privada de OpenAPI y colocarla en `contracts/salvabolsa.openapi.json`. Sin ese archivo pytest omite las pruebas que lo consultan.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Para integración, crear una base **exclusiva de pruebas**, por ejemplo `salvabolsa_pruebas`, con el mismo propietario. Establecer `PGDATABASE` con ese nombre y aplicar allí el esquema inicial y las migraciones con el bloque anterior. Comprobar que el archivo de contraseñas permite el acceso a esa base.

```powershell
$env:PGDATABASE = 'salvabolsa_pruebas'
psql -Atc 'SELECT current_database()'
$env:SALVA_TEST_POSTGRES = '1'
.\.venv\Scripts\python.exe -m pytest -q
```

Las pruebas HTTP crean sus propios vecinos, comercios y pedidos. La clave pública del emisor real y las cuentas de desarrollo del equipo son independientes de estas pruebas.
