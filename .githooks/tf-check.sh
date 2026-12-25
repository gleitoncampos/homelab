#!/usr/bin/env bash
#
# tf-check — `terraform validate` e tflint sobre os arquivos RASTREADOS.
#
# Uso: TFLINT_IMAGE=<repo:tag@sha256:...> bash .githooks/tf-check.sh
# (a imagem é fixada no Makefile; chame por `make validate-tf`)
#
# ⚠️ O diretório da stack guarda tfvars e state locais, com segredo. Ele nunca é
# montado em container nem usado pelo terraform daqui: só os `.tf` e o lock que
# o git rastreia são copiados para um diretório temporário.

set -euo pipefail

: "${TFLINT_IMAGE:?TFLINT_IMAGE não definida — rode 'make validate-tf'}"

# Em worktree vinculada o git exporta GIT_DIR ao hook; sem GIT_WORK_TREE, o
# diretório corrente viraria a raiz e o `ls-files` devolveria caminhos errados.
# GIT_INDEX_FILE fica: é o índice do commit em andamento.
unset GIT_DIR GIT_WORK_TREE
REPO="$(git rev-parse --show-toplevel)"
STACK="IaC/terraform/proxmox"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
WORK="$TMP/stack"
mkdir "$WORK"

cd "$REPO/$STACK"
mapfile -t ARQUIVOS < <(git ls-files -- '*.tf' .terraform.lock.hcl)
(( ${#ARQUIVOS[@]} )) || { echo "✗ nenhum arquivo rastreado em $STACK"; exit 1; }
for f in "${ARQUIVOS[@]}"; do
  # Um link rastreado poderia apontar para um tfvars, e o `cp` o seguiria.
  [[ ! -L "$f" ]] || { echo "✗ link simbólico em $STACK: $f"; exit 1; }
  cp --parents -- "$f" "$WORK"
done
cp -- "$REPO/.tflint.hcl" "$WORK/"

proibido="$(find "$WORK" \( -name '*.tfvars' -o -name '*.tfvars.json' -o -name '*.tfstate*' -o -name .terraform \))"
[[ -z "$proibido" ]] || { echo "✗ tfvars, state ou .terraform na cópia; nada foi executado"; exit 1; }

# O cache só guarda binário de provider, e evita baixar a cada commit.
export TF_PLUGIN_CACHE_DIR="${TF_PLUGIN_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/terraform-plugins}"
export TF_DATA_DIR="$TMP/data"
mkdir -p "$TF_PLUGIN_CACHE_DIR"

terraform -chdir="$WORK" init -backend=false -input=false -lockfile=readonly -no-color >/dev/null
terraform -chdir="$WORK" validate -no-color
echo "✓ terraform validate"

docker run --rm --network none --user "$(id -u):$(id -g)" -v "$WORK:/stack:ro" \
  "$TFLINT_IMAGE" --chdir=/stack --config=/stack/.tflint.hcl \
  --minimum-failure-severity=warning --no-color
echo "✓ tflint"
