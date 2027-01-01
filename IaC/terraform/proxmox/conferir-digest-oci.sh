#!/usr/bin/env bash
#
# conferir-digest-oci — confere, NO NÓ Proxmox, que o .tar baixado pelo PVE
# (`oci-registry-pull`) é a imagem do digest fixado no terraform.tfvars.
#
# Uso (no nó):  bash -s -- <volid> <repo>:<tag>@sha256:<64 hex> < conferir-digest-oci.sh
# Quem chama é o `terraform_data.scf_agenda_digest` (main.tf), por ssh, entre a
# `proxmox_oci_image` e o CT: divergência sai com código 1, o apply para e o CT
# não nasce.
#
# Por que existe: o provider e a API do PVE só aceitam `<repo>:<tag>` (o regex
# da API termina na tag), então o pull é pela tag, que é mutável. O digest
# fixado é de um índice multi-arch, e o PVE roda `skopeo copy` SEM `--all`: o
# arquivo guarda só o manifest da plataforma do nó. Por isso se confere:
#   1. o índice, lido do registry PELO DIGEST (o skopeo recusa conteúdo que não
#      bate com o digest pedido), tem uma entrada linux/amd64;
#   2. o index.json do arquivo aponta para essa entrada, e só para ela;
#   3. o blob do manifest dentro do arquivo tem esse hash.
# Só leitura: não baixa camada nem altera o arquivo.

set -euo pipefail

falha() { echo "✗ conferir-digest-oci: $*" >&2; exit 1; }

main() {
  local volid="${1:-}" imagem="${2:-}"
  [[ -n "$volid" && -n "$imagem" ]] || falha "uso: <volid> <repo>:<tag>@sha256:<64 hex>"
  [[ "$imagem" =~ ^([^@]+):[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}@(sha256:[0-9a-f]{64})$ ]] \
    || falha "imagem sem <tag>@sha256:<64 hex>: $imagem"
  local repo="${BASH_REMATCH[1]}" indice="${BASH_REMATCH[2]}"
  [[ "$(uname -m)" == x86_64 ]] || falha "nó não é amd64 ($(uname -m)): a plataforma conferida seria outra"

  local caminho
  caminho="$(pvesm path "$volid" </dev/null)" || falha "pvesm path falhou para $volid"
  [[ -f "$caminho" ]] || falha "arquivo do volume não existe: $caminho"

  local esperado
  esperado="$(skopeo inspect --raw "docker://$repo@$indice" </dev/null | python3 -c '
import json, sys
d = json.load(sys.stdin)
if "manifests" not in d:
    print(sys.argv[1])  # digest fixado já é de um manifest de plataforma
    sys.exit(0)
amd64 = [m["digest"] for m in d["manifests"]
         if (m.get("platform") or {}).get("os") == "linux"
         and (m.get("platform") or {}).get("architecture") == "amd64"]
if len(amd64) != 1:
    sys.exit("índice sem exatamente uma entrada linux/amd64: %d" % len(amd64))
print(amd64[0])
' "$indice")" || falha "não consegui ler o índice $repo@$indice no registry"

  local obtido
  obtido="$(tar -xOf "$caminho" index.json | python3 -c '
import json, sys
m = json.load(sys.stdin).get("manifests", [])
if len(m) != 1:
    sys.exit("index.json do arquivo com %d manifests (esperado 1)" % len(m))
print(m[0]["digest"])
')" || falha "index.json ilegível em $caminho"

  [[ "$obtido" == "$esperado" ]] \
    || falha "DIGEST NÃO BATE: o arquivo tem $obtido, o índice $indice fixa $esperado para linux/amd64 (a tag foi movida?)"

  local hash
  hash="$(tar -xOf "$caminho" "blobs/sha256/${obtido#sha256:}" | sha256sum | cut -d' ' -f1)" \
    || falha "blob do manifest ausente no arquivo"
  [[ "sha256:$hash" == "$obtido" ]] || falha "blob do manifest no arquivo tem hash sha256:$hash, não $obtido"

  echo "✓ digest conferido: $obtido (linux/amd64 de $indice) em $volid"
}

main "$@"
exit
