#!/usr/bin/env python3
"""Gate das regras de alerta de LOG do Loki (docker/monitoring/swarm/alertas-log/).

O ruler do Loki avalia LogQL sobre o syslog e entrega ao Alertmanager da stack
`monitoring`. Um ruler quebrado fica silencioso (foi o estado de produção: `alertmanager_url`
apontava para `localhost`, dentro do próprio container, e não havia arquivo de regra), por isso
o gate tem duas camadas, como os outros deste repositório:

1. FORMA do alvo real, lida por parse (não por cópia da lógica): o bloco `ruler:` do template
   renderizado, o volume das regras no compose, a cópia e o recriar no playbook 03, o job
   `loki` do Prometheus e, em cada regra, `severity` (decide o tópico do ntfy), `summary`,
   `description` e ao menos um caso positivo e um negativo neste gate (o `WatchdogLog`, que
   sempre dispara, só tem o positivo).
2. SEMÂNTICA, na imagem do Loki que o compose fixa (uma fonte, dois consumidores): sobe o
   Loki com a configuração renderizada de verdade (só `evaluation_interval`,
   `alertmanager_url` e o limiar de disco do WAL trocados para o ambiente do gate), empurra linhas de log, e afirma
   "dispara" ou "não dispara" lendo `GET /prometheus/api/v1/alerts` do próprio Loki e o
   Alertmanager da imagem fixada. Só roda com a forma certa. Pula, avisando, sem docker
   (localmente); no CI falha.

Cada sonda tem controle negativo dentro do gate: LogQL inválido tem de ser detectado; o
`alertmanager_url` do defeito de produção (`localhost`) tem de mover a métrica que o
`RegraDeLogFalhando` vigia COM SÓ AS REGRAS REAIS (o `WatchdogLog` é o alerta em voo: sem ele o
erro não sobe, e a regra sabotada sem o watchdog reprova); e a rota do `WatchdogLog` para o
receptor `nulo` é provada com o amtool da imagem fixada, com a rota removida detectada.

`rodar_loki` e `empurrar` são a interface que os casos de cada regra reusam.
"""
import atexit
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import jinja2
import yaml

REPO = Path(__file__).resolve().parents[3]
SWARM = REPO / "docker/monitoring/swarm"
REGRAS_DIR = SWARM / "alertas-log"
LOKI_TEMPLATE = SWARM / "loki-config.yml.j2"
PROM_TEMPLATE = SWARM / "prometheus.yml.j2"
AM_TEMPLATE = SWARM / "alertmanager.yml.j2"
ALERTAS = SWARM / "alertas/alertas.yml"
COMPOSE = (SWARM / "compose.yml").read_text(encoding="utf-8")
PLAYBOOK = REPO / "IaC/ansible/playbooks/03-stack-monitoring.yml"
ALL_YML = REPO / "IaC/ansible/inventories/_common/all.yml"

SEVERIDADES = {"critico", "aviso"}
AM_PRODUCAO = "http://tasks.monitoring_alertmanager:9093"
DESTINO_REGRAS = "/srv/containers/loki/rules/fake/"
VOLUME_REGRAS = "/srv/containers/loki/rules:/etc/loki/rules:ro"
# Espera máxima por uma avaliação do ruler (no gate o intervalo é de 10 s).
ESPERA = 60


# Linhas sintéticas de `filterlog` (CSV; a linha do Loki é só a mensagem), com endereços das
# faixas de documentação (RFC 5737 e RFC 3849). Posição dos campos: 4=iface, 6=action, 7=dir,
# 8=versão do IP. IPv4: 16=proto (nome), 21=dport. IPv6: 12=proto (nome), 18=dport.
def filterlog_v4(iface, acao, proto, dport, sentido="in"):
    return (f"100,,,0123456789abcdef,{iface},match,{acao},{sentido},4,0x0,,64,12345,0,none,6,{proto},60,"
            f"192.0.2.10,198.51.100.5,40000,{dport},0,S,123,,,")


def filterlog_v6(iface, acao, proto, dport, sentido="in"):
    return (f"100,,,0123456789abcdef,{iface},match,{acao},{sentido},6,0x00,0x12345,64,{proto},6,60,"
            f"2001:db8::10,2001:db8::1,40000,{dport},0,S,123,,,")


STREAM_FILTERLOG = {"job": "syslog", "service": "filterlog", "host": "fw-sintetico", "level": "info"}
VLAN_ALERTA = "VlanInternaPortaDeRisco"
WATCHDOG = "WatchdogLog"


# Linhas sintéticas de autenticação (usuários e endereços fictícios, faixa RFC 5737).
def stream_login(host, servico="sshd"):
    return {"job": "syslog", "service": servico, "host": host, "level": "info"}


FALHA = "Failed password for teste from 192.0.2.10 port 40000 ssh2"
FALHA_KBD = "Failed keyboard-interactive/pam for teste from 192.0.2.10 port 40000 ssh2"
ACEITO = "Accepted publickey for usuario from 192.0.2.10 port 40000 ssh2: ED25519 SHA256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
# O bloco que o sshd com PAM escreve por CONEXÃO com senha errada (3 tentativas): 5 linhas, 3 delas
# `Failed password`. É o caso que o filtro por `authentication failure` contava errado.
PAM_UNIX = "pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh ruser= rhost=192.0.2.10  user=teste"
PAM_FALHA = "Failed password for teste from 192.0.2.10 port 40000 ssh2"
PAM_MAIS = "PAM 2 more authentication failures; logname= uid=0 euid=0 tty=ssh ruser= rhost=192.0.2.10  user=teste"
BLOCO_PAM = [PAM_UNIX, PAM_FALHA, PAM_FALHA, PAM_FALHA, PAM_MAIS]
LOGIN_AVISO = "LoginFalhou"
LOGIN_CRITICO = "LoginRajada"

# Casos de cada regra. `stream` são os rótulos do Loki; `esperas` lista
# (alertname, rótulos que o alerta tem de conter, dispara?). Nada de dado real: hosts e
# endereços sintéticos. Cada caso de VLAN usa um par (iface, dport) próprio (o alerta é por
# esse par) e cada caso de login usa um host próprio (o alerta é por host).
CASOS = [
    {"nome": "v4 vtnet0_vlan20 tcp 6667 bloqueado", "stream": STREAM_FILTERLOG,
     "linhas": [filterlog_v4("vtnet0_vlan20", "block", "tcp", 6667)],
     "esperas": [(VLAN_ALERTA, {"iface": "vtnet0_vlan20", "dport": "6667"}, True),
                 (WATCHDOG, {}, True)]},
    {"nome": "v6 vtnet0_vlan30 tcp 445 bloqueado (campo de porta do IPv6)", "stream": STREAM_FILTERLOG,
     "linhas": [filterlog_v6("vtnet0_vlan30", "block", "tcp", 445)],
     "esperas": [(VLAN_ALERTA, {"iface": "vtnet0_vlan30", "dport": "445"}, True)]},
    {"nome": "v4 vtnet0_vlan20 tcp 443 (anti-DoH, porta fora da lista)", "stream": STREAM_FILTERLOG,
     "linhas": [filterlog_v4("vtnet0_vlan20", "block", "tcp", 443)],
     "esperas": [(VLAN_ALERTA, {"iface": "vtnet0_vlan20", "dport": "443"}, False)]},
    {"nome": "v4 igc1 (WAN) tcp 22 bloqueado", "stream": STREAM_FILTERLOG,
     "linhas": [filterlog_v4("igc1", "block", "tcp", 22)],
     "esperas": [(VLAN_ALERTA, {"iface": "igc1"}, False)]},
    {"nome": "v4 vtnet0_vlan30 udp 6667 bloqueado", "stream": STREAM_FILTERLOG,
     "linhas": [filterlog_v4("vtnet0_vlan30", "block", "udp", 6667)],
     "esperas": [(VLAN_ALERTA, {"iface": "vtnet0_vlan30", "dport": "6667"}, False)]},
    {"nome": "v4 vtnet0_vlan40 tcp 22 liberado (pass)", "stream": STREAM_FILTERLOG,
     "linhas": [filterlog_v4("vtnet0_vlan40", "pass", "tcp", 22)],
     "esperas": [(VLAN_ALERTA, {"iface": "vtnet0_vlan40"}, False)]},
    {"nome": "1 Failed password: só aviso", "stream": stream_login("host-um"),
     "linhas": [FALHA],
     "esperas": [(LOGIN_AVISO, {"host": "host-um"}, True), (LOGIN_CRITICO, {"host": "host-um"}, False)]},
    {"nome": "12 Failed password em 5 min: só crítico", "stream": stream_login("host-rajada"),
     "linhas": [FALHA] * 12,
     "esperas": [(LOGIN_CRITICO, {"host": "host-rajada"}, True), (LOGIN_AVISO, {"host": "host-rajada"}, False)]},
    {"nome": "50 Accepted publickey: nenhum (login aceito não é falha)", "stream": stream_login("host-aceito"),
     "linhas": [ACEITO] * 50,
     "esperas": [(LOGIN_AVISO, {"host": "host-aceito"}, False), (LOGIN_CRITICO, {"host": "host-aceito"}, False)]},
    {"nome": "Invalid user em sshd-session: aviso", "stream": stream_login("host-sessao", "sshd-session"),
     "linhas": ["Invalid user teste from 192.0.2.10 port 40000"],
     "esperas": [(LOGIN_AVISO, {"host": "host-sessao"}, True), (LOGIN_CRITICO, {"host": "host-sessao"}, False)]},
    {"nome": "5 tentativas com usuário inexistente (Invalid user + Failed password for invalid user): só aviso",
     "stream": stream_login("host-invalido"),
     "linhas": ["Invalid user teste from 192.0.2.10 port 40000",
                "Failed password for invalid user teste from 192.0.2.10 port 40000 ssh2"] * 5,
     "esperas": [(LOGIN_AVISO, {"host": "host-invalido"}, True), (LOGIN_CRITICO, {"host": "host-invalido"}, False)]},
    {"nome": "2 conexões com o bloco PAM completo (10 linhas, 6 tentativas): só aviso, NÃO crítico",
     "stream": stream_login("host-pam"),
     "linhas": BLOCO_PAM * 2,
     "esperas": [(LOGIN_AVISO, {"host": "host-pam"}, True), (LOGIN_CRITICO, {"host": "host-pam"}, False)]},
    {"nome": "12 linhas `pam_unix authentication failure` sem tentativa de senha: nenhum (frase fora do filtro)",
     "stream": stream_login("host-pamunix"),
     "linhas": [PAM_UNIX] * 12,
     "esperas": [(LOGIN_AVISO, {"host": "host-pamunix"}, False), (LOGIN_CRITICO, {"host": "host-pamunix"}, False)]},
    {"nome": "Failed keyboard-interactive/pam (host com PAM e senha por teclado): aviso",
     "stream": stream_login("host-kbd"),
     "linhas": [FALHA_KBD],
     "esperas": [(LOGIN_AVISO, {"host": "host-kbd"}, True), (LOGIN_CRITICO, {"host": "host-kbd"}, False)]},
]

falhas = []


def checar(ok, msg):
    print(f"  {'OK' if ok else 'FALHOU'} {msg}")
    if not ok:
        falhas.append(msg)


def imagem(padrao, nome):
    achou = re.search(padrao, COMPOSE)
    if achou is None:
        sys.exit(f"✗ não achei a imagem do {nome} no compose")
    return achou.group(0)


# ---------------------------------------------------------------------------
# Forma do alvo real
# ---------------------------------------------------------------------------
for arq in (LOKI_TEMPLATE, PROM_TEMPLATE, AM_TEMPLATE, ALERTAS, PLAYBOOK, ALL_YML):
    if not arq.is_file():
        sys.exit(f"✗ {arq.name}: arquivo ausente ({arq.relative_to(REPO)})")

_all = yaml.safe_load(ALL_YML.read_text(encoding="utf-8"))


def renderizar(template, contexto):
    # StrictUndefined: variável que o template pede e o gate não dá é erro, não vazio.
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, trim_blocks=True, keep_trailing_newline=True)
    # `regex_escape` é filtro do Ansible, não do Jinja puro.
    env.filters["regex_escape"] = re.escape
    return env.from_string(template.read_text(encoding="utf-8")).render(**contexto)


print("Ruler do Loki (forma):")
LOKI = yaml.safe_load(renderizar(LOKI_TEMPLATE, {"loki_retention_period": _all["loki_retention_period"],
                                                 "loki_chunk_encoding": _all["loki_chunk_encoding"]}))
_ruler = LOKI.get("ruler") or {}
checar(_ruler.get("alertmanager_url") == AM_PRODUCAO,
       f"ruler.alertmanager_url é o Alertmanager do Swarm ({_ruler.get('alertmanager_url')})")
checar("localhost" not in str(_ruler.get("alertmanager_url")),
       "ruler.alertmanager_url não é localhost (dentro do container do Loki não há Alertmanager)")
checar(_ruler.get("enable_api") is True, "ruler.enable_api ligado (o gate e a conferência pós-deploy leem as regras por ela)")
checar(_ruler.get("evaluation_interval") == "1m", f"ruler.evaluation_interval 1m ({_ruler.get('evaluation_interval')})")
checar(_ruler.get("rule_path") == "/tmp/loki/rules-temp", f"ruler.rule_path dentro do volume de dados ({_ruler.get('rule_path')})")
checar(_ruler.get("storage") == {"type": "local", "local": {"directory": "/etc/loki/rules"}},
       f"ruler.storage local em /etc/loki/rules ({_ruler.get('storage')})")

print("Compose, playbook 03 e Prometheus (forma):")
_loki_svc = yaml.safe_load(COMPOSE)["services"].get("loki") or {}
checar(VOLUME_REGRAS in (_loki_svc.get("volumes") or []),
       f"o serviço loki monta {VOLUME_REGRAS} (somente-leitura)")

_tasks = next(p for p in yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8")) if p.get("hosts") == "homelab_managers")["tasks"]
_nomes = [t.get("name", "") for t in _tasks]
_cp = [t for t in _tasks if (t.get("ansible.builtin.copy") or {}).get("dest") == DESTINO_REGRAS]
_dir = [t for t in _tasks if (t.get("ansible.builtin.file") or {}).get("path") == DESTINO_REGRAS.rstrip("/")]
_i_deploy = next((i for i, n in enumerate(_nomes) if n.startswith("Deploy da Stack Monitoring")), None)
_i_recria = next((i for i, n in enumerate(_nomes) if n.startswith("Recriar os serviços")), None)
checar(len(_cp) == 1, f"o 03 copia alertas-log/ para {DESTINO_REGRAS}")
checar(len(_dir) == 1, f"o 03 cria o diretório {DESTINO_REGRAS.rstrip('/')}")
if len(_cp) == 1 and len(_dir) == 1 and _i_deploy is not None and _i_recria is not None:
    _c = _cp[0]["ansible.builtin.copy"]
    checar(str(_c.get("src", "")).endswith("docker/monitoring/swarm/alertas-log/"),
           "a cópia entrega o diretório alertas-log/ inteiro")
    checar(_c.get("owner") == "root" and str(_c.get("mode")) == "0644",
           "a cópia entrega como root, 0644 (o uid da imagem do Loki só precisa ler)")
    checar(_tasks.index(_dir[0]) < _tasks.index(_cp[0]) < _i_deploy,
           "diretório criado, regras copiadas e só então o deploy (o compose monta este caminho)")
    _reg = _cp[0].get("register")
    checar(bool(_reg), "a cópia das regras é registrada (o recriar depende do `changed` dela)")
    _loop = str(_tasks[_i_recria].get("loop", ""))
    checar(bool(_reg) and f"{_reg}.changed" in _loop and "'servico': 'loki'" in _loop,
           "o recriar consome o `changed` da cópia e o mapeia para o serviço loki")
    if _reg:
        def _recria(log_mudou):
            ctx = {"sidecar_render": {"results": []}, "sidecar_copia": {"results": []},
                   "regras_alertas": {"changed": False}, "senha_alertmanager": {"changed": False},
                   "ntfy_servidor": {"changed": False}, _reg: {"changed": log_mudou}}
            expr = _loop.strip().removeprefix("{{").removesuffix("}}")
            return jinja2.Environment().compile_expression(expr)(**ctx)
        checar(_recria(True) == ["loki"], f"regra de log mudou: recria só o loki (veio {_recria(True)!r})")
        checar(_recria(False) == [], f"regra de log igual: não recria nada (veio {_recria(False)!r})")

_prom = yaml.safe_load(renderizar(PROM_TEMPLATE, {"groups": {}}))
_job = next((j for j in _prom["scrape_configs"] if j["job_name"] == "loki"), None)
checar(_job is not None, "o Prometheus tem o job loki")
if _job is not None:
    _alvos = [t for sc in _job.get("static_configs", []) for t in sc.get("targets", [])]
    checar(_alvos == ["tasks.monitoring_loki:3100"], f"o job loki raspa tasks.monitoring_loki:3100 (veio {_alvos})")

print("Regras de log (forma):")
regras_log = {}
_grupos = set()
if REGRAS_DIR.is_dir():
    for arq in sorted(REGRAS_DIR.glob("*.yml")):
        for g in yaml.safe_load(arq.read_text(encoding="utf-8"))["groups"]:
            _grupos.add(g["name"])
            checar(g.get("interval") == "1m", f"{arq.name}/{g['name']}: avalia a cada 1m ({g.get('interval')})")
            for r in g.get("rules") or []:
                regras_log.setdefault(r["alert"], []).append(r)
checar(REGRAS_DIR.is_dir() and any(REGRAS_DIR.glob("*.yml")), "alertas-log/ tem ao menos um arquivo de regras")
checar(_grupos == {"seguranca-log"}, f"grupo seguranca-log ({sorted(_grupos)})")
checar(all(len(v) == 1 for v in regras_log.values()), "nenhum alertname repetido")
for nome, [r] in ((n, v) for n, v in regras_log.items() if len(v) == 1):
    sev = (r.get("labels") or {}).get("severity")
    ann = r.get("annotations") or {}
    checar(sev in SEVERIDADES, f"{nome}: severity válida ({sev})")
    checar(bool(ann.get("summary")) and bool(ann.get("description")), f"{nome}: summary e description")
    checar(r.get("for") == "0m", f"{nome}: for 0m (evento de segurança não espera) ({r.get('for')})")
_esperas = [e for c in CASOS for e in c["esperas"]]
for nome in regras_log:
    _tem = {d for (b, _, d) in _esperas if b == nome}
    if nome == WATCHDOG:
        # Sempre dispara: não existe entrada que o apague, então só há caso positivo.
        checar(_tem == {True}, f"{nome}: tem caso que dispara (e nenhum que não dispare: é `vector(1)`)")
    else:
        checar(_tem == {True, False}, f"{nome}: tem caso que dispara e caso que não dispara neste gate")
checar(WATCHDOG in regras_log and regras_log[WATCHDOG][0]["expr"].strip() == "vector(1)",
       f"{WATCHDOG} existe e é `vector(1)` (alerta sempre em voo, para o erro de entrega aparecer)")
_orfaos = {b for (b, _, _) in _esperas} - set(regras_log)
checar(not _orfaos, f"todo caso aponta para regra que existe (órfãos: {sorted(_orfaos)})")

_rdlf = next((r for g in yaml.safe_load(ALERTAS.read_text(encoding="utf-8"))["groups"] for r in g["rules"]
              if r.get("alert") == "RegraDeLogFalhando"), None)
checar(_rdlf is not None, "alertas.yml tem RegraDeLogFalhando (o ruler quebrado não pode ficar silencioso)")
METRICAS_VIGIADAS = set(re.findall(r"\bloki_[a-z0-9_]+", _rdlf["expr"])) if _rdlf else set()

if falhas:
    sys.exit(f"\n✗ gates-alertas-log: {len(falhas)} falha(s) de forma (a semântica só roda com a forma certa)")

# ---------------------------------------------------------------------------
# Semântica: a imagem do Loki que o compose fixa
# ---------------------------------------------------------------------------
if shutil.which("docker") is None:
    if os.environ.get("CI"):
        sys.exit("✗ docker ausente no CI — a semântica do ruler não pode ficar sem execução")
    print("  ! docker ausente — semântica do Loki pulada (localmente; no CI falha)")
    sys.exit(0)

IMG_LOKI = imagem(r"ghcr\.io/gleitoncampos/loki:v?[0-9][0-9.]*@sha256:[0-9a-f]{64}", "Loki")
IMG_AM = imagem(r"ghcr\.io/gleitoncampos/alertmanager:v[0-9.]+@sha256:[0-9a-f]{64}", "Alertmanager")
_containers = []
_redes = []
_raizes = []
_logs = {}


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True)


def limpar():
    for c in _containers:
        docker("rm", "-f", c)
    for r in _redes:
        docker("network", "rm", r)
    for d in _raizes:
        shutil.rmtree(d, ignore_errors=True)
    _containers.clear()
    _redes.clear()
    _raizes.clear()


atexit.register(limpar)


def legivel(pasta):
    """Diretório 0755 e arquivos 0644: o uid da imagem (10001 no Loki, 65534 no Alertmanager) só lê."""
    for p in [Path(pasta), *Path(pasta).rglob("*")]:
        p.chmod(0o755 if p.is_dir() else 0o644)


def raiz():
    d = Path(tempfile.mkdtemp(prefix="gate-loki-"))
    _raizes.append(d)
    return d


def rede():
    if not _redes:
        nome = f"gate-loki-{os.getpid()}"
        r = docker("network", "create", nome)
        if r.returncode != 0:
            sys.exit(f"✗ docker network create: {(r.stdout + r.stderr)[-300:]}")
        _redes.append(nome)
    return _redes[0]


def publicada(cid, interna):
    return docker("port", cid, f"{interna}/tcp").stdout.splitlines()[0].split(":")[-1].strip()


def get(url, timeout=5):
    return urllib.request.urlopen(url, timeout=timeout).read().decode()


def esperar(url, ate=90):
    for _ in range(ate):
        try:
            get(url, timeout=2)
            return True
        except Exception:
            time.sleep(1)
    return False


def rodar_am():
    """Alertmanager da imagem fixada, na rede do gate. Devolve (url pela rede, url publicada)."""
    pasta = raiz()
    (pasta / "alertmanager.yml").write_text(yaml.safe_dump({"route": {"receiver": "nulo"}, "receivers": [{"name": "nulo"}]}),
                                            encoding="utf-8")
    legivel(pasta)
    nome = f"gate-am-{os.getpid()}"
    r = docker("run", "-d", "--rm", "--name", nome, "--network", rede(), "-p", "127.0.0.1::9093",
               "-v", f"{pasta}:/etc/alertmanager:ro", IMG_AM, "--config.file=/etc/alertmanager/alertmanager.yml",
               "--storage.path=/tmp/am", "--cluster.listen-address=")
    if r.returncode != 0:
        sys.exit(f"✗ docker run do Alertmanager: {(r.stdout + r.stderr)[-300:]}")
    _containers.append(nome)
    pub = f"http://127.0.0.1:{publicada(nome, 9093)}"
    if not esperar(f"{pub}/-/ready"):
        sys.exit(f"✗ Alertmanager do gate não ficou pronto: {docker('logs', '--tail', '20', nome).stderr[-600:]}")
    return f"http://{nome}:9093", pub


def rodar_loki(regras, alertmanager=None):
    """Sobe o Loki da imagem do compose com a configuração RENDERIZADA e o diretório de regras `regras`.

    Só três chaves mudam para o ambiente do gate: `ruler.evaluation_interval` (10 s, em vez de
    1 m), `ruler.alertmanager_url` e `ingester.wal.disk_full_threshold` (0, desligado): com o
    padrão (0.9), um disco de host acima de 90% faz o push devolver 500 "Ingester is shutting
    down", e o gate falharia por causa da máquina, não das regras. O `interval` de cada grupo (1m) vence o do ruler, então
    também é reescrito na CÓPIA das regras. `alertmanager=None` aponta para um nome que não
    resolve. Devolve a URL base publicada; o container sai no `limpar`."""
    pasta = raiz()
    cfg = copy.deepcopy(LOKI)
    cfg["ruler"]["evaluation_interval"] = "10s"
    cfg["ruler"]["alertmanager_url"] = alertmanager or "http://am-inexistente:9093"
    cfg.setdefault("ingester", {}).setdefault("wal", {})["disk_full_threshold"] = 0
    (pasta / "loki-config.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    destino = pasta / "rules" / "fake"
    destino.mkdir(parents=True)
    for arq in sorted(Path(regras).glob("*.yml")):
        dados = yaml.safe_load(arq.read_text(encoding="utf-8"))
        for g in dados["groups"]:
            g["interval"] = "10s"
        (destino / arq.name).write_text(yaml.safe_dump(dados, sort_keys=False), encoding="utf-8")
    legivel(pasta)
    nome = f"gate-loki-{os.getpid()}-{len(_containers)}"
    r = docker("run", "-d", "--rm", "--name", nome, "--network", rede(), "-p", "127.0.0.1::3100",
               "-v", f"{pasta / 'loki-config.yml'}:/etc/loki/loki-config.yml:ro",
               "-v", f"{pasta / 'rules'}:/etc/loki/rules:ro", IMG_LOKI, "-config.file=/etc/loki/loki-config.yml")
    if r.returncode != 0:
        sys.exit(f"✗ docker run do Loki: {(r.stdout + r.stderr)[-300:]}")
    _containers.append(nome)
    url = f"http://127.0.0.1:{publicada(nome, 3100)}"
    _logs[url] = nome
    if not esperar(f"{url}/ready", ate=120):
        sys.exit(f"✗ Loki do gate não ficou pronto: {docker('logs', '--tail', '30', nome).stderr[-1200:]}")
    return url


def empurrar(url, stream, linhas):
    """Empurra `linhas` no stream `stream` (rótulos), com timestamps de agora, em ordem crescente."""
    base = time.time_ns() - len(linhas) * 1_000_000
    valores = [[str(base + i * 1_000_000), linha] for i, linha in enumerate(linhas)]
    corpo = json.dumps({"streams": [{"stream": stream, "values": valores}]}).encode()
    req = urllib.request.Request(f"{url}/loki/api/v1/push", data=corpo, headers={"Content-Type": "application/json"},
                                 method="POST")
    urllib.request.urlopen(req, timeout=10).read()


def grupos_carregados(url):
    """Nomes dos grupos que o ruler carregou (`GET /loki/api/v1/rules` devolve YAML; 404 = nenhum)."""
    try:
        dados = yaml.safe_load(get(f"{url}/loki/api/v1/rules")) or {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return set()
        raise
    return {g["name"] for grupos in dados.values() for g in grupos}


def esperar_grupos(url, nomes, ate=ESPERA):
    for _ in range(ate // 2):
        carregados = grupos_carregados(url)
        if nomes <= carregados:
            return carregados
        time.sleep(2)
    return grupos_carregados(url)


def alertas(url):
    dados = json.loads(get(f"{url}/prometheus/api/v1/alerts"))
    return [a for a in dados["data"]["alerts"] if a.get("state") == "firing"]


def contem(alerta, nome, rotulos):
    lab = alerta["labels"]
    return lab.get("alertname") == nome and all(lab.get(k) == v for k, v in rotulos.items())


def metricas(url):
    saida = {}
    for linha in get(f"{url}/metrics", timeout=10).splitlines():
        if not linha or linha.startswith("#"):
            continue
        serie, _, valor = linha.rpartition(" ")
        saida.setdefault(serie.split("{")[0], []).append((serie, float(valor)))
    return saida


def regra_sintetica(pasta):
    """Arquivo de regra do próprio gate: dispara com uma linha no stream {service="gate-entrega"}."""
    (pasta / "gate-entrega.yml").write_text(yaml.safe_dump({"groups": [{"name": "gate-entrega", "interval": "10s", "rules": [{
        "alert": "GateEntrega", "expr": 'sum(count_over_time({service="gate-entrega"} [10m])) > 0', "for": "0m",
        "labels": {"severity": "aviso"}, "annotations": {"summary": "gate", "description": "gate"}}]}]}, sort_keys=False),
        encoding="utf-8")


ENTREGA = {"service": "gate-entrega", "job": "gate"}
print("Loki (execução):")
am_rede, am_pub = rodar_am()

# --- A. regras reais + Alertmanager saudável ------------------------------
_pasta_a = raiz()
for _arq in REGRAS_DIR.glob("*.yml"):
    shutil.copy(_arq, _pasta_a / _arq.name)
regra_sintetica(_pasta_a)
legivel(_pasta_a)
URL_A = rodar_loki(_pasta_a, alertmanager=am_rede)
_carregados = esperar_grupos(URL_A, {"seguranca-log", "gate-entrega"})
checar({"seguranca-log", "gate-entrega"} <= _carregados,
       f"GET /loki/api/v1/rules lista o grupo seguranca-log (carregados: {sorted(_carregados)})")

empurrar(URL_A, ENTREGA, ["gate entrega"])
_entregue = False
_watchdog_chegou = False
for _ in range(ESPERA // 2):
    _no_am = {a["labels"].get("alertname") for a in json.loads(get(f"{am_pub}/api/v2/alerts"))}
    _entregue = "GateEntrega" in _no_am
    _watchdog_chegou = WATCHDOG in _no_am
    if _entregue and _watchdog_chegou:
        break
    time.sleep(2)
checar(_entregue, "o ruler entrega o alerta ao Alertmanager (ruler -> Alertmanager de ponta a ponta)")
checar(_watchdog_chegou, f"{WATCHDOG} (`vector(1)` em LogQL, no Loki real) chega ao Alertmanager sem nenhum log empurrado")
_m_a = metricas(URL_A)

# --- B. controle negativo: o defeito de produção (alertmanager_url = localhost) --
# SÓ as regras reais: nenhum alerta sintético e nenhuma linha empurrada. O único alerta em voo
# é o `WatchdogLog`, e é ele que faz o Alertmanager inalcançável virar erro de entrega. Sem o
# watchdog (regra removida) o contador fica em 0 e este caso reprova.
_pasta_b = raiz()
for _arq in REGRAS_DIR.glob("*.yml"):
    shutil.copy(_arq, _pasta_b / _arq.name)
legivel(_pasta_b)
URL_B = rodar_loki(_pasta_b, alertmanager="http://localhost:9093")
esperar_grupos(URL_B, {"seguranca-log"})
_erros = 0.0
_m_b = {}
for _ in range(ESPERA // 2):
    _m_b = metricas(URL_B)
    _erros = sum(v for _, v in _m_b.get("loki_prometheus_notifications_errors_total", []))
    if _erros > 0:
        break
    time.sleep(2)
checar(_erros > 0, "controle negativo: alertmanager_url=localhost, SÓ com as regras reais (sem alerta de segurança em voo), "
                   f"faz loki_prometheus_notifications_errors_total subir ({_erros:g})")
_erros_a = sum(v for _, v in _m_a.get("loki_prometheus_notifications_errors_total", []))
checar(_erros_a == 0, f"com o Alertmanager saudável o contador de erros de entrega fica em 0 ({_erros_a:g})")

# --- C. controle negativo: LogQL inválido --------------------------------
# O Loki recusa o conjunto de regras com HTTP 400 em `GET /loki/api/v1/rules` (em A, com as
# mesmas regras válidas, a resposta é 200 e lista o grupo): esse contraste é a prova.
_pasta_c = raiz()
for _arq in REGRAS_DIR.glob("*.yml"):
    _d = yaml.safe_load(_arq.read_text(encoding="utf-8"))
    for _g in _d["groups"]:
        _g["rules"] = (_g.get("rules") or []) + [{"alert": "GateLogQLInvalido", "expr": "isto nao e LogQL (", "for": "0m",
                                                  "labels": {"severity": "aviso"},
                                                  "annotations": {"summary": "gate", "description": "gate"}}]
    (_pasta_c / _arq.name).write_text(yaml.safe_dump(_d, sort_keys=False), encoding="utf-8")
legivel(_pasta_c)
URL_C = rodar_loki(_pasta_c)
_c_codigo, _c_carregados = None, set()
for _ in range(20):
    try:
        _c_carregados, _c_codigo = grupos_carregados(URL_C), 200
    except urllib.error.HTTPError as _exc:
        _c_codigo = _exc.code
    if _c_codigo == 400 or "seguranca-log" in _c_carregados:
        break
    time.sleep(2)
checar(_c_codigo == 400 or "seguranca-log" not in _c_carregados,
       f"controle negativo: LogQL inválido é recusado (HTTP {_c_codigo}; grupos carregados {sorted(_c_carregados)})")

# --- D. rota do WatchdogLog no Alertmanager real (amtool da imagem fixada) -----
# O watchdog tem `severity: aviso`: sem a rota por `alertname` ANTES das de severity ele
# chegaria ao celular. A rota removida tem de ser detectada.
_AM_CONFIG = yaml.safe_load(renderizar(AM_TEMPLATE, {}))


def receptor(config, **rotulos):
    pasta = raiz()
    (pasta / "alertmanager.yml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    (pasta / "ntfy-senha").write_text("senha-sintetica-do-gate", encoding="utf-8")
    legivel(pasta)
    r = docker("run", "--rm", "-v", f"{pasta}:/etc/alertmanager:ro", "--entrypoint", "amtool", IMG_AM,
               "config", "routes", "test", "--config.file=/etc/alertmanager/alertmanager.yml",
               *[f"{k}={v}" for k, v in rotulos.items()])
    return r.stdout.strip() if r.returncode == 0 else f"ERRO: {(r.stdout + r.stderr).strip()[-300:]}"


_sem_rota = copy.deepcopy(_AM_CONFIG)
_sem_rota["route"]["routes"] = [r for r in _sem_rota["route"]["routes"]
                                if 'alertname="WatchdogLog"' not in (r.get("matchers") or [])]
_r_real = receptor(_AM_CONFIG, alertname=WATCHDOG, severity="aviso")
_r_sab = receptor(_sem_rota, alertname=WATCHDOG, severity="aviso")
checar(_r_real == "nulo", f"amtool: {WATCHDOG} (severity aviso) vai para o receptor nulo (veio {_r_real})")
checar(_r_sab == "ntfy-aviso", f"controle negativo: sem a rota do {WATCHDOG} ele cairia no celular (veio {_r_sab})")
_r_log = receptor(_AM_CONFIG, alertname=LOGIN_CRITICO, severity="critico")
checar(_r_log == "ntfy-critico", f"amtool: o alerta de log crítico segue para ntfy-critico (veio {_r_log})")

# --- Métricas que o RegraDeLogFalhando vigia: nomes lidos da imagem real ---
_vistas = set(_m_a) | set(_m_b)
checar(bool(METRICAS_VIGIADAS) and METRICAS_VIGIADAS <= _vistas,
       f"as métricas do RegraDeLogFalhando existem em /metrics do Loki {IMG_LOKI.split(':')[1]} "
       f"(faltam {sorted(METRICAS_VIGIADAS - _vistas)}; loki_prometheus_* vistas: {sorted(n for n in _vistas if n.startswith('loki_prometheus'))})")

# --- Casos de cada regra --------------------------------------------------
if CASOS:
    print("Casos das regras (execução):")
    for caso in CASOS:
        empurrar(URL_A, caso["stream"], caso["linhas"])
    positivos = [(b, r) for c in CASOS for (b, r, d) in c["esperas"] if d]
    disparando = []
    for _ in range(ESPERA // 2):
        disparando = alertas(URL_A)
        if all(any(contem(a, b, r) for a in disparando) for b, r in positivos):
            break
        time.sleep(2)
    # Âncora do caso negativo: só vale depois de uma avaliação comprovada DEPOIS do push (os
    # positivos do mesmo lote já dispararam), e mais uma rodada inteira do ruler (10 s).
    time.sleep(12)
    disparando = alertas(URL_A)
    for caso in CASOS:
        for b, r, d in caso["esperas"]:
            achou = any(contem(a, b, r) for a in disparando)
            checar(achou == d, f"{caso['nome']}: {b} {r} {'dispara' if d else 'NÃO dispara'} (disparando: {achou})")

if falhas:
    print(f"\n  Loki A (logs): {docker('logs', '--tail', '15', _logs[URL_A]).stderr[-1500:]}")
    sys.exit(f"\n✗ gates-alertas-log: {len(falhas)} falha(s)")
print("\n✓ gates-alertas-log")
