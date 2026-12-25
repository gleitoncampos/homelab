#!/usr/bin/env bash
#
# higiene — chave privada, arquivo grande, marcador de conflito e commit na main.
#
# Uso: bash .githooks/higiene.sh --staged|--tree
#   --staged  o conteúdo que está no índice (hook), e a branch atual
#   --tree    os arquivos rastreados (make gates-higiene, CI)
#
# As mensagens trazem só caminho e linha: o conteúdo nunca é impresso.
# `.githooks/` guarda os próprios padrões, então fica isento das checagens de
# conteúdo (não da de tamanho).

set -euo pipefail

# 500 KB aqui é 500 * 1024 bytes.
LIMITE=512000
CHAVE='-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY-----'
CONFLITO='^(<<<<<<<|>>>>>>>) '

MODO="${1:-}"
[[ "$MODO" == --staged || "$MODO" == --tree ]] || { echo "uso: $0 --staged|--tree"; exit 2; }

# Em worktree vinculada o git exporta GIT_DIR ao hook (ver tf-check.sh).
# GIT_INDEX_FILE fica: é o índice do commit em andamento.
unset GIT_DIR GIT_WORK_TREE
REPO="$(git rev-parse --show-toplevel)"
cd "$REPO"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

FALHOU=0
falha() { printf '✗ %s\n' "$1"; FALHOU=1; }

# `=======` sozinho também é sublinhado de título; só conta durante um merge.
if [[ -e "$(git rev-parse --git-path MERGE_HEAD)" ]]; then
  CONFLITO="$CONFLITO|^======="$'\r''?$'
fi

# Números das linhas que casam. Binário é ignorado; LC_ALL=C impede que um
# texto fora de UTF-8 passe por binário. Erro do grep derruba o script.
linhas() { # linhas <regex> <arquivo>
  local out rc=0
  out="$(LC_ALL=C grep -nIE -e "$1" <"$2")" || rc=$?
  (( rc <= 1 )) || return "$rc"
  [[ -z "$out" ]] || cut -d: -f1 <<<"$out"
}

confere_conteudo() { # confere_conteudo <caminho> <arquivo-com-o-conteúdo>
  local achados n
  [[ "$1" != .githooks/* ]] || return 0
  achados="$(linhas "$CHAVE" "$2")"
  for n in $achados; do falha "chave privada: $1:$n"; done
  achados="$(linhas "$CONFLITO" "$2")"
  for n in $achados; do falha "marcador de conflito: $1:$n"; done
}

confere_tamanho() { # confere_tamanho <caminho> <bytes>
  (( $2 <= LIMITE )) || falha "arquivo grande (mais de 500 KB): $1 ($2 bytes)"
}

# A lista vai para um arquivo, e não para `< <(...)`, para que erro do git
# reprove em vez de virar lista vazia.
if [[ "$MODO" == --staged ]]; then
  [[ "$(git symbolic-ref --short -q HEAD || true)" != main ]] \
    || falha "commit na main: crie uma branch (git switch -c <nome>)"
  git diff --cached --name-only --diff-filter=ACMRT --ignore-submodules=all -z >"$TMP/lista"
else
  git ls-files -z --deduplicate >"$TMP/lista"
fi
mapfile -d '' -t ARQUIVOS <"$TMP/lista"

for f in "${ARQUIVOS[@]}"; do
  if [[ "$MODO" == --staged ]]; then
    bytes="$(git cat-file -s ":$f")"
    git show ":$f" >"$TMP/blob"
    conteudo="$TMP/blob"
  else
    # Link não é seguido: poderia apontar para arquivo local com segredo.
    # Submódulo e arquivo apagado no disco também saem aqui.
    [[ -f "$f" && ! -L "$f" ]] || continue
    bytes="$(wc -c <"$f")"
    conteudo="$f"
  fi
  confere_tamanho "$f" "$bytes"
  confere_conteudo "$f" "$conteudo"
done

(( ! FALHOU )) || exit 1
echo "✓ higiene ($MODO, ${#ARQUIVOS[@]} arquivos)"
