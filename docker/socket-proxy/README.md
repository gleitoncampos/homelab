# socket-proxy

Proxy filtrado do socket do Docker (`tecnativa/docker-socket-proxy`, imagem
da fábrica `ghcr.io/gleitoncampos/docker-socket-proxy`). Serviço
novo que precisa da API do Docker entra na rede do proxy; não monta o socket.

| Serviço | Onde roda | Rede | Pode |
|---|---|---|---|
| `ro` | todo nó (`mode: global`) | `socket_proxy_ro` | só leitura (`POST=0`): containers, services, tasks, networks, nodes, info, events, version |
| `orca-api` | nó com a label `homelab.vision=true`; 1 réplica, para o Orca da stack vision | `socket_proxy_orca` (attachable) | criar e gerir container, imagem, rede e volume; sem exec, swarm, secrets, configs, plugins e system |

- Nenhuma porta publicada; as duas redes são overlay `internal` (sem saída
  para a internet; não limita quem entra, e a do Orca aceita container avulso).
- ⚠️ "Só leitura" não é inofensivo: `GET /containers/{id}/json`, `/logs` e
  `/services` devolvem o env e o log dos containers, com segredo incluso.
- ⚠️ O filtro olha caminho e método, nunca o corpo: com `POST` e `CONTAINERS`,
  o `orca-api` cria container privilegiado com bind de `/`, isto é, root no nó
  (e no host Proxmox, com o CT privilegiado). Risco aceito no desenho da stack
  vision; o `:ro` do socket não impede escrita pela API.
- O consumidor chama `tcp://socket-proxy_<serviço>:2375` pela rede do serviço.
- A label vem do playbook `02` para os hosts com `homelab_vision_node=true`
  no `hosts.ini`. Sem label, o `orca-api` fica `pending`.
- O `orca-api` tem 1 réplica: o consumidor é o Orca da stack vision
  (`DOCKER_HOST=tcp://socket-proxy_orca-api:2375`). Sem a vision, volte a 0.
- Deploy: `IaC/ansible/playbooks/02-bootstrap-cluster.yml`. Gate:
  `make gates-socket-proxy`.
