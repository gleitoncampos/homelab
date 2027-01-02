# Entrada única para validar o repositório.
#
# Os comandos estavam espalhados por sete READMEs, o que garante que uma cópia
# fique para trás. A CI chama estes alvos em vez de repetir os comandos no YAML
# dela — duplicar seria recriar o mesmo problema num lugar novo.
#
# Alvos que precisam de rede ou de credencial (deploy, snapshot) estão
# separados dos que só leem o repositório, para que `make check` seja sempre
# seguro de rodar.

SHELL := /usr/bin/env bash
.DEFAULT_GOAL := help

ANSIBLE_DIR := IaC/ansible
TF_DIR      := IaC/terraform/proxmox
# Só as stacks no ar. O catálogo não passa em `docker stack config` porque
# várias definições ainda estão incompletas — é o que significa estar no
# catálogo.
COMPOSES    := $(shell git ls-files 'docker/*/swarm/compose.yml' | grep -v '_catalog')
SHELLS      := $(shell git ls-files "*.sh")
HOOK_SCRIPTS := .githooks/pre-commit .githooks/commit-msg .githooks/lib.sh .githooks/tf-check.sh .githooks/betterleaks.sh .githooks/higiene.sh
PLAYBOOKS   := $(wildcard $(ANSIBLE_DIR)/playbooks/*.yml $(ANSIBLE_DIR)/playbooks/network/*.yml)

# Imagens de ferramenta, fixadas por tag e digest. O Renovate atualiza os dois
# (customManagers no .renovaterc.json): mantenha o formato `X_IMAGE := repo:tag@sha256:...`.
BETTERLEAKS_IMAGE := ghcr.io/betterleaks/betterleaks:v2.0.3@sha256:71cbc4c4a4e5778ee99f178c0ddd1cfd5c7df2619c95b159fe3514e0dab27cf3
ACTIONLINT_IMAGE := rhysd/actionlint:1.7.12@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667
ZIZMOR_IMAGE     := ghcr.io/zizmorcore/zizmor:1.33.1@sha256:ecd3ffe6158de1322e05a044ed43749bee12b1dccb7e1a7859bc6ac4b2a1c516
TFLINT_IMAGE     := ghcr.io/terraform-linters/tflint:v0.66.0@sha256:65b9944a9274c4989492c1d79998c2801664bf8a55fddb4bd3a9e6d73a006ddc

# Um alvo por ferramenta, para que a saída diga qual falhou.
.PHONY: help hooks check lint lint-yaml lint-ansible lint-shell lint-tf validate-tf lint-workflows ssh-keys \
        validate-compose validate-ansible validate-patterns check-common-copies \
        secrets secrets-betterleaks secrets-betterleaks-staged links snapshot omv-fs discover clean render-opnsense render-monitoring \
        render-proxmox-ifaces render-openwrt-led render-openwrt-network render-openwrt-wifi-neighbors render-opnsense-kea render-opnsense-wan6 render-opnsense-dnsbl render-opnsense-pf-estados render-opnsense-dns-bypass gates-unbound-overrides render-opnsense-antiportscan render-opnsense-ipv6 render-opnsense-ssh render-opnsense-syslog gates-node-bootstrap gates-swarm-ct gates-pve-exporter gates-monitoring gates-statuspage-promql gates-alertas gates-alertas-log gates-notificacao gates-nut gates-openwrt-nfc gates-openwrt-upgrade \
        gates-ordem-vlan gateway-metrics gates-crowdsec-metrics inventario-diretorio gates-identidade \
        gates-tailscale gates-vault-local gates-cpu-pinning validate-alloy render-traefik \
        gates-repositorios gates-proxmox-hardening gates-omv-spindown gates-docker-prune gates-openipmi gates-gpu-host gates-orca-host gates-hermes-host gates-metube-nas gates-nas-docs-galeria gates-scf-agenda test-scf-agenda-oci gates-metube gates-midia gates-paperless gates-syncthing-darkhold gates-galeria gates-securo gates-socket-proxy gates-tools gates-vision gates-higiene \
        gates-imagens-fabrica gates-imagens-fabrica-rede

help: ## Lista os alvos
	@echo "Alvos disponíveis:"
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'
	@echo
	@echo "Comece por:  make hooks && make check"

xinfc: ## Compila do fonte o xinfc-wsc (NFC do AP) no SDK oficial; saída gitignorada
	@set -euo pipefail; \
	eval "$$(python3 -c 'import yaml; d=yaml.safe_load(open("$(ANSIBLE_DIR)/inventories/prod/group_vars/network/10-defaults.yml")); print("url=%s ref=%s img=%s" % (d["xinfc_git_url"], d["xinfc_git_ref"], d["xinfc_sdk_image"]))')"; \
	$(ANSIBLE_DIR)/files/xinfc/build.sh "$$url" "$$ref" "$$img"

hooks: ## Ativa o gate de pre-commit neste clone (obrigatório, uma vez)
	@git config core.hooksPath .githooks
	@echo "✓ core.hooksPath = .githooks"
	@if [ ! -f .githooks/secret-patterns.local.txt ]; then \
	  cp .githooks/secret-patterns.local.txt.example .githooks/secret-patterns.local.txt; \
	  echo "✓ secret-patterns.local.txt criado a partir do .example"; \
	  echo "  ⚠️  O make bootstrap o regenera com os hostnames e o domínio das respostas."; \
	else \
	  echo "✓ secret-patterns.local.txt já existe"; \
	fi

bootstrap: ## Gera vault, inventário, tfvars e chave SSH a partir de uma fonte única
	@python3 IaC/bootstrap/bootstrap.py $(ARGS)

ssh-keys: ## Instala a chave gerada pelo bootstrap em todo host do inventário (ENV=prod|dev)
	@bash IaC/bootstrap/distribuir_chave.sh $(or $(ENV),prod)

test-bootstrap: ## Testa os renderizadores do bootstrap contra os consumidores reais
	@python3 IaC/bootstrap/test_render.py

check: lint validate-tf validate-compose validate-ansible validate-patterns check-common-copies links test-bootstrap render-opnsense render-monitoring render-proxmox-ifaces render-openwrt-led render-openwrt-network render-openwrt-wifi-neighbors render-opnsense-kea render-opnsense-wan6 render-opnsense-dnsbl render-opnsense-pf-estados render-opnsense-dns-bypass gates-unbound-overrides render-opnsense-antiportscan render-opnsense-ipv6 render-opnsense-ssh render-opnsense-syslog gates-node-bootstrap gates-swarm-ct gates-pve-exporter gates-monitoring gates-statuspage-promql gates-alertas gates-alertas-log gates-notificacao gates-nut gates-openwrt-nfc gates-openwrt-upgrade gates-ordem-vlan gateway-metrics gates-crowdsec-metrics inventario-diretorio gates-identidade gates-tailscale gates-vault-local gates-cpu-pinning validate-alloy render-traefik gates-repositorios gates-proxmox-hardening gates-omv-spindown gates-docker-prune gates-openipmi gates-gpu-host gates-orca-host gates-hermes-host gates-metube-nas gates-nas-docs-galeria gates-scf-agenda test-scf-agenda-oci gates-metube gates-midia gates-paperless gates-syncthing-darkhold gates-galeria gates-securo gates-socket-proxy gates-tools gates-vision gates-higiene gates-imagens-fabrica ## Tudo que a CI roda
	@echo
	@echo "✓ check completo"

lint: lint-yaml lint-ansible lint-shell lint-tf lint-workflows ## Só os linters

# Cada linha de receita roda num shell próprio: um `exit 0` na checagem de
# ausência NÃO pula a linha seguinte. Por isso cada alvo é um comando só.
# Ferramenta ausente avisa e passa; ferramenta presente que falha derruba o
# alvo. Assim o mesmo `make check` roda no laptop sem tudo instalado e na CI,
# onde tudo está.

lint-yaml: ## yamllint (config em .yamllint)
	@if command -v yamllint >/dev/null; then \
	  yamllint . && echo "✓ yamllint"; \
	else echo "– yamllint ausente, pulado"; fi

lint-ansible: ## ansible-lint, perfil production (config em .ansible-lint)
	@if command -v ansible-lint >/dev/null; then \
	  cd $(ANSIBLE_DIR) && ansible-lint --nocolor -q && echo "✓ ansible-lint"; \
	else echo "– ansible-lint ausente, pulado"; fi

lint-shell: ## shellcheck nos scripts e nos hooks
	@if command -v shellcheck >/dev/null; then \
	  shellcheck -S warning $(SHELLS) $(HOOK_SCRIPTS) && echo "✓ shellcheck"; \
	else \
	  for f in $(SHELLS) $(HOOK_SCRIPTS); do bash -n "$$f" || exit 1; done; \
	  echo "– shellcheck ausente; só 'bash -n' rodou"; \
	fi

lint-tf: ## terraform fmt
	@if command -v terraform >/dev/null; then \
	  terraform -chdir=$(TF_DIR) fmt -check -recursive && echo "✓ terraform fmt"; \
	else echo "– terraform ausente, pulado"; fi

validate-tf: ## terraform validate e tflint nos arquivos rastreados (imagem pinada)
	@if ! command -v terraform >/dev/null; then echo "– terraform ausente, pulado"; \
	elif ! command -v docker >/dev/null; then echo "– docker ausente, pulado"; \
	else TFLINT_IMAGE=$(TFLINT_IMAGE) bash .githooks/tf-check.sh; fi

# Sem GH_TOKEN o zizmor roda offline e sem rede; com ele, liga as auditorias
# online. `-e GH_TOKEN` sem valor: o token não aparece na linha de comando.
# Só o .github é montado: a raiz guarda arquivo local com segredo.
lint-workflows: ## actionlint e zizmor nos workflows (imagens pinadas, via docker)
	@if command -v docker >/dev/null; then \
	  run=(docker run --rm --user "$$(id -u):$$(id -g)" -v "$(CURDIR)/.github:/repo/.github:ro" -w /repo); \
	  shopt -s nullglob; wf=(.github/workflows/*.yml .github/workflows/*.yaml); \
	  if [ -n "$${GH_TOKEN:-}" ]; then rede=(-e GH_TOKEN); modo=(); \
	  else rede=(--network none); modo=(--offline); fi; \
	  "$${run[@]}" --network none $(ACTIONLINT_IMAGE) -no-color "$${wf[@]}" && echo "✓ actionlint" && \
	  "$${run[@]}" -e HOME=/tmp "$${rede[@]}" $(ZIZMOR_IMAGE) "$${modo[@]}" --no-progress .github/workflows/ && echo "✓ zizmor"; \
	else echo "– docker ausente, pulado"; fi

# DOCKER_GID é obrigatório (`:?`) no compose e vem do playbook; aqui basta um valor.
validate-compose: ## docker stack config nas stacks no ar
	@if command -v docker >/dev/null; then \
	  for f in $(COMPOSES); do \
	    DOCKER_GID=0 docker stack config -c "$$f" >/dev/null || { echo "✗ $$f"; exit 1; }; \
	  done; \
	  echo "✓ docker stack config ($(words $(COMPOSES)) stacks)"; \
	else echo "– docker ausente, pulado"; fi

validate-ansible: ## ansible-playbook --syntax-check
	@if command -v ansible-playbook >/dev/null; then \
	  cd $(ANSIBLE_DIR) && for p in $(patsubst $(ANSIBLE_DIR)/%,%,$(PLAYBOOKS)); do \
	    ansible-playbook --syntax-check "$$p" >/dev/null || { echo "✗ $$p"; exit 1; }; \
	  done; \
	  echo "✓ syntax-check ($(words $(PLAYBOOKS)) playbooks)"; \
	else echo "– ansible ausente, pulado"; fi

validate-patterns: ## Valida os arquivos de padrões (separadores, isenção não vira catch-all, regex casa amostra conhecida-ruim)
	@bash .githooks/validate-patterns.sh

# prod/ e dev/group_vars/all/00-common.yml são CÓPIAS de _common/all.yml, não
# symlinks (o git não preserva symlink de forma confiável entre clones — ver
# o cabeçalho do próprio all.yml). Cópia manual diverge sem avisar; já
# divergiu uma vez nesta base. Nada mais aqui compara as três, então falhar
# rápido é este alvo.
check-common-copies: ## Falha se alguma cópia divergir da sua fonte (00-common.yml e AGENTS.md)
	@fail=0; \
	src=$(ANSIBLE_DIR)/inventories/_common/all.yml; \
	for env in prod dev; do \
	  dst=$(ANSIBLE_DIR)/inventories/$$env/group_vars/all/00-common.yml; \
	  if ! diff -u "$$src" "$$dst"; then \
	    echo "✗ $$dst diverge de $$src (ver diff acima)"; fail=1; \
	  fi; \
	done; \
	if ! diff -u CLAUDE.md AGENTS.md; then \
	  echo "✗ AGENTS.md diverge de CLAUDE.md (ver diff acima)"; fail=1; \
	fi; \
	for f in AGENTS.md $(ANSIBLE_DIR)/inventories/prod/group_vars/all/00-common.yml \
	         $(ANSIBLE_DIR)/inventories/dev/group_vars/all/00-common.yml; do \
	  if [ -L "$$f" ]; then \
	    echo "✗ $$f voltou a ser symlink — o Portainer não clona repositório com link simbólico"; fail=1; \
	  fi; \
	done; \
	[ "$$fail" -eq 0 ] && echo "✓ cópias idênticas às fontes, e nenhuma delas é symlink" || exit 1

# O baseline (tests/baseline/opnsense-fase0.xml) fica congelado a partir da
# fase 0 do plano OPNsense Plano A — ele MESMO é regenerado uma vez, na tarefa
# que move homenet/privateaddress do template para variável (fase 0). Depois
# disso, HEAD~1 nunca mais é a referência: comparar contra o commit anterior
# transformaria toda regressão estrutural em "esperado". Esta é a exceção
# documentada, não um convite a repetir a regeneração depois.
render-monitoring: ## Renderiza os templates da stack de monitoramento com 2 hosts por grupo
	@python3 $(ANSIBLE_DIR)/tests/render_monitoring.py

render-traefik: ## Renderiza as rotas do Traefik e trava o vínculo entre a rota e a variável que renomeia o equipamento
	@python3 $(ANSIBLE_DIR)/tests/render_traefik.py

render-proxmox-ifaces: ## Renderiza proxmox_interfaces.j2 e valida o gate de sub-rede (gateway na /24 do address)
	@python3 $(ANSIBLE_DIR)/tests/render_proxmox_ifaces.py

render-openwrt-led: ## Renderiza o daemon led-health do AP e trava START e ritmos de piscada
	@python3 $(ANSIBLE_DIR)/tests/render_openwrt_led.py

render-openwrt-network: ## Renderiza a rede do AP e trava o que tranca o equipamento (interface do dropbear, trunk, ordem do failsafe)
	@python3 $(ANSIBLE_DIR)/tests/render_openwrt_network.py

render-openwrt-wifi-neighbors: ## Roda o script de redes Wi-Fi vizinhas no ucode do AP e valida a saída no promtool (escape de SSID)
	@python3 $(ANSIBLE_DIR)/tests/render_openwrt_wifi_neighbors.py

render-opnsense-kea: ## Confere o DHCPv4 do Kea no render do OPNsense (interfaces, subnets, gateway, reservas)
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_kea.py

render-opnsense-wan6: ## Confere o modo IPv6 da WAN PPPoE (dhcp6 com prefixo delegado)
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_wan6.py

render-opnsense-dnsbl: ## Confere que a DNSBL do Unbound é gerada no apply e atualizada por cron
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_dnsbl.py

render-opnsense-pf-estados: ## Confere que o timeout adaptativo do pf não derruba conexão estabelecida
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_pf_estados.py

render-opnsense-dns-bypass: ## Confere que os managers do Swarm escapam do DNS forçado (DNS-01 do Traefik)
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_dns_bypass.py

gates-unbound-overrides: ## Confere que o playbook do OPNsense recusa override do Unbound que derruba o daemon (curinga redirect)
	@python3 $(ANSIBLE_DIR)/tests/gates_unbound_overrides.py

render-opnsense-ipv6: ## Confere o IPv6 das VLANs (opt-in, DNS externo fechado, NAT66 na CLARO, v6 default na CLARO)
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_ipv6.py

render-opnsense-antiportscan: ## Confere que IoT e visitantes têm TCP para a internet, com limite anti-portscan
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_antiportscan.py

render-opnsense-ssh: ## Confere que o SSH do firewall não liga root nem senha, e o no_log das tasks com segredo
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_ssh.py

render-opnsense-syslog: ## Confere que o destino syslog do firewall encaminha o log de SSH (sshd e sshd-session) ao Loki
	@python3 $(ANSIBLE_DIR)/tests/render_opnsense_syslog.py

render-opnsense: ## Renderiza o template do OPNsense e compara com o baseline congelado
	@set -euo pipefail; \
	command -v xmllint >/dev/null || { echo "✗ xmllint ausente (pacote libxml2-utils)"; exit 1; }; \
	python3 -c 'import jinja2, yaml' 2>/dev/null || { echo "✗ Jinja2/PyYAML ausentes"; exit 1; }; \
	tpl=$(ANSIBLE_DIR)/templates/network/opnsense/config.xml.j2; \
	[ -f "$$tpl" ] || { echo "✗ template ausente: $$tpl"; exit 1; }; \
	tmp="$$(mktemp -d)"; trap 'rm -rf "$$tmp"' EXIT; \
	python3 $(ANSIBLE_DIR)/tests/render_opnsense.py \
	  --template "$$tpl" \
	  --common $(ANSIBLE_DIR)/inventories/_common/opnsense.yml \
	  --fixture $(ANSIBLE_DIR)/tests/fixtures/opnsense.yml \
	  --out "$$tmp/raw.xml"; \
	[ -s "$$tmp/raw.xml" ] || { echo "✗ render vazio"; exit 1; }; \
	xmllint --c14n "$$tmp/raw.xml" | xmllint --format - > "$$tmp/novo.xml"; \
	[ -s "$$tmp/novo.xml" ] || { echo "✗ normalização produziu arquivo vazio"; exit 1; }; \
	base=$(ANSIBLE_DIR)/tests/baseline/opnsense-fase0.xml; \
	[ -s "$$base" ] || { echo "✗ baseline ausente ou vazio: $$base"; exit 1; }; \
	diff -u --label baseline --label novo "$$base" "$$tmp/novo.xml" > "$$tmp/obtido.diff" || true; \
	: 'A ordem de concatenacao decide a ordem dos hunks, e ela NAO pode vir do'; \
	: 'glob: a collation de locale ignora pontuacao, e sob en_US.UTF-8 um'; \
	: 'fase-1a2.diff ordena ANTES de fase-1a.diff — observado nesta base. O'; \
	: 'sintoma e a comparacao falhar sem que nenhum fragmento esteja errado.'; \
	: 'Nao adianta prefixar LC_ALL=C no cat: quem expande o glob e o SHELL,'; \
	: 'antes de o cat existir. Por isso a ordem sai de um sort byte a byte.'; \
	esperado=$$(for f in $$(ls $(ANSIBLE_DIR)/tests/expected/*.diff 2>/dev/null | LC_ALL=C sort); do cat "$$f"; done); \
	if [ -z "$$esperado" ]; then \
	  if [ -s "$$tmp/obtido.diff" ]; then \
	    echo "✗ diff inesperado (nenhum expected/*.diff registrado):"; \
	    head -40 "$$tmp/obtido.diff"; exit 1; \
	  fi; \
	else \
	  printf '%s\n' "$$esperado" | diff -u - "$$tmp/obtido.diff" || \
	    { echo "✗ diff difere do aprovado em expected/"; exit 1; }; \
	fi; \
	echo "✓ render-opnsense"

gates-node-bootstrap: ## Confere que o 00-node-bootstrap entra como root apesar do ansible_user do inventário
	@python3 $(ANSIBLE_DIR)/tests/gates_node_bootstrap.py

gates-swarm-ct: ## Confere CTs do Swarm privilegiados (IPVS) e keyctl só em CT não privilegiado
	@python3 $(ANSIBLE_DIR)/tests/gates_swarm_ct.py

gates-pve-exporter: ## Confere o usuário só leitura do exporter do Proxmox no playbook de tokens
	@python3 $(ANSIBLE_DIR)/tests/gates_pve_exporter.py

gates-monitoring: ## Confere a stack de monitoramento (sem InfluxDB/Statping, pve-exporter no manager, exportador do AP)
	@python3 $(ANSIBLE_DIR)/tests/gates_monitoring.py

gates-alertas: ## Testa com o promtool as regras de alerta de métrica (severidade, nobreak sem espera, hulk fora do AlvoFora)
	@python3 $(ANSIBLE_DIR)/tests/gates_alertas.py

gates-alertas-log: ## Testa no Loki real as regras de alerta de log (ruler, entrega ao Alertmanager, caso que dispara e que não dispara)
	@python3 $(ANSIBLE_DIR)/tests/gates_alertas_log.py

gates-notificacao: ## Confere o ntfy (deny-all, ACL, hashes fora do log) e a rota dele restrita no Traefik (rede-ntfy)
	@python3 $(ANSIBLE_DIR)/tests/gates_notificacao.py

gates-statuspage-promql: ## Avalia com o promtool as expressões do painel de status pages (alvo mudo, severidade, ordem do or)
	@python3 $(ANSIBLE_DIR)/tests/gates_statuspage_promql.py

gates-openwrt-upgrade: ## Confere o upgrade do AP pelo owut e a preservação dos arquivos do IaC no sysupgrade
	@python3 $(ANSIBLE_DIR)/tests/gates_openwrt_upgrade.py

gates-openwrt-nfc: ## Confere o NFC do AP (teto do NDEF, no_log, modo de visitantes, binário fora do git)
	@python3 $(ANSIBLE_DIR)/tests/gates_openwrt_nfc.py

gates-nut: ## Confere que o 07-nut-ups só sobe o nut.target depois do upsmon.conf
	@python3 $(ANSIBLE_DIR)/tests/gates_nut.py

gates-ordem-vlan: ## Confere os gates da ordem de aplicação da migração de VLANs
	@python3 $(ANSIBLE_DIR)/tests/gates_ordem_vlan.py

gates-identidade: ## Confere que o apply não pode renomear firewall e AP
	@python3 $(ANSIBLE_DIR)/tests/gates_identidade.py

gates-tailscale: ## Confere que o apply não pode apagar a VPN de acesso remoto
	@python3 $(ANSIBLE_DIR)/tests/gates_tailscale.py

# Só a máquina de controle tem vault e senha; na CI e num clone de terceiro os
# dois não existem e o alvo só avisa. Lê os 14 primeiros bytes do vault — o
# cabeçalho `$ANSIBLE_VAULT` —, nunca o conteúdo: em texto puro, o que se lê
# fica na variável e não é impresso. O .gitignore e o pre-commit já impedem o
# vault de ir para o repositório; isto cobre o disco local (`ansible-vault
# decrypt` esquecido) e a senha legível por outro usuário.
gates-vault-local: ## Vault cifrado e senha do vault em 600, quando existirem
	@fail=0; \
	for f in $(ANSIBLE_DIR)/inventories/*/group_vars/all/vault.yml; do \
	  [ -f "$$f" ] || continue; \
	  if [ "$$(head -c 14 "$$f")" = '$$ANSIBLE_VAULT' ]; then echo "✓ vault cifrado: $$f"; \
	  else echo "✗ vault em texto puro: $$f (ansible-vault encrypt)"; fail=1; fi; \
	done; \
	p=$(ANSIBLE_DIR)/.ansible_vault_pass; \
	if [ -f "$$p" ]; then \
	  m=$$(stat -L -c %a "$$p"); \
	  if [ "$$m" = 600 ]; then echo "✓ $$p em 600"; else echo "✗ $$p em $$m, esperado 600 (chmod 600)"; fail=1; fi; \
	else echo "· sem $$p (CI ou clone de terceiro): nada a conferir"; fi; \
	exit $$fail

gates-cpu-pinning: ## Afirma que VM 100 e CT 200 não têm pinning de CPU (sem affinity/cores)
	@python3 $(ANSIBLE_DIR)/tests/gates_cpu_pinning.py

gates-proxmox-hardening: ## Confere unattended-upgrades só de segurança, sysctl, export 0700, consent-text, Fail2ban e pwquality dos Proxmox
	@python3 $(ANSIBLE_DIR)/tests/gates_proxmox_hardening.py

# ⚠️ As tasks de repositório do Proxmox são uma UNIDADE: a primeira esvazia
# /etc/apt/sources.list, as três últimas é que declaram os repositórios em
# deb822. Como a seleção é por --tags, marcar só parte do bloco deixa o
# hipervisor SEM repositório Debian nenhum — em silêncio, porque o playbook
# reporta sucesso e o sintoma só aparece no próximo apt install.
#
# O gate também mantém `upgrade: dist` FORA da tag: trocar a declaração de um
# repositório e atualizar o sistema inteiro têm riscos diferentes e não podem
# voltar a viajar na mesma task.
gates-repositorios: ## Afirma que a tag repositorios cobre o bloco inteiro e não arrasta o dist-upgrade
	@python3 $(ANSIBLE_DIR)/tests/gates_repositorios.py

gates-docker-prune: ## Confere a limpeza diária do Docker nos nós do Swarm (só build cache e imagens dangling, com idade mínima)
	@python3 $(ANSIBLE_DIR)/tests/gates_docker_prune.py

gates-omv-spindown: ## Confere o spindown dos HDDs do NAS pelo OMV (setHdParm), wcache ligado e hdparm.conf do pacote
	@python3 $(ANSIBLE_DIR)/tests/gates_omv_spindown.py

gates-openipmi: ## Confere que o openipmi é mascarado só em host sem BMC, sem remover o pacote
	@python3 $(ANSIBLE_DIR)/tests/gates_openipmi.py

gates-gpu-host: ## Confere o hulk: fora do grupo homelab, rede só gravada, 30 amostras de ociosidade, imagem com tag fixa
	@python3 $(ANSIBLE_DIR)/tests/gates_gpu_host.py

gates-orca-host: ## Confere o CT do Orca: fora do grupo homelab, defaults orca_* e a lista de arquivos locais
	@python3 $(ANSIBLE_DIR)/tests/gates_orca_host.py

gates-hermes-host: ## Confere o CT do Hermes: fora do grupo homelab, defaults hermes_*, segredos só no vault e o playbook 10
	@python3 $(ANSIBLE_DIR)/tests/gates_hermes_host.py

gates-metube-nas: ## Confere o 11-metube-nas: subpasta da fila do share montada no nó, entregue ao CT do node02 por mp0, hookscript e ignore_changes no main.tf
	@python3 $(ANSIBLE_DIR)/tests/gates_metube_nas.py

gates-nas-docs-galeria: ## Confere o 12-nas-documentos-galeria: shares paperless, galeria e triagem (ro) montados no nó, entregues aos CTs por mpN, hookscript e ignore_changes no main.tf
	@python3 $(ANSIBLE_DIR)/tests/gates_nas_docs_galeria.py

gates-scf-agenda: ## Confere o CT da agenda (13): sem privilégio, imagem OCI com digest, shares NEW, gdrive e darkhold por mp0/mp1/mp2, cofre sem git, chave do Syncthing em 0600, janela recusada, Drive do OMV sem ler o rclone.conf
	@python3 $(ANSIBLE_DIR)/tests/gates_scf_agenda.py

test-scf-agenda-oci: ## Plan offline do CT da agenda (o provider só aceita a tag na oci_image; controle negativo) e a conferência do digest contra oci-archive sintético
	@bash $(TF_DIR)/test-scf-agenda-oci.sh

gates-metube: ## Confere o MeTube: imagem da fábrica, sem porta, atrás de rede-admin, fila do NAS conferida no 04 antes do deploy
	@python3 $(ANSIBLE_DIR)/tests/gates_metube.py

gates-midia: ## Confere a stack de mídia: imagens por digest, biblioteca :ro, arrs com Forms, qBittorrent só pelo Gluetun, portas == midia_uis, 14 standalone com remoção de órfãos
	@python3 $(ANSIBLE_DIR)/tests/gates_midia.py

gates-paperless: ## Confere o paperless-ngx: imagens da fábrica, sem porta, atrás de rede-admin, share do NAS conferido no 04, só a parte do paperless com a tag paperless
	@python3 $(ANSIBLE_DIR)/tests/gates_paperless.py

gates-syncthing-darkhold: ## Confere o Syncthing do cofre: sem root, GUI só pelo Traefik atrás de rede-admin, portas do protocolo em modo host e o .stignore
	@python3 $(ANSIBLE_DIR)/tests/gates_syncthing_darkhold.py

gates-galeria: ## Confere a Noodle Gallery: imagens da fábrica, sem porta, atrás de rede-admin, shares galeria (rw) e triagem (ro) conferidos no 04, só a parte da galeria com a tag galeria
	@python3 $(ANSIBLE_DIR)/tests/gates_galeria.py

gates-securo: ## Confere o Securo: tag fixa, sem porta, rotas atrás de rede-admin, plugins isolados, dados em /srv/containers/securo
	@python3 $(ANSIBLE_DIR)/tests/gates_securo.py

gates-socket-proxy: ## Confere o socket-proxy: ro global e só leitura, orca-api preso ao nó vision, sem exec/swarm/secrets, sem porta
	@python3 $(ANSIBLE_DIR)/tests/gates_socket_proxy.py

gates-tools: ## Confere a stack tools: ferramentas a 0 réplicas no node02 ligadas pelo Sablier, rede-admin antes do sablier, plugin v1.5.1 no Traefik
	@python3 $(ANSIBLE_DIR)/tests/gates_tools.py

gates-vision: ## Confere a stack vision: nó vision, E5 (volume no NAS), E6 (VNC sem noVNC), E7 (sem sandbox sob cap_drop ALL), E8 (Orca 1.4.323), segredos fora do compose
	@python3 $(ANSIBLE_DIR)/tests/gates_vision.py

gates-imagens-fabrica: ## Confere que toda imagem implantada é da fábrica com digest ou está na lista de pendências, e testa a task do cosign
	@python3 $(ANSIBLE_DIR)/tests/gates_imagens_fabrica.py

# Fora do `check`: precisa de rede e do Docker. Roda o cosign real
# (fabrica_cosign_image, sem cópia aqui) contra uma imagem pública da fábrica:
# identidade certa passa, identidade de outra branch sai ≠ 0.
gates-imagens-fabrica-rede: ## (rede) cosign real contra imagem publicada da fábrica: identidade trocada falha
	@cd $(ANSIBLE_DIR)/tests && ANSIBLE_CONFIG=inexistente.cfg ANSIBLE_LOCALHOST_WARNING=False \
	  ANSIBLE_INVENTORY_UNPARSED_WARNING=False ansible-playbook -i localhost, -c local --tags rede verificar_imagens_teste.yml

# ⚠️ A configuração do Alloy NÃO é YAML e nenhum linter deste repositório a
# enxergava. O arquivo versionado carregava um erro de sintaxe — uma vírgula
# faltando num mapa — que fazia o Alloy recusar o arquivo inteiro na subida.
# Passou despercebido porque a produção rodava uma cópia antiga no host, e o
# arquivo do repositório nunca chegou a ser aplicado.
#
# A versão da imagem sai do compose, não é fixada aqui: uma fonte, dois
# consumidores. Docker ausente vira aviso, não falha — mesma convenção dos
# linters, para que um clone de terceiro não trave.
validate-alloy: ## Valida config.alloy com o binário do Alloy, na versão do compose
	@if ! command -v docker >/dev/null 2>&1; then \
	  echo -e "\033[33m  ! docker ausente — validação do Alloy pulada\033[0m"; exit 0; fi; \
	img=$$(grep -oE 'ghcr\.io/gleitoncampos/alloy:[^"[:space:]]+' docker/monitoring/swarm/compose.yml | head -1); \
	if [ -z "$$img" ]; then echo "✗ não achei a imagem do Alloy no compose"; exit 1; fi; \
	docker run --rm -v "$(CURDIR)/docker/monitoring/swarm:/c:ro" --entrypoint /bin/alloy "$$img" \
	  validate /c/config.alloy && echo "✓ config.alloy válido ($$img)"

inventario-diretorio: ## Confere que `-i <dir>` lê o inventário real, e não o .example
	@python3 $(ANSIBLE_DIR)/tests/inventario_diretorio.py

gateway-metrics: ## Confere a coleta de métricas de gateway do OPNsense
	@python3 $(ANSIBLE_DIR)/tests/gateway_metrics.py

gates-crowdsec-metrics: ## Confere a coleta de métricas do CrowdSec no OPNsense (alerta local x CAPI, null, falha do cscli)
	@python3 $(ANSIBLE_DIR)/tests/gates_crowdsec_metrics.py

gates-higiene: ## Chave privada, arquivo acima de 500 KB e marcador de conflito nos arquivos rastreados
	@bash .githooks/higiene.sh --tree

secrets: secrets-betterleaks ## Varre a árvore inteira, não só o índice (o hook cobre o índice)
	@bash .githooks/scan-tree.sh

secrets-betterleaks: ## betterleaks na árvore rastreada e, com BL_RANGE=A..B, nos commits (via docker)
	@if command -v docker >/dev/null; then BETTERLEAKS_IMAGE=$(BETTERLEAKS_IMAGE) bash .githooks/betterleaks.sh tree; \
	else echo "– docker ausente, pulado"; fi

secrets-betterleaks-staged: ## betterleaks no que está no índice (usado pelo pre-commit)
	@if command -v docker >/dev/null; then BETTERLEAKS_IMAGE=$(BETTERLEAKS_IMAGE) bash .githooks/betterleaks.sh staged; \
	else echo "– docker ausente, pulado"; fi

links: ## Confere links relativos de markdown e stack_compose_path
	@bash .githooks/scan-refs.sh

snapshot: ## Coleta o estado real da produção (precisa de SSH e credencial)
	@cd prod-snapshot && ./collect.sh

omv-fs: ## Propõe a lista de filesystems de dados do NAS para o group_vars local
	@cd prod-snapshot && ./collect-omv-fs.py $(ARGS)

discover: ## Descobre hosts na rede e sugere o hosts.ini
	@cd prod-snapshot && ./discover.sh

clean: ## Remove artefato local de execução
	@rm -rf .ansible/tmp .pytest_cache
	@echo "✓ limpo"
