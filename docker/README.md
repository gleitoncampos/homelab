# Docker & Docker Swarm Stacks

Esta pasta centraliza todas as definições de serviços e infraestrutura containerizada do HomeLab, padronizados principalmente para execução em **Docker Swarm** com ingress via **Traefik** e gerenciamento visual via **Portainer**.

---

## 🚀 Fluxo de Inicialização do Cluster

### 1. Ingress & Gerenciamento Base
1. **Traefik** (`docker/traefik/`): Reverse Proxy central, resolve certificados SSL/TLS (Cloudflare / Let's Encrypt) e roteia domínios.
2. **Portainer** (`docker/portainer/`): Interface visual de gerenciamento das Stacks.
   - O `${FQDN}` desta stack é injetado pelo Ansible (`02-bootstrap-cluster.yml`) via `environment:` no `docker stack deploy` — não há `.env` para copiar; o valor vem de `fqdn_portainer`, derivado de `homelab_domain` no vault.

A rede overlay `traefik_public` e o `docker swarm init` são feitos por `02-bootstrap-cluster.yml`, não à mão — ver o aviso no [`README.md`](../README.md) da raiz.

### 2. Monitoramento & Observabilidade
- **Monitoring Stack** ([`docker/monitoring/`](./monitoring/README.md)): Grafana + Prometheus + Loki + Grafana Alloy + cAdvisor + node_exporter, mais os exporters do Proxmox (`prometheus-pve-exporter`) e do nobreak (`nut_exporter`), para centralização de métricas e logs de containers, do host e da energia.
  - **Alertmanager** (`monitoring_alertmanager`, só na overlay `monitoring`, sem Traefik): recebe os alertas do Prometheus e os entrega ao ntfy por webhook. A rota segue o rótulo `severity` (`critico` -> tópico `critico`, `aviso` -> tópico `aviso`); o `Watchdog` (alerta que dispara sempre, prova de que a cadeia está viva) vai **de propósito** para um receptor nulo e não chega ao celular. A config é `swarm/alertmanager.yml.j2`; a senha do usuário `alertmanager` no ntfy vai em arquivo próprio (`/srv/containers/alertmanager/ntfy-senha`, modo 0400), nunca no YAML.
  - **ntfy** (`${FQDN_NTFY}`): servidor de notificação que recebe o webhook do Alertmanager (e o aviso direto do `upssched` do nobreak) e empurra para o celular. É o segundo serviço roteado pelo Traefik, mas só para a lista `traefik_ntfy_cidrs` (middleware `rede-ntfy@file`, definido em `traefik/swarm/rotas.yml.j2`; o padrão herda `traefik_admin_cidrs`) e com `auth-default-access: deny-all`: usuários `alertmanager` e `nut` só escrevem, `celular` só lê, nos tópicos `critico` e `aviso`. O `server.yml` (hashes bcrypt do Vault) é entregue pelo `03-stack-monitoring.yml` com `no_log`, não pelo Portainer.
  - **Regras de alerta** (`monitoring/swarm/alertas/`): `alertas.yml` (carregado pelo Prometheus por `rule_files`, citado pelo nome) e `alertas_test.yml` (casos do `promtool`, não é regra). Regra nova entra em `alertas.yml` **com ao menos um caso** em `alertas_test.yml` e `severity` válida; `make gates-alertas` roda `promtool check rules` e `promtool test rules` na imagem do Prometheus que o compose fixa, e confere a config do Alertmanager (`amtool`). `make gates-notificacao` guarda o ntfy: `deny-all`, ACL, hashes fora do log e a rota restrita no Traefik. Ambos entram em `make check`.
  - ⚠️ **Limite conhecido:** o ntfy mora em casa e o celular o alcança pela rota de sub-rede do Tailscale **via firewall**. Alerta sobre a queda do firewall ou do link de casa, portanto, não chega. Um heartbeat externo é passo futuro, com desenho próprio.
  - **O Grafana é publicado pelo Traefik sem middleware de origem** (rota `${FQDN_GRAFANA}`; o controle é o login do próprio Grafana). **Prometheus e Loki não têm label de roteamento** e ficam acessíveis apenas dentro da rede overlay interna `monitoring` — nenhum dos dois tem autenticação própria, e o middleware `forwardAuth` de um futuro SSO não serve para eles: o portal de login redireciona para uma página HTML, o que quebra qualquer cliente de máquina (Grafana consultando o Prometheus como datasource, Alloy fazendo `remote_write` para o Loki). Expor os dois exigiria autenticação nativa própria de cada um — nenhum tem hoje — então a decisão de arquitetura foi não publicá-los.
- **Statping** (`docker/_catalog/statping/`): Dashboard de status de serviços e alertas de uptime.

### 3. Demais stacks
Das 30 no total, tirando Traefik e Portainer já apresentadas na §1 e o socket-proxy (também do `02`), sobram 27. Elas chegam ao cluster por um destes dois caminhos, nunca por edição manual do serviço já no ar: 9 são implantadas por playbook — 7 pelos `03` a `05` (6 de `_catalog/` mais a Monitoring Stack), a vision pelo `14` e a tools pelo `15`; as outras 18 — Dozzle inclusive, apesar de já estar fora de `_catalog/` — não têm playbook e sobem pelo formulário de Stacks do Portainer. `docker/` vs. `docker/_catalog/` não é "implantado" vs. "não implantado": é "convenção de Swarm ok para promover" vs. "ainda precisa adequação" — ver [`docker/_catalog/README.md`](./_catalog/README.md).

---

## 🛠️ Convenções das Stacks

- **Rede Externa**: Todas as aplicações expostas utilizam a rede `traefik_public` (`external: true`).
- **Rotas Traefik — nome de variável**: a maioria das stacks usa `${FQDN}` genérico (uma stack = um domínio). Stacks com **mais de um serviço público no mesmo compose** usam um nome de variável específico por serviço, ex.: `${FQDN_GRAFANA}` e `${FQDN_NTFY}` em `docker/monitoring/swarm/compose.yml` — necessário porque essa stack tem vários serviços (Grafana, Prometheus, Loki, ntfy…) e só o Grafana e o ntfy são roteados (ver secção de Monitoramento acima); um `${FQDN}` genérico não deixaria claro qual serviço ele endereça. As variáveis são preenchidas pelo Ansible (quando existe playbook, via `tasks/portainer_stack.yml`) ou digitadas manualmente no formulário da Stack no Portainer (quando ainda não existe playbook).
- **Persistência de Dados**: Volumes são mapeados em caminhos padronizados do host (ex: `/srv/containers/<servico>`).

---

## 📋 Lista Completa de Serviços

| Categoria | Serviço | Caminho | Descrição |
| :--- | :--- | :--- | :--- |
| **Infra & Ingress** | Traefik | `docker/traefik/` | Reverse Proxy & SSL Auto-Certificates |
| | Portainer | `docker/portainer/` | Interface de Gerenciamento do Swarm |
| | socket-proxy | `docker/socket-proxy/` | Proxy filtrado do socket do Docker (leitura em todo nó; instância do Orca) |
| **Agentes** | vision | `docker/vision/` | Orca, Hermes, Muse4AI (com proxy de saída e VNC) e OpenBot desligado, no nó vision |
| **Monitoramento** | Monitoring Stack | `docker/monitoring/` | Grafana, Prometheus, Loki, Alloy |
| | Dozzle | `docker/dozzle/` | Visualizador de Logs de Containers em Tempo Real |
| | Statping | `docker/_catalog/statping/` | Status Page & Uptime Monitoring |
| | Glance | `docker/_catalog/glance/` | Dashboard Unificado de Homelab |
| | Organizr | `docker/_catalog/organizr/` | Hub de Serviços e Dashboard |
| **Produtividade & Cloud**| Nextcloud | `docker/_catalog/nextcloud/` | Armazenamento em Nuvem & Fotos |
| | Paperless-ngx | `docker/_catalog/paperless-ngx/` | Gestão e OCR de Documentos |
| | Obsidian Sync | `docker/_catalog/obsidian/` | Sincronização de Notas |
| | Syncthing | `docker/_catalog/syncthing/` | Sincronização de Arquivos P2P entre Dispositivos |
| | Syncthing do cofre | `docker/_catalog/syncthing-darkhold/` | Sincronização do cofre do Obsidian (share do NAS) com o PC |
| | Linkwarden | `docker/_catalog/linkwarden/` | Arquivamento de Links e Bookmarks |
| | ByteStash | `docker/_catalog/bytestash/` | Gerenciador de Snippets de Código |
| | Tools | `docker/tools/` | Ferramentas sob demanda pelo Sablier: IT-Tools, OmniTools, Stirling PDF, LibreSpeed, Web-Check, Mermaid Live e Firefox isolado |
| | Composerize | `docker/_catalog/composerize/` | Conversor de `docker run` para Compose |
| **Gestão & Finanças** | Vikunja | `docker/_catalog/vikunja/` | Gestão de Tarefas e Projetos |
| | Securo | `docker/_catalog/securo/` | Finanças Pessoais com Open Finance e Agentes de IA |
| | Wallos | `docker/_catalog/wallos/` | Rastreador de Assinaturas e Mensalidades |
| | Thrifty | `docker/_catalog/thrifty/` | Gerenciador de Despesas Leve |
| | PriceBuddy | `docker/_catalog/pricebuddy/` | Acompanhamento de Preços |
| **Utilitários & Mídia** | Cronicle | `docker/_catalog/cronicle/` | Agendador de Tarefas Distribuído |
| | JDownloader | `docker/_catalog/jdownloader/` | Gerenciador de Downloads |
| | KASM Workspaces | `docker/_catalog/kasm/` | Ambientes Desktop / Navegador isolados |
| | MeTube | `docker/_catalog/metube/` | Fila de Downloads do YouTube (yt-dlp) para o NAS |
| | ZoneMinder | `docker/_catalog/zoneminder/` | Sistema NVR / Monitoramento de Câmeras |
