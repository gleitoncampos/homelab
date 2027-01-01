#!/usr/bin/env bash
#
# test-scf-agenda-oci — make test-scf-agenda-oci
#
# ⚠️ `terraform validate` não enxerga este defeito: a `reference` da
# `proxmox_oci_image` é validada pelo provider contra o VALOR, e no validate as
# variáveis são desconhecidas. O plan do PR que criou o CT passou no `make check`
# e falhou no primeiro `terraform plan` real (`Invalid Attribute Value Match`:
# o provider só aceita `<repo>:<tag>`, e a variável exige `<tag>@sha256:<64>`).
#
# Parte 1 — plan OFFLINE da stack rastreada, com o tfvars.example, endpoints
# inalcançáveis, sem state e `-refresh=false`: o provider valida a `reference`
# sem tocar na API. Exige o plan do CT da agenda com a oci_image pela TAG e a
# conferência do digest entre ela e o CT. Controle negativo dentro do teste:
# a mesma stack com `reference = var.scf_agenda_imagem` TEM de falhar.
#
# Parte 2 — `conferir-digest-oci.sh`, chamado como o main.tf chama
# (`bash -s -- <volid> <imagem> < script`), contra um oci-archive sintético,
# com `pvesm`, `skopeo` e `uname` de mentira no PATH: aceita o arquivo certo e
# falha alto com tag movida, blob adulterado, índice sem amd64 e imagem sem
# digest.

set -euo pipefail

unset GIT_DIR GIT_WORK_TREE
REPO="$(git rev-parse --show-toplevel)"
STACK="$REPO/IaC/terraform/proxmox"
SCRIPT="$STACK/conferir-digest-oci.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
falhas=0
ok() { echo "  ✓ $*"; }
ruim() { echo "  ✗ $*"; falhas=$((falhas + 1)); }

# ------------------------------------------------------------------ parte 1 --
if ! command -v terraform >/dev/null; then
  echo "– terraform ausente; parte 1 (plan offline) pulada"
else
  WORK="$TMP/stack"
  mkdir "$WORK"
  cd "$STACK"
  mapfile -t ARQUIVOS < <(git ls-files -- '*.tf' .terraform.lock.hcl)
  for f in "${ARQUIVOS[@]}"; do
    [[ ! -L "$f" ]] || { echo "✗ link simbólico em $STACK: $f"; exit 1; }
    cp --parents -- "$f" "$WORK"
  done
  cp -- terraform.tfvars.example "$TMP/exemplo.tfvars"

  export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/terraform-plugins}"
  export TF_DATA_DIR="$TMP/data" TF_IN_AUTOMATION=1
  mkdir -p "$TF_PLUGIN_CACHE_DIR"
  terraform -chdir="$WORK" init -backend=false -input=false -lockfile=readonly -no-color >/dev/null

  IMAGEM_EX="ghcr.io/gleitoncampos/scf-agenda:1.0.0@sha256:$(printf 'a%.0s' {1..64})"
  plano() {
    # 127.0.0.1:9 (discard): qualquer chamada à API falha na hora, em vez de
    # pendurar num endereço de documentação.
    terraform -chdir="$WORK" plan -input=false -no-color -lock=false -refresh=false \
      -var-file="$TMP/exemplo.tfvars" \
      -var 'proxmox_api_url_primary=https://127.0.0.1:9/' \
      -var 'proxmox_api_url_secondary=https://127.0.0.1:9/' \
      -var 'proxmox_api_token_secret_primary=00000000-0000-0000-0000-000000000000' \
      -var 'proxmox_api_token_secret_secondary=00000000-0000-0000-0000-000000000000' \
      -var 'proxmox_node_primary=no1' -var 'proxmox_node_secondary=no2' \
      -var 'orca_vm_id=990' -var 'orca_hostname=orca-teste' \
      -var 'hermes_vm_id=991' -var 'hermes_hostname=hermes-teste' \
      -var 'scf_agenda_vm_id=992' -var 'scf_agenda_hostname=scf-teste' \
      -var "scf_agenda_imagem=$IMAGEM_EX" \
      -target=proxmox_virtual_environment_container.scf_agenda 2>&1
  }

  echo "plan offline do CT da agenda:"
  if saida="$(plano)"; then ok "plan sem erro"; else ruim "plan falhou:"; printf '%s\n' "$saida" | grep -E 'Error|│' | head -20; fi
  grep -q 'Plan: 3 to add, 0 to change, 0 to destroy' <<<"$saida" \
    && ok "3 to add (oci_image, conferência, CT)" || ruim "esperado 'Plan: 3 to add, 0 to change, 0 to destroy'"
  grep -qE '^\s+\+ reference\s+= "ghcr\.io/gleitoncampos/scf-agenda:1\.0\.0"$' <<<"$saida" \
    && ok "oci_image pela tag, sem o digest" || ruim "reference da oci_image não é só a tag"
  grep -q '# terraform_data.scf_agenda_digest will be created' <<<"$saida" \
    && ok "conferência do digest no plano" || ruim "terraform_data.scf_agenda_digest ausente do plano"
  grep -qF "\"$IMAGEM_EX\"" <<<"$saida" \
    && ok "conferência recebe a imagem com o digest" || ruim "imagem com digest não chega à conferência"

  # Controle negativo: o defeito original tem de ficar vermelho aqui.
  sed -i -E 's|^(\s*reference\s*=\s*)replace\(var\.scf_agenda_imagem,.*$|\1var.scf_agenda_imagem|' "$WORK/main.tf"
  grep -qE '^\s*reference\s*=\s*var\.scf_agenda_imagem$' "$WORK/main.tf" || ruim "controle negativo não aplicou a sabotagem"
  if saida="$(plano)"; then
    ruim "controle negativo: o plan com o digest na reference PASSOU (o teste não pega o defeito)"
  elif grep -q 'Invalid Attribute Value Match' <<<"$saida"; then
    ok "controle negativo: digest na reference reprovado pelo provider"
  else
    ruim "controle negativo falhou por outro motivo:"; printf '%s\n' "$saida" | grep -E 'Error' | head -5
  fi
fi

# ------------------------------------------------------------------ parte 2 --
echo "conferir-digest-oci.sh contra oci-archive sintético:"
F="$TMP/f"
mkdir -p "$F/bin"
sha() { sha256sum "$1" | cut -d' ' -f1; }

# Dois manifests de plataforma: o "certo" e o de uma tag movida.
printf '{"schemaVersion":2,"mediaType":"application/vnd.oci.image.manifest.v1+json","layers":[],"x":"certo"}' >"$F/m1"
printf '{"schemaVersion":2,"mediaType":"application/vnd.oci.image.manifest.v1+json","layers":[],"x":"movido"}' >"$F/m2"
M1="sha256:$(sha "$F/m1")"
M2="sha256:$(sha "$F/m2")"

indice() { # $1 = arquivo, $2 = arquitetura da entrada de plataforma
  printf '{"schemaVersion":2,"mediaType":"application/vnd.oci.image.index.v1+json","manifests":[{"mediaType":"application/vnd.oci.image.manifest.v1+json","digest":"%s","size":1,"platform":{"architecture":"%s","os":"linux"}},{"mediaType":"application/vnd.oci.image.manifest.v1+json","digest":"sha256:%s","size":1,"platform":{"architecture":"unknown","os":"unknown"}}]}' \
    "$M1" "$2" "$(printf 'b%.0s' {1..64})" >"$1"
}
indice "$F/indice-ok.json" amd64
indice "$F/indice-arm.json" arm64
IMAGEM="ghcr.io/gleitoncampos/scf-agenda:1.0.0@sha256:$(sha "$F/indice-ok.json")"

arquivo() { # $1 = saída, $2 = digest no index.json, $3 = conteúdo do blob com esse nome
  local d="$F/arq-$RANDOM"
  mkdir -p "$d/blobs/sha256"
  printf '{"schemaVersion":2,"manifests":[{"mediaType":"application/vnd.oci.image.manifest.v1+json","digest":"%s","size":1}]}' "$2" >"$d/index.json"
  cp "$3" "$d/blobs/sha256/${2#sha256:}"
  printf '{"imageLayoutVersion":"1.0.0"}' >"$d/oci-layout"
  tar -C "$d" -cf "$1" oci-layout index.json blobs
}
arquivo "$F/certo.tar" "$M1" "$F/m1"
arquivo "$F/movido.tar" "$M2" "$F/m2"
arquivo "$F/adulterado.tar" "$M1" "$F/m2"

cat >"$F/bin/pvesm" <<'EOF'
#!/usr/bin/env bash
[[ "$1" == path ]] && printf '%s\n' "$ARQ_TESTE"
EOF
cat >"$F/bin/skopeo" <<'EOF'
#!/usr/bin/env bash
[[ "$1 $2" == "inspect --raw" ]] && cat "$INDICE_TESTE"
EOF
cat >"$F/bin/uname" <<'EOF'
#!/usr/bin/env bash
echo x86_64
EOF
chmod +x "$F/bin/"*

caso() { # $1 = descrição, $2 = rc esperado (0/1), $3 = trecho esperado, $4 = arquivo, $5 = índice, $6 = imagem
  local saida rc=0
  saida="$(PATH="$F/bin:$PATH" ARQ_TESTE="$4" INDICE_TESTE="$5" \
    bash -s -- local:vztmpl/teste.tar "$6" <"$SCRIPT" 2>&1)" || rc=$?
  if [[ "$rc" == "$2" ]] && grep -qF -- "$3" <<<"$saida"; then
    ok "$1"
  else
    ruim "$1 (rc=$rc): $saida"
  fi
}
caso "arquivo do digest fixado: aceito" 0 "✓ digest conferido: $M1" "$F/certo.tar" "$F/indice-ok.json" "$IMAGEM"
caso "tag movida: reprovado" 1 "DIGEST NÃO BATE" "$F/movido.tar" "$F/indice-ok.json" "$IMAGEM"
caso "blob do manifest adulterado: reprovado" 1 "blob do manifest no arquivo tem hash" "$F/adulterado.tar" "$F/indice-ok.json" "$IMAGEM"
caso "índice sem linux/amd64: reprovado" 1 "exatamente uma entrada linux/amd64" "$F/certo.tar" "$F/indice-arm.json" "$IMAGEM"
caso "imagem sem digest: reprovada" 1 "imagem sem <tag>@sha256" "$F/certo.tar" "$F/indice-ok.json" "${IMAGEM%@*}"

if ((falhas)); then
  echo "✗ test-scf-agenda-oci: $falhas falha(s)"
  exit 1
fi
echo "✓ test-scf-agenda-oci"
