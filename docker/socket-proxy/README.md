# socket-proxy

Proxy filtrado do socket do Docker (`tecnativa/docker-socket-proxy`). Serviço
novo que precisa da API do Docker entra na rede do proxy; não monta o socket.

| Serviço | Onde roda | Rede | Pode |
|---|---|---|---|
| `ro` | todo nó (`mode: global`) | `socket_proxy_ro` | só leitura (`POST=0`): containers, services, tasks, networks, nodes, info, events, version |
| `orca-api` | nó com a label `homelab.vision=true`, 1 réplica | `socket_proxy_orca` (attachable) | criar e gerir container, imagem, rede e volume; sem exec, swarm, secrets, configs, plugins e system |

- Nenhuma porta publicada; as duas redes são overlay `internal`.
- O consumidor chama `tcp://socket-proxy_<serviço>:2375` pela rede do serviço.
- A label vem do playbook `02` para os hosts com `homelab_vision_node=true`
  no `hosts.ini`. Sem label, o `orca-api` fica `pending`.
- Deploy: `IaC/ansible/playbooks/02-bootstrap-cluster.yml`. Gate:
  `make gates-socket-proxy`.
