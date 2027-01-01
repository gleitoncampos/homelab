#!/usr/bin/env python3
"""Gate das regras de alerta de métrica (docker/monitoring/swarm/alertas/).

Duas camadas, como nos outros gates deste repositório:

1. FORMA do alvo real, lida do `alertas.yml` por parse (não por cópia da lógica):
   todo alerta tem `severity` válida (decide o tópico), `summary` e `description`;
   o grupo crítico avalia a cada 15 s; o alerta do nobreak espera 10 s na bateria (`for: 10s`,
   filtra oscilação de rede); `AlvoFora` exclui o hulk (`role="gpu"`, sob demanda) e as status pages
   de terceiros (`statuspage_*`); toda regra tem ao menos um caso em
   `alertas_test.yml`.
2. SEMÂNTICA: `promtool check rules` e `promtool test rules` na imagem do
   Prometheus que o compose fixa (uma fonte, dois consumidores). Pula, avisando, se
   não houver docker (localmente); no CI falha.
3. ALERTMANAGER (`alertmanager.yml.j2`, o serviço no compose e a entrega da senha no
   playbook 03): forma lida por parse; `amtool check-config` e `amtool config routes
   test` na imagem que o compose fixa; e a entrega do arquivo de senha EXECUTADA
   (task extraída do playbook, rodada com `ansible-playbook` contra uma senha
   sintética com `'`, `$`, `\\` e espaço, relida byte a byte). Cada sonda tem
   controle negativo dentro do próprio gate: a rota sabotada tem de reprovar.
4. INIBIÇÃO e CONFERÊNCIA PÓS-DEPLOY: o Alertmanager da imagem fixada sobe com o config e
   recebe alertas pela API (só `AlvoFora` cala o aviso da mesma instância; crítico
   qualquer não; a regra antiga, sabotada, tem de ser detectada); as tasks de assert
   do 03 (serviços alertmanager/ntfy, regras carregadas no Prometheus) rodam contra
   resultados sintéticos e falham com a causa provável (main remoto sem o compose novo).
"""
import os
import re
import shutil
import copy
import json
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import jinja2
import yaml

REPO = Path(__file__).resolve().parents[3]
DIR = REPO / "docker/monitoring/swarm/alertas"
REGRAS = DIR / "alertas.yml"
TESTES = DIR / "alertas_test.yml"
COMPOSE = (REPO / "docker/monitoring/swarm/compose.yml").read_text(encoding="utf-8")
AM_TEMPLATE = REPO / "docker/monitoring/swarm/alertmanager.yml.j2"
PLAYBOOK = REPO / "IaC/ansible/playbooks/03-stack-monitoring.yml"
ALL_YML = REPO / "IaC/ansible/inventories/_common/all.yml"

SEVERIDADES = {"critico", "aviso"}
OBRIGATORIOS = {"Watchdog", "AlvoFora", "NobreakNaBateria", "WanDpingerSemResposta",
                "WanPerdaAlta", "WanTextfileParado", "WanCaiuPrincipal", "WanCaiuBackup", "WanInstavel", "DiscoQuaseCheio", "DiscoEnchendo", "MemoriaAlta",
                "PveStorageQuaseCheio", "PveStorageEnchendo", "PveStorageEnchendoRapido",
                "NoDoSwarmSumiu", "NobreakLB", "NobreakTensaoEntradaCritica", "NobreakTensaoEntradaPrecaria",
                "NobreakPotenciaAlta", "NobreakPotenciaCritica", "NobreakTemperaturaAlta", "NobreakTemperaturaCritica",
                "NobreakTrocarBateria", "NobreakCargaBaixa", "RegraDeLogFalhando",
                "CrowdSecDetectou", "CrowdSecTextfileParado"}

falhas = []


def checar(ok, msg):
    print(f"  {'OK' if ok else 'FALHOU'} {msg}")
    if not ok:
        falhas.append(msg)


for arq in (REGRAS, TESTES, AM_TEMPLATE):
    if not arq.is_file():
        sys.exit(f"✗ {arq.name}: arquivo ausente ({arq.relative_to(REPO)})")

print("Forma das regras:")
grupos = {g["name"]: g for g in yaml.safe_load(REGRAS.read_text(encoding="utf-8"))["groups"]}
checar(set(grupos) == {"alertas-criticos", "alertas-avisos"}, f"grupos alertas-criticos e alertas-avisos ({sorted(grupos)})")
checar(grupos.get("alertas-criticos", {}).get("interval") == "15s", "grupo alertas-criticos avalia a cada 15s")
checar(grupos.get("alertas-avisos", {}).get("interval") == "1m", "grupo alertas-avisos avalia a cada 1m")

regras = {}
for g in grupos.values():
    for r in g["rules"]:
        regras.setdefault(r["alert"], []).append((g["name"], r))
checar(all(len(v) == 1 for v in regras.values()), "nenhum alertname repetido")
checar(OBRIGATORIOS <= set(regras), f"alertas obrigatórios presentes (faltam {sorted(OBRIGATORIOS - set(regras))})")
for nome, [(grupo, r)] in ((n, v) for n, v in regras.items() if len(v) == 1):
    sev = (r.get("labels") or {}).get("severity")
    ann = r.get("annotations") or {}
    checar(sev in SEVERIDADES, f"{nome}: severity válida ({sev})")
    checar(bool(ann.get("summary")) and bool(ann.get("description")), f"{nome}: summary e description")
    if grupo == "alertas-criticos":
        checar(sev == "critico", f"{nome}: no grupo crítico a severity é critico")

if "NobreakNaBateria" in regras:
    _r = regras["NobreakNaBateria"][0][1]
    checar(_r.get("for") == "10s", f"NobreakNaBateria espera 10 s (for={_r.get('for', 'ausente')})")

if "AlvoFora" in regras:
    _e = regras["AlvoFora"][0][1]["expr"]
    checar(re.search(r'role\s*!=\s*"gpu"|role\s*!~\s*"[^"]*gpu[^"]*"', _e) is not None,
           "AlvoFora exclui role=gpu (hulk, sob demanda)")
    checar(re.search(r'job\s*!~\s*"statuspage_[^"]*"', _e) is not None, "AlvoFora exclui os jobs statuspage_*")

# WanDpingerSemResposta: `opnsense_gateway_up` mede "o socket do dpinger respondeu", não
# "a WAN está fora" (vale 1 com 100% de perda). Crítico aqui acordaria por um sinal
# que não prova nada, e o nome antigo prometia o que a métrica não entrega.
checar("WanGatewayDown" not in regras, "o alerta WanGatewayDown (nome que mentia) não existe mais")
if "WanDpingerSemResposta" in regras:
    _g, _r = regras["WanDpingerSemResposta"][0]
    checar((_r.get("labels") or {}).get("severity") == "aviso" and _g == "alertas-avisos",
           f"WanDpingerSemResposta é AVISO, no grupo de avisos (grupo {_g}, severity {(_r.get('labels') or {}).get('severity')})")
    checar("Não prova que a WAN caiu" in _r["annotations"]["description"] and "fora" not in _r["annotations"]["summary"],
           "WanDpingerSemResposta: o texto diz o que a métrica mede (dpinger sem resposta), não 'gateway fora'")

# O "onde" do texto é o nome do nó (instance é IP de overlay nos jobs dns_sd): as três
# regras por nó fazem o join com node_uname_info SEM perder alerta (fallback) e usam
# `nodename` no texto. AlvoFora (alvo caído não tem node_uname_info) e NoDoSwarmSumiu não.
for _nome in ("DiscoQuaseCheio", "DiscoEnchendo", "MemoriaAlta"):
    if _nome in regras:
        _r = regras[_nome][0][1]
        _e = re.sub(r"\s+", " ", _r["expr"])
        checar("group_left (nodename)" in _e and "max by (instance, nodename) (node_uname_info)" in _e,
               f"{_nome}: join com node_uname_info (group_left nodename, uma série por instância)")
        checar("or on (instance)" in _e and "max by (instance) (up)" in _e,
               f"{_nome}: o join tem fallback para instância sem node_uname_info (o alerta não some)")
        _txt = _r["annotations"]["summary"] + _r["annotations"]["description"]
        checar("$labels.nodename" in _txt and "{{ or $labels.nodename $labels.instance }}" in _r["annotations"]["summary"],
               f"{_nome}: o texto usa o nome do nó e cai para instance")
for _nome in ("AlvoFora", "NoDoSwarmSumiu"):
    if _nome in regras:
        checar("node_uname_info" not in regras[_nome][0][1]["expr"], f"{_nome} não depende de node_uname_info")

print("Cobertura dos testes:")
_testado = set()
for t in yaml.safe_load(TESTES.read_text(encoding="utf-8"))["tests"]:
    for a in t.get("alert_rule_test", []):
        _testado.add(a["alertname"])
checar(set(regras) <= _testado, f"todo alerta tem caso em alertas_test.yml (sem teste: {sorted(set(regras) - _testado)})")
checar(_testado <= set(regras), f"todo caso aponta para alerta que existe (órfãos: {sorted(_testado - set(regras))})")

# ---------------------------------------------------------------------------
# Alertmanager: forma do alvo real
# ---------------------------------------------------------------------------
print("Alertmanager (forma):")
AM_SENHA_CONTAINER = "/etc/alertmanager/ntfy-senha"
AM_ROTULOS_EXISTENTES = {"alertname", "instance", "severity"}


def renderizar_am():
    # StrictUndefined: variável que o template pede e o gate não dá é erro, não vazio.
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    return env.from_string(AM_TEMPLATE.read_text(encoding="utf-8")).render()


def matchers(m):
    """`['severity="critico"']` -> {'severity': 'critico'} (só igualdade, o que o template usa)."""
    out = {}
    for item in m or []:
        achou = re.fullmatch(r'\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"([^"]*)"\s*', item)
        out[achou.group(1) if achou else item] = achou.group(2) if achou else None
    return out


def chaves(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from chaves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from chaves(v)


AM_TEXTO = renderizar_am()
AM = yaml.safe_load(AM_TEXTO)
_recv = {r["name"]: r for r in AM.get("receivers", [])}
checar(set(_recv) == {"ntfy-critico", "ntfy-aviso", "nulo"}, f"receptores ntfy-critico, ntfy-aviso e nulo ({sorted(_recv)})")
checar(not (_recv.get("nulo") or {}).get("webhook_configs"), "receptor nulo não notifica ninguém")
for _nome, _topico in (("ntfy-critico", "critico"), ("ntfy-aviso", "aviso")):
    _w = (_recv.get(_nome) or {}).get("webhook_configs") or []
    checar(len(_w) == 1, f"{_nome}: um webhook")
    if len(_w) == 1:
        _url = _w[0].get("url", "")
        checar(re.fullmatch(rf"http://monitoring_ntfy:80/{_topico}\?template=alertmanager(&priority=5)?", _url) is not None,
               f"{_nome}: URL do tópico {_topico} com template=alertmanager ({_url})")
        checar(("priority=5" in _url) == (_topico == "critico"),
               f"{_nome}: priority=5 só no tópico crítico (o template embutido não define prioridade)")
        checar((_w[0].get("http_config") or {}).get("basic_auth") == {"username": "alertmanager", "password_file": AM_SENHA_CONTAINER},
               f"{_nome}: basic_auth alertmanager com password_file (senha fora do config)")
checar("password" not in set(chaves(AM)) and "bearer_token" not in set(chaves(AM)),
       "config sem `password` nem token literal (só password_file)")

_rotas = (AM.get("route") or {}).get("routes") or []
checar((AM.get("route") or {}).get("group_by") == ["alertname", "instance"], "group_by [alertname, instance]")
checar((AM.get("route") or {}).get("receiver") not in (None, "nulo"),
       "receptor padrão NÃO é o nulo (alerta sem severity não some em silêncio)")
checar(bool(_rotas) and matchers(_rotas[0].get("matchers")) == {"alertname": "Watchdog"} and _rotas[0].get("receiver") == "nulo",
       "a PRIMEIRA rota manda alertname=Watchdog para o nulo (vem antes das rotas de severity)")
_por_sev = {matchers(r.get("matchers")).get("severity"): r for r in _rotas[1:]}
checar((_por_sev.get("critico") or {}).get("receiver") == "ntfy-critico" and (_por_sev.get("critico") or {}).get("group_wait") == "5s",
       "rota severity=critico -> ntfy-critico com group_wait 5s")
checar((_por_sev.get("aviso") or {}).get("receiver") == "ntfy-aviso" and (_por_sev.get("aviso") or {}).get("group_wait") == "30s",
       "rota severity=aviso -> ntfy-aviso com group_wait 30s")
_inib = AM.get("inhibit_rules") or []
checar(len(_inib) == 1 and matchers(_inib[0].get("source_matchers")) == {"alertname": "AlvoFora"}
       and matchers(_inib[0].get("target_matchers")) == {"severity": "aviso"} and _inib[0].get("equal") == ["instance"],
       "inibição: só AlvoFora cala os avisos da mesma instância (fonte alertname=AlvoFora, alvo severity=aviso, equal [instance]); "
       "crítico qualquer NÃO cala o aviso")
checar((_por_sev.get("critico") or {}).get("repeat_interval") == "4h" and (_por_sev.get("aviso") or {}).get("repeat_interval") == "12h",
       "repeat_interval 4h no crítico (priority=5 a 1h tocaria 24x por dia) e 12h no aviso")
for _i in AM.get("inhibit_rules", []):
    _usados = set(matchers(_i.get("source_matchers"))) | set(matchers(_i.get("target_matchers"))) | set(_i.get("equal", []))
    checar(_usados <= AM_ROTULOS_EXISTENTES, f"inibição só entre rótulos que existem hoje ({sorted(_usados)})")

# --- serviço no compose ----------------------------------------------------
_svc = yaml.safe_load(COMPOSE)["services"].get("alertmanager") or {}
checar(bool(_svc), "serviço alertmanager no compose")
checar(re.fullmatch(r"ghcr\.io/gleitoncampos/alertmanager:v[0-9]+\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}", _svc.get("image", "")) is not None,
       f"imagem do Alertmanager com tag fixa ({_svc.get('image')})")
checar("ports" not in _svc, "alertmanager sem `ports:` (só a overlay; o Prometheus o alcança por ela)")
checar("container_name" not in _svc, "alertmanager sem container_name (Swarm)")
checar(_svc.get("networks") == ["monitoring"], f"alertmanager só na overlay monitoring ({_svc.get('networks')})")
_dep = _svc.get("deploy") or {}
checar((_dep.get("placement") or {}).get("constraints") == ["node.role == manager"], "alertmanager no manager")
checar(bool(((_dep.get("resources") or {}).get("limits") or {}).get("cpus")) and bool(((_dep.get("resources") or {}).get("limits") or {}).get("memory")),
       "alertmanager com limite de cpu e memória")
checar((_dep.get("restart_policy") or {}).get("condition") == "any", "alertmanager com restart_policy")
_vol = _svc.get("volumes") or []
checar("/srv/containers/alertmanager/data:/alertmanager" in _vol, "volume de dados PERSISTENTE (silêncios e estado de notificação)")
checar("/srv/containers/alertmanager/alertmanager.yml:/etc/alertmanager/alertmanager.yml:ro" in _vol, "config montada somente-leitura")
checar(f"/srv/containers/alertmanager/ntfy-senha:{AM_SENHA_CONTAINER}:ro" in _vol, "senha montada somente-leitura")
checar("--storage.path=/alertmanager" in (_svc.get("command") or []), "command com --storage.path=/alertmanager")
checar("--cluster.listen-address=" in (_svc.get("command") or []), "command desliga o gossip (--cluster.listen-address=): instância única")

# --- inventário: o template entra na lista de sidecars ---------------------
_sidecars = yaml.safe_load(ALL_YML.read_text(encoding="utf-8"))["monitoring_sidecar_files"]
checar(any(e["src"] == "alertmanager.yml.j2" and e["servico"] == "alertmanager"
           and e["dest"] == "/srv/containers/alertmanager/alertmanager.yml" for e in _sidecars),
       "monitoring_sidecar_files renderiza alertmanager.yml.j2 em /srv/containers/alertmanager/alertmanager.yml")

# --- playbook 03: a senha e o diretório de dados ---------------------------
_play = next(p for p in yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8")) if p.get("hosts") == "homelab_managers")
_tasks = _play["tasks"]
_senha = [t for t in _tasks if (t.get("ansible.builtin.copy") or {}).get("dest") == "/srv/containers/alertmanager/ntfy-senha"]
_dados = [t for t in _tasks if (t.get("ansible.builtin.file") or {}).get("path") == "/srv/containers/alertmanager/data"]
checar(len(_senha) == 1, "task dedicada que entrega /srv/containers/alertmanager/ntfy-senha")
checar(len(_dados) == 1, "task que cria /srv/containers/alertmanager/data")
if len(_senha) == 1 and len(_dados) == 1:
    _ts, _td = _senha[0], _dados[0]
    _cs, _cd = _ts["ansible.builtin.copy"], _td["ansible.builtin.file"]
    checar(_ts.get("no_log") is True, "task da senha com no_log: true")
    checar(_ts.get("diff") is False, "task da senha com diff: false")
    checar(str(_cs.get("mode")) == "0400", f"senha com modo 0400 ({_cs.get('mode')})")
    checar(str(_cs.get("content")).strip() == "{{ ntfy_alertmanager_password }}", "conteúdo = só a senha do vault, sem newline")
    checar(str(_cs.get("owner")) == str(_cs.get("group")) == str(_cd.get("owner")) == str(_cd.get("group")) and _cs.get("owner") is not None,
           f"senha e diretório de dados com o mesmo dono (uid:gid {_cs.get('owner')}:{_cs.get('group')})")
    _ordem = [t.get("name", "") for t in _tasks]
    _i_mkdir = next((i for i, t in enumerate(_tasks) if "monitoring_sidecar_files" in str((t.get("ansible.builtin.file") or {}).get("loop", t.get("loop", "")))), None)
    _i_deploy = next(i for i, n in enumerate(_ordem) if n.startswith("Deploy da Stack Monitoring"))
    checar(_i_mkdir is not None and _i_mkdir < _tasks.index(_ts) < _i_deploy and _tasks.index(_td) < _i_deploy,
           "senha e dados entregues DEPOIS do mkdir de /srv/containers/alertmanager e ANTES do deploy")
    _recria = next(t for t in _tasks if t.get("name", "").startswith("Recriar os serviços"))
    checar(_ts.get("register") is not None and f"{_ts.get('register')}.changed" in str(_recria.get("loop", "")),
           "senha trocada recria o serviço (bind mount de arquivo por inode)")
# Conferência PÓS-DEPLOY (o `main` remoto sem o compose novo deixava o play verde e sem
# alerta algum): consulta e assert, DEPOIS do deploy e do recriar, `changed_when: false`.
_nomes = [t.get("name", "") for t in _tasks]


def _tarefa(prefixo):
    return next((t for t in _tasks if t.get("name", "").startswith(prefixo)), None)


_cs_serv = _tarefa("Consultar os serviços de alerta implantados")
_as_serv = _tarefa("Conferir que a stack implantada tem os serviços alertmanager e ntfy")
_cs_reg = _tarefa("Consultar as regras carregadas no Prometheus implantado")
_as_reg = _tarefa("Conferir que o Prometheus implantado carregou as regras de alerta")
checar(all(t is not None for t in (_cs_serv, _as_serv, _cs_reg, _as_reg)),
       "playbook 03: as 4 tasks da conferência pós-deploy (serviços e regras) existem")
if all(t is not None for t in (_cs_serv, _as_serv, _cs_reg, _as_reg)):
    _i = [_tasks.index(t) for t in (_cs_serv, _as_serv, _cs_reg, _as_reg)]
    _i_recria = _nomes.index(_recria["name"])
    _i_exibe = next(i for i, n in enumerate(_nomes) if n.startswith("Exibir status do Monitoramento"))
    checar(_i_deploy < _i_recria < min(_i) and _i == sorted(_i) and max(_i) < _i_exibe,
           "a conferência pós-deploy vem DEPOIS do deploy e do recriar, na ordem consulta -> assert")
    checar(_cs_serv.get("changed_when") is False and _cs_reg.get("changed_when") is False,
           "as consultas da conferência têm changed_when: false")
    checar(_cs_serv.get("retries") and _cs_reg.get("retries") and _cs_serv.get("until") and _cs_reg.get("until"),
           "as consultas esperam (until/retries): o serviço acabou de ser criado ou recriado")
    _am = re.escape(r"monitoring_prometheus\.")
    checar(re.search(_am, str(_cs_reg["ansible.builtin.shell"])) is not None and "/api/v1/rules" in str(_cs_reg["ansible.builtin.shell"]),
           "a consulta das regras roda no container do Prometheus (âncora ^monitoring_prometheus\\.) em /api/v1/rules")
    for _t in (_as_serv, _as_reg):
        _fm = str((_t.get("ansible.builtin.assert") or {}).get("fail_msg", ""))
        checar("`main`" in _fm and "push" in _fm, f"{_t['name'][:50]}...: fail_msg diz a causa provável (main remoto sem o compose novo)")

_req = []
for _pt in _play.get("pre_tasks", []):
    _req += (_pt.get("vars") or {}).get("required_secrets", [])
checar("ntfy_alertmanager_password" in _req, "required_secrets do play 03 inclui ntfy_alertmanager_password")

# ---------------------------------------------------------------------------
# Entrega da senha EXECUTADA: a task extraída do playbook, contra uma senha
# sintética com os caracteres que quebram escape (`'`, `$`, `\`, espaço).
# ---------------------------------------------------------------------------
print("Senha do Alertmanager (execução):")
SENHA_SINTETICA = "p'a$s\\ s"  # p'a$s\ s


def entregar_senha(task_senha, pasta):
    """Roda a task com ansible-playbook num dest temporário; devolve (bytes, modo)."""
    t = copy.deepcopy(task_senha)
    args = t["ansible.builtin.copy"]
    args["dest"] = str(pasta / "ntfy-senha")
    args.pop("owner", None)  # chown para o uid da imagem exige root; dono é afirmado por parse + `id` abaixo
    args.pop("group", None)
    jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": [t]}]
    (pasta / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
    (pasta / "vars.json").write_text(json.dumps({"ntfy_alertmanager_password": SENHA_SINTETICA}), encoding="utf-8")
    env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
               ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-e", f"@{pasta / 'vars.json'}", str(pasta / "jogo.yml")],
                       capture_output=True, text=True, cwd=pasta, env=env)
    alvo = pasta / "ntfy-senha"
    if r.returncode != 0 or not alvo.exists():
        return None, (r.stdout + r.stderr)[-800:]
    return alvo.read_bytes(), stat.S_IMODE(alvo.stat().st_mode)


if shutil.which("ansible-playbook") is None:
    if os.environ.get("CI"):
        sys.exit("✗ ansible-playbook ausente no CI — a entrega da senha não pode ficar sem execução")
    print("  ! ansible-playbook ausente — entrega da senha não executada (localmente; no CI falha)")
elif len(_senha) == 1:
    with tempfile.TemporaryDirectory() as _d:
        _pasta = Path(_d)
        _lido, _modo = entregar_senha(_senha[0], _pasta)
        checar(_lido == SENHA_SINTETICA.encode(), f"senha com `'`, `$`, `\\` e espaço relida byte a byte ({_lido!r})")
        checar(_modo == 0o400, f"arquivo da senha com modo 0400 ({oct(_modo) if isinstance(_modo, int) else _modo})")
    # Controle negativo da sonda: um newline a mais no `content` TEM de ser visto.
    with tempfile.TemporaryDirectory() as _d:
        _ruim = copy.deepcopy(_senha[0])
        _ruim["ansible.builtin.copy"]["content"] = _ruim["ansible.builtin.copy"]["content"] + "\n"
        _lido, _ = entregar_senha(_ruim, Path(_d))
        checar(_lido is not None and _lido != SENHA_SINTETICA.encode(), "controle negativo: newline a mais no content é detectado")

# A conferência pós-deploy EXECUTADA: as tasks de assert extraídas do playbook rodam
# contra resultados sintéticos. Estado bom passa; `groups: []` e serviço ausente FALHAM
# com a causa provável (a falha é barulhenta, não silenciosa).
def conferir(task, variaveis):
    with tempfile.TemporaryDirectory() as d:
        pasta = Path(d)
        jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local",
                 "vars": variaveis, "tasks": [copy.deepcopy(task)]}]
        (pasta / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
        env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
                   ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
        r = subprocess.run(["ansible-playbook", "-i", "localhost,", str(pasta / "jogo.yml")],
                           capture_output=True, text=True, cwd=pasta, env=env)
        return r.returncode, r.stdout + r.stderr


if shutil.which("ansible-playbook") is not None and _as_reg is not None and _as_serv is not None:
    print("Conferência pós-deploy (execução):")
    with tempfile.TemporaryDirectory() as d:
        pasta = Path(d)
        jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local",
                 "tasks": [copy.deepcopy(t) for t in (_cs_serv, _as_serv, _cs_reg, _as_reg)]}]
        for task in jogo[0]["tasks"]:
            if "retries" in task:
                task["retries"] = 1
                task["delay"] = 0
        (pasta / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
        env = dict(os.environ, ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
        r = subprocess.run(["ansible-playbook", "-i", "localhost,", str(pasta / "jogo.yml"), "--check"],
                           capture_output=True, text=True, cwd=pasta, env=env)
        checar(r.returncode == 0 and "skipped=4" in r.stdout,
               "as quatro conferências pós-deploy são puladas no pré-voo --check")
    _ok = json.dumps({"status": "success", "data": {"groups": [{"name": "alertas-criticos"}]}})
    _vazio = json.dumps({"status": "success", "data": {"groups": []}})
    _rc, _ = conferir(_as_reg, {"_regras_prometheus": {"rc": 0, "stdout": _ok}})
    checar(_rc == 0, "Prometheus com grupo de regras passa na conferência")
    _rc, _out = conferir(_as_reg, {"_regras_prometheus": {"rc": 0, "stdout": _vazio}})
    checar(_rc != 0 and "`main` do repositório remoto" in _out, "Prometheus com `groups: []` FALHA, com a causa provável")
    _rc, _ = conferir(_as_serv, {"_servicos_alerta": {"results": [{"rc": 0}, {"rc": 0}]}})
    checar(_rc == 0, "alertmanager e ntfy presentes passam na conferência")
    _rc, _out = conferir(_as_serv, {"_servicos_alerta": {"results": [{"rc": 0}, {"rc": 1}]}})
    checar(_rc != 0 and "`main` do repositório remoto" in _out, "ntfy ausente FALHA, com a causa provável")
    # Controle negativo: sem o assert (task apagada) o estado ruim passaria; a sonda o vê.
    _sem = copy.deepcopy(_as_reg)
    _sem["ansible.builtin.assert"]["that"] = ["true"]
    _rc, _ = conferir(_sem, {"_regras_prometheus": {"rc": 0, "stdout": _vazio}})
    checar(_rc == 0, "controle negativo: assert enfraquecido deixa `groups: []` passar (a sonda distingue)")

if shutil.which("docker") is None:
    if os.environ.get("CI"):
        sys.exit("✗ docker ausente no CI — o gate do promtool não pode ser pulado")
    print("  ! docker ausente — promtool pulado (localmente; no CI falha)")
    if falhas:
        sys.exit(f"\n✗ gates-alertas: {len(falhas)} falha(s)")
    sys.exit(0)

_img = re.search(r"ghcr\.io/gleitoncampos/prometheus:v[0-9.]+@sha256:[0-9a-f]{64}", COMPOSE)
if _img is None:
    sys.exit("✗ não achei a imagem do Prometheus no compose")
IMG = _img.group(0)

print("promtool:")
for etapa, args in (("check rules", ["check", "rules", "/t/alertas.yml"]),
                    ("test rules", ["test", "rules", "/t/alertas_test.yml"])):
    r = subprocess.run(["docker", "run", "--rm", "-v", f"{DIR}:/t:ro", "--entrypoint", "promtool", IMG, *args],
                       capture_output=True, text=True)
    saida = (r.stdout + r.stderr).strip()
    checar(r.returncode == 0 and ("SUCCESS" in saida), f"promtool {etapa} ({'ok' if r.returncode == 0 else saida[-1500:]})")

print("amtool (Alertmanager):")
_img_am = re.search(r"ghcr\.io/gleitoncampos/alertmanager:v[0-9.]+@sha256:[0-9a-f]{64}", COMPOSE)
if _img_am is None:
    sys.exit("✗ não achei a imagem do Alertmanager no compose")
IMG_AM = _img_am.group(0)


def amtool(pasta, *args):
    return subprocess.run(["docker", "run", "--rm", "-v", f"{pasta}:/etc/alertmanager:ro", "--entrypoint", "amtool", IMG_AM, *args],
                          capture_output=True, text=True)


def pasta_com_config(raiz, config_dict_ou_texto):
    """Diretório legível pelo uid da imagem, com o config e uma senha FALSA no caminho que o config cita."""
    raiz = Path(raiz)
    raiz.chmod(0o755)
    texto = config_dict_ou_texto if isinstance(config_dict_ou_texto, str) else yaml.safe_dump(config_dict_ou_texto, sort_keys=False)
    (raiz / "alertmanager.yml").write_text(texto, encoding="utf-8")
    (raiz / "ntfy-senha").write_text("senha-sintetica-do-gate", encoding="utf-8")
    for f in raiz.iterdir():
        f.chmod(0o644)
    return raiz


def receptores(pasta, **rotulos):
    r = amtool(pasta, "config", "routes", "test", "--config.file=/etc/alertmanager/alertmanager.yml",
               *[f"{k}={v}" for k, v in rotulos.items()])
    return r.stdout.split() if r.returncode == 0 else [f"ERRO: {(r.stdout + r.stderr).strip()[-300:]}"]


# O usuário que a imagem roda é MEDIDO, não deduzido, e tem de ser o dono do que o playbook entrega.
_uid = subprocess.run(["docker", "run", "--rm", "--entrypoint", "id", IMG_AM, "-u"], capture_output=True, text=True).stdout.strip()
_gid = subprocess.run(["docker", "run", "--rm", "--entrypoint", "id", IMG_AM, "-g"], capture_output=True, text=True).stdout.strip()
print(f"  . usuário medido na imagem {IMG_AM}: uid={_uid} gid={_gid}")
if len(_senha) == 1 and len(_dados) == 1:
    checar(str(_senha[0]["ansible.builtin.copy"].get("owner")) == _uid and str(_senha[0]["ansible.builtin.copy"].get("group")) == _gid,
           f"dono da senha no playbook = usuário da imagem ({_uid}:{_gid})")
    checar(str(_dados[0]["ansible.builtin.file"].get("owner")) == _uid and str(_dados[0]["ansible.builtin.file"].get("group")) == _gid,
           f"dono do diretório de dados no playbook = usuário da imagem ({_uid}:{_gid})")

with tempfile.TemporaryDirectory() as _d:
    _p = pasta_com_config(_d, AM_TEXTO)
    _r = amtool(_p, "check-config", "/etc/alertmanager/alertmanager.yml")
    checar(_r.returncode == 0 and "SUCCESS" in _r.stdout, f"amtool check-config ({'ok' if _r.returncode == 0 else (_r.stdout + _r.stderr)[-800:]})")
    for _rot, _esperado in (
            (dict(alertname="AlvoFora", severity="critico", instance="192.0.2.10:9100"), ["ntfy-critico"]),
            (dict(severity="critico"), ["ntfy-critico"]),
            (dict(alertname="MemoriaAlta", severity="aviso", instance="192.0.2.10:9100"), ["ntfy-aviso"]),
            (dict(severity="aviso"), ["ntfy-aviso"]),
            (dict(alertname="Watchdog", severity="aviso"), ["nulo"]),
            (dict(alertname="Watchdog"), ["nulo"]),
            (dict(alertname="SemSeveridade"), ["ntfy-aviso"])):
        _got = receptores(_p, **_rot)
        checar(_got == _esperado, f"amtool routes test {_rot} -> {_esperado} (veio {_got})")

# Controles negativos DENTRO do gate: sabotar a rota do Watchdog e ver a sonda reprovar.
_sab_ordem = copy.deepcopy(AM)
_sab_ordem["route"]["routes"] = _sab_ordem["route"]["routes"][1:] + _sab_ordem["route"]["routes"][:1]
_sab_dest = copy.deepcopy(AM)
_sab_dest["route"]["routes"][0]["receiver"] = "ntfy-aviso"
for _nome, _cfg in (("Watchdog depois das rotas de severity", _sab_ordem), ("Watchdog apontando para o celular", _sab_dest)):
    with tempfile.TemporaryDirectory() as _d:
        _got = receptores(pasta_com_config(_d, _cfg), alertname="Watchdog", severity="aviso")
        checar(_got != ["nulo"] and not _got[0].startswith("ERRO"), f"controle negativo: {_nome} é detectado (veio {_got})")

# Inibição EXECUTADA: o Alertmanager da imagem fixada sobe com o config e recebe alertas
# pela API. Só `AlvoFora` pode calar o aviso da mesma instância; um crítico qualquer
# (DiscoQuaseCheio) não. O destino do webhook não resolve fora do Swarm: a falha de
# entrega é irrelevante, o que se lê é o estado `inhibitedBy` dos alertas recebidos.
def inibidos(texto_config, alertas):
    """Sobe o Alertmanager, posta `alertas` e devolve {alertname: inhibitedBy não vazio}."""
    import time
    import urllib.request
    with tempfile.TemporaryDirectory() as d:
        pasta = pasta_com_config(d, texto_config)
        r = subprocess.run(["docker", "run", "-d", "--rm", "-p", "127.0.0.1::9093", "-v", f"{pasta}:/etc/alertmanager:ro",
                            IMG_AM, "--config.file=/etc/alertmanager/alertmanager.yml", "--storage.path=/tmp/am",
                            "--cluster.listen-address="], capture_output=True, text=True)
        cid = r.stdout.strip()
        if r.returncode != 0 or not cid:
            return {"ERRO": (r.stdout + r.stderr)[-300:]}
        try:
            porta = subprocess.run(["docker", "port", cid, "9093/tcp"], capture_output=True, text=True).stdout.split(":")[-1].strip()
            base = f"http://127.0.0.1:{porta}/api/v2/alerts"
            for _ in range(40):
                try:
                    urllib.request.urlopen(base, timeout=2).read()
                    break
                except Exception:
                    time.sleep(0.5)
            req = urllib.request.Request(base, data=json.dumps([{"labels": a} for a in alertas]).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=5).read()
            time.sleep(1)
            got = json.loads(urllib.request.urlopen(base, timeout=5).read())
            return {a["labels"]["alertname"]: bool(a["status"]["inhibitedBy"]) for a in got}
        finally:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True)


_X = "192.0.2.10:9100"
_so_critico = [dict(alertname="DiscoQuaseCheio", severity="critico", instance=_X),
               dict(alertname="DiscoEnchendo", severity="aviso", instance=_X),
               dict(alertname="MemoriaAlta", severity="aviso", instance=_X)]
_alvo_fora = [dict(alertname="AlvoFora", severity="critico", instance=_X),
              dict(alertname="MemoriaAlta", severity="aviso", instance=_X),
              dict(alertname="MemoriaAlta", severity="aviso", instance="192.0.2.99:9100")]
print("Inibição (execução):")
_g1 = inibidos(AM_TEXTO, _so_critico)
checar(_g1 == {"DiscoQuaseCheio": False, "DiscoEnchendo": False, "MemoriaAlta": False},
       f"crítico qualquer (DiscoQuaseCheio) NÃO cala os avisos da mesma instância (veio {_g1})")
_g2 = inibidos(AM_TEXTO, _alvo_fora[:2])
checar(_g2 == {"AlvoFora": False, "MemoriaAlta": True}, f"AlvoFora CALA o aviso da mesma instância (veio {_g2})")
_g3 = inibidos(AM_TEXTO, [_alvo_fora[0], _alvo_fora[2]])
checar(_g3 == {"AlvoFora": False, "MemoriaAlta": False}, f"AlvoFora NÃO cala o aviso de OUTRA instância (veio {_g3})")
# Controle negativo: a regra antiga (fonte severity=critico) TEM de calar o aviso no primeiro caso.
_antiga = copy.deepcopy(AM)
_antiga["inhibit_rules"][0]["source_matchers"] = ['severity="critico"']
_gn = inibidos(yaml.safe_dump(_antiga, sort_keys=False), _so_critico)
checar(_gn.get("DiscoEnchendo") is True, f"controle negativo: a inibição por severity=critico cala o aviso e é detectada (veio {_gn})")

if falhas:
    sys.exit(f"\n✗ gates-alertas: {len(falhas)} falha(s)")
print("\n✓ gates-alertas")
