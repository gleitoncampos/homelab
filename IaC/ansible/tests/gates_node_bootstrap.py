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
        tpl.read_text(encoding="utf-8")).render(mgmt_allowed_cidrs=["192.0.2.0/24", "198.51.100.0/24"],
                                                   vision_vnc_cidrs=["100.64.0.0/10"])
    linhas = [l for l in bloco.splitlines() if l.startswith("-A DOCKER-USER")]
    ret = [i for i, l in enumerate(linhas) if l.endswith("-j RETURN")]
    drop = [i for i, l in enumerate(linhas) if l.endswith("-j DROP")]
    checar(bloco.lstrip().startswith("*filter") and bloco.rstrip().endswith("COMMIT"),
           "o bloco é *filter ... COMMIT")
    checar(":DOCKER-USER - [0:0]" in bloco, "o bloco declara a chain DOCKER-USER (reload a reconstrói)")
    checar(len(ret) == 7 and len(drop) == 4, f"7 RETURN e 4 DROP com 2 faixas e 1 do VNC (veio {len(ret)}/{len(drop)})")
    vnc = [l for l in linhas if "--dport 5900" in l]
    checar(vnc == ['-A DOCKER-USER -s 100.64.0.0/10 -p tcp -m tcp --dport 5900 -m comment --comment "homelab: VNC do Muse 5900/tcp" -j RETURN',
                   '-A DOCKER-USER -p tcp -m tcp --dport 5900 -m comment --comment "homelab: fecha 5900/tcp" -j DROP'],
           "5900/tcp (VNC do Muse): RETURN só de vision_vnc_cidrs, depois DROP")
    checar(ret and drop and max(ret) < min(drop), "todo RETURN vem antes de todo DROP")
checar("_drops | length == 4" in regras and "vision_vnc_cidrs | length" in regras,
       "a conferência da chain conta o DROP e os RETURN do VNC")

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

# Traefik rootless da fábrica: uid 65532 com o GID do grupo docker do nó (o
# socket e o traefik/config são do grupo docker). Sem o DOCKER_GID o Swarm sobe
# com outro grupo e o Traefik perde as rotas em silêncio. O /data do Traefik e o
# do Portainer têm de ser do 65532, senão o rerun do 01 devolve root.
_tr = yaml.safe_load((_raiz_repo / "docker/traefik/swarm/compose.yml").read_text(encoding="utf-8"))
checar(_tr["services"]["traefik"].get("user") == "65532:${DOCKER_GID:?DOCKER_GID ausente}",
       "compose do Traefik: user = 65532:${DOCKER_GID:?DOCKER_GID ausente}")
_t02 = [t for p in yaml.safe_load((PB.parent / "02-bootstrap-cluster.yml").read_text(encoding="utf-8"))
        for t in (p.get("tasks") or [])]
_sobe = next((i for i, t in enumerate(_t02) if str(t.get("name", "")).startswith("Subir a Stack do Traefik")), None)
_env = {e["name"]: e["value"] for e in ((_t02[_sobe].get("vars") or {}).get("stack_env") or [])} if _sobe else {}
checar("getent_group['docker'][1]" in str(_env.get("DOCKER_GID")),
       "02: o stack_env do Traefik leva o DOCKER_GID do getent")
checar(any((t.get("ansible.builtin.getent") or {}) == {"database": "group", "key": "docker"}
           for t in _t02[:_sobe]), "02: getent do grupo docker antes do deploy do Traefik")
checar(any("getent_group['docker'][1] | default('') | length > 0"
           in str((t.get("ansible.builtin.assert") or {}).get("that")) for t in _t02[:_sobe]),
       "02: assert de DOCKER_GID não vazio antes do deploy do Traefik")

for caminho, modo in (("traefik/data", "0700"), ("traefik/data/acme.json", "0600"), ("portainer", "0700")):
    donas = [f for t in t01 if (f := t.get("ansible.builtin.file") or {})
             .get("path") == "{{ containers_base_dir }}/" + caminho]
    checar(len(donas) == 1 and (donas[0].get("owner"), donas[0].get("group"), donas[0].get("mode"))
           == ("65532", "65532", modo), f"01: {caminho} com dono 65532:65532 e modo {modo}")
    if caminho == "portainer":
        checar(bool(donas) and donas[0].get("recurse") is True, "01: ownership do portainer é recursivo")
        # `follow` é true por padrão: um symlink nos dados levaria o dono para fora.
        checar(bool(donas) and donas[0].get("follow") is False,
               "01: ownership recursivo do portainer não segue symlink (follow: false)")
checar(not any("portainer" in (t.get("loop") or []) for t in t01),
       "01: nenhum loop devolve o /data do Portainer ao system_user")

# O 02 sozinho (sem o 01) trocaria o Portainer para 65532 sobre um /data de
# root: crash loop e gerência fora. O 02 confere o dono antes de subir a stack.
# As condições são AVALIADAS com o resultado de stat sintético.
from jinja2 import Environment as _Env

_caminhos = ["portainer", "traefik/data", "traefik/data/acme.json"]
_i_verif = next((i for i, t in enumerate(_t02) if t.get("name") == "Verificar as imagens da Stack do Portainer"), 0)
_stat = next((t for t in _t02[:_i_verif] if "ansible.builtin.stat" in t and t.get("loop") == _caminhos), {})
checar((_stat.get("ansible.builtin.stat") or {}).get("path") == "{{ containers_base_dir }}/{{ item }}",
       "02: stat de portainer, traefik/data e acme.json antes de verificar as imagens")
_dono = [t for t in _t02[:_i_verif] if "ansible.builtin.assert" in t and _stat
         and t.get("loop") == "{{ " + str(_stat.get("register")) + ".results }}"]
checar(len(_dono) == 1, "02: assert sobre o resultado do stat antes de verificar as imagens")
if len(_dono) == 1:
    _conds = [_Env().compile_expression(c) for c in _dono[0]["ansible.builtin.assert"]["that"]]
    for _caminho, _st, _passa in (
            *((c, {"exists": True, "uid": 65532}, True) for c in _caminhos),
            *((c, {"exists": True, "uid": 0}, False) for c in _caminhos),
            ("portainer", {"exists": False}, False), ("traefik/data", {"exists": False}, False),
            ("traefik/data/acme.json", {"exists": False}, True)):
        checar(all(c(item={"item": _caminho, "stat": _st}) for c in _conds) is _passa,
               f"02: assert do dono {'aceita' if _passa else 'recusa'} {_caminho} {_st}")
    checar("01-bootstrap-os" in str(_dono[0]["ansible.builtin.assert"].get("fail_msg", "")),
           "02: a mensagem manda rodar o 01-bootstrap-os antes")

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
