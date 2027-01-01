#!/usr/bin/env python3
"""Confere as decisões de 13/10/2026 sobre a stack de monitoramento.

- InfluxDB fora: nenhum datasource do Grafana, nenhum dashboard e nada no
  repositório escrevia nele.
- Statping fora: o 03-stack-monitoring não implanta mais a página de status.
- prometheus-pve-exporter fixo no manager: a exceção do firewall que deixa a
  VLAN do homelab chegar à API do Proxmox vale só para o IP do manager.
- Exportador do AP escutando na interface de gerência: a `lan` deixou de
  existir na migração de VLANs, e ele ficou sem escutar porta nenhuma.
"""
import sys
from pathlib import Path

import yaml

ANSIBLE = Path(__file__).resolve().parents[1]
REPO = ANSIBLE.parents[1]
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


compose = yaml.safe_load((REPO / "docker/monitoring/swarm/compose.yml").read_text(encoding="utf-8"))
servicos = compose.get("services") or {}
checar("influxdb" not in servicos, "compose de monitoring sem influxdb")
pve = servicos.get("prometheus-pve-exporter") or {}
restricoes = ((pve.get("deploy") or {}).get("placement") or {}).get("constraints") or []
checar("node.role == manager" in restricoes, "prometheus-pve-exporter fixo no manager")

# `on-failure` deixa a task `Complete` num restart limpo do dockerd e o Swarm
# não a recria (o Traefik ficou 0/1 assim, 13/10/2026).
for nome, sv in servicos.items():
    cond = ((sv.get("deploy") or {}).get("restart_policy") or {}).get("condition", "any")
    checar(cond == "any", f"monitoring/{nome}: restart_policy.condition = any (veio {cond})")

# Alloy em todo nó (plano de 25/12/2026, stack vision): o log dos containers do
# worker só chega ao Loki com um Alloy ali. Portas em mode host: o syslog aponta
# para o IP do manager, e em ingress o Swarm repartiria os pacotes entre os nós.
import re  # noqa: E402

alloy = servicos.get("alloy") or {}
checar((alloy.get("deploy") or {}).get("mode") == "global", "alloy global")
checar("node.role == manager" not in str((alloy.get("deploy") or {}).get("placement", "")),
       "alloy sem constraint de manager")
checar(bool(alloy.get("ports")) and all(isinstance(p, dict) and p.get("mode") == "host" for p in alloy["ports"]),
       "1514/1515 em mode host")
alloy_cfg = (REPO / "docker/monitoring/swarm/config.alloy").read_text(encoding="utf-8")
_drop = re.search(r'loki\.process\s+"docker_logs"\s*\{.*?stage\.drop\s*\{[^}]*expression\s*=\s*"([^"]+)"', alloy_cfg, re.S)
checar(_drop is not None, "loki.process docker_logs tem stage.drop com expression")
if _drop:
    # A expressão é RE2 (Go); as amostras só usam a parte comum com o `re`.
    _expr = re.compile(_drop.group(1).replace("\\\\", "\\"))
    for _linha in ("orca://pair?code=abc123",
                   "Web client URL: http://h:6768/?pair=orca%3A%2F%2Fpair%3Fcode%3Dabc123",
                   "ORCA://PAIR?CODE=abc123", "Pairing code: QX7-KP2", "pairing_code=QX7KP2",
                   "http://h:6768/connect?code=abc123"):
        checar(_expr.search(_linha) is not None, f"stage.drop descarta {_linha!r}")
    for _linha in ("Orca server ready", "GET /health 200", "Bound endpoint: ws://0.0.0.0:6768"):
        checar(_expr.search(_linha) is None, f"stage.drop mantém {_linha!r}")
checar(re.search(r'loki\.source\.docker\s+"docker_logs"\s*\{[^}]*forward_to\s*=\s*\[loki\.process\.docker_logs\.receiver\]',
                 alloy_cfg, re.S) is not None, "log de container passa pelo loki.process")
play03 = (ANSIBLE / "playbooks/03-stack-monitoring.yml").read_text(encoding="utf-8")
checar(re.search(r"hosts:\s*homelab_workers\b", play03) is not None and "config.alloy" in play03,
       "03 entrega config.alloy também nos workers")

boot = (ANSIBLE / "playbooks/01-bootstrap-os.yml").read_text(encoding="utf-8")
checar("influxdb" not in boot, "01-bootstrap-os não cria diretório do influxdb")

mon = (ANSIBLE / "playbooks/03-stack-monitoring.yml").read_text(encoding="utf-8")
checar("statping" not in mon.lower(), "03-stack-monitoring não implanta o Statping")
_dirs03 = next(t for t in yaml.safe_load(mon)[-1]["tasks"]
               if t.get("name") == "Criar os diretórios dos arquivos de configuração dos sidecars")
checar(_dirs03["ansible.builtin.file"].get("mode") == "0750",
       "03 cria as pastas dos sidecars em 0750, o mesmo modo do 01-bootstrap-os (sem vai e volta)")

exp = (ANSIBLE / "playbooks/network/02-openwrt-exporter.yml").read_text(encoding="utf-8")
checar("listen_interface" in exp and "openwrt_mgmt_vlan" in exp,
       "02-openwrt-exporter põe o exportador na interface de gerência")
checar("openwrt_mgmt_ip" in exp, "02-openwrt-exporter acha o AP no endereço de gerência")

# O AP rodou só com --tags rede/wifi: o /etc/config/system novo foi gravado,
# mas o restart do `log` (sem tag) ficou de fora e o logread seguiu mandando
# syslog para o servidor antigo (13/10/2026).
setup = yaml.safe_load((ANSIBLE / "playbooks/network/02-openwrt-setup.yml").read_text(encoding="utf-8"))[0]
ap = setup.get("tasks") or []
grava = [t for t in ap if "/etc/config/system" in str(t.get("ansible.builtin.raw", "")) and "cat <<" in str(t.get("ansible.builtin.raw", ""))]
reinicia = [t for t in ap if "/etc/init.d/log restart" in str(t.get("ansible.builtin.raw", ""))]
checar(len(grava) == 1 and len(reinicia) == 1, "02-openwrt-setup: uma task grava o system e uma reinicia o log")


def tags(t):
    v = t.get("tags") or []
    return {v} if isinstance(v, str) else set(v)


if grava and reinicia:
    tg = tags(grava[0])
    checar(bool(tg) and tg <= tags(reinicia[0]),
           f"o restart do log roda com as tags de quem grava o system ({sorted(tg)})")

# Updates do OpenWrt no dashboard, como o apt_upgrades_pending dos Proxmox
# (14/10/2026): script -> textfile -> painéis. Uma ponta sem a outra é painel
# vazio sem erro nenhum.
import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402

script = ANSIBLE / "templates/network/openwrt_update_metrics.sh.j2"
roda = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
checar(roda.returncode == 0, f"openwrt_update_metrics.sh.j2 passa no `sh -n` {roda.stderr.strip()}")
metricas_script = set(re.findall(r"^(openwrt_[a-z_]+)", script.read_text(encoding="utf-8"), re.M))
pacotes = yaml.safe_load((ANSIBLE / "inventories/prod/group_vars/network/10-defaults.yml")
                         .read_text(encoding="utf-8"))["openwrt_exporter_packages"]
checar("prometheus-node-exporter-lua-textfile" in pacotes, "o coletor textfile está nos pacotes do exportador")
checar("openwrt_update_metrics.sh.j2" in exp and "* * * * /usr/bin/openwrt-update-metrics" in exp,
       "02-openwrt-exporter instala o script e o agenda no cron")
# O exportador só enxerga coletor instalado antes da partida (14/10/2026).
_cura = [t for t in yaml.safe_load(exp)[0]["tasks"]
         if "^openwrt_firmware_update_level" in str(t.get("ansible.builtin.raw", ""))
         and "prometheus-node-exporter-lua restart" in str(t.get("ansible.builtin.raw", ""))]
checar(len(_cura) == 1, "02-openwrt-exporter reinicia o exportador se o /metrics não traz o textfile")
# Redes vizinhas (20/10/2026): script -> textfile -> painel, de hora em hora
# por banda. Scan a cada 15 min dava soluço de 1,5 s nos clientes do 5 GHz.
checar("openwrt_wifi_neighbors.uc.j2" in exp, "02-openwrt-exporter instala o script de redes vizinhas")
_cron_viz = re.findall(r'"(\S+) (\S+) \* \* \* /usr/bin/openwrt-wifi-neighbors (\S+) (\S+)"', exp)
checar(sorted(b for *_, b in _cron_viz) == ["2g", "5g"], f"um cron de redes vizinhas por banda ({_cron_viz})")
checar(all(h == "*" and m.isdigit() and m != "17" for m, h, *_ in _cron_viz),
       "redes vizinhas de hora em hora, fora do minuto do update-metrics")
painel = json.loads((REPO / "docker/monitoring/swarm/dashboards/openwrt.json").read_text(encoding="utf-8"))
exprs = " ".join(t.get("expr", "") for p in painel["panels"] for t in p.get("targets") or [])
usadas = set(re.findall(r"\bopenwrt_[a-z_]+", exprs))
checar({"openwrt_firmware_update_level", "openwrt_packages_upgradable"} <= usadas,
       "dashboard do OpenWrt mostra firmware e pacotes pendentes")
# O exportador lua não tem coletor de filesystem: o painel de disco lia
# node_filesystem_* e ficava sempre vazio (20/10/2026).
checar({"openwrt_filesystem_size_bytes", "openwrt_filesystem_avail_bytes"} <= usadas,
       "dashboard do OpenWrt mede o armazenamento pelo script")
checar("node_filesystem_" not in exprs, "dashboard do OpenWrt não consulta node_filesystem_* (o AP não publica)")

# Curvas por canal dos vizinhos (20/10/2026): plugin Business Charts instalado
# antes da partida e na MESMA versão dos painéis; métrica do painel tem que
# sair do script, senão é painel vazio sem erro.
_graf = (servicos.get("grafana") or {}).get("environment") or {}
_pin = re.fullmatch(r"volkovlabs-echarts-panel@(\d+\.\d+\.\d+)", str(_graf.get("GF_PLUGINS_PREINSTALL_SYNC", "")))
checar(_pin is not None, "Grafana instala o volkovlabs-echarts-panel com versão fixada, antes de subir (_SYNC)")
_ech = [p for p in painel["panels"] if p.get("type") == "volkovlabs-echarts-panel"]
checar(len(_ech) == 2, f"dashboard do OpenWrt tem as curvas das duas bandas ({len(_ech)})")
checar(bool(_pin) and all(p.get("pluginVersion") == _pin.group(1) for p in _ech),
       "painéis ECharts na mesma versão do plugin instalado")
# SSID é escrito por terceiros e o tooltip do ECharts faz innerHTML: nome cru
# num formatter é XSS armazenado no Grafana (Hades, 20/10/2026).
for _p in _ech:
    _js = _p["options"]["getOption"]
    checar("html(nome)" in _js and "${nome}" not in _js,
           f"painel {_p['id']}: SSID só entra no tooltip com escape de HTML")
_viz_script = set(re.findall(r"\b(wifi_neighbors?_[a-z_]+)\b",
                             (ANSIBLE / "templates/network/openwrt_wifi_neighbors.uc.j2").read_text(encoding="utf-8")))
_viz_painel = set(re.findall(r"\b(wifi_neighbors?_[a-z_]+)\b", exprs))
checar(bool(_viz_painel) and _viz_painel <= _viz_script,
       f"toda métrica de vizinhos do dashboard sai do script ({sorted(_viz_painel - _viz_script)})")
checar(usadas <= metricas_script,
       f"toda métrica openwrt_* do dashboard sai do script ({sorted(usadas - metricas_script)})")

# Painel "o que está fora" (blackbox_exporter).
_bb = servicos.get("blackbox") or {}
checar(re.fullmatch(r"ghcr\.io/gleitoncampos/blackbox-exporter:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", _bb.get("image", "")) is not None,
       f"blackbox com tag de versão fixa (veio {_bb.get('image')!r})")
checar(not _bb.get("cap_add") and _bb.get("cap_drop") == ["ALL"], "blackbox sem capability (icmp pelo ping_group_range; NET_RAW não vale para uid não-root)")
checar("node.role == manager" in (((_bb.get("deploy") or {}).get("placement") or {}).get("constraints") or []),
       "blackbox fixo no manager (só ele escapa do DNS forçado)")
_bb_mount = "/srv/containers/blackbox/blackbox.yml:/etc/blackbox/blackbox.yml:ro"
checar(_bb_mount in (_bb.get("volumes") or []), "blackbox monta o arquivo de módulos somente-leitura")
_comum = yaml.safe_load((ANSIBLE / "inventories/_common/all.yml").read_text(encoding="utf-8"))
checar(any(f.get("src") == "blackbox.yml" and f.get("dest") == _bb_mount.split(":")[0]
           for f in _comum.get("monitoring_sidecar_files", [])),
       "blackbox.yml é entregue pelo playbook no caminho que o compose monta")
_modulos = set(yaml.safe_load((REPO / "docker/monitoring/swarm/blackbox.yml").read_text(encoding="utf-8"))["modules"])
_prom = (REPO / "docker/monitoring/swarm/prometheus.yml.j2").read_text(encoding="utf-8")
checar('replacement: "tasks.monitoring_blackbox:9115"' in _prom, "o Prometheus raspa o blackbox pelo serviço do Swarm")
_bb_dash = (REPO / "docker/monitoring/swarm/dashboards/blackbox.json").read_text(encoding="utf-8")
_dash_mod = set(re.findall(r'job=\\"blackbox_([a-z0-9_]+)\\"', _bb_dash))
_dash_nomes = set(re.findall(r'nome=\\"([a-z0-9-]+)\\"', _bb_dash))
_dash_grupos = set(re.findall(r'grupo=\\"([a-z0-9-]+)\\"', _bb_dash))
checar(bool(_dash_mod) and _dash_mod <= _modulos, f"todo job blackbox_* do dashboard é um módulo do blackbox.yml ({sorted(_dash_mod - _modulos)})")

# http_auth sonda API que exige chave: 401 é "no ar", e só 401 — aceitar 404/5xx
# faria API quebrada passar por saudável; sem fail_if_not_ssl, TLS quebrado também.
_http_auth = (yaml.safe_load((REPO / "docker/monitoring/swarm/blackbox.yml").read_text(encoding="utf-8"))["modules"].get("http_auth") or {}).get("http") or {}
checar(_http_auth.get("valid_status_codes") == [401], f"http_auth aceita só 401 (veio {_http_auth.get('valid_status_codes')!r})")
checar(_http_auth.get("fail_if_not_ssl") is True and _http_auth.get("follow_redirects") is False,
       "http_auth exige TLS e não segue redirect")

# Painel cego não pode parecer saudável: exporter/scrape caído tem de aparecer.
checar('min(up{job=~\\"blackbox_.*\\"})' in _bb_dash, "dashboard do blackbox tem o stat da própria sonda (up dos jobs)")
checar("or vector(0)" not in _bb_dash, "dashboard do blackbox não converte sonda parada em 0 verde (or vector(0))")


def _alvos_validos(alvos, origem):
    checar(all({"nome", "grupo", "modulo", "alvo"} <= set(a) for a in alvos), f"{origem}: todo alvo tem nome, grupo, modulo e alvo")
    checar({a.get("modulo") for a in alvos} <= _modulos, f"{origem}: todo módulo existe no blackbox.yml")
    checar({a.get("grupo") for a in alvos} <= _dash_grupos, f"{origem}: todo grupo é um dos do dashboard ({sorted(_dash_grupos)})")
    checar(_dash_nomes <= {a.get("nome") for a in alvos}, f"{origem}: tem os nomes que o dashboard compara ({sorted(_dash_nomes)})")
    # Módulo sem TLS só para serviço do Swarm pela overlay, nunca para host de fora.
    checar(all(re.fullmatch(r"http://[a-z0-9-]+_[a-z0-9_-]+:\d+(/\S*)?", a.get("alvo", ""))
               for a in alvos if a.get("modulo") == "http_interno"),
           f"{origem}: http_interno só com alvo http://<stack>_<serviço>:<porta>")
    nomes = [a.get("nome") for a in alvos]
    checar(len(nomes) == len(set(nomes)), f"{origem}: nome de alvo sem duplicata")


_padrao = _comum.get("blackbox_alvos", [])
_alvos_validos(_padrao, "blackbox_alvos padrão")
# O padrão é público: só RFC 5737 e example.com, nunca alvo real.
checar(all(re.fullmatch(r"(192\.0\.2|198\.51\.100|203\.0\.113)\.\d+(:\d+)?|https://([a-z0-9-]+\.)?example\.com/?", a["alvo"])
           for a in _padrao), "blackbox_alvos padrão só com endereço de documentação")
# As listas reais vivem no arquivo local que o bootstrap não gera (gitignorado);
# quando existe, seguem o mesmo contrato.
_local = ANSIBLE / "inventories/prod/group_vars/all/90-monitoracao.local.yml"
# No 99-local.yml elas venceriam o arquivo acima sem passar por este gate.
_gerado = ANSIBLE / "inventories/prod/group_vars/all/99-local.yml"
if _gerado.exists():
    _chaves = set((yaml.safe_load(_gerado.read_text(encoding="utf-8")) or {}))
    checar(not _chaves & {"blackbox_alvos", "statuspage_alvos"},
           "listas reais fora do 99-local.yml (moram no 90-monitoracao.local.yml)")
if _local.exists():
    _real = (yaml.safe_load(_local.read_text(encoding="utf-8")) or {}).get("blackbox_alvos")
    if _real is not None:
        _alvos_validos(_real, "blackbox_alvos local")

# Painel "o que está fora", fase 2 (json_exporter, status pages oficiais).
_je = servicos.get("json_exporter") or {}
checar(re.fullmatch(r"ghcr\.io/gleitoncampos/json-exporter:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", _je.get("image", "")) is not None,
       f"json_exporter com tag de versão fixa (veio {_je.get('image')!r})")
_je_mount = "/srv/containers/json_exporter/json_exporter.yml:/config.yml:ro"
checar(_je_mount in (_je.get("volumes") or []), "json_exporter monta o arquivo de módulos somente-leitura")
checar(f"--config.file={_je_mount.split(':')[1]}" in (_je.get("command") or []),
       "json_exporter lê o arquivo no mesmo caminho em que o volume o monta (--config.file)")
def _bind_local(v):
    """Sintaxe curta (`/srv/containers/x:/y`) ou longa (`type: bind`, `source: /srv/containers/x`)."""
    origem = v if isinstance(v, str) else (v.get("source") if isinstance(v, dict) else None)
    return isinstance(origem, str) and origem.startswith("/srv/containers/")


# Exceção única: o `alloy` é global, e o `03b` entrega o `config.alloy` nos
# workers (check do Alloy em todo nó, no topo); `alloy/data` vem do `01`.
for _nome, _svc in servicos.items():
    if _nome == "alloy":
        continue
    if any(_bind_local(v) for v in (_svc.get("volumes") or [])):
        checar("node.role == manager" in (((_svc.get("deploy") or {}).get("placement") or {}).get("constraints") or []),
               f"{_nome}: bind em /srv/containers (disco local, entregue só nos managers) exige node.role == manager")
checar(any(f.get("src") == "json_exporter.yml" and f.get("dest") == _je_mount.split(":")[0]
           for f in _comum.get("monitoring_sidecar_files", [])),
       "json_exporter.yml é entregue pelo playbook no caminho que o compose monta")
checar('replacement: "tasks.monitoring_json_exporter:7979"' in _prom, "o Prometheus raspa o json_exporter pelo serviço do Swarm")
_je_cfg = yaml.safe_load((REPO / "docker/monitoring/swarm/json_exporter.yml").read_text(encoding="utf-8"))["modules"]
checar(set(_je_cfg) == {"status", "componentes", "cstate"}, f"módulos do json_exporter.yml ({sorted(_je_cfg)})")
# O json_exporter nomeia a série `<name>_<chave de values>`: derivado das chaves, não cravado.
_je_metricas = {f"{m['name']}_{k}" for mod in _je_cfg.values() for m in mod["metrics"] for k in m["values"]}
_dash_exprs = [t["expr"] for pn in json.loads(_bb_dash)["panels"] for t in pn.get("targets", [])]
_dash_metricas = {m for e in _dash_exprs for m in re.findall(r'(?<!")\b((?:statuspage|cstate)_[A-Za-z0-9_]*[A-Za-z0-9])\b', e)}
checar(bool(_dash_metricas) and _dash_metricas <= _je_metricas,
       f"toda métrica de status page do dashboard sai do json_exporter.yml ({sorted(_dash_metricas - _je_metricas)})")
checar(_je_metricas <= _dash_metricas,
       f"toda métrica do json_exporter.yml é usada pelo dashboard ({sorted(_je_metricas - _dash_metricas)})")
# Valor de rótulo que o dashboard compara tem de existir no enum de quem o publica.
_enum_ind = {"none", "maintenance", "minor", "major", "critical"}
_enum_sum = {"ok", "notice", "disrupted", "down"}
_ind = {v for e in _dash_exprs for v in re.findall(r'indicator="([^"]*)"', e)}
_sum = {v for e in _dash_exprs for v in re.findall(r'summary="([^"]*)"', e)}
checar(_ind == _enum_ind, f"o dashboard trata todo indicator do Statuspage e só eles (faltam {sorted(_enum_ind - _ind)}, sobram {sorted(_ind - _enum_ind)})")
checar(_sum == _enum_sum, f"o dashboard trata todo summary do cState e só eles (faltam {sorted(_enum_sum - _sum)}, sobram {sorted(_sum - _enum_sum)})")
# Mapeamento dos painéis 19 e 20: o 5 (DESCONHECIDO) nunca pode parecer saudável, e "sem dado" tem de estar mapeado.
for _pid in (19, 20):
    _pn = next(p for p in json.loads(_bb_dash)["panels"] if p["id"] == _pid)
    _map = _pn["fieldConfig"]["defaults"]["mappings"]
    _vals = next((m["options"] for m in _map if m["type"] == "value"), {})
    checar(_vals.get("0", {}).get("color") == "green" and _vals.get("0", {}).get("text") == "OK",
           f"painel {_pid}: severidade 0 é OK em verde")
    checar(_vals.get("5", {}).get("color") == "purple" and _vals.get("5", {}).get("text") == "DESCONHECIDO",
           f"painel {_pid}: severidade 5 é DESCONHECIDO em roxo, nunca verde")
    checar(all(_vals.get(str(k), {}).get("color") not in (None, "green") for k in (1, 2, 3, 4, 5)),
           f"painel {_pid}: nenhuma severidade acima de 0 é verde")
    _esp = {"0": ("OK", "green"), "1": ("MANUTENÇÃO / AVISO", "blue"), "2": ("DEGRADADO", "yellow"),
            "3": ("FORA PARCIAL", "orange"), "4": ("FORA", "red"), "5": ("DESCONHECIDO", "purple")}
    checar({k: (v.get("text"), v.get("color")) for k, v in _vals.items()} == _esp,
           f"painel {_pid}: mapeamento 0-5 exato (texto e cor)")
    checar(len(_pn["targets"]) == 2, f"painel {_pid}: exatamente dois alvos ({len(_pn['targets'])})")
    checar(any(m["type"] == "special" and m["options"].get("match") == "null" for m in _map),
           f"painel {_pid}: `sem dado` (null) está mapeado")
    _cores = [st["color"] for st in _pn["fieldConfig"]["defaults"]["thresholds"]["steps"]]
    checar(_cores == ["green", "blue", "yellow", "orange", "red", "purple"],
           f"painel {_pid}: degraus de cor do mais brando ao DESCONHECIDO ({_cores})")
# Linha do tempo com mergeValues e cor por thresholds troca o valor pelo rótulo do degrau
# ("< 1", "2+") e ignora o mapeamento (Grafana, TimelineChart/utils.ts, mergeThresholdValues).
for _pn in json.loads(_bb_dash)["panels"]:
    if _pn.get("type") == "state-timeline" and (_pn.get("options") or {}).get("mergeValues"):
        _modo = ((_pn.get("fieldConfig") or {}).get("defaults") or {}).get("color", {}).get("mode")
        checar(_modo != "thresholds", f"painel {_pn['id']}: linha do tempo com mergeValues não usa cor por thresholds (mostra texto do mapeamento)")
# Instância sem indicador conhecido (HTML 200, formato novo, alvo parado) não pode sumir do painel.
for _job, _met in (("statuspage_status", "statuspage_status_info"), ("statuspage_cstate", "cstate_summary_info")):
    _ex = [e for e in _dash_exprs if _met in e]
    checar(bool(_ex) and all(f'up{{job="{_job}"}}' in e and "* 0 + 5" in e for e in _ex),
           f"dashboard: toda expressão de {_met} tem o termo DESCONHECIDO (up do job)")
checar('min(up{job=~\\"statuspage_.*\\"})' in _bb_dash, "dashboard tem o stat da própria sonda das status pages (up dos jobs)")
_sufixo = {"status": "/api/v2/status.json", "componentes": "/api/v2/components.json", "cstate": "/index.json"}


def _statuspage_validos(alvos, origem):
    checar(len(alvos) >= 1, f"{origem}: tem ao menos um alvo (lista vazia passaria por vacuidade)")
    checar(all({"nome", "modulo", "alvo"} <= set(a) for a in alvos), f"{origem}: todo alvo tem nome, modulo e alvo")
    checar({a.get("modulo") for a in alvos} <= set(_je_cfg), f"{origem}: todo módulo existe no json_exporter.yml")
    pares = [(a.get("modulo"), a.get("nome")) for a in alvos]
    checar(len(pares) == len(set(pares)), f"{origem}: nome de alvo sem duplicata dentro do módulo")
    checar(all(a.get("alvo", "").startswith("https://") and a["alvo"].endswith(_sufixo.get(a.get("modulo"), "\0"))
               for a in alvos),
           f"{origem}: alvo em https e com o caminho do seu módulo (o json_exporter não segue redirect: URL final)")


_sp_padrao = _comum.get("statuspage_alvos", [])
_statuspage_validos(_sp_padrao, "statuspage_alvos padrão")
checar(all(re.match(r"https://([a-z0-9-]+\.)?example\.com/", a["alvo"]) for a in _sp_padrao),
       "statuspage_alvos padrão só com example.com")
if _local.exists():
    _sp_real = (yaml.safe_load(_local.read_text(encoding="utf-8")) or {}).get("statuspage_alvos")
    if _sp_real is not None:
        _statuspage_validos(_sp_real, "statuspage_alvos local")
        # Componente por página só onde cabe: página com centenas de componentes usa `status`.
        checar(len([a for a in _sp_real if a["modulo"] == "componentes"]) <= 8,
               "statuspage_alvos local: poucos alvos no módulo `componentes` (páginas pequenas, sem grupos)")

# Regras de alerta do Prometheus (notificacao-alertas fase 1). O Prometheus lê
# /etc/prometheus/alertas/alertas.yml; o diretório é bind mount do host e quem o
# põe lá é o playbook. Sem a entrega ANTES do deploy, a primeira execução sobe a
# stack com `rule_files` apontando para nada.
_prom_svc = servicos.get("prometheus") or {}
_alertas_mount = "/srv/containers/prometheus/alertas:/etc/prometheus/alertas:ro"
checar(_alertas_mount in (_prom_svc.get("volumes") or []), "prometheus monta o diretório de regras somente-leitura")
_mon_play = next(p for p in yaml.safe_load(mon) if p.get("hosts") == "homelab_managers")
_tarefas = _mon_play["tasks"]


def _idx(nome_parte):
    achadas = [i for i, t in enumerate(_tarefas) if nome_parte in str(t.get("name", ""))]
    return achadas[0] if len(achadas) == 1 else None


_i_dir = _idx("Criar o diretório das regras de alerta")
_i_copia = _idx("Entregar as regras de alerta do Prometheus")
_i_deploy = _idx("Deploy da Stack Monitoring")
_i_recria = _idx("Recriar os serviços cujo arquivo de configuração mudou")
checar(None not in (_i_dir, _i_copia, _i_deploy, _i_recria), "playbook 03 tem as tasks do diretório, da cópia das regras, do deploy e do recriar")
if None not in (_i_dir, _i_copia, _i_deploy, _i_recria):
    checar(_i_dir < _i_copia < _i_deploy < _i_recria,
           f"ordem: criar diretório ({_i_dir}) < copiar regras ({_i_copia}) < deploy ({_i_deploy}) < recriar ({_i_recria})")
    _dir = _tarefas[_i_dir]["ansible.builtin.file"]
    _cp = _tarefas[_i_copia]["ansible.builtin.copy"]
    checar(_dir.get("path") == "/srv/containers/prometheus/alertas" and _dir.get("state") == "directory",
           "a task do diretório cria o caminho que o compose monta")
    checar(_cp.get("dest", "").rstrip("/") == "/srv/containers/prometheus/alertas"
           and _cp.get("src", "").endswith("docker/monitoring/swarm/alertas/")
           and _cp.get("owner") == "root" and str(_cp.get("mode")) == "0644",
           "a cópia entrega alertas/ inteiro (root, 0644) no caminho que o compose monta")
    _reg = _tarefas[_i_copia].get("register")
    checar(bool(_reg), "a cópia das regras é registrada (o recriar depende do `changed` dela)")
    # O recriar: executa a expressão REAL do `loop` contra resultados sintéticos.
    from jinja2 import Environment  # noqa: E402
    _loop = _tarefas[_i_recria]["loop"]
    checar(bool(_reg) and _reg in _loop, "o loop do recriar consome o registro da cópia das regras")

    def _recria(regras_changed, render_changed=False, senha_changed=False, ntfy_changed=False, log_changed=False,
                alloy_worker=None):
        ctx = {"alloy_workers_mudados": [{"changed": True}] if alloy_worker else []} if alloy_worker is not None else {}
        ctx |= {"sidecar_render": {"results": [{"changed": render_changed, "item": {"servico": "prometheus"}}]},
               "sidecar_copia": {"results": [{"changed": False, "item": {"servico": "loki"}}]},
               "senha_alertmanager": {"changed": senha_changed},
               "ntfy_servidor": {"changed": ntfy_changed},
               "regras_alertas_log": {"changed": log_changed},
               _reg: {"changed": regras_changed}}
        expr = _loop.strip().removeprefix("{{").removesuffix("}}")
        return Environment().compile_expression(expr)(**ctx)

    if _reg:
        checar(_recria(True) == ["prometheus"], f"regra mudou: recria prometheus (veio {_recria(True)!r})")
        checar(_recria(False) == [], f"regras iguais: não recria nada (veio {_recria(False)!r})")
        checar(_recria(True, True) == ["prometheus"], "regra e prometheus.yml mudaram juntos: recria prometheus UMA vez")
        checar(_recria(False, False, True) == ["alertmanager"], f"senha do ntfy mudou: recria alertmanager (veio {_recria(False, False, True)!r})")
        checar(_recria(False, False, False, True) == ["ntfy"], f"server.yml do ntfy mudou: recria ntfy (veio {_recria(False, False, False, True)!r})")
        checar(_recria(False, log_changed=True) == ["loki"], f"regra de log mudou: recria loki (veio {_recria(False, log_changed=True)!r})")
        # Worker fora numa rodada recebe o config.alloy na seguinte sem mudança no
        # manager: sem isto o Alloy dele seguiria com o arquivo velho (bind por inode).
        checar(_recria(False, alloy_worker=True) == ["alloy"],
               f"config.alloy mudou só num worker: recria alloy (veio {_recria(False, alloy_worker=True)!r})")
        checar(_recria(False, alloy_worker=False) == [], "config.alloy igual nos workers: não recria nada")

# Executa os includes reais em --check com rede bloqueada. No modo normal,
# substitui só os arquivos incluídos por marcadores locais, sem API nem Docker.
import copy  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402

_portainer_nomes = ("Fazer Login na API do Portainer", "Deploy da Stack Monitoring",
                    "Exibir status do Monitoramento")
_portainer_tasks = [next((t for t in _tarefas if t.get("name", "").startswith(n)), None)
                    for n in _portainer_nomes]
checar(all(_portainer_tasks), "playbook 03 contém login, deploy e status do monitoring")
if all(_portainer_tasks) and shutil.which("ansible-playbook"):
    def _portainer_exec(check, remover_guarda=None, canario=False):
        with tempfile.TemporaryDirectory() as d:
            pasta = Path(d)
            bloqueio = pasta / "rede-bloqueada"
            (pasta / "sitecustomize.py").write_text(
                "import socket, pathlib\n"
                "original = socket.socket.connect\n"
                "def conectar(self, endereco):\n"
                "    if self.family in (socket.AF_INET, socket.AF_INET6):\n"
                f"        pathlib.Path({str(bloqueio)!r}).write_text('bloqueada')\n"
                "        raise OSError('rede bloqueada pelo gate')\n"
                "    return original(self, endereco)\n"
                "socket.socket.connect = conectar\n", encoding="utf-8")
            # Mesmo se uma task command sair de --check, jamais chama o Docker real.
            docker = pasta / "docker"
            docker.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
            docker.chmod(0o755)
            tasks = copy.deepcopy(_portainer_tasks)
            for i, task in enumerate(tasks[:2]):
                if check:
                    task["ansible.builtin.include_tasks"] = str(
                        (ANSIBLE / "playbooks" / task["ansible.builtin.include_tasks"]).resolve())
                else:
                    arquivo = pasta / f"substituto{i}.yml"
                    arquivo.write_text(yaml.safe_dump([{"name": f"MARCADOR_PORTAINER_{i}",
                                                        "ansible.builtin.debug": {"msg": "local"}}]), encoding="utf-8")
                    task["ansible.builtin.include_tasks"] = str(arquivo)
            if remover_guarda is not None:
                tasks[remover_guarda].pop("when", None)
            if canario:
                tasks = [{"name": "Canário de rede", "ansible.builtin.uri": {"url": "http://127.0.0.1:9/"},
                          "check_mode": False}]
            jogo = [{"hosts": "localhost", "connection": "local", "gather_facts": False,
                     "vars": {"portainer_admin_password": "senha-sintetica"}, "tasks": tasks}]  # betterleaks:allow: valor sintético de teste
            play = pasta / "jogo.yml"
            play.write_text(yaml.safe_dump(jogo, allow_unicode=True), encoding="utf-8")
            env = dict(os.environ, ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1",
                       PYTHONPATH=str(pasta), PATH=str(pasta) + os.pathsep + os.environ.get("PATH", ""))
            args = ["ansible-playbook", "-i", "localhost,", str(play)]
            if check:
                args.append("--check")
            r = subprocess.run(args, capture_output=True, text=True, cwd=pasta, env=env)
            return r.returncode, r.stdout + r.stderr, bloqueio.exists()

    def _check_puro(resultado):
        rc, saida, bloqueou = resultado
        return rc == 0 and not bloqueou and "skipped=3" in saida

    _rc_canario, _saida_canario, _bloqueou = _portainer_exec(True, canario=True)
    checar(_rc_canario != 0 and _bloqueou and "rede bloqueada pelo gate" in _saida_canario,
           "guarda bloqueia uma chamada real de ansible.builtin.uri")
    checar(_check_puro(_portainer_exec(True)), "--check pula login, deploy e status de sucesso do Portainer")
    _rc_normal, _saida_normal, _bloqueou_normal = _portainer_exec(False)
    checar(_rc_normal == 0 and not _bloqueou_normal
           and all(f"MARCADOR_PORTAINER_{i}" in _saida_normal for i in range(2))
           and "skipped=0" in _saida_normal,
           "execução normal inclui login, deploy e status do Portainer")
    for _i in range(3):
        checar(not _check_puro(_portainer_exec(True, _i)),
               f"controle negativo: remover guarda {_i + 1} faz a sonda do pré-voo falhar")
elif not shutil.which("ansible-playbook"):
    checar(not os.environ.get("CI"), "ansible-playbook disponível para testar pré-voo (obrigatório no CI)")

# Troca de modo do Alloy (replicated para global): o Swarm recusa com "service
# mode change is not allowed". O 03 remove o Alloy no ar antes do chown dos
# dados (o global não aceita `scale`), e o deploy o recria global. Roda as tasks
# reais com um `docker` falso.
_i_alloy_le = _idx("Listar os serviços no ar")
_i_alloy_rm = _idx("Remover o Alloy antes de trocar o dono dos dados")
checar(None not in (_i_alloy_le, _i_alloy_rm, _i_deploy) and _i_alloy_le < _i_alloy_rm < _i_deploy,
       "03 lista os serviços e remove o Alloy no ar antes do deploy")
if None not in (_i_alloy_le, _i_alloy_rm) and shutil.which("ansible-playbook"):
    def _alloy_exec(no_ar, check=False):
        with tempfile.TemporaryDirectory() as d:
            pasta = Path(d)
            chamadas = pasta / "chamadas"
            docker = pasta / "docker"
            docker.write_text("#!/bin/sh\n"
                              f"echo \"$*\" >> {chamadas}\n"
                              f"[ \"$2\" = ls ] && printf '{''.join(n + chr(92) + 'n' for n in no_ar)}'\n"
                              "exit 0\n", encoding="utf-8")
            docker.chmod(0o755)
            tarefas = copy.deepcopy([_tarefas[_i_alloy_le], _tarefas[_i_alloy_rm]])
            jogo = [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tarefas}]
            play = pasta / "jogo.yml"
            play.write_text(yaml.safe_dump(jogo, allow_unicode=True), encoding="utf-8")
            env = dict(os.environ, ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1",
                       PATH=str(pasta) + os.pathsep + os.environ.get("PATH", ""))
            args = ["ansible-playbook", "-i", "localhost,", str(play)] + (["--check"] if check else [])
            r = subprocess.run(args, capture_output=True, text=True, cwd=pasta, env=env)
            linhas = chamadas.read_text().splitlines() if chamadas.exists() else []
            return r.returncode, [l for l in linhas if l.startswith("service rm")]

    checar(_alloy_exec(["monitoring_grafana", "monitoring_alloy"]) == (0, ["service rm monitoring_alloy"]),
           "Alloy no ar (replicated ou global) é removido")
    checar(_alloy_exec(["monitoring_grafana"]) == (0, []), "Alloy ausente não é removido nem falha")
    checar(_alloy_exec([]) == (0, []), "stack inexistente: nada é removido")
    checar(_alloy_exec(["monitoring_alloy"], check=True) == (0, []), "--check não remove o Alloy")
elif not shutil.which("ansible-playbook"):
    checar(not os.environ.get("CI"), "ansible-playbook disponível para testar a troca de modo do Alloy (obrigatório no CI)")

if falhas:
    sys.exit(f"\n✗ gates-monitoring: {len(falhas)} falha(s)")
print("\n✓ gates-monitoring")
