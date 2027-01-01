#!/usr/bin/env python3
"""Renderiza os templates da stack de monitoramento fora do Ansible e checa
o que o gate não vê.

Motivo: `yamllint` ignora `.j2` e `docker stack config` só olha `compose.yml`.
Os templates desta stack são carregados e nada os validava. Um laço Jinja em
volta de um bloco `local.file_match` chegou a gerar dois componentes com o
mesmo rótulo, o que faz o Alloy recusar a configuração inteira; o defeito era
invisível com um host por grupo, que é como a produção está hoje.

Por isso a fixture tem DOIS hosts em cada grupo: é a única forma de o laço
mostrar o problema.

⚠️ O terceiro template validado aqui — `config-rsyslog.alloy.j2`, do coletor
intermediário — saiu em 07/09/2026, junto com o próprio coletor: os cinco
equipamentos passaram a enviar syslog direto para a stack, e um `tcpdump` de
40 s no CT não viu um pacote sequer.
"""
import json
import re
import sys
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

RAIZ = Path(__file__).resolve().parents[3]
SWARM = RAIZ / "docker" / "monitoring" / "swarm"

# Faixas de documentação da RFC 5737 e domínios .example — nunca dado real.
GRUPOS = {
    "omv": ["nas-um", "nas-dois"],
    "openwrt": ["ap-um", "ap-dois"],
    "opnsense": ["fw-um"],
    "proxmox": ["hv-um", "hv-dois"],
    "gpu": ["gpu-um"],
    "orca": ["orca-um"],
    "hermes": ["hermes-um"],
    "midia": ["midia-um"],
}
ENDERECOS = {
    "mgr-um": "192.0.2.10", "mgr-dois": "192.0.2.11",
    "nas-um": "192.0.2.20", "nas-dois": "192.0.2.21",
    "ap-um": "192.0.2.30", "ap-dois": "192.0.2.31",
    "fw-um": "192.0.2.1",
    "hv-um": "192.0.2.40", "hv-dois": "192.0.2.41",
    "gpu-um": "192.0.2.50",
    "orca-um": "192.0.2.60",
    "hermes-um": "192.0.2.70",
    "midia-um": "192.0.2.80",
}
# O AP saiu para a VLAN de gerência e o inventário segue no endereço antigo:
# o alvo tem de vir de `openwrt_mgmt_ip` (13/10/2026, alvo `down` por timeout).
GERENCIA_AP = {"ap-um": "192.0.2.130", "ap-dois": "192.0.2.131"}
CONTEXTO = {
    "groups": GRUPOS,
    "hostvars": {h: {"ansible_host": ip} for h, ip in ENDERECOS.items()},
    "prometheus_scrape_interval": "15s",
    "nut_ups_name": "nobreak",
    "loki_retention_period": "720h",
    "loki_chunk_encoding": "gzip",
    # Dois alvos no mesmo módulo e um em outro: prova o agrupamento por módulo.
    "blackbox_alvos": [
        {"nome": "net-a", "grupo": "base", "modulo": "icmp", "alvo": "192.0.2.200"},
        {"nome": "net-b", "grupo": "base", "modulo": "icmp", "alvo": "192.0.2.201"},
        {"nome": "web-a", "grupo": "trabalho", "modulo": "http_2xx", "alvo": "https://www.example.com"},
    ],
    # Dois alvos em `status` e um em `cstate`: prova o agrupamento por módulo.
    "statuspage_alvos": [
        {"nome": "forn-a", "modulo": "status", "alvo": "https://status.example.com/api/v2/status.json"},
        {"nome": "forn-b", "modulo": "status", "alvo": "https://status.example.org/api/v2/status.json"},
        {"nome": "forn-c", "modulo": "cstate", "alvo": "https://cstate.example.com/index.json"},
        {"nome": "forn-a", "modulo": "componentes", "alvo": "https://status.example.com/api/v2/components.json"},
    ],
}

# Em produção a variável vem do group_vars/network, que inclui o firewall:
# ele também a enxerga e NÃO pode ser raspado nela.
for _h in GRUPOS["openwrt"] + GRUPOS["opnsense"]:
    CONTEXTO["hostvars"][_h]["openwrt_mgmt_ip"] = GERENCIA_AP.get(_h, "192.0.2.199")

# Portas e UIs do CT da mídia: lidas do _common/all.yml real (fonte única),
# não copiadas para a fixture.
_COMUM = yaml.safe_load((RAIZ / "IaC/ansible/inventories/_common/all.yml").read_text(encoding="utf-8"))
for _k in ("midia_uis", "midia_porta_cadvisor", "midia_porta_gluetun_saude"):
    CONTEXTO[_k] = _COMUM[_k]

falhas = []


def checar(condicao, mensagem):
    if condicao:
        print(f"  OK {mensagem}")
    else:
        print(f"  FALHOU {mensagem}")
        falhas.append(mensagem)


def render(nome):
    # trim_blocks/lstrip_blocks iguais ao padrão do Ansible para `.j2`.
    env = Environment(
        loader=FileSystemLoader(str(SWARM)),
        undefined=StrictUndefined,
        trim_blocks=True,
        keep_trailing_newline=True,
    )
    # `regex_escape` é filtro do Ansible, não do Jinja puro. Sem registrá-lo
    # aqui o teste falharia por motivo que não existe na execução real.
    env.filters["regex_escape"] = re.escape
    return env.get_template(nome).render(**CONTEXTO)


print("\n== prometheus.yml.j2 ==")
prom_txt = render("prometheus.yml.j2")
try:
    prom = yaml.safe_load(prom_txt)
    checar(True, "YAML válido")
except yaml.YAMLError as exc:  # pragma: no cover - só aparece quando quebra
    prom = None
    checar(False, f"YAML válido ({exc})")

if prom:
    jobs = [j["job_name"] for j in prom["scrape_configs"]]
    checar(len(jobs) == len(set(jobs)), f"job_name sem duplicata: {jobs}")
    checar("nut" in jobs, "job do nobreak presente")
    # Alertas (notificacao-alertas fase 1): regras, intervalo de avaliação e Alertmanager.
    checar(prom["global"].get("evaluation_interval") == "15s", "avaliação das regras a cada 15 s (global.evaluation_interval)")
    _nut = next((j for j in prom["scrape_configs"] if j["job_name"] == "nut"), {})
    checar(_nut.get("scrape_interval") == "10s", f"job nut raspado a cada 10 s (veio {_nut.get('scrape_interval')!r})")
    _rf = prom.get("rule_files")
    checar(_rf == ["/etc/prometheus/alertas/alertas.yml"],
           f"rule_files aponta só para o arquivo de regras, sem glob (veio {_rf!r})")
    # ⚠️ `alertas_test.yml` mora no mesmo diretório e é arquivo de TESTE do promtool, não de
    # regras: um glob o carregaria como regra e o Prometheus recusaria subir.
    _teste = "alertas_test.yml"
    checar(bool(_rf) and not any(any(c in r for c in "*?[") for r in _rf)
           and all(r.rsplit("/", 1)[-1] != _teste for r in _rf),
           "rule_files sem glob: alertas_test.yml não é carregado como regra")
    _am = (prom.get("alerting") or {}).get("alertmanagers") or []
    _am_alvos = [t for a in _am for sc in a.get("static_configs") or [] for t in sc.get("targets") or []]
    checar(_am_alvos == ["tasks.monitoring_alertmanager:9093"],
           f"Prometheus entrega alertas ao Alertmanager do Swarm (veio {_am_alvos!r})")
    alvos = " ".join(
        t for j in prom["scrape_configs"] for t in (j.get("static_configs") or [{"targets": []}])[0]["targets"]
    )
    # Serviço global do Swarm vira alvo por DNS SD: o `tasks.<serviço>` devolve
    # um A por nó e o alvo estático usaria só o primeiro (14/10/2026).
    for job, svc in (("cadvisor", "monitoring_cadvisor"), ("node_exporter", "monitoring_node_exporter")):
        j = next(x for x in prom["scrape_configs"] if x["job_name"] == job)
        estaticos = " ".join(t for sc in j.get("static_configs") or [] for t in sc["targets"])
        checar(f"tasks.{svc}" not in estaticos
               and j.get("dns_sd_configs", [{}])[0].get("names") == [f"tasks.{svc}"]
               and j["dns_sd_configs"][0].get("type") == "A",
               f"{job} do Swarm descoberto por dns_sd_configs (todas as tasks)")
    for host in GRUPOS["omv"] + GRUPOS["proxmox"]:
        checar(ENDERECOS[host] in alvos, f"{host} virou alvo")
    ow_job = next(j for j in prom["scrape_configs"] if j["job_name"] == "openwrt")
    ow_alvos = ow_job["static_configs"][0]["targets"]
    rel = " ".join(r["regex"] for r in ow_job["relabel_configs"])
    for host in GRUPOS["openwrt"]:
        checar(f"{GERENCIA_AP[host]}:9100" in ow_alvos and ENDERECOS[host] not in " ".join(ow_alvos),
               f"{host} é alvo pelo endereço de gerência")
        checar(re.escape(GERENCIA_AP[host]) in rel, f"{host}: relabel do instance casa o endereço de gerência")
    fw_job = next(j for j in prom["scrape_configs"] if j["job_name"] == "opnsense")
    checar(f"{ENDERECOS['fw-um']}:9100" in fw_job["static_configs"][0]["targets"],
           "firewall segue raspado no próprio endereço")
    # ⚠️ A checagem acima ("virou alvo") passava mesmo quando os hipervisores
    # NÃO tinham node_exporter: eles já apareciam pelo job `pve`, que fala com a
    # API do PVE e cobre convidado e storage, não o sistema operacional do host.
    # Esta confere o job certo, na porta certa.
    node_job = next(j for j in prom["scrape_configs"]
                    if j["job_name"] == "node_exporter")
    node_alvos = " ".join(node_job["static_configs"][0]["targets"])
    for host in GRUPOS["omv"] + GRUPOS["proxmox"]:
        checar(f"{ENDERECOS[host]}:9100" in node_alvos,
               f"{host} é alvo do job node_exporter")
    # O seletor do dashboard do NAS filtra por `role`: NAS e hipervisor têm de
    # sair com o papel do próprio grupo, casado pelo endereço de cada um.
    papel = {r["regex"]: r["replacement"] for r in node_job["relabel_configs"]
             if r.get("target_label") == "role"}
    for host in GRUPOS["omv"] + GRUPOS["proxmox"]:
        esperado = "nas" if host in GRUPOS["omv"] else "hipervisor"
        checar(papel.get(f"{re.escape(ENDERECOS[host])}:9100") == esperado,
               f"{host} sai com role={esperado}")
    # hulk (grupo gpu, sob demanda): alvo do mesmo job, com role próprio, sem
    # cair no `nas` (dashboard do NAS) nem no `hipervisor`.
    checar(f"{ENDERECOS['gpu-um']}:9100" in node_alvos, "gpu-um é alvo do job node_exporter")
    checar(papel.get(f"{re.escape(ENDERECOS['gpu-um'])}:9100") == "gpu", "gpu-um sai com role=gpu")
    nome_gpu = {r["regex"]: r["replacement"] for r in node_job["relabel_configs"]
                if r.get("target_label") == "instance"}
    checar(nome_gpu.get(f"{re.escape(ENDERECOS['gpu-um'])}:9100") == "GPU-UM", "gpu-um sai com instance em maiúsculas (HULK no real)")
    # CT do Orca (grupo orca): mesmo job, role próprio e instance em maiúsculas.
    checar(f"{ENDERECOS['orca-um']}:9100" in node_alvos, "orca-um é alvo do job node_exporter")
    checar(papel.get(f"{re.escape(ENDERECOS['orca-um'])}:9100") == "orca", "orca-um sai com role=orca")
    checar(nome_gpu.get(f"{re.escape(ENDERECOS['orca-um'])}:9100") == "ORCA-UM", "orca-um sai com instance em maiúsculas (hostname real)")
    # CT do Hermes (grupo hermes): idem.
    checar(f"{ENDERECOS['hermes-um']}:9100" in node_alvos, "hermes-um é alvo do job node_exporter")
    checar(papel.get(f"{re.escape(ENDERECOS['hermes-um'])}:9100") == "hermes", "hermes-um sai com role=hermes")
    checar(nome_gpu.get(f"{re.escape(ENDERECOS['hermes-um'])}:9100") == "HERMES-UM", "hermes-um sai com instance em maiúsculas")
    # CT da mídia (grupo midia): idem, mais cAdvisor próprio e sondas das UIs.
    checar(f"{ENDERECOS['midia-um']}:9100" in node_alvos, "midia-um é alvo do job node_exporter")
    checar(papel.get(f"{re.escape(ENDERECOS['midia-um'])}:9100") == "midia", "midia-um sai com role=midia")
    checar(nome_gpu.get(f"{re.escape(ENDERECOS['midia-um'])}:9100") == "MIDIA-UM", "midia-um sai com instance em maiúsculas")
    _cad = next((j for j in prom["scrape_configs"] if j["job_name"] == "cadvisor_midia"), {})
    checar(_cad.get("static_configs", [{}])[0].get("targets") == [f"{ENDERECOS['midia-um']}:{CONTEXTO['midia_porta_cadvisor']}"],
           "cadvisor_midia raspa o IP do CT na porta midia_porta_cadvisor")
    checar(_cad.get("fallback_scrape_protocol") == "PrometheusText1.0.0", "cadvisor_midia declara o fallback_scrape_protocol")
    _bbm = next((j for j in prom["scrape_configs"] if j["job_name"] == "blackbox_midia"), {})
    _mods = set(yaml.safe_load((SWARM / "blackbox.yml").read_text(encoding="utf-8"))["modules"])
    checar(_bbm.get("params", {}).get("module") == ["http_ct"] and "http_ct" in _mods, "blackbox_midia usa o módulo http_ct, que existe no blackbox.yml")
    _sc = {sc["labels"]["nome"]: sc["targets"][0] for sc in _bbm.get("static_configs", [])}
    _esperado = {u["nome"]: f"http://{ENDERECOS['midia-um']}:{u['porta']}{u['saude']}" for u in CONTEXTO["midia_uis"]}
    _esperado["gluetun"] = f"http://{ENDERECOS['midia-um']}:{CONTEXTO['midia_porta_gluetun_saude']}/"
    checar(_sc == _esperado, f"blackbox_midia sonda cada UI de midia_uis e o health do Gluetun ({sorted(set(_sc) ^ set(_esperado))})")
    checar(all(sc["labels"].get("grupo") == "midia" for sc in _bbm.get("static_configs", [])), "sondas da mídia com grupo=midia")
    hulk_dash = json.loads((SWARM / "dashboards" / "hulk.json").read_text(encoding="utf-8"))
    exprs = [t["expr"] for pn in hulk_dash["panels"] for t in pn.get("targets", [])]
    checar(hulk_dash["uid"] == "homelab-hulk" and len(exprs) >= 15, f"dashboard do hulk com uid e painéis ({len(exprs)} queries)")
    checar(all('instance="HULK"' in e for e in exprs), "toda query do dashboard do hulk filtra instance=HULK")
    checar(all("192.168" not in e and "192.0.2" not in e for e in exprs), "dashboard do hulk sem IP nas queries")
    for metrica in ("gpu_temperature_celsius", "gpu_utilization_ratio", "gpu_memory_used_bytes", "gpu_memory_total_bytes",
                    "node_cpu_seconds_total", "node_memory_MemAvailable_bytes", "node_filesystem_avail_bytes"):
        checar(any(metrica in e for e in exprs), f"dashboard do hulk consulta {metrica}")
    nas_dash = (SWARM / "dashboards" / "nas.json").read_text(encoding="utf-8")
    checar('label_values(smartmon_device_active{role=\\"nas\\"}, instance)' in nas_dash
           and "label_values(smartmon_device_active, instance)" not in nas_dash,
           "seletor do dashboard do NAS lista só role=nas")

    # Blackbox: um job por módulo, o exporter como endereço e o alvo real em
    # `?target=`; `instance` é o nome do alvo, não o endereço.
    bb = {j["job_name"]: j for j in prom["scrape_configs"] if j["job_name"].startswith("blackbox_")}
    checar(sorted(bb) == ["blackbox_http_2xx", "blackbox_icmp", "blackbox_midia"], f"um job por módulo do blackbox, mais o da mídia: {sorted(bb)}")
    for job, modulo in (("blackbox_icmp", "icmp"), ("blackbox_http_2xx", "http_2xx")):
        j = bb.get(job, {})
        checar(j.get("metrics_path") == "/probe" and j.get("params", {}).get("module") == [modulo],
               f"{job}: /probe com module={modulo}")
        rel = j.get("relabel_configs", [])
        checar({"source_labels": ["__address__"], "target_label": "__param_target"} in rel
               and {"source_labels": ["nome"], "target_label": "instance"} in rel
               and {"target_label": "__address__", "replacement": "tasks.monitoring_blackbox:9115"} in rel,
               f"{job}: alvo vai em ?target=, instance = nome, raspa o exporter")
    icmp = bb.get("blackbox_icmp", {}).get("static_configs", [])
    checar([(sc["targets"], sc["labels"]) for sc in icmp] == [
        (["192.0.2.200"], {"nome": "net-a", "grupo": "base"}),
        (["192.0.2.201"], {"nome": "net-b", "grupo": "base"}),
    ], "cada alvo do blackbox leva os rótulos nome e grupo")

    # Status pages oficiais: um job por módulo do json_exporter, mesmo molde.
    sp = {j["job_name"]: j for j in prom["scrape_configs"] if j["job_name"].startswith("statuspage_")}
    checar(sorted(sp) == ["statuspage_componentes", "statuspage_cstate", "statuspage_status"], f"um job por módulo do json_exporter: {sorted(sp)}")
    for job, modulo in (("statuspage_status", "status"), ("statuspage_componentes", "componentes"), ("statuspage_cstate", "cstate")):
        j = sp.get(job, {})
        checar(j.get("metrics_path") == "/probe" and j.get("params", {}).get("module") == [modulo],
               f"{job}: /probe com module={modulo}")
        rel = j.get("relabel_configs", [])
        checar({"source_labels": ["__address__"], "target_label": "__param_target"} in rel
               and {"source_labels": ["nome"], "target_label": "instance"} in rel
               and {"target_label": "__address__", "replacement": "tasks.monitoring_json_exporter:7979"} in rel,
               f"{job}: alvo vai em ?target=, instance = nome, raspa o exporter")
    checar([(sc["targets"], sc["labels"]) for sc in sp.get("statuspage_status", {}).get("static_configs", [])] == [
        (["https://status.example.com/api/v2/status.json"], {"nome": "forn-a"}),
        (["https://status.example.org/api/v2/status.json"], {"nome": "forn-b"}),
    ], "cada alvo de status page leva o rótulo nome")
    checar(sp.get("statuspage_status", {}).get("scrape_interval") == "60s", "status pages raspadas a cada 60 s")

    rotulos = re.findall(r"replacement:\s*(\S+)", prom_txt)
    checar(
        all(r.startswith('"') for r in rotulos),
        "todo `replacement:` está entre aspas (hostname não vira booleano)",
    )

print("\n== loki-config.yml.j2 ==")
loki_txt = render("loki-config.yml.j2")
try:
    loki = yaml.safe_load(loki_txt)
    checar(True, "YAML válido")
    checar(loki["limits_config"]["retention_period"] == "720h",
           "retenção vem do inventário, não cravada no arquivo")
    checar(loki["ingester"]["chunk_encoding"] == "gzip",
           "compressão dos chunks declarada")
    checar(loki["schema_config"]["configs"][0]["store"] == "tsdb",
           "schema tsdb preservado")
except yaml.YAMLError as exc:  # pragma: no cover
    checar(False, f"YAML válido ({exc})")

# ----------------------------------------------------------------------
# O compose NÃO é template, mas depende de duas coisas que vivem fora dele:
# as variáveis que o playbook injeta, e os arquivos que o playbook escreve no
# host. As duas já quebraram a stack em produção, cada uma do seu jeito.
#
# ⚠️ Leia a diferença entre as três asserções abaixo, porque elas NÃO são a
# mesma checagem em três formas:
#
#   1. e 2. pegam DESACORDO entre compose e playbook — um lado tem, o outro
#      não. Não pegam os dois lados esquecendo a mesma coisa.
#   3. pega exatamente isso: uma exigência que só a IMAGEM conhece, e que
#      nenhum dos dois arquivos do repositório teria como deduzir sozinho.
#
# A distinção não é acadêmica. Foi (3) que aconteceu: nem o compose nem o
# playbook mencionavam `PVE_USER`, e por isso (1) e (2) ficariam verdes para
# sempre. Escrever só (1) e (2) e declarar o caso coberto seria o defeito que
# o guia chama de "teste verde não é o mesmo que alvo testado".
# ----------------------------------------------------------------------
print("\n== contrato entre compose.yml e o playbook ==")
compose_txt = (SWARM / "compose.yml").read_text(encoding="utf-8")
playbook_txt = (RAIZ / "IaC/ansible/playbooks/03-stack-monitoring.yml").read_text(encoding="utf-8")
comum_txt = (RAIZ / "IaC/ansible/inventories/_common/all.yml").read_text(encoding="utf-8")

# ⚠️ O pareamento é por bloco de `stack_name:`: o playbook já implantou MAIS DE
# UMA stack (`monitoring` e `statping`, este removido em 13/10/2026), cada uma
# com seu compose e seu `stack_env`. Varrer o arquivo inteiro de uma vez
# misturava as duas e acusava desacordo que não existia.
blocos = re.split(r"^\s*stack_name:\s*", playbook_txt, flags=re.M)[1:]
pares = []
for bloco in blocos:
    caminho = re.search(r"^\s*stack_compose_path:\s*\"([^\"]+)\"", bloco, re.M)
    if not caminho:
        continue
    nomes = set(re.findall(r"^\s*-\s+name:\s*\"([A-Z_][A-Z0-9_]*)\"", bloco, re.M))
    pares.append((caminho.group(1), nomes))

checar(len(pares) >= 1, f"blocos de deploy de stack encontrados no playbook ({len(pares)})")
for caminho, fornecidas in pares:
    arq = RAIZ / caminho
    if not arq.is_file():
        checar(False, f"compose referenciado pelo playbook existe ({caminho})")
        continue
    txt = arq.read_text(encoding="utf-8")
    usadas = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)(?::\?[^}]*)?\}", txt))

    # (1) Usada no compose e nunca injetada: a stack sobe com o valor vazio,
    #     sem erro nenhum na subida.
    faltando = usadas - fornecidas
    checar(not faltando, f"{caminho}: toda variável usada é injetada ({len(usadas)} usadas)")
    if faltando:
        print(f"     usadas e não injetadas: {sorted(faltando)}")

    # (2) Injetada e nunca usada: configuração morta. Quem a edita pensa que
    #     mudou algo, e não mudou.
    sobrando = fornecidas - usadas
    checar(not sobrando, f"{caminho}: toda variável injetada é usada ({len(fornecidas)} injetadas)")
    if sobrando:
        print(f"     injetadas e não usadas: {sorted(sobrando)}")

# (3) Exigência da IMAGEM, que nenhum dos dois arquivos revela.
#     `pve_exporter/cli.py` usa a PRESENÇA de `PVE_USER` como interruptor
#     entre configurar por ambiente e ler `/etc/prometheus/pve.yml` — arquivo
#     que esta stack não monta. Sem a variável ele morre com
#     `FileNotFoundError`, mensagem que não menciona credencial nenhuma.
#
#     ⚠️ `config_from_env` aceita DOIS modos e o exportador não avisa qual
#     está em uso: `PVE_PASSWORD`, ou o par `PVE_TOKEN_NAME`/`PVE_TOKEN_VALUE`.
#     Declarar metade de um e metade do outro não dá erro de configuração —
#     dá 401 em toda coleta, com o serviço em `1/1`. Por isso a asserção cobra
#     um modo INTEIRO, e reprova a mistura.
#
#     Hoje o modo é senha, e é temporário: o alvo é token, e a credencial dele
#     não existe em hipervisor nenhum (item 1.2.16 do roadmap). Ao reverter,
#     troque `MODO_PVE` para "token" — a asserção acompanha.
MODO_PVE = "senha"
CAMPOS_PVE = {
    "senha": ("PVE_USER", "PVE_PASSWORD"),
    "token": ("PVE_USER", "PVE_TOKEN_NAME", "PVE_TOKEN_VALUE"),
}
bloco_pve = re.search(r"^  prometheus-pve-exporter:.*?(?=^  \S|\Z)", compose_txt, re.M | re.S)
checar(bloco_pve is not None, "serviço prometheus-pve-exporter presente no compose")
if bloco_pve:
    corpo = bloco_pve.group(0)
    # ⚠️ Casar a CHAVE, não a string solta: os comentários deste bloco citam os
    # nomes das variáveis várias vezes, e um `in` simples ficava verde com a
    # declaração apagada — a asserção era satisfeita pela prosa que a explica.
    def declarada(var):
        return re.search(rf"^\s+{var}:\s", corpo, re.M) is not None

    for var in CAMPOS_PVE[MODO_PVE]:
        checar(declarada(var), f"{var} declarada no exportador (modo {MODO_PVE})")

    outro = "token" if MODO_PVE == "senha" else "senha"
    intrusas = [v for v in CAMPOS_PVE[outro] if v not in CAMPOS_PVE[MODO_PVE] and declarada(v)]
    checar(not intrusas,
           f"nenhuma variável do modo {outro} misturada ao modo {MODO_PVE}")
    if intrusas:
        print(f"     intrusas: {sorted(intrusas)}")

# ----------------------------------------------------------------------
# As portas publicadas pela stack e os ouvintes declarados na configuração do
# Alloy são DOIS arquivos que precisam concordar, e nada os obrigava a isso.
#
# ⚠️ Os três modos de falha são todos silenciosos:
#   - porta publicada sem ouvinte  -> o pacote chega ao host e morre ali;
#   - ouvinte sem porta publicada  -> o processo escuta e ninguém alcança;
#   - dois FORMATOS na mesma porta -> o ouvinte descarta o que não casa, sem
#     erro em ponta nenhuma. Foi por isso que a coleta ficou dividida em duas
#     portas, e é a divisão que este bloco protege.
# ----------------------------------------------------------------------
print("\n== portas da stack x ouvintes do Alloy ==")
alloy_cfg = (SWARM / "config.alloy").read_text(encoding="utf-8")

bloco_alloy = re.search(r"^  alloy:.*?(?=^  \S|\Z)", compose_txt, re.M | re.S)
checar(bloco_alloy is not None, "serviço alloy presente no compose")

publicadas = set()
if bloco_alloy:
    for porta, proto in re.findall(r'-\s+"(\d+):\d+/(tcp|udp)"', bloco_alloy.group(0)):
        publicadas.add((porta, proto))
    # Sintaxe longa (`mode: host`), em fluxo: `{ target: N, published: N, protocol: P, ... }`.
    for porta, proto in re.findall(r"published:\s*(\d+),\s*protocol:\s*(tcp|udp)", bloco_alloy.group(0)):
        publicadas.add((porta, proto))

# Cada `listener { ... }` traz address, protocol e syslog_format.
ouvintes = set()
formato_por_porta = {}
for corpo in re.findall(r"listener\s*\{(.*?)\n  \}", alloy_cfg, re.S):
    end = re.search(r'address\s*=\s*"[^"]*:(\d+)"', corpo)
    proto = re.search(r'protocol\s*=\s*"(\w+)"', corpo)
    fmt = re.search(r'syslog_format\s*=\s*"(\w+)"', corpo)
    if not (end and proto):
        continue
    ouvintes.add((end.group(1), proto.group(1)))
    if fmt:
        formato_por_porta.setdefault(end.group(1), set()).add(fmt.group(1))

checar(bool(publicadas), f"portas publicadas encontradas no compose ({len(publicadas)})")
checar(bool(ouvintes), f"ouvintes encontrados no config.alloy ({len(ouvintes)})")

sem_ouvinte = publicadas - ouvintes
checar(not sem_ouvinte, "toda porta publicada tem ouvinte correspondente")
if sem_ouvinte:
    print(f"     publicadas e sem ouvinte: {sorted(sem_ouvinte)}")

sem_porta = ouvintes - publicadas
checar(not sem_porta, "todo ouvinte tem porta publicada")
if sem_porta:
    print(f"     escutando e não publicadas: {sorted(sem_porta)}")

# ⚠️ O invariante que mais importa: uma porta, um formato.
misturadas = {p: sorted(f) for p, f in formato_por_porta.items() if len(f) > 1}
checar(not misturadas, f"cada porta declara UM formato de syslog só ({len(formato_por_porta)} portas)")
if misturadas:
    print(f"     portas com formato misturado: {misturadas}")

# Todo bind mount de ARQUIVO sob /srv/containers precisa de um `dest`
# correspondente em `monitoring_sidecar_files`. Diretório não entra: é criado
# pela task de mkdir, ou é estado do serviço. Sem isto, um arquivo renomeado no
# repositório deixa o host com o nome velho e o Swarm recusa a tarefa com
# `bind source path does not exist` — foi o que pôs o Grafana em 0/1.
montados = {
    m for m in re.findall(r"-\s+(/srv/containers/[^\s:]+):", compose_txt)
    if Path(m).suffix
}
escritos = set(re.findall(r"^\s*dest:\s*\"?(/srv/containers/[^\s\"]+)\"?", comum_txt, re.M))
# Arquivo com segredo (o server.yml do ntfy leva hash do Vault) é escrito por task
# PRÓPRIA do playbook, com no_log e diff: false, e não pelo laço genérico de sidecars.
escritos |= set(re.findall(r"^\s*dest:\s*\"?(/srv/containers/[^\s\"]+)\"?", playbook_txt, re.M))
orfaos = montados - escritos
checar(not orfaos, f"todo arquivo montado do host é escrito pelo playbook ({len(montados)} arquivos)")
if orfaos:
    print(f"     montados e nunca escritos: {sorted(orfaos)}")

print()
if falhas:
    print(f"  {len(falhas)} FALHA(S)")
    sys.exit(1)
print("  TODOS OS RENDERS DE MONITORAMENTO PASSARAM")
