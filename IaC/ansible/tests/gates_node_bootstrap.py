#!/usr/bin/env python3
"""O 00-node-bootstrap entra como root mesmo com `ansible_user` no inventário.

`remote_user: root` no play PERDE para `ansible_user` de host: em prod o
hosts.ini declara `ansible_user=<system_user>`, a conta que este playbook
existe para criar — `Permission denied` como gleiton (13/10/2026). Só
`vars: ansible_user: root` no play vence a variável de host.
"""
import sys
from pathlib import Path

import yaml

PB = Path(__file__).resolve().parents[1] / "playbooks" / "00-node-bootstrap.yml"
play = yaml.safe_load(PB.read_text(encoding="utf-8"))[0]
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


checar((play.get("vars") or {}).get("ansible_user") == "root", "play declara vars.ansible_user = root")

# O template Debian 13 do CT vem SEM o pacote sudo: /etc/sudoers.d não existe
# e o `visudo` do validate também não (13/10/2026). O pacote tem de entrar
# antes da task que escreve em /etc/sudoers.d.
tarefas = (play.get("pre_tasks") or []) + (play.get("tasks") or [])
nomes = [t.get("name", "") for t in tarefas]
i_sudo = next((i for i, t in enumerate(tarefas)
               if (t.get("ansible.builtin.apt") or {}).get("name") == "sudo"), None)
i_sudoers = next((i for i, n in enumerate(nomes) if "sudoers.d" in n), None)
checar(i_sudo is not None, "o play instala o pacote sudo")
checar(None not in (i_sudo, i_sudoers) and i_sudo < i_sudoers,
       "o sudo é instalado antes de escrever em /etc/sudoers.d")
# 01-bootstrap-os: o dist-upgrade atualiza a libc, o systemd se re-executa e
# reinicia o systemd-networkd do CT — a conexão SSH da task morre e o
# ansible-playbook fica pendurado sem timeout (13/10/2026, 21 min parado com
# o upgrade já concluído nos nós). Assíncrona, cada consulta usa conexão nova.
PB01 = PB.parent / "01-bootstrap-os.yml"
t01 = [t for p in yaml.safe_load(PB01.read_text(encoding="utf-8")) for t in (p.get("tasks") or [])]
up = next((t for t in t01 if (t.get("ansible.builtin.apt") or {}).get("upgrade")), None)
checar(up is not None, "01-bootstrap-os tem a task de upgrade")
if up is not None:
    checar(int(up.get("async") or 0) > 0 and int(up.get("poll") or 0) > 0,
           "o upgrade do 01-bootstrap-os é assíncrono (async + poll)")

# Repositório do Docker: `arch=` é nome do dpkg (amd64), não do kernel.
# `ansible_architecture` dá `x86_64`, o apt ignora a linha e `docker-ce`
# some (13/10/2026: "No package matching 'docker-ce' is available").
repo = next((t for t in t01 if "ansible.builtin.apt_repository" in t
             and "download.docker.com" in str(t["ansible.builtin.apt_repository"].get("repo"))
             and t["ansible.builtin.apt_repository"].get("state", "present") == "present"), None)
checar(repo is not None, "01-bootstrap-os adiciona o repositório do Docker")
if repo is not None:
    checar("ansible_architecture" not in str(repo["ansible.builtin.apt_repository"]["repo"]),
           "o arch= do repositório do Docker não vem de ansible_architecture")

# DOCKER-USER: a faixa de gerência é LISTA (`mgmt_allowed_cidrs`), e os DROP
# entram DEPOIS de todos os RETURN dela — posição fixa 4/5/6 só valia para uma
# faixa; com três, DROP no meio dos RETURN fecharia a porta a quem foi liberado.
regras = (PB.parent.parent / "tasks" / "docker_user_rules.yml").read_text(encoding="utf-8")
checar("mgmt_allowed_cidr " not in regras and "mgmt_allowed_cidr }}" not in regras
       and "mgmt_allowed_cidr is" not in regras,
       "docker_user_rules não usa mais a faixa única `mgmt_allowed_cidr`")
checar("mgmt_allowed_cidrs | length" in regras,
       "a posição dos DROP é calculada pelo tamanho de `mgmt_allowed_cidrs`")

# Persistência do DOCKER-USER pelo UFW, não pelo iptables-persistent: os dois
# pacotes conflitam no Debian, e instalar um removia o outro a cada execução
# (13/10/2026: `Remove: ufw` no history do apt dos nós).
_instala = [t for t in yaml.safe_load(regras)
            if "iptables-persistent" in str((t.get("ansible.builtin.apt") or {}).get("name"))
            and (t.get("ansible.builtin.apt") or {}).get("state", "present") == "present"]
checar(not _instala, "docker_user_rules não instala o iptables-persistent")
checar("/etc/ufw/after.rules" in regras, "docker_user_rules persiste pelo /etc/ufw/after.rules")
tpl = PB.parent.parent / "templates" / "ufw_docker_user.rules.j2"
checar(tpl.exists(), "existe o template do bloco DOCKER-USER do UFW")
if tpl.exists():
    from jinja2 import Environment, StrictUndefined
    bloco = Environment(undefined=StrictUndefined, trim_blocks=True).from_string(
        tpl.read_text(encoding="utf-8")).render(mgmt_allowed_cidrs=["192.0.2.0/24", "198.51.100.0/24"])
    linhas = [l for l in bloco.splitlines() if l.startswith("-A DOCKER-USER")]
    ret = [i for i, l in enumerate(linhas) if l.endswith("-j RETURN")]
    drop = [i for i, l in enumerate(linhas) if l.endswith("-j DROP")]
    checar(bloco.lstrip().startswith("*filter") and bloco.rstrip().endswith("COMMIT"),
           "o bloco é *filter ... COMMIT")
    checar(":DOCKER-USER - [0:0]" in bloco, "o bloco declara a chain DOCKER-USER (reload a reconstrói)")
    checar(len(ret) == 6 and len(drop) == 3, f"6 RETURN e 3 DROP com 2 faixas (veio {len(ret)}/{len(drop)})")
    checar(ret and drop and max(ret) < min(drop), "todo RETURN vem antes de todo DROP")

# 02-bootstrap-cluster: Portainer 2.39+ sem admin só aceita o
# /api/users/admin/init com o X-Setup-Token que ele registra no log
# (`setup_token=`). Sem o cabeçalho o init falhava (13/10/2026).
login = yaml.safe_load((PB.parent.parent / "tasks" / "portainer_login.yml").read_text(encoding="utf-8"))
init = next((t for t in login if "admin/init" in str((t.get("ansible.builtin.uri") or {}).get("url"))), None)
checar(init is not None, "portainer_login tem a task de admin/init")
if init is not None:
    checar("X-Setup-Token" in (init["ansible.builtin.uri"].get("headers") or {}),
           "o admin/init envia o X-Setup-Token")
checar(any("setup_token=" in str(t) for t in login), "o token é lido do log do Portainer (setup_token=)")

# Âncora da traefik_public: overlay só existe no nó que tem container nela.
# O Portainer manda o deploy por `tasks.portainer-agent`, que sorteia entre os
# agentes; caindo no worker, "network traefik_public ... could not be found"
# e HTTP 500 (13/10/2026). Um serviço `global` na rede a mantém em todo nó.
cp = yaml.safe_load((PB.parent.parent.parent.parent / "docker/portainer/swarm/compose.yml").read_text(encoding="utf-8"))
ancoras = [n for n, sv in (cp.get("services") or {}).items()
           if ((sv.get("deploy") or {}).get("mode") == "global")
           and "traefik_public" in (sv.get("networks") or [])]
checar(len(ancoras) == 1, f"a stack do Portainer tem um serviço global na traefik_public (veio {ancoras})")
if ancoras:
    sv = cp["services"][ancoras[0]]
    checar(not sv.get("ports"), "a âncora não publica porta")
    checar(not any(str(l).startswith("traefik.enable=true") for l in (sv.get("deploy") or {}).get("labels") or []),
           "a âncora não é exposta pelo Traefik")

# Serviço de infraestrutura volta SEMPRE: com `on-failure`, um restart limpo do
# dockerd (exit 0) deixa a task `Complete` e o Swarm não a recria — o Traefik
# ficou 0/1 depois do `systemctl restart docker` (13/10/2026).
_raiz_repo = PB.parent.parent.parent.parent
for arq in ("docker/portainer/swarm/compose.yml", "docker/traefik/swarm/compose.yml"):
    for nome, sv in (yaml.safe_load((_raiz_repo / arq).read_text(encoding="utf-8")).get("services") or {}).items():
        cond = ((sv.get("deploy") or {}).get("restart_policy") or {}).get("condition", "any")
        checar(cond == "any", f"{arq.split('/')[1]}/{nome}: restart_policy.condition = any (veio {cond})")

# F5 (monitoring rootless): imagens da fábrica rodam sem root. Dono errado em
# /data não dá erro de deploy, só crash loop; o 03 acerta (recursivo) antes de
# subir e o 01 tem de concordar, senão o rerun dele devolve o dono antigo.
_mon = yaml.safe_load((_raiz_repo / "docker/monitoring/swarm/compose.yml").read_text(encoding="utf-8"))["services"]
for _nome, _sv in _mon.items():
    checar(_sv.get("cap_drop") == ["ALL"], f"monitoring/{_nome}: cap_drop [ALL] (veio {_sv.get('cap_drop')})")
    _add = ["DAC_READ_SEARCH"] if _nome == "cadvisor" else None
    checar(_sv.get("cap_add") == _add, f"monitoring/{_nome}: cap_add = {_add} (veio {_sv.get('cap_add')})")
    checar("security_opt" not in _sv, f"monitoring/{_nome}: sem security_opt (o stack deploy descarta)")
checar((_mon.get("cadvisor") or {}).get("read_only") is True, "monitoring/cadvisor: read_only")
checar((_mon.get("alloy") or {}).get("user") == "473:${DOCKER_GID:?DOCKER_GID ausente}",
       "monitoring/alloy: user = 473:${DOCKER_GID:?DOCKER_GID ausente}")

_t03 = yaml.safe_load((PB.parent / "03-stack-monitoring.yml").read_text(encoding="utf-8"))[1]["tasks"]
_sobe = next(i for i, t in enumerate(_t03) if str(t.get("name", "")).startswith("Deploy da Stack Monitoring"))
_env = {e["name"]: e["value"] for e in _t03[_sobe]["vars"]["stack_env"]}
checar("getent_group['docker'][1]" in str(_env.get("DOCKER_GID")), "03: o stack_env leva o DOCKER_GID do getent")
checar(any((t.get("ansible.builtin.getent") or {}) == {"database": "group", "key": "docker"}
           for t in _t03[:_sobe]), "03: getent do grupo docker antes do deploy")
checar(any("getent_group['docker'][1] | default('') | length > 0"
           in str((t.get("ansible.builtin.assert") or {}).get("that")) for t in _t03[:_sobe]),
       "03: assert de DOCKER_GID não vazio antes do deploy")

_donos = {"prometheus/data": ("65534", "65534"), "grafana/data": ("472", "0"), "loki/data": ("10001", "10001"),
          "alloy/data": ("473", "473"), "alertmanager/data": ("65534", "65534"), "ntfy/data": ("65534", "65534")}
_rec = next((t for t in _t03[:_sobe] if (t.get("ansible.builtin.file") or {}).get("recurse") is True), {})
_achado = {i["path"]: (i["owner"], i["group"]) for i in _rec.get("loop") or []}
checar(_achado == _donos, f"03: dono recursivo dos dados antes do deploy (veio {_achado})")
_f = _rec.get("ansible.builtin.file") or {}
checar((_f.get("path"), _f.get("owner"), _f.get("group")) ==
       ("/srv/containers/{{ item.path }}", "{{ item.owner }}", "{{ item.group }}"),
       "03: a task recursiva usa path, owner e group do item")
_l01 = next((t.get("loop") for t in t01 if str(t.get("name", "")).startswith("Ajustar ownership dos diretórios de dados de monitoring")), [])
_achado = {i["path"]: (i["owner"], i["group"]) for i in _l01 or []}
_esperado = {k: v for k, v in _donos.items() if k.split("/")[0] in ("prometheus", "grafana", "loki", "alloy")}
checar(_achado == _esperado, f"01: mesmos donos do 03 (veio {_achado})")

# Deploy de stack tenta de novo: logo depois de a stack do Portainer mudar, os
# agentes reiniciam e o do worker responde 500 ("unable to redirect request to
# a manager") até o do manager voltar ao cluster (13/10/2026: 4 s de corrida).
pst = yaml.safe_load((PB.parent.parent / "tasks" / "portainer_stack.yml").read_text(encoding="utf-8"))
for rotulo in ("Criar stack nova", "Redeploy da stack existente"):
    t = next((x for x in pst if str(x.get("name", "")).startswith(rotulo)), {})
    checar(int(t.get("retries") or 0) >= 3 and "until" in t,
           f"portainer_stack: '{rotulo}' repete até HTTP 200 (until/retries)")

if falhas:
    sys.exit("\n✗ gates-node-bootstrap")
print("\n✓ gates-node-bootstrap")
