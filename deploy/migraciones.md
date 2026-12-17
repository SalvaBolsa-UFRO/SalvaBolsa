# Operar las migraciones en la VPS

## Actualizar el receptor una vez

Antes del primer push a `main` con este workflow, instala la nueva versión de
`deploy/recibir.sh`. El prefijo `migrar-v1` protege contra el uso del receptor viejo.
El frontend sigue enviando el SHA. Se conservan las dos claves SSH restringidas,
los archivos de entorno, Compose y los datos. No vuelvas a ejecutar `preparar.py`.

Desde la raíz de SalvaBolsa en PowerShell usa el usuario administrador habitual.
Copia solo el receptor. Guarda la huella que se imprime para comparar en Ubuntu.

```powershell
$Servidor = Read-Host 'Usuario administrador y host SSH (usuario@host)'
(Get-FileHash -Algorithm SHA256 -LiteralPath .\deploy\recibir.sh).Hash.ToLowerInvariant()
scp -P 22 .\deploy\recibir.sh "${Servidor}:recibir-nuevo.sh"
```

En Ubuntu, en la sesión de ese administrador, pega la huella anterior cuando se
solicite. El bloque verifica el archivo, guarda la versión anterior e instala
la nueva mediante un cambio de nombre dentro de `/opt/salvabolsa`. Coordina
el cambio fuera de un despliegue en curso.

```bash
(
  set -eu
  cd "$HOME"
  read -r -p "SHA-256 obtenido en PowerShell: " huella
  [[ "$huella" =~ ^[a-f0-9]{64}$ ]]
  printf '%s  recibir-nuevo.sh\n' "$huella" | sha256sum --check -
  bash -n recibir-nuevo.sh
  destino=/opt/salvabolsa/recibir.sh
  copia=$(sudo -u sbdeploy mktemp "$destino.anterior.XXXXXXXX")
  sudo -u sbdeploy cp -p "$destino" "$copia"
  echo "Versión previa guardada en $copia"
  sudo install -m 600 -o sbdeploy -g sbdeploy recibir-nuevo.sh "$destino.nuevo"
  sudo -u sbdeploy mv "$destino.nuevo" "$destino"
  sudo -u sbdeploy bash -n "$destino"
  sudo -u sbdeploy sha256sum "$destino"
  sudo -iu sbdeploy docker compose -f /opt/salvabolsa/compose.yaml config --quiet
  echo "Receptor instalado"
)
```

## Primer despliegue

El receptor carga la imagen, comprueba el SHA y ejecuta el plan en un contenedor
efímero con las mismas variables y red que la API. El bloqueo `flock` cubre la
operación completa, incluido el respaldo, para los dos repositorios.

- Si solo existe el esquema base, el lote incluye las versiones 001 a 003.
- Si ya se aplicaron las tres y falta el historial, comprueba las fechas y su
  trigger, la tabla e índice de idempotencia y la secuencia de pedidos. Registra
  las tres con `adoptada=true` sin repetir sus sentencias. Una instalación parcial
  debe revisarse antes de reintentar. No marques versiones manualmente.
- Las versiones siguientes se toman de la imagen probada en CI, en orden.
  Si el estado es `actual`, se omiten el respaldo y la ejecución de SQL.
- Los archivos aplicados conservan su nombre y SHA-256. Si una revisión anterior
  desconoce una migración ya registrada se cancela el despliegue de esa revisión.

En una sesión `sudo -iu sbdeploy` comprueba el estado tras el primer despliegue.

```bash
cd /opt/salvabolsa
docker compose ps
docker compose exec -T db psql -X -U salvabolsa -d salvabolsa \
  -c 'SELECT version, archivo, adoptada, registrada_at FROM salvabolsa.migraciones ORDER BY version'
ls -lh respaldos/
df -h /opt/salvabolsa
```

## Aprobar un cambio revisado

Si hace falta aprobación, el trabajo de despliegue falla **antes de migrar**
y deja el SHA completo, el plan `revision:…` y los nombres de archivo en Actions.
No hay un proceso esperando. Revisa los SQL de ese commit, los datos existentes
y la compatibilidad con la imagen en uso y con la anterior. Coordina una ventana
de mantenimiento si existe riesgo de bloqueo o pérdida de datos. Si cambió
`main` usa el plan del commit vigente.

Tras la revisión, en una sesión `sudo -iu sbdeploy` ejecuta el bloque y pega
los identificadores exactos de Actions cuando se soliciten.

```bash
(
  set -eu
  cd /opt/salvabolsa
  umask 077
  read -r -p "Commit aprobado (40 caracteres): " sha
  read -r -p "Plan aprobado (revision:…): " plan
  [[ "$sha" =~ ^[a-f0-9]{40}$ && "$plan" =~ ^revision:[a-f0-9]{64}$ ]]
  printf '%s\n' "$plan" > "aprobaciones/$sha"
)
```

Reejecuta el trabajo fallido en GitHub Actions. El permiso solo sirve para ese
commit y ese plan. Se consume después del respaldo y antes de ejecutar el lote,
incluso si el SQL falla. Si decides cancelar una aprobación pendiente, retira
su archivo de `aprobaciones/`. Las claves de GitHub no necesitan acceso a una
terminal interactiva para desplegar.

## Respaldos y recuperación

Antes de escribir en la base, el receptor ejecuta [pg_dump](https://www.postgresql.org/docs/17/app-pgdump.html)
en formato personalizado y usa `pg_restore` para leer el archivo completo.
Si falla cualquiera de los dos se cancela el despliegue. Los archivos quedan
en `/opt/salvabolsa/respaldos/`, privados para `sbdeploy`. Se conservan las cinco
copias más recientes del receptor tras cada lote exitoso. Son respaldos locales
previos a migraciones. Para cubrir fallos de disco y escrituras posteriores,
programa copias periódicas fuera de la VPS, cifradas y con acceso restringido.

Para ensayar una restauración, usa una base nueva y aislada. Este ejemplo usa el
mismo servidor, con los roles originales. Comprueba que haya espacio suficiente.
Selecciona el archivo antes de ejecutar el bloque como `sbdeploy`.

```bash
(
  set -eu
  cd /opt/salvabolsa
  read -r -p "Archivo .dump sin directorio: " archivo
  [[ "$archivo" =~ ^[0-9]{8}T[0-9]{15}Z-[0-9a-f]{40}\.dump$ ]]
  test -s "respaldos/$archivo"
  ensayo="ensayo_$(date -u +%Y%m%d_%H%M%S)"
  echo "Base de ensayo $ensayo"
  docker compose exec -T db createdb -U postgres "$ensayo"
  docker compose exec -T db pg_restore --exit-on-error -U postgres -d "$ensayo" < "respaldos/$archivo"
  docker compose exec -T db psql -X -U postgres -d "$ensayo" -c 'SELECT count(*) FROM salvabolsa.pedidos'
)
```

Comprueba los datos y retira únicamente la base de ensayo cuando termines.
Si falla el SQL se revierte el lote transaccional y sigue activa la imagen
anterior. Los cambios en secuencias y efectos externos pueden no ser reversibles.
Si falla la salud de la API **después** de confirmar el lote, el receptor intenta
recuperar la imagen previa y conserva el esquema migrado. Prioriza una corrección
compatible. Una restauración sobre producción exige detener las escrituras y
reconciliar los datos creados desde el respaldo.
