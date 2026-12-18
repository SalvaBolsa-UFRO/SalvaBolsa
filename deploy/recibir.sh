#!/usr/bin/env bash
set -euo pipefail

# El prefijo evita que un receptor anterior despliegue sin migrar.
sha=${SSH_ORIGINAL_COMMAND:-}
case "${1:-}" in
  backend)
    servicios=(api planificador)
    espera_salud=270
    if [[ "$sha" != "migrar-v1 "* ]]; then
      echo "El backend requiere el protocolo migrar-v1." >&2
      exit 2
    fi
    sha=${sha#* }
    ;;
  frontend)
    servicios=(web)
    espera_salud=100
    ;;
  *) echo "Componente desconocido." >&2; exit 2 ;;
esac
if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Se esperaba el SHA del commit." >&2
  exit 2
fi

cd "$(dirname "$0")"
umask 077
imagen="salvabolsa-$1"
candidata="$imagen:$sha"
actual="$imagen:actual"
compose=(docker compose -f compose.yaml)

# Los dos repositorios pueden publicar al mismo tiempo en la misma VPS.
exec 9<compose.yaml
flock -w 300 9
"${compose[@]}" config --quiet
previa=$(docker image inspect --format '{{.Id}}' "$actual" 2>/dev/null || true)
docker image load --quiet
revision=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$candidata")
if [[ "$revision" != "$sha" ]]; then
  echo "La imagen no corresponde al commit solicitado." >&2
  exit 1
fi

arrancar() {
  "${compose[@]}" up -d --wait --wait-timeout "$espera_salud" --pull never --no-deps "${servicios[@]}"
}

migrador() {
  # Usar la imagen candidata en la misma red y con el entorno del backend.
  # El servicio en ejecución conserva su imagen y sus puertos.
  "${compose[@]}" -f - run --rm --no-deps --pull never -T --interactive=false \
    api python -m app.migraciones "$@" <<YAML
services:
  api:
    image: $candidata
YAML
}

respaldar() {
  local destino
  mkdir -p respaldos
  destino="respaldos/$(date -u +%Y%m%dT%H%M%S%NZ)-$sha.dump"
  temporal=$(mktemp respaldos/.parcial.XXXXXXXX)
  "${compose[@]}" exec -T db pg_dump -U postgres -d salvabolsa -Fc --lock-wait-timeout=10s > "$temporal"
  # Leer el archivo completo sin restaurar sobre la base activa.
  "${compose[@]}" exec -T db pg_restore --exit-on-error --file=/dev/null < "$temporal"
  mv -- "$temporal" "$destino"
  temporal=
  echo "Respaldo verificado: $destino"
}

migrar() {
  local plan permiso
  local -a opciones=()
  plan=$(migrador plan)
  if [[ "$plan" == actual ]]; then
    echo "Base al día."
    return
  fi
  if [[ ! "$plan" =~ ^(automatico|revision):[0-9a-f]{64}$ ]]; then
    echo "Plan inválido. Se cancela el despliegue." >&2
    exit 1
  fi
  permiso="aprobaciones/$sha"
  if [[ "$plan" == revision:* ]]; then
    mkdir -p aprobaciones
    if [[ ! -f "$permiso" || "$(<"$permiso")" != "$plan" ]]; then
      echo "Se requiere revisión manual en la VPS. Commit $sha. Plan $plan." >&2
      exit 1
    fi
    opciones=(--aprobar "$plan")
  fi
  respaldar
  if (( ${#opciones[@]} )); then
    # Consumir la aprobación incluso si la ejecución falla.
    rm -- "$permiso"
  fi
  migrador aplicar --esperado "$plan" "${opciones[@]}"

  # Conservar los cinco últimos respaldos creados por este receptor.
  local -a copias=(respaldos/[0-9]*Z-*.dump)
  local i
  for ((i=0; i<${#copias[@]}-5; i++)); do
    if [[ "${copias[i]}" =~ ^respaldos/[0-9]{8}T[0-9]{15}Z-[0-9a-f]{40}\.dump$ ]]; then
      rm -- "${copias[i]}" || echo "Revisar espacio en respaldos." >&2
    fi
  done
}

if [[ "$1" == backend ]]; then
  temporal=
  trap 'if [[ -n "$temporal" ]]; then rm -f -- "$temporal"; fi; docker image rm "$candidata" >/dev/null 2>&1 || true' EXIT
  migrar
  trap - EXIT
fi

nueva=$(docker image inspect --format '{{.Id}}' "$candidata")
if [[ -n "$previa" && "$previa" != "$nueva" ]]; then
  docker image tag "$previa" "$imagen:anterior"
fi
docker image tag "$candidata" "$actual"
docker image rm "$candidata" >/dev/null
if arrancar; then
  echo "$imagen desplegada en $sha."
else
  echo "Falló la verificación de $imagen en $sha." >&2
  if [[ "$1" == backend ]]; then
    echo "La recuperación de imagen conserva los cambios ya confirmados en PostgreSQL." >&2
  fi
  if [[ -n "$previa" ]]; then
    docker image tag "$previa" "$actual"
    arrancar
    echo "Versión previa restaurada." >&2
  else
    "${compose[@]}" stop "${servicios[@]}"
    docker image tag "$actual" "$imagen:fallida"
    docker image rm "$actual" >/dev/null
    echo "Primer despliegue sin versión previa. Servicios detenidos." >&2
  fi
  exit 1
fi
