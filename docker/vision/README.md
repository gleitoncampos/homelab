# vision

Stack dos agentes, toda no nó com a label `homelab.vision=true` (o playbook
`02` põe a label nos hosts com `homelab_vision_node=true` no `hosts.ini`).

| Serviço | Réplicas | Rede | Acesso |
|---|---|---|---|
| `orca` | 1 | `traefik_public`, `vision_interna`, `socket_proxy_orca` | `https://${FQDN_ORCA}` (só rede admin) |
| `hermes` | 1 | `traefik_hermes`, `vision_interna` | `https://${FQDN_HERMES}` (só rede admin), Webapp na 9120 |
| `muse4ai` | 1 | `vision_interna` | só interno: MCP em `http://muse4ai:47821/mcp` |
| `muse4ai-proxy` | 1 | `vision_interna`, `vision_saida` | saída HTTP do Muse (tinyproxy na 8888, nega destino interno) |
| `muse4ai-vnc` | 0 | `vision_interna` | cliente VNC na 5900 do nó (modo host, só de `vision_vnc_cidrs`), quando ligado |
| `meridian` | 1 | `vision_interna`, `vision_saida` | só interno: `http://meridian:3456` (APIs Anthropic e OpenAI), exige `vision_meridian_api_key` |
| `openbot` | 0 | `vision_interna` | nenhum (licença PolyForm Noncommercial; seccomp pendente) |

- `vision_interna` é overlay `internal`: o Muse só sai pelo proxy.
- `traefik_hermes` (criada pelo `02`) tem só o Traefik e o Hermes: o
  `trusted_proxies` do Hermes confia só na sub-rede dela. Rode o `02` antes ou
  junto do `14`: ele cria a rede, põe o Traefik nela e tira a rota antiga do
  Hermes por `@file`.
- Proxy de saída: config própria em `IaC/ansible/files/vision/tinyproxy/`, que
  nega destino RFC1918, link-local, CGNAT (faixa da tailnet) e IP fora da forma
  canônica. ⚠️ O filtro vê o host do pedido: nome que resolve para IP interno
  passa.
- Todo serviço com `cap_drop: ALL`. O Hermes devolve só as caps de que o s6 e
  o `setuidgid` da imagem precisam. O Muse roda com `MUSE4AI_NO_SANDBOX=1`:
  o sandbox do Chromium não sobe sem caps.
- O Orca fala com o Docker pelo `socket-proxy_orca-api`, nunca pelo socket.
- Dados: home do Orca, dados do Hermes e do Muse em `/srv/containers/vision/`
  no disco do nó. A mídia do Muse vai para o share `vision-midia` do NAS
  (`/mnt/vision-midia`, só do uid 10001, 0600/0700). Os arquivos locais do clone
  do Orca são links para o share `homelab-local`, montado em 0600/0700 só para o
  uid do Orca (1000). Os dois shares vêm do `12`; usuários SMB, do `00-omv-setup`.
- VNC: suba o `muse4ai-vnc` para 1 réplica só enquanto usar a UI do Muse (gerar
  a chave da API, por exemplo) e volte a 0. A senha é `vision_muse_vnc_senha`
  do vault; o VNC só usa os 8 primeiros caracteres. A 5900 só aceita origem de
  `vision_vnc_cidrs` (DOCKER-USER, pelo `01`; padrão: a faixa da tailnet). ⚠️
  Com o SNAT do tailscaled no firewall o peer chega com o IP do firewall: com o
  padrão, o VNC fica fechado até o /32 dele entrar no `99-local.yml`.
- A chave da API do Muse, depois de gerada, entra no vault como
  `vision_muse4ai_api_key`. No rerun do `14`, ela vai para o `.env` do Hermes
  (MCP) e para `~/.config/muse4ai/api_key` do Orca.
- Meridian (assinatura Claude como API): login uma vez, à mão, no container
  (`docker exec -it <container> claude login` no nó); a credencial fica em
  `/srv/containers/vision/meridian/` (disco do nó, 0700, uid 1000), fora do
  vzdump (`06`): restaurou o CT, refaz o login. O
  `~/.claude.json` do login fica na camada do container: copie para
  `~/.claude/.claude.json` logo depois, senão some na recriação do task. Para o
  Hermes usar: `vision_hermes_provedor: meridian` e `vision_hermes_modelo` com
  um id Claude no `99-local.yml`, e rerun do `14`. Outro cliente na tailnet não
  alcança: a `vision_interna` não é attachable.
- Variáveis locais (`99-local.yml`): `vision_hermes_modelo`,
  `vision_hermes_webapp_usuario` e, se preciso, `vision_vnc_cidrs`.
- Config, `.env` ou skill do Hermes e filtro do proxy novos: o `14` reinicia o
  serviço (`docker service update --force`).
- Deploy: `IaC/ansible/playbooks/14-stack-vision.yml`. Gate: `make gates-vision`.
