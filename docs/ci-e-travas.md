# CI e travas do repositório

O que é verificado antes de uma mudança entrar.

## Camadas

| Camada | Quando | Escopo |
|---|---|---|
| `.githooks/pre-commit` | a cada commit | o que está no índice |
| `.githooks/commit-msg` | a cada commit | a mensagem |
| `make check` e `make secrets` | antes do PR | árvore inteira |
| `.github/workflows/ci.yml` | push e PR em `main` e `development`, ou manual | árvore inteira e commits do PR |

Ativação dos hooks, uma vez por clone:

```bash
make hooks
```

## pre-commit

1. Vazamento: padrões sensíveis nas linhas adicionadas, arquivos proibidos (vault, inventário, tfvars, state, chaves), chave privada, arquivo grande, marcador de conflito, commit na `main` e betterleaks.
2. Referências: links relativos de Markdown e `stack_compose_path` (`.githooks/scan-refs.sh`).
3. Sintaxe do que mudou: compose, YAML, `--syntax-check` do Ansible.
4. Linters do que mudou: ansible-lint, shellcheck, Terraform (fmt, validate, tflint), actionlint e zizmor.

## commit-msg

Varre a mensagem pelos padrões sensíveis e exige Conventional Commits: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`, `security`.

## make check

| Grupo | O que cobre |
|---|---|
| `lint` | yamllint, ansible-lint, shellcheck, `terraform fmt`, workflows |
| `validate-*` | Terraform, compose no schema do Swarm, sintaxe do Ansible, padrões de segredo, `validate-alloy` |
| `check-common-copies`, `links` | cópias de arquivos comuns e referências |
| `test-bootstrap`, `inventario-diretorio`, `gateway-metrics` | renderizadores do bootstrap, leitura do inventário, métricas de gateway |
| `render-*` | renderiza templates de OPNsense, OpenWrt, Proxmox, Traefik e monitoramento e confere o resultado |
| `gates-*` | invariantes por sistema: ordem de aplicação, identidade dos equipamentos, VPN, alertas, hosts fora do Swarm, higiene |

Cada alvo tem descrição no comentário `##` da própria linha no `Makefile`; `make help` lista os que não têm dígito no nome. Na máquina local, parte das verificações é pulada com aviso quando a ferramenta não está instalada; `render-opnsense` exige `xmllint`.

`make secrets` roda betterleaks e `.githooks/scan-tree.sh`. Não faz parte do `make check`.

## CI

| Job | Faz |
|---|---|
| `check` | instala as ferramentas, roda `make check` e `make secrets` (com os commits da faixa) |
| `commits` | somente em PR; aplica o `commit-msg` a cada commit |
| `conclusion` | agrega o resultado em um único check |

O workflow começa com `permissions: {}`. As imagens de betterleaks, actionlint, zizmor e tflint usadas pelo `Makefile` são fixadas por digest; `validate-alloy` usa a imagem do Alloy com a tag do compose.
