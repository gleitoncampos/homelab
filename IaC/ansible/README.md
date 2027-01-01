# 🚀 Infraestrutura como Código (IaC) com Ansible - Homelab

Este diretório centraliza toda a automação de **Infraestrutura como Código (IaC)** do Homelab. O objetivo é garantir que o provisionamento do servidor, a segurança do sistema operacional e o deploy das aplicações sejam **100% automatizados, idênticos, modulares e reprodutíveis**.

---

## 📂 Estrutura Modular: Inventários, Playbooks & Tasks

Árvore resumida: `tasks/`, `templates/`, `tests/` e `group_vars/` têm mais arquivos do que os listados; os de `tests/` são chamados pelos alvos do `make help`.

```text
ansible/
├── README.md                  # Este arquivo (Guia de uso e comandos)
├── site.yml                   # Master Playbook (Executa todo o Homelab do zero em sequência)
├── ansible.cfg                # inventory = inventories/prod/hosts.ini (default explícito)
├── requirements.yml            # Coleções exigidas, fixadas por commit do GitHub (community.docker, community.general, ansible.posix)
├── inventories/
│   ├── _common/
│   │   ├── all.yml            # Camada 1: comum aos dois ambientes (nunca segredo, nunca o que difere)
│   │   └── opnsense.yml       # Constante de PROTOCOLO do OPNsense (HOME_NET, privateaddress) — mesmo valor em qualquer instalação, não a rede deste lab
│   ├── vault.yml.example      # Modelo único do Vault — copiar para cada ambiente, ver Passo 0
│   ├── prod/
│   │   ├── hosts.ini          # ⚠️ GITIGNORADO — inventário real (IPs internos), você cria localmente
│   │   ├── hosts.ini.example  # Modelo rastreado, base para criar o hosts.ini real. ⚠️ Mora ao lado do real de propósito, e por isso `ansible.cfg` põe `.example` na lista de extensões ignoradas — sem isso a forma `-i inventories/prod` lê o MODELO
│   │   └── group_vars/
│   │       ├── all/
│   │       │   ├── 00-common.yml  # cópia de ../../../_common/all.yml (make check-common-copies garante identidade)
│   │       │   ├── main.yml       # Camada 2: só o que difere de dev (homelab_env, branch, ACME)
│   │       │   └── vault.yml      # Camada 3: segredos de PROD, cifrado (gitignorado, você cria)
│   │       └── network/           # Variáveis de rede (OPNsense/OpenWrt) — duas camadas
│   │           ├── 10-defaults.yml  # Versionado: estrutura e nomes reais, endereço de documentação
│   │           └── 99-local.yml     # ⚠️ GITIGNORADO: a faixa real. Sem ele o inventário ainda sobe
│   └── dev/
│       ├── hosts.ini          # ⚠️ GITIGNORADO, idem prod
│       ├── hosts.ini.example
│       └── group_vars/
│           ├── all/
│           │   ├── 00-common.yml  # cópia de ../../../_common/all.yml, idem prod
│           │   ├── main.yml       # homelab_env: dev, branch development, ACME staging
│           │   └── vault.yml      # segredos de DEV — valores DIFERENTES dos de prod
│           └── network/           # dev não tem OPNsense/OpenWrt próprio: só a VLAN do CT 210
│               ├── 10-defaults.yml  # Versionado, endereço de documentação
│               └── 99-local.yml     # ⚠️ GITIGNORADO: a faixa real
├── tasks/
│   ├── docker_user_rules.yml  # Regras na chain DOCKER-USER: publish de porta ignora o UFW
│   ├── portainer_login.yml    # Task reutilizável de Login & Token JWT na API do Portainer
│   ├── portainer_stack.yml    # Create-or-update de stack via API (usada por 02, 03, 04 e 05)
│   └── validate_vault.yml     # Exige que os segredos existam antes de provisionar
├── templates/
│   ├── network/
│   │   ├── opnsense/          # Esqueleto (config.xml.j2) + 10 partials orientados a dado — ver seção abaixo
│   │   └── openwrt_*.j2       # 6 templates do AP/roteador Wi-Fi: 4 de config UCI, ainda monolíticos
│   │                          # (fora deste refactor), mais o daemon led-health e seu init procd
│   └── proxmox/                # datacenter.cfg, interfaces e storage.cfg do host Proxmox VE
├── tests/                     # Render de templates e gates de playbook fora da caixa — ver "make render-*" e "make gates-ordem-vlan" abaixo
│   ├── render_opnsense.py     # Jinja2 com trim_blocks=True, igual ao Ansible; nenhum inventário real (make render-opnsense)
│   ├── render_monitoring.py   # Render da stack de monitoramento com 2 hosts por grupo (make render-monitoring)
│   ├── render_proxmox_ifaces.py  # (1) afirma que o assert de sub-rede do playbook existe e tem as 3 condições; (2) renderiza proxmox_interfaces.j2, RFC 5737 (make render-proxmox-ifaces)
│   ├── gates_ordem_vlan.py    # (1) afirma que os gates da ORDEM da migração de VLANs seguem nos playbooks de rede, e que a fase do AP continua partida em --tags rede/wifi; (2) renderiza e confere que o template cria uma interface por VLAN e que cada `politica` vira as regras prometidas, na ordem certa (make gates-ordem-vlan)
│   ├── gateway_metrics.py      # Coleta de métricas de gateway: ordem no playbook, nome da ação, e config/script concordando sobre os grupos (make gateway-metrics)
│   ├── fixtures/opnsense.yml  # Variáveis de exemplo — RFC 5737, MAC de documentação IANA
│   ├── baseline/opnsense-fase0.xml  # Render congelado da fase 0 deste refactor — nunca regenerar
│   └── expected/               # Diff aprovado por fase, comparado byte a byte (ver expected/README.md)
└── playbooks/
    ├── 00-node-bootstrap.yml     # Ponte root -> usuário de automação, contra CT recém-criado
    ├── 00-proxmox-api-token.yml  # Usuário, role e token de API do Terraform, em cada nó
    ├── 00-proxmox-setup.yml      # Setup do host Proxmox VE
    ├── 00-omv-setup.yml          # Setup do NAS OpenMediaVault
    ├── 01-bootstrap-os.yml       # Setup do SO, Docker CE, UFW, Fail2ban e diretórios /srv
    ├── 02-bootstrap-cluster.yml  # Swarm + Portainer Native + Traefik Ingress (Bootstrap Base)
    ├── 03-stack-monitoring.yml   # Deploy de Observabilidade (Grafana/Loki/Prometheus/Alloy/Alertmanager/ntfy)
    ├── 04-stack-management.yml  # Deploy de Gestão & Finanças (Securo, MeTube, paperless-ngx, galeria; `--tags paperless`/`--tags galeria` só a stack)
    ├── 05-stack-utilities.yml   # Deploy de Utilitários (Cronicle/Linkwarden/Stirling-PDF/ByteStash/IT-Tools)
    ├── 06-backup.yml            # Backup agendado dos convidados do Proxmox que sustentam o Swarm
    ├── 07-nut-ups.yml           # Nobreak (NUT): driver no nó com o cabo USB, upsmon nos demais
    ├── 08-gpu-host.yml          # Host de GPU sob demanda (fora do site.yml)
    ├── 09-orca-host.yml         # CT do Orca (fora do site.yml)
    ├── 10-hermes-host.yml       # CT do Hermes (fora do site.yml)
    ├── 11-metube-nas.yml        # Fila do share NEW montada no nó e entregue ao CT do MeTube (fora do site.yml)
    ├── 12-nas-documentos-galeria.yml # Shares paperless, galeria e triagem (ro) montados no nó e entregues aos CTs do Swarm (fora do site.yml)
    ├── 13-scf-agenda.yml        # CT da agenda do feeder: shares NEW/gdrive, chave presa a wrapper no hulk/node1, feeder, Claude e cron (fora do site.yml)
    └── network/
        ├── 01-opnsense-setup.yml   # Provisionamento do firewall (só roda contra o inventário de prod)
        ├── 02-openwrt-setup.yml    # Provisionamento do AP/roteador Wi-Fi
        ├── 02-openwrt-exporter.yml # Exportador de métricas do AP
        ├── 02-openwrt-nfc.yml      # NFC da rede de visitantes
        └── 02-openwrt-upgrade.yml  # Upgrade do firmware do AP (owut)
```

### Por que `group_vars/` vive dentro do inventário

O Ansible carrega `group_vars/` **adjacente ao arquivo de inventário**, nunca num diretório
"global" do projeto. `group_vars/` fora de `inventories/<env>/` só carrega via `site.yml` (que
roda com o cwd certo) e falha com variável indefinida em qualquer playbook rodado isolado — por
isso ele vive dentro de cada inventário, o único lugar que o Ansible sempre resolve sozinho.

### Precedência de três camadas

Dentro de `group_vars/all/`, o Ansible faz merge de **todos** os arquivos, em ordem alfabética —
o que carrega depois **sobrescreve** o que carrega antes, chave por chave:

```
00-common.yml  (cópia de inventories/_common/all.yml — make check-common-copies garante identidade)
      │  comum aos dois ambientes: timezone, pacotes, portas, fqdn_* derivados
      ▼
main.yml       (por ambiente: prod/ ou dev/)
      │  só o que DIFERE entre os dois: homelab_env, github_repo_branch, acme_caserver
      ▼
vault.yml      (por ambiente, cifrado — VENCE por último)
         segredo ou nocivo em repo público: homelab_domain, senhas, tokens, ssh_public_key
```

Nunca redeclare uma variável em mais de uma camada por engano — em especial `fqdn_*`, que é
**derivado** de `homelab_domain` em `00-common.yml`: um `fqdn_*` fixo em `vault.yml` sobrescreveria
o mapa derivado em silêncio, porque `vault.yml` carrega depois.

---

## 🧩 OPNsense: por que `templates/network/opnsense/` é um esqueleto com partials

`templates/network/opnsense_config.xml.j2` — um único arquivo de 2.486 linhas, dump direto
do `/conf/config.xml` vivo — não existe mais. No lugar, `templates/network/opnsense/` guarda
`config.xml.j2`, que só contém a estrutura XML fixa (IPsec, Kea, VLANs, certificados) e um
`{% include %}` por seção, e dez partials — cada um responsável por uma fatia do config e
consumindo dado de `inventories/_common/opnsense.yml` ou de `group_vars/network/`:

| partial | conteúdo | variável consumida |
|---|---|---|
| `_sysctl.xml.j2` | tunables de kernel | `opnsense_tunables` |
| `_system.xml.j2` | hostname, WebGUI, SSH, usuários e grupos | `opnsense_hostname`, `opnsense_users`, `opnsense_groups` |
| `_interfaces.xml.j2` | LAN nativa e WAN | `lan_ipaddr`, `parent_interface` |
| `_kea_dhcp4.xml.j2` | Kea DHCPv4: subnets, pools, reservas | `lan_dhcp_range_from/to`, `vlans[].dhcp_*`, `dhcp_static_maps` |
| `_nat.xml.j2` | redirecionamento de porta e outbound | `opnsense_dns_redirect_*` |
| `_aliases.xml.j2` | aliases de firewall | `opnsense_aliases` |
| `_filter.xml.j2` | regras de filtro | `opnsense_rules` |
| `_plugins.xml.j2` | lista única de plugins — incluído em 5 pontos do esqueleto, um por seção do XML onde o OPNsense declara plugin | `opnsense_plugins` |
| `_dns.xml.j2` | Unbound, DNSBL, DoT, host overrides | `opnsense_unbound_privateaddress`, `unbound_host_overrides`, `opnsense_dnsbl_allowlists`, `opnsense_dnsbl_blocklists` |
| `_certs.xml.j2` | certificado da WebGUI | `opnsense_gui_cert_crt_b64` |

Nenhum partial declara endereço de rede, alias ou usuário como literal dentro do `.j2` — é a
mesma razão do split de `group_vars/network.yml` em duas camadas (ver árvore acima): um
template Jinja versionado não tem licença para carregar a topologia real de um repositório
destinado a ser público. O split em si (um monolito → onze arquivos) existe porque um único
arquivo de 2.486 linhas concentrava aliases, regras, DHCP, DNS e usuários no mesmo lugar —
editar qualquer seção exigia revisar tudo em volta, e foi assim que ele acumulou tunable
duplicado, `ifgroup` morto e um `<monit>` com dois blocos conflitantes sem que ninguém notasse.
Partido por seção, cada `_*.xml.j2` só cresce quando a variável que ele consome muda.

### Provar uma mudança sem hardware: `make render-opnsense`

Nenhum destes templates roda contra um OPNsense de verdade em CI. O alvo `render-opnsense` do
`Makefile` (raiz do repositório) prova a mudança fora da caixa:

1. Renderiza `templates/network/opnsense/config.xml.j2` com
   [`tests/render_opnsense.py`](./tests/render_opnsense.py) — mesmo motor Jinja2
   (`trim_blocks=True`), sem depender do Ansible instalado — usando as constantes de
   `inventories/_common/opnsense.yml` e o fixture sintético em `tests/fixtures/opnsense.yml`
   (RFC 5737 e MAC de documentação IANA, nunca topologia real).
2. Normaliza o XML com `xmllint --c14n | xmllint --format`, para que o diff não reaja a
   diferença cosmética de atributo ou espaço.
3. Compara o resultado contra `tests/baseline/opnsense-fase0.xml`, o render congelado da fase
   0 deste refactor — **nunca regenerado depois**, para que uma regressão estrutural não vire
   "baseline da fase seguinte" por omissão.
4. Se o diff bater exatamente com o que já está registrado em `tests/expected/*.diff` (ver
   [`tests/expected/README.md`](./tests/expected/README.md) para a convenção de nome dos
   arquivos), passa. Se o diff for novo e nenhum `expected/*.diff` existir, falha e imprime o
   hunk — sinal de que a fase precisa registrar sua própria aprovação antes de seguir.

Rodar isolado, da raiz do repositório:

```bash
make render-opnsense
```

Encadeado em `make check`, então roda em toda CI e a cada verificação local antes do PR.

Este não é o único render fora da caixa. O baseline congelado descrito acima é
específico do OPNsense — os outros dois provam a mudança de outra forma, mas no
mesmo espírito (Jinja2 fora do Ansible, sem hardware, sem topologia real) e
também entram em `make check`:

- `make render-monitoring` — [`tests/render_monitoring.py`](./tests/render_monitoring.py)
  renderiza os templates da stack de monitoramento com 2 hosts por grupo, provando
  que o template lida com mais de um alvo.
- `make gateway-metrics` — [`tests/gateway_metrics.py`](./tests/gateway_metrics.py)
  protege a publicação do estado dos gateways (dpinger) como métrica do
  Prometheus. Três camadas. A primeira afirma que o agendamento NÃO voltou para
  dentro do `config.xml`: agendar como `<job>` seria o caminho nativo e
  visível na GUI, mas faria um coletor de métricas depender da reescrita
  completa do firewall para subir ou mudar de intervalo — o drop-in de
  `/usr/local/etc/cron.d/` desacopla, ao preço de o job não aparecer na GUI. A
  segunda confere que o cron chama o mesmo caminho que o playbook instala. A
  terceira é a que mais importa: `opnsense_gateway_groups` tem dois
  consumidores — o `config.xml.j2`, que escreve os `<gateway_group>` do
  failover, e o `gateway_metrics.sh.j2`, que publica o rótulo de grupo — e o
  teste exige que os dois rendam os mesmos pares. ⚠️ Divergir ali não dá erro
  em lugar nenhum: o firewall segue fazendo failover pelo config e o painel
  segue desenhando com o rótulo antigo, plausível e errado.

- `make gates-ordem-vlan` — [`tests/gates_ordem_vlan.py`](./tests/gates_ordem_vlan.py)
  protege a **ordem de aplicação** da migração de VLANs, na mesma forma de duas
  camadas. Os gates EFETIVOS são três `assert` em `pre_tasks`: dois em
  [`playbooks/network/01-opnsense-setup.yml`](./playbooks/network/01-opnsense-setup.yml)
  (regra de filtro citando interface que o config não cria; interface de VLAN
  sem regra `pass` de porta irrestrita) e um em
  [`playbooks/network/02-openwrt-setup.yml`](./playbooks/network/02-openwrt-setup.yml)
  (sonda o gateway da VLAN de gerência **do nó de controle** e recusa o play se
  ele não responder). Camada 1 abre os dois playbooks, localiza cada task pelo
  `name` e afirma a forma do gate. Camada 2 renderiza o config do OPNsense e
  confere que o template de fato cria uma `<vlan<tag>>` por entrada de `vlans`,
  DHCP só onde `dhcp_enabled`, e o Unbound escutando em todas — sem ela o gate
  do playbook compararia contra `vlans` e passaria a mentir no dia em que o
  template parasse de emitir. Camada 2b faz o mesmo pela política: confere no
  XML renderizado que cada `politica` produz as regras que promete **e na ordem
  certa**. ⚠️ A ordem é o ponto: com o bloqueio do lab depois da saída para a
  internet, o conjunto de regras fica idêntico e a VLAN alcança tudo — só a
  `sequence` denuncia, e por isso o teste a compara.

  A camada 1c cobre a **separação da fase do AP** em `--tags rede` e
  `--tags wifi`. As duas juntas mudavam, no mesmo instante, o endereço do AP e
  a rede de todo cliente sem fio — e uma queda não distinguia trunk quebrado de
  política de firewall errada. O teste afirma que o wireless não é arrastado
  por `--tags rede` (nem a rede por `--tags wifi`), que toda `pre_task` leva
  `tags: always` (tag não pode desarmar gate), e que numa execução completa o
  wireless vem depois da reconexão.

- `make render-proxmox-ifaces` — [`tests/render_proxmox_ifaces.py`](./tests/render_proxmox_ifaces.py)
  protege o gate de sub-rede do Proxmox em duas camadas. O gate EFETIVO é o
  `assert` da task "Abortar se o gateway e o endereço do nó caírem em /24
  diferentes" em [`playbooks/00-proxmox-setup.yml`](./playbooks/00-proxmox-setup.yml),
  avaliado no apply contra os facts do host — este teste **não** é o gate.
  Camada 1: abre o playbook, localiza a task pelo `name` e afirma que o `that:`
  dela ainda contém as três condições do gate (prefixo `== 24`, `'/' not in
  proxmox_gateway_ip`, e a comparação de 3 octetos entre `ansible_host` e
  `proxmox_gateway_ip`). Apagar ou descaracterizar o assert no playbook faz
  este teste FALHAR — o teste verifica a PRESENÇA e a FORMA do gate real, não
  uma cópia da lógica dele. Camada 2: renderiza `proxmox_interfaces.j2` com
  fixtures RFC 5737 e confere que o template emite `address`/`gateway` a partir
  das variáveis (o template não decide nada; a decisão é do assert do playbook,
  coberto pela Camada 1).

---

## 🔐 Passo 0 (obrigatório): Ansible Vault

**Nenhum playbook roda sem isto.** Todos os segredos (senha do Portainer, token da
Cloudflare, senhas de banco, PSKs de Wi-Fi) vivem em arquivos criptografados, **um por
ambiente**. Não existe valor default: playbook sem vault falha na largada, de propósito.

### Instalar as collections (uma vez, ou após clonar)

```bash
cd IaC/ansible/
ansible-galaxy collection install --no-deps -r requirements.yml
```

### Caminho curto: `make bootstrap`

`make bootstrap`, da raiz do repositório, automatiza tudo o que o restante desta
seção descreve — ver [`IaC/bootstrap/README.md`](../bootstrap/README.md). O caminho manual
abaixo continua válido para quando só um valor precisa mudar.

### Criar o vault (uma vez por ambiente)

```bash
cd IaC/ansible/

# 1. Senha que protege o vault (arquivo gitignorado, permissão 600) — a MESMA
#    senha abre o vault de prod e o de dev (ver inventories/vault.yml.example).
openssl rand -base64 32 > .ansible_vault_pass
chmod 600 .ansible_vault_pass

# 2. Partir do modelo único e preencher com valores reais — um arquivo por ambiente
cp inventories/vault.yml.example inventories/prod/group_vars/all/vault.yml
cp inventories/vault.yml.example inventories/dev/group_vars/all/vault.yml
$EDITOR inventories/prod/group_vars/all/vault.yml   # valores de PRODUÇÃO
$EDITOR inventories/dev/group_vars/all/vault.yml    # valores de DEV — nunca reaproveitar os de prod

# 3. Criptografar os dois
ansible-vault encrypt inventories/prod/group_vars/all/vault.yml
ansible-vault encrypt inventories/dev/group_vars/all/vault.yml
```

Gerar valores fortes: `openssl rand -base64 32` para senhas, `openssl rand -hex 32`
para chaves de assinatura (`paperless_secret_key`).

### Operar no dia a dia

O `ansible.cfg` já aponta `vault_password_file = .ansible_vault_pass`, então nenhum
comando precisa de `--ask-vault-pass`:

```bash
ansible-vault edit inventories/prod/group_vars/all/vault.yml    # editar prod
ansible-vault view inventories/prod/group_vars/all/vault.yml    # apenas ver
ansible-vault rekey inventories/prod/group_vars/all/vault.yml   # trocar a senha do vault (repita p/ dev)
ansible-playbook site.yml                                       # roda PROD (inventário default do ansible.cfg)
ansible-playbook -i inventories/dev/hosts.ini site.yml          # roda DEV (sempre explícito)
```

> ⚠️ **Aponte o `-i` para o ARQUIVO, não para o diretório** — ou pelo menos
> saiba por que a forma diretório funciona. O Ansible traz `.ini` na lista de
> extensões que ignora ao varrer um diretório de inventário (junto de `.bak` e
> `.retry`). Sem ajuste, `-i inventories/prod` **pula o `hosts.ini` real** e
> parseia o `hosts.ini.example`, que fica ao lado. Medido nesta base:
> `--list-hosts` do playbook do firewall devolvia `hosts (0)`, e `node1`
> aparecia com `ansible_host` = o literal `<IP-DO-MANAGER>` do modelo.
>
> O `ansible.cfg` corrige isso pondo `.example` na lista e tirando `.ini`, então
> hoje as duas formas funcionam. Mas a correção é invisível — a forma arquivo
> nunca deixou de funcionar, então nada denuncia se ela voltar ao default. É o
> que `make inventario-diretorio` protege.

> ⚠️ **Nunca reintroduza `| default('...')` em variável de segredo.** O default
> converte "segredo ausente" em "senha pública" e o playbook reporta sucesso. Foi
> exatamente assim que o Portainer — que monta o socket do Docker e portanto é
> root-equivalente nos dois nós — chegou a ser provisionado com uma senha versionada
> no repositório.

### ⚠️ `hosts.ini` é gitignorado — guarde backup junto da senha do vault

`inventories/prod/hosts.ini` e `inventories/dev/hosts.ini` carregam IP interno real do
lab e **não são rastreados** (só os `.example` estão no git — ver `.gitignore`). Um clone
novo deste repositório **não tem como reconstruir o cluster** sem os dois:

- `.ansible_vault_pass` (senha do vault)
- `inventories/prod/hosts.ini` **e** `inventories/dev/hosts.ini` (inventários reais)
- `inventories/prod/group_vars/network/99-local.yml` **e** o de `dev` (a topologia real)

Guarde uma cópia dos cinco arquivos junto, no mesmo gerenciador de senhas/backup. Perder só o
vault não basta para travar a automação — perder o `hosts.ini` também trava, porque
`ansible-playbook` sem inventário real não sabe contra qual host conectar. Perder o
`99-local.yml` não trava: o inventário continua válido e cai para os endereços de
documentação do `10-defaults.yml` ao lado. É pior que travar — o playbook roda e
configura a rede errada.

### Criar o `hosts.ini` real num clone novo

`make bootstrap` gera os dois automaticamente, com os IPs de hoje — ver
[`IaC/bootstrap/README.md`](../bootstrap/README.md#as-duas-redes) sobre a
diferença entre esses IPs e o plano de VLANs alvo.

Manualmente:

```bash
cd IaC/ansible/
cp inventories/prod/hosts.ini.example inventories/prod/hosts.ini
cp inventories/dev/hosts.ini.example inventories/dev/hosts.ini
$EDITOR inventories/prod/hosts.ini   # preencher com o IP real dos nós de produção
$EDITOR inventories/dev/hosts.ini    # idem, nós de dev
```

### Ainda fora do vault

Estas stacks não têm playbook, então seus segredos existem apenas no banco do Portainer
(digitados na UI), sem registro nem rotação: **firefly3, pricebuddy**
e as demais anotadas no backlog de hardening, que fica fora do versionamento.
Serão migradas aos poucos. (**cronicle** e **grafana** já saíram desta lista:
`05-stack-utilities.yml` injeta `cronicle_secret_key` e `03-stack-monitoring.yml`
injeta `grafana_admin_password`, ambos do vault.)

---

## 🚀 Como Executar os Playbooks (Modular vs Completo)

Acesse a pasta `IaC/ansible/`, a partir da raiz do repositório:

```bash
cd IaC/ansible
```

Todo exemplo abaixo é para **produção**. Para rodar contra **dev**, troque
`-i inventories/prod/hosts.ini` por `-i inventories/dev/hosts.ini` (ou omita o `-i`
em produção, já que é o default do `ansible.cfg`).

### 🔹 Opção A: Subir Bloco por Bloco (Recomendado)

#### 0. Bootstrap de um nó novo (só CTs recém-criados pelo Terraform)
Necessário **antes** de `01-bootstrap-os.yml` em qualquer host que ainda não tenha o
usuário de automação (`nuvidio`) — típico do CT 210 de dev, recém-provisionado:
```bash
ansible-playbook -i inventories/dev/hosts.ini playbooks/00-node-bootstrap.yml --limit novo-ct-dev
```
Nos nós de produção já existentes esse passo não é necessário (o usuário foi criado
manualmente, uma vez, antes deste playbook existir).

#### 1. Setup Base do Sistema Operacional & Docker
```bash
ansible-playbook -i inventories/prod/hosts.ini playbooks/01-bootstrap-os.yml --ask-become-pass
```

#### 2. Bootstrap do Cluster (Swarm + Portainer + Traefik Ingress)
Sobe o Swarm, o Portainer e o Traefik de uma só vez para deixar a infraestrutura 100% pronta:
```bash
ansible-playbook -i inventories/prod/hosts.ini playbooks/02-bootstrap-cluster.yml --ask-become-pass
```
O `02` também exige `traefik_ntfy_cidrs` (padrão: `traefik_admin_cidrs`), a lista do middleware `rede-ntfy` que
restringe o ntfy no Traefik. O assert aborta se ela faltar, vier vazia, não for lista ou sobrepuser
`100.64.0.0/10` (CGNAT, a faixa da tailnet do Tailscale). Rode o `02` **antes** do `03`: sem o middleware, o router do ntfy não carrega.

#### 3. Deploy da Stack de Monitoramento (Grafana, Loki, Prometheus)
```bash
ansible-playbook -i inventories/prod/hosts.ini playbooks/03-stack-monitoring.yml --ask-become-pass
```
Além dos sidecars da lista `monitoring_sidecar_files` (agora com `alertmanager.yml.j2`), o `03` entrega, cada um por
task própria e antes do deploy: o diretório de regras de alerta (`docker/monitoring/swarm/alertas/` ->
`/srv/containers/prometheus/alertas/`), a senha do Alertmanager no ntfy (`/srv/containers/alertmanager/ntfy-senha`,
0400, dono `65534`, `no_log`) e o `server.yml` do ntfy (`/srv/containers/ntfy/server.yml`, 0640, `no_log` e
`diff: false` por levar hashes bcrypt). Mudança em qualquer um deles recria o serviço correspondente. Exige no Vault
`ntfy_alertmanager_password` e os hashes de `ntfy_alertmanager`, `ntfy_celular` e `ntfy_nut`, e injeta `FQDN_NTFY`
(de `fqdn_ntfy`) na stack. O `make bootstrap` gera as seis chaves `ntfy_*` (três senhas e três hashes bcrypt; o hash
acompanha a senha). Rotação: `make bootstrap ARGS=--senhas` troca só a senha de pessoa, a do `celular` (o hash acompanha);
as do `alertmanager` e do `nut` são preservadas, então, para trocá-las, apague do vault as DUAS chaves do usuário
(`ntfy_<usuario>_password` e `_password_hash`) e rode `make bootstrap`; apagar só a senha deixa o hash antigo.

O `07-nut-ups.yml` passou a exigir `ntfy_nut_password` e o `curl` no nó, e grava `/etc/nut/ntfy.cred` (formato netrc,
dono `nut`, 0400, `no_log`) para o `upssched-cmd` avisar o ntfy direto quando o nobreak vai para a bateria (`ONBATT`),
sem depender do Alertmanager. Aplique um nó por vez (`--limit`): o `upsmon` é reiniciado.

#### 4. Deploy do Bloco de Gestão & Finanças (Securo, MeTube)
```bash
ansible-playbook -i inventories/prod/hosts.ini playbooks/04-stack-management.yml --ask-become-pass
```

O MeTube grava a fila no share do NAS: rode antes o `11-metube-nas.yml`. Sem o share montado no node02, o 04 para antes do deploy. O download parcial fica em `.tmp`, dentro da própria fila: quem consome a fila deve ignorar dotdirs.

#### 5. Deploy do Bloco de Utilitários & Ferramentas (Stirling-PDF, IT-Tools, etc.)
```bash
ansible-playbook -i inventories/prod/hosts.ini playbooks/05-stack-utilities.yml --ask-become-pass
```

---

### 🔹 Opção B: Subir Todo o Homelab de Uma Vez (`site.yml`)

Para rodar todo o ecossistema do zero em sequência (produção, inventário default):

```bash
ansible-playbook site.yml --ask-become-pass
```

`site.yml` não importa `00-node-bootstrap.yml` — ele é sempre disparado à mão, uma vez por
CT novo, com `--limit` apontando só para o host recém-criado (ver Opção A, passo 0).

Para dev:

```bash
ansible-playbook -i inventories/dev/hosts.ini site.yml --ask-become-pass
```
