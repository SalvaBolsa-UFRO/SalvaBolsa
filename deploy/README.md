# Desplegar SalvaBolsa desde main

Cada repositorio ejecuta sus propias pruebas. En un `push` a `main`, incluido
un merge, GitHub Actions construye la imagen del commit probado y comprueba
que siga siendo la punta de la rama antes de enviarla por SSH. Los pull requests
y los cambios en `develop` solo ejecutan las comprobaciones.

| Repositorio | Servicios que se actualizan | Comprobación en la VPS |
| --- | --- | --- |
| SalvaBolsa | API y planificador | La API responde y puede leer PostgreSQL. El planificador tiene el bloqueo de trabajo. |
| SalvaBolsaFront | Web Flutter | Nginx sirve `main.dart.js`. |

La VPS recibe imágenes comprimidas. Los despliegues mantienen PostgreSQL y
su volumen, y dejan intactos los archivos de configuración del servidor.
El receptor del backend respalda y migra la base antes de actualizar la API y el
planificador. **En una VPS ya preparada**, sigue la [actualización del receptor y
la guía de aprobación](migraciones.md). Omite la inicialización de la base.

## 1. Preparar la VPS una vez

Esta configuración presupone Linux x86-64, Bash, `flock`, OpenSSH, Docker
Engine y Docker Compose con soporte para `start_interval` y `up --wait`.
El usuario de despliegue debe poder ejecutar Docker sin interacción. Usa
una cuenta dedicada y limita quién puede publicar cambios en `main`.

1. En `/opt/salvabolsa`, instala `compose.yaml` y `recibir.sh` de esta carpeta.
   Conserva los finales de línea LF. En instalaciones nuevas copia también
   `db/SalvaBolsa_PostgreSQL.sql`. La imagen trae las migraciones.
2. En ese mismo directorio crea `db.env` con una línea
   `POSTGRES_PASSWORD=...` para el administrador de PostgreSQL. Copia
   `backend.env.example` como `backend.env`, completa las variables y usa
   una contraseña distinta en `PGPASSWORD` para el rol `salvabolsa`.
   Restringe la lectura de los dos archivos al usuario de despliegue.
3. Configura el origen web, los pares de claves JWT y QR, las claves independientes
   de 32 bytes en base64url para códigos y cuentas, los secretos y el SMTP según
   el [README del backend](../README.md). Conserva las claves y sus versiones
   entre despliegues. El ejemplo usa simuladores. Para probar el pago por navegador
   hace falta la URL de un simulador accesible. El pipeline no instala ese servicio.
4. En el proxy HTTPS de la VPS dirige `/api/` a `http://127.0.0.1:8000` conservando
   la ruta y el resto a `http://127.0.0.1:8080`. Mantén `/api/v1/internal/`
   fuera de las rutas públicas. PostgreSQL queda en la red interna de Compose.

Comprueba la configuración e inicia la base desde la VPS.

```bash
cd /opt/salvabolsa
docker compose config --quiet
docker compose up -d --wait db
```

**Solo en una base nueva y vacía**, crea el rol y establece su contraseña
en el diálogo de `psql` con el mismo valor de `PGPASSWORD`.

```bash
docker compose exec db psql -U postgres -d salvabolsa
```

```sql
CREATE ROLE salvabolsa LOGIN;
GRANT CREATE ON DATABASE salvabolsa TO salvabolsa;
\password salvabolsa
\q
```

En esa base nueva, aplica el esquema inicial una vez desde `/opt/salvabolsa`.

```bash
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U salvabolsa -d salvabolsa \
  < db/SalvaBolsa_PostgreSQL.sql
docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U postgres -d salvabolsa \
  -c 'REVOKE CREATE ON DATABASE salvabolsa FROM salvabolsa'
```

El primer despliegue aplicará las migraciones. El respaldo usa el servicio
`db` local de este Compose. Una base externa necesitaría su propio mecanismo
de respaldo y la correspondiente adaptación del receptor.

## 2. Conectar los repositorios

Usa un par SSH exclusivo por repositorio. En `~/.ssh/authorized_keys` del usuario
de despliegue, agrega una línea por clave pública. Sustituye cada marcador por
la línea pública completa, incluido su tipo. El [comando restringido de OpenSSH](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)
entrega al receptor `migrar-v1 <SHA>` para el backend o el SHA para el frontend
mediante `SSH_ORIGINAL_COMMAND`.

```text
restrict,command="/bin/bash /opt/salvabolsa/recibir.sh backend" CLAVE_PUBLICA_BACKEND
restrict,command="/bin/bash /opt/salvabolsa/recibir.sh frontend" CLAVE_PUBLICA_FRONTEND
```

En cada repositorio prepara el entorno `vps` en **Settings → Environments** y
limita los despliegues a la rama `main`. Para publicar automáticamente deja
el entorno sin revisores obligatorios. Define estos valores en el entorno.

| Nombre | Tipo | Valor |
| --- | --- | --- |
| `VPS_HOST` | Secreto | Host o IP accesible por el ejecutor de GitHub, sin protocolo ni puerto. |
| `VPS_USER` | Secreto | Usuario de despliegue. |
| `VPS_SSH_KEY` | Secreto | Clave privada multilínea del repositorio para uso no interactivo. |
| `VPS_KNOWN_HOSTS` | Secreto | Línea completa de `known_hosts` verificada con la consola del proveedor. Para puerto alternativo usa `[host]:puerto`. |
| `VPS_PORT` | Variable opcional | Puerto SSH. Por defecto se usa 22. |
| `API_URL` | Variable solo en SalvaBolsaFront | URL pública HTTPS de la API, por ejemplo `https://salvabolsa.example/api/v1`. |

## 3. Publicar y verificar

Integra los cambios en `main` del backend y luego en `main` del frontend.
En **Actions**, comprueba primero las pruebas y luego el trabajo de despliegue.
Las [reglas de concurrencia](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
evitan interrumpir un despliegue con otro del mismo repositorio. En la VPS,
`flock` coordina los dos repositorios.

```bash
cd /opt/salvabolsa
docker compose ps
curl -fsS 'https://salvabolsa.example/api/v1/publicaciones/cercanas?comuna=TEMUCO&size=1'
curl -fsSI 'https://salvabolsa.example/main.dart.js'
```

Sustituye el dominio de ejemplo por el real. Durante el reemplazo puede haber
una breve interrupción. Si falla la [espera de salud de Compose](https://docs.docker.com/reference/cli/docker/compose/up/),
el receptor intenta arrancar la imagen previa y marca el despliegue como fallido.
En el primer despliegue detiene el componente fallido si aún no existe una versión previa.
La recuperación cubre imágenes, sin revertir datos ni cambios en la configuración.
Tras corregir el problema, vuelve a ejecutar el workflow del último commit de `main`.

Si cambian `compose.yaml` o `recibir.sh`, actualiza esos archivos en la VPS antes
de publicar una versión que dependa de ellos. El pipeline solo transfiere imágenes.

### Si se agota el tiempo de conexión SSH

El backend intenta conectar hasta tres veces con `ConnectTimeout=20`.
Si el envío termina con `ssh: connect to host … port 22: Connection timed out`,
la VPS aún no recibió la imagen ni inició las migraciones de ese intento.
El mensaje `gzip: stdout: Broken pipe` aparece cuando SSH cierra la tubería.

Comprueba que el commit siga en la punta de `main` y selecciona **Re-run jobs →
Re-run failed jobs** en Actions. Si el problema persiste, revisa `VPS_HOST`,
`VPS_PORT` y la conectividad desde GitHub hacia la VPS. Si el registro ya muestra
`Loaded image`, revisa el resultado de las migraciones y el estado de los
contenedores antes de repetir el despliegue.

### Diagnosticar el arranque del backend

Si Compose detiene el primer despliegue, los contenedores conservan el historial de
sus últimas sondas. Desde la cuenta de despliegue puedes consultar la salida y la
duración de cada intento.

```bash
docker inspect -f '{{.Name}}{{range .State.Health.Log}}{{println}}{{.Start}} {{.End}} exit={{.ExitCode}} {{.Output}}{{end}}' \
  salvabolsa-api-1 salvabolsa-planificador-1
```

Las sondas de la API y el planificador tienen 35 segundos para completar cada
intento. Compose les da 60 segundos de arranque y el receptor espera hasta 270
segundos por ambos servicios en paralelo. Si aparece `Health check exceeded
timeout (8s)`, los contenedores aún tienen la configuración anterior. Actualiza
los dos archivos de despliegue y reintenta el trabajo fallido del commit vigente
de `main`. Cuando termine, comprueba que ambos servicios figuren como `healthy`
en `docker compose ps`.
