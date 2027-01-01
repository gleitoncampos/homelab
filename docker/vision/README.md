# vision

Stack dos agentes, toda no nó com a label `homelab.vision=true` (o playbook
`02` põe a label nos hosts com `homelab_vision_node=true` no `hosts.ini`).

| Serviço | Réplicas | Rede | Acesso |
|---|---|---|---|
| `orca` | 1 | `traefik_public`, `vision_interna`, `socket_proxy_orca` | `https://${FQDN_ORCA}` (só rede admin) |
| `hermes` | 1 | `traefik_public`, `vision_interna` | `https://${FQDN_HERMES}` (só rede admin), Webapp na 9120 |
| `muse4ai` | 1 | `vision_interna` | só interno: MCP em `http://muse4ai:47821/mcp` |
| `muse4ai-proxy` | 1 | `vision_interna`, `vision_saida` | saída HTTP do Muse (tinyproxy na 8888) |
| `muse4ai-vnc` | 0 | `vision_interna` | cliente VNC na 5900 do nó (modo host), quando ligado |
| `openbot` | 0 | `vision_interna` | nenhum (licença PolyForm Noncommercial; seccomp pendente) |

- `vision_interna` é overlay `internal`: o Muse só sai pelo proxy.
- Todo serviço com `cap_drop: ALL`. O Hermes devolve só as caps de que o s6 e
  o `setuidgid` da imagem precisam. O Muse roda com `MUSE4AI_NO_SANDBOX=1`:
  o sandbox do Chromium não sobe sem caps.
- O Orca fala com o Docker pelo `socket-proxy_orca-api`, nunca pelo socket.
- Dados: home do Orca, dados do Hermes e do Muse em `/srv/containers/vision/`
  no disco do nó. A mídia do Muse vai para `/mnt/homelab-local/vision/` no share
  do NAS. Os arquivos locais do clone do Orca são links para o share.
- VNC: suba o `muse4ai-vnc` para 1 réplica só enquanto usar a UI do Muse (gerar
  a chave da API, por exemplo) e volte a 0. A senha é `vision_muse_vnc_senha`
  do vault; o VNC só usa os 8 primeiros caracteres.
- A chave da API do Muse, depois de gerada, entra no vault como
  `vision_muse4ai_api_key`. No rerun do `14`, ela vai para o `.env` do Hermes
  (MCP) e para `~/.config/muse4ai/api_key` do Orca.
- Variáveis locais (`99-local.yml`): `vision_hermes_modelo`,
  `vision_hermes_webapp_usuario`.
- Deploy: `IaC/ansible/playbooks/14-stack-vision.yml`. Gate: `make gates-vision`.
