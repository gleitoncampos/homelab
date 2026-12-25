---
name: orca
description: Criar agentes e espaços no Orca e ler as respostas
---

# Orca

O Orca roda em outra máquina. Daqui se usa só o cliente, o comando `orca`,
sempre com `--environment orca` nas operações remotas (exceção:
`orchestration send`, que usa `--on orca`). Peça `--json` e leia os
campos indicados. O ambiente `orca` é configurado pelo operador: se ele não
existir ou não responder, avise e pare.

## Conferir a conexão

```
orca environment list --json
orca status --environment orca --json
```

Segue só com `.result.runtime.reachable` igual a `true`.

## Listar espaços

Subcomando não confirmado; se falhar, consulte o guia abaixo.

```
orca worktree list --environment orca --json
```

## Criar um espaço com agente e prompt

```
orca worktree create --environment orca --repo name:<repo> --setup skip --no-parent --name <nome> --agent claude --surface terminal --prompt "<prompt>" --json
```

- O repositório de teste é `hermes-sandbox`.
- Guarde o handle do terminal em `.result.agent.outcome.handle`.

## Ler a resposta

```
orca terminal read --environment orca --terminal <handle> --json
```

O texto vem em `.result.terminal.tail[]`. Se o agente ainda não respondeu, leia
de novo depois.

## Mandar prompt a um espaço que já existe

Não confirmado.

```
orca orchestration send --on orca --to <handle> --subject <assunto> --body <texto>
```

## Guia completo

```
orca skills get orca-cli
```

## Remover espaço

Remover espaço (`worktree rm`): só com pedido explícito no app.
