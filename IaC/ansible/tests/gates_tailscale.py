#!/usr/bin/env python3
"""Protege a VPN de acesso remoto contra ser apagada pelo próprio apply.

O `01-opnsense-setup.yml` escreve `/conf/config.xml` INTEIRO, sem merge. Tudo
que a implantação de 03/09/2026 construiu — plugin, elemento de configuração,
interface e regra de firewall — some no próximo apply se não estiver declarado
aqui. E some em silêncio: o playbook não tem como saber que aquilo existia.

O roteiro está em `.local/docs/historico/planos/2026-09-03-vpn-tailscale.md`;
a decisão, no §3.7 do roadmap.

CAMADA 1 — `os-tailscale` declarado em `opnsense_plugins`.
  Declarar não instala: quem prova a instalação é o `pkg info -e` do playbook.
  Mas NÃO declarar garante que o plugin saia do alvo, e com ele a VPN.

CAMADA 2 — o partial existe E a skeleton o inclui.
  Um sem o outro rende um template que parece cobrir Tailscale e não emite uma
  linha sobre ele.

CAMADA 3 — nenhuma chave de autenticação literal no template.
  `tskey-` é prefixo literal da Tailscale, então a busca não tem falso
  positivo. A chave é segredo e vem do vault, como a senha do admin.

CAMADA 4 — existe regra `pass` na interface do Tailscale.
  O plugin cria a `tailscale0` SEM regra nenhuma, e o padrão do OPNsense é
  bloquear: sem a regra o túnel sobe e nada passa.

CAMADA 5 — o bloqueio de blocklist cobre as DUAS WANs.
  Não é sobre Tailscale, e está aqui porque foi descoberto no mesmo diff: a
  regra `cd96ee46` valia só para `wan`, deixando a segunda WAN receber tráfego
  de IP em blocklist. Corrigido na produção em 03/09/2026; sem esta camada, o
  apply devolve para `wan` e reabre o buraco sem aviso.

CAMADA 5-B — o ruído da WAN atrás de NAT é SILENCIADO, nunca LIBERADO.
  A segunda WAN está atrás do NAT do provedor e divide o segmento com outros
  assinantes. Medido em 07/09/2026: 1.012 bloqueios em 21 horas, e 908 deles
  eram broadcast e multicast de vizinho — 607 de IGMP, 201 de broadcast, 12 de
  SSDP. Ruído que existiria mesmo sem blocklist, porque o deny padrão do
  OPNsense também loga.

  ⚠️ A tentação, ao ver `Firehol_v1` bloqueando o roteador do provedor, é
  LIBERAR a faixa privada naquela interface. Isso passaria a aceitar tráfego
  não solicitado dos outros assinantes do segmento — troca ruído de log por
  buraco de firewall. Esta camada existe para impedir exatamente isso: a regra
  que trata o ruído tem de ser `block` com `log: 0`, e tem de vir ANTES da
  blocklist, porque com `quick` a primeira que casa decide.

CAMADA 7 — as VLANs 20 (HOMELAB) e 30 (MAIN) são anunciadas como subnet route.
  O exit node só entrega pacote a faixa privada ANUNCIADA: sem a rota, o peer
  resolve o nome do Traefik e o HTTP morre em timeout (06/11/2026). O CIDR é
  renderizado com o Jinja do próprio inventário e comparado com o que o
  `ipaddress` calcula da VLAN de tag 20.

CAMADA 8 — o apply regenera o Tailscale e confere as rotas, no fim do play.
  `rc.reload_all` não regenera /etc/rc.conf.d/tailscaled. Duas travas de ordem:
  o restart é DESTACADO (`daemon`) e vem DEPOIS do sshd (falhar antes pularia
  DNSBL, serviços e a conferência do sshd).

Sai 0 só quando as oito passam.
"""
import sys
from pathlib import Path

try:
    import yaml
except ImportError as exc:
    sys.exit(f"dependência ausente: {exc}. Instale PyYAML.")

ANSIBLE = Path(__file__).resolve().parents[1]
COMUM = ANSIBLE / "inventories" / "_common" / "opnsense.yml"
TEMPLATES = ANSIBLE / "templates" / "network" / "opnsense"
PARTIAL = TEMPLATES / "_tailscale.xml.j2"
SKELETON = TEMPLATES / "config.xml.j2"
INCLUDE = "{% include '_tailscale.xml.j2' %}"
REGRA_BLOCKLIST = "cd96ee46-46bf-429f-ba88-7cc0c3d66e4d"
# A WAN que está atrás do NAT do provedor, e o alias de destino do ruído.
WAN_ATRAS_DE_NAT = "opt1"
ALIAS_RUIDO = "BROADCAST_E_MULTICAST"

falhas = []
dados = yaml.safe_load(COMUM.read_text(encoding="utf-8"))

print("== CAMADA 1: o plugin está declarado ==")
plugins = dados.get("opnsense_plugins") or []
if "os-tailscale" in plugins:
    print("  OK os-tailscale em opnsense_plugins")
else:
    falhas.append(
        "opnsense_plugins não declara os-tailscale: o apply removeria o plugin "
        "e derrubaria a VPN de acesso remoto"
    )

print("\n== CAMADA 2: o partial existe e a skeleton o inclui ==")
if not PARTIAL.is_file():
    falhas.append(f"{PARTIAL.name} não existe")
else:
    print(f"  OK {PARTIAL.name} existe")
    if INCLUDE in SKELETON.read_text(encoding="utf-8"):
        print(f"  OK config.xml.j2 inclui {PARTIAL.name}")
    else:
        falhas.append(f"config.xml.j2 não inclui {PARTIAL.name}")

print("\n== CAMADA 3: nenhuma chave literal no template ==")
# ⚠️ Sem o `is_file()` explícito aqui, esta camada imprimiria OK quando o
# partial NÃO existe — verde por não ter sido avaliada, que é o defeito que
# este arquivo inteiro existe para evitar.
if not PARTIAL.is_file():
    print("  -- não avaliada: o partial não existe (ver camada 2)")
elif "tskey-" in PARTIAL.read_text(encoding="utf-8"):
    falhas.append(f"{PARTIAL.name} contém uma chave de autenticação literal")
else:
    print("  OK nenhum prefixo tskey- no partial")

print("\n== CAMADA 4: a tailnet tem regra de passagem ==")
# A regra tem que apontar para o MESMO identificador que _interfaces.xml.j2 dá
# à tailscale0 — hoje `opt2`. Descobrir o nome lendo o template, em vez de
# fixá-lo aqui, é o que liga as duas peças: renomear a interface sem renomear a
# regra deixa este gate vermelho, que é exatamente o acidente a evitar. Fixar
# "opt2" no teste faria ele aprovar uma regra órfã.
IFACES = TEMPLATES / "_interfaces.xml.j2"
chave_ts = None
anterior = None
for linha in IFACES.read_text(encoding="utf-8").splitlines():
    if "<if>tailscale0</if>" in linha and anterior:
        chave_ts = anterior.strip().lstrip("<").rstrip(">")
        break
    if linha.strip().startswith("<") and not linha.strip().startswith("</"):
        anterior = linha
regras = dados.get("opnsense_rules") or []
if chave_ts is None:
    falhas.append(
        "_interfaces.xml.j2 não atribui tailscale0: sem interface atribuída não "
        "há regra de firewall possível, e a geração automática de NAT de saída "
        "deixa de cobrir a tailnet"
    )
elif any(
    chave_ts in [i.strip() for i in str(r.get("interface", "")).split(",")]
    and r.get("action") == "pass"
    for r in regras
):
    print(f"  OK regra pass na interface do Tailscale (`{chave_ts}`)")
else:
    falhas.append(
        f"opnsense_rules não tem regra pass em `{chave_ts}`, que é a interface "
        "que _interfaces.xml.j2 dá à tailscale0: o túnel subiria e nenhum "
        "tráfego passaria"
    )

print("\n== CAMADA 5: a blocklist cobre as duas WANs ==")
bloqueio = next((r for r in regras if r.get("uuid") == REGRA_BLOCKLIST), None)
if bloqueio is None:
    falhas.append(f"a regra de blocklist {REGRA_BLOCKLIST} sumiu de opnsense_rules")
else:
    ifaces = {i.strip() for i in str(bloqueio.get("interface", "")).split(",")}
    if {"wan", "opt1"} <= ifaces:
        print(f"  OK a regra de blocklist cobre {sorted(ifaces)}")
    else:
        falhas.append(
            f"a regra de blocklist cobre só {sorted(ifaces)}: a segunda WAN "
            "voltaria a receber tráfego de IP em blocklist"
        )

print("\n== CAMADA 5-B: o ruído é silenciado, não liberado ==")

def _campos(regra, campo):
    return {x.strip() for x in str(regra.get(campo, "")).split(",")}

# ⚠️ Varre TODAS as regras, não só a que conhecemos: proteger uma regra nomeada
# deixaria passar uma regra NOVA que cometesse o mesmo erro.
liberadoras = [r.get("sequence", r.get("uuid", "?")) for r in regras
               if r.get("action") == "pass"
               and WAN_ATRAS_DE_NAT in _campos(r, "interface")
               and r.get("direction") == "in"]
if liberadoras:
    falhas.append(
        f"regra(s) {liberadoras} LIBERAM entrada em `{WAN_ATRAS_DE_NAT}`: aquela "
        "WAN divide segmento com outros assinantes do provedor, e permitir ali "
        "aceita tráfego não solicitado deles"
    )
else:
    print(f"  OK nenhuma regra libera entrada em `{WAN_ATRAS_DE_NAT}`")

silencio = [r for r in regras
            if ALIAS_RUIDO in _campos(r, "destination_net")
            and WAN_ATRAS_DE_NAT in _campos(r, "interface")]
if not silencio:
    falhas.append(
        f"nenhuma regra usa `{ALIAS_RUIDO}` como destino em `{WAN_ATRAS_DE_NAT}`: "
        "o ruído de broadcast e multicast do segmento voltaria para o log"
    )
elif len(silencio) > 1:
    falhas.append(f"mais de uma regra de silêncio para `{ALIAS_RUIDO}`: "
                  f"{[r.get('sequence') for r in silencio]}")
else:
    r = silencio[0]
    if r.get("action") != "block":
        falhas.append(f"a regra de silêncio é `{r.get('action')}`, não `block`: "
                      "silenciar o ruído nunca pode virar liberar o ruído")
    elif str(r.get("log")) != "0":
        falhas.append("a regra de silêncio está com `log` ligado: ela existe "
                      "justamente para não escrever essas linhas")
    elif r.get("quick") != "1":
        falhas.append("a regra de silêncio não é `quick`: sem isso a blocklist "
                      "seguinte ainda pode casar e logar o mesmo pacote")
    else:
        print(f"  OK a regra {r.get('sequence')} bloqueia o ruído sem logar")
        # ⚠️ ORDEM, e `sequence` sozinho NÃO a decide. Custou uma aplicação em
        # produção descobrir: `FilterRuleField.php:getPriority()` devolve 200000
        # para regra com mais de uma interface, e o comentário do método diz
        # "first floating then groups and single interface rules are handled
        # last". `sequence` só ordena DENTRO da mesma faixa.
        #
        # A regra de silêncio nasceu com uma interface e sequência 140, contra
        # uma blocklist floating de sequência 141. Pelo número deveria vir
        # antes; saiu depois, e com `quick` a blocklist casou primeiro. Gate
        # verde afirmando a condição necessária e não a suficiente.
        #
        # Por isso as DUAS asserções: mesma faixa de prioridade E sequência
        # menor. Uma sem a outra deixa passar o caso real que já aconteceu.
        bl = next((x for x in regras if x.get("uuid") == REGRA_BLOCKLIST), None)
        if bl is None:
            falhas.append("sem a regra de blocklist não dá para afirmar ordem")
        else:
            flut = lambda x: len(_campos(x, "interface")) > 1 or x.get("interfacenot") == "1"
            if flut(r) != flut(bl):
                falhas.append(
                    f"a regra de silêncio e a blocklist estão em FAIXAS de "
                    f"prioridade diferentes (floating: {flut(r)} contra "
                    f"{flut(bl)}): `sequence` não as ordena entre si, e a de "
                    "interface única é avaliada por último aconteça o que "
                    "acontecer"
                )
            elif int(r.get("sequence", 0)) >= int(bl.get("sequence", 0)):
                falhas.append(
                    f"a regra de silêncio ({r.get('sequence')}) vem DEPOIS da "
                    f"blocklist ({bl.get('sequence')}): com `quick` a blocklist "
                    "casa primeiro e o ruído continua no log"
                )
            else:
                print(f"  OK mesma faixa de prioridade (floating={flut(r)}) e "
                      f"sequência menor ({r.get('sequence')} < {bl.get('sequence')})")

print("\n== CAMADA 6: a chave de registro não é obrigatória ==")
# Decisão de 03/09/2026: `preAuthKey` renderiza VAZIO por padrão. Uma auth key
# registra dispositivos novos na tailnet — credencial de admissão, não segredo
# de comparação — e o nó já registrado não precisa dela (o plugin só a usa
# quando tailscaled.state não tem `_current-profile`).
#
# Duas peças, e a segunda é a que engana: exigir a chave em `required_secrets`
# obriga alguém a colocar uma chave VIVA no vault, que hoje está em texto puro,
# só para o playbook rodar. Foi assim que a linha nasceu, e foi por isso que
# saiu.
PLAYBOOK = ANSIBLE / "playbooks" / "network" / "01-opnsense-setup.yml"
if not PARTIAL.is_file():
    print("  -- não avaliada: o partial não existe (ver camada 2)")
else:
    corpo = PARTIAL.read_text(encoding="utf-8")
    if "{% if opnsense_tailscale_preauth_key %}" in corpo and "<preAuthKey/>" in corpo:
        print("  OK o partial renderiza preAuthKey vazio quando não há chave")
    else:
        falhas.append(
            "_tailscale.xml.j2 não trata a chave ausente: sem o ramo vazio, o "
            "apply exige uma credencial de admissão viva guardada em arquivo"
        )
    if "opnsense_tailscale_preauth_key" in PLAYBOOK.read_text(encoding="utf-8"):
        falhas.append(
            "01-opnsense-setup.yml voltou a exigir opnsense_tailscale_preauth_key "
            "em required_secrets: isso obriga a guardar uma chave viva no vault"
        )
    else:
        print("  OK o playbook não exige a chave como segredo obrigatório")

print("\n== CAMADA 7: a VLAN 20 é anunciada ==")
import ipaddress
import re

import jinja2

VLANS = ANSIBLE / "inventories" / "prod" / "group_vars" / "network" / "10-defaults.yml"
vlans = yaml.safe_load(VLANS.read_text(encoding="utf-8"))["vlans"]
rotas = (dados.get("opnsense_tailscale") or {}).get("subnets") or []
# `regex_replace` é filtro do Ansible, não do Jinja puro.
ambiente = jinja2.Environment(undefined=jinja2.StrictUndefined)
ambiente.filters["regex_replace"] = lambda v, padrao, novo: re.sub(padrao, novo, str(v))
for tag, nome, sem_rota in (
    (20, "HOMELAB", "sem a rota o exit node não entrega pacote ao Traefik (VLAN 20)"),
    (30, "MAIN", "sem a rota o exit node não entrega pacote às estações (VLAN 30)"),
):
    vlan = next((v for v in vlans if v.get("tag") == tag), None)
    achadas = [r for r in rotas if r.get("description") == nome]
    if vlan is None:
        falhas.append(f"a VLAN de tag {tag} não existe em vlans: a rota {nome} não tem de onde derivar")
    elif len(achadas) != 1:
        falhas.append(f"opnsense_tailscale.subnets tem {len(achadas)} entrada(s) {nome}, esperada 1: {sem_rota}")
    else:
        obtido = ambiente.from_string(achadas[0]["subnet"]).render(vlans=vlans)
        esperado = str(ipaddress.ip_network(f"{vlan['ip']}/{vlan['subnet']}", strict=False))
        if obtido != esperado:
            falhas.append(f"a rota {nome} renderiza `{obtido}`, e a VLAN {tag} é `{esperado}`: "
                          "o Tailscale anunciaria a rede errada")
        else:
            print(f"  OK a rota {nome} renderiza `{obtido}` = rede da VLAN {tag}")

print("\n== CAMADA 8: restart e conferência no fim do play ==")
# Assertiva sobre o YAML PARSEADO, não sobre texto: `find("- name: ...")` casa
# também linha comentada, e o gate ficava verde com a task fora do play.
T_SSHD = "Conferir no sshd efetivo do firewall que root e senha estão fechados"
T_RESTART = "Gerar a configuração do Tailscale e reiniciá-lo, fora da sessão"
T_RECON = ("Encerrar a conexão antiga com o OPNsense", "Esperar o OPNsense aceitar conexão nova")
T_CONF = "Conferir que o Tailscale anuncia as rotas declaradas"
plays = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
tarefas = next((p.get("tasks") or [] for p in plays
                if any(t.get("name") == T_SSHD for t in (p.get("tasks") or []))), None)
if tarefas is None:
    falhas.append(f"nenhum play do 01-opnsense-setup.yml tem a task `{T_SSHD}`")
else:
    nomes = [t.get("name") for t in tarefas]
    # Cada uma das três EXATAMENTE uma vez: com `max()` sobre cópias, uma
    # duplicata antes do sshd ou do restart passava com a ordem falsa.
    contagem = {n: nomes.count(n) for n in (T_SSHD, T_RESTART, T_CONF)}
    erradas = {n: c for n, c in contagem.items() if c != 1}
    i_sshd, i_rst, i_cnf = (nomes.index(n) if contagem[n] else -1
                            for n in (T_SSHD, T_RESTART, T_CONF))
    if erradas:
        falhas.append(f"cada task deve aparecer exatamente 1 vez no play: {erradas}")
    else:
        rst, cnf = tarefas[i_rst], tarefas[i_cnf]
        if not (i_sshd < i_rst < i_cnf):
            falhas.append("ordem errada: sshd, restart do Tailscale e conferência devem "
                          "vir nesta ordem, no fim do play")
        cmd = str(rst.get("ansible.builtin.command", ""))
        if "daemon -f" not in cmd or "configctl tailscale restart" not in cmd \
                or "configctl template reload OPNsense/Tailscale" not in cmd:
            falhas.append("o restart não é `daemon -f` com template reload + "
                          "`configctl tailscale restart`: preso à sessão SSH, corta o play")
        entre = tarefas[i_rst + 1:i_cnf]
        if not any(t.get("ansible.builtin.meta") == "reset_connection" for t in entre) \
                or not any("ansible.builtin.wait_for_connection" in t for t in entre):
            falhas.append("falta reconectar (meta: reset_connection + wait_for_connection) "
                          "entre o restart e a conferência")
        if str(cnf.get("when")).strip() != "not ansible_check_mode":
            falhas.append("a conferência deve ter exatamente `when: not ansible_check_mode`: "
                          "sem a guarda falharia em falso contra o estado vivo")
        # Chaves que calam falha, ou pulam etapa, derrubam a prova sem avisar.
        for rotulo, t in (("restart", rst), ("conferência", cnf)):
            ruins = [k for k in ("failed_when", "ignore_errors", "ignore_unreachable") if k in t]
            if ruins:
                falhas.append(f"{rotulo} do Tailscale usa {ruins}: calaria a falha")
        if "when" in rst:
            falhas.append("o restart do Tailscale tem `when`: pularia a regeneração das rotas")
        for t in entre:
            if "when" in t or "ignore_errors" in t:
                falhas.append(f"`{t.get('name', t.get('ansible.builtin.meta'))}` entre o "
                              "restart e a conferência não pode ter when/ignore_errors")
        until = str(cnf.get("until", ""))
        if "from_json" not in until or "difference" not in until \
                or "default([], true)" not in until:
            falhas.append("o `until` da conferência não compara AdvertiseRoutes por "
                          "`from_json` + `difference` com `default([], true)` (null lança exceção)")
if not falhas:
    print("  OK restart destacado, depois do sshd, com reconexão e conferência por JSON")

if falhas:
    print()
    for f in falhas:
        print(f"FALHA: {f}", file=sys.stderr)
    sys.exit(1)

print("\n  TAILSCALE OK (plugin declarado; partial incluído; sem chave literal; "
      "tráfego liberado; blocklist nas duas WANs; chave de registro não exigida; VLAN 20 declarada; restart e conferência no playbook)")
