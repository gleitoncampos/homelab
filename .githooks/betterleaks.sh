#!/usr/bin/env bash
#
# betterleaks — varredura de segredo com o conjunto genérico de regras.
# Complementa o scan-tree.sh e o hook, que conhecem os padrões deste repositório.
#
# Uso: BETTERLEAKS_IMAGE=<repo:tag@sha256:...> bash .githooks/betterleaks.sh <modo>
#   staged  o que está no índice (hook)
#   tree    os arquivos rastreados e, com BL_RANGE=A..B, também esses commits
# (a imagem é fixada no Makefile; chame por `make secrets-betterleaks`)
#
# ⚠️ A raiz do repositório guarda arquivo local com segredo. Ela nunca é montada
# em container: vai o diff, uma cópia só do que o git rastreia, ou o .git.

set -euo pipefail

: "${BETTERLEAKS_IMAGE:?BETTERLEAKS_IMAGE não definida — rode 'make secrets-betterleaks'}"

# Em worktree vinculada o git exporta GIT_DIR ao hook (ver tf-check.sh).
# GIT_INDEX_FILE fica: é o índice do commit em andamento.
unset GIT_DIR GIT_WORK_TREE
REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"

RUN=(docker run --rm --network none --user "$(id -u):$(id -g)"
     -v "$REPO/.betterleaks.toml:/betterleaks.toml:ro")
FLAGS=(--config /betterleaks.toml --redact --validate=false --analyze=false
       --no-banner --no-color)

case "${1:-}" in
  staged)
    # Prefixos explícitos: a configuração de diff de quem roda não muda o
    # caminho que o betterleaks lê.
    git diff --cached --no-ext-diff --no-textconv --no-color \
        --src-prefix=a/ --dst-prefix=b/ \
      | "${RUN[@]}" -i "$BETTERLEAKS_IMAGE" stdin --git-diff "${FLAGS[@]}"
    echo "✓ betterleaks (índice)"
    ;;
  tree)
    TMP="$(mktemp -d)"
    trap 'rm -rf "$TMP"' EXIT
    git ls-files -z | tar --null --ignore-failed-read -T - -cf - | tar -xf - -C "$TMP"
    "${RUN[@]}" -v "$TMP:/src:ro" -w /src "$BETTERLEAKS_IMAGE" . "${FLAGS[@]}"
    echo "✓ betterleaks (árvore rastreada)"

    range="${BL_RANGE:-}"
    [[ -n "$range" ]] || exit 0
    if [[ "$range" =~ ^0+\.\. ]]; then
      echo "– branch nova (sem commit anterior): só a árvore foi varrida"
      exit 0
    fi
    [[ "$range" == ?*..?* ]] || { echo "✗ BL_RANGE fora do formato A..B"; exit 1; }
    # Resolvido aqui: um commit que não existe tem de reprovar, e HEAD numa
    # worktree vinculada não é o HEAD do .git montado.
    base="$(git rev-parse --verify --quiet "${range%%..*}^{commit}")" \
      && head="$(git rev-parse --verify --quiet "${range##*..}^{commit}")" \
      || { echo "✗ BL_RANGE aponta para commit inexistente neste clone"; exit 1; }
    # safe.directory: o dono do .git montado não é reconhecido no container.
    "${RUN[@]}" -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory \
      -e 'GIT_CONFIG_VALUE_0=*' \
      -v "$(git rev-parse --path-format=absolute --git-common-dir):/repo/.git:ro" \
      "$BETTERLEAKS_IMAGE" git /repo --revision "$base..$head" "${FLAGS[@]}"
    echo "✓ betterleaks (commits de $range)"
    ;;
  *)
    echo "uso: $0 staged|tree"; exit 2
    ;;
esac
