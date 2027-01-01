#!/usr/bin/env python3
"""Gate do ntfy (servidor de notificação) e da rota restrita dele no Traefik.

⚠️ O risco que este gate existe para barrar: o ntfy atrás do Traefik sem o
middleware `rede-ntfy@file` fica aberto a quem alcançar o Traefik (label
esquecida ou com o nome errado, e o Traefik não reclama: o router sobe sem
restrição). E o `server.yml` carrega hash bcrypt do Vault, então a task que o
escreve não pode imprimir diff nem log.

Camadas, no molde dos outros gates (cada uma lê o ALVO REAL, não uma cópia da
lógica, e as sondas têm controle negativo dentro do próprio gate):

1. `ntfy-server.yml.j2` renderizado com hashes sintéticos: deny-all, três
   usuários só com hash (`$2`), ACL exata, cache de 7 dias.
2. O serviço `ntfy` no compose: tag fixa, sem `ports:`, labels EM `deploy.labels`
   com `middlewares=rede-ntfy@file`, dados em /srv/containers/ntfy.
3. `rotas.yml.j2`: `rede-ntfy` existe SEMPRE (mesmo sem rota) com a lista de
   `traefik_ntfy_cidrs`, e nenhum middleware tem 100.64.0.0/10 (CGNAT/Tailscale).
4. Inventário: `traefik_ntfy_cidrs` resolve para LISTA não vazia no Ansible de
   verdade (a expressão preguiçosa poderia virar string), sem 100.64.0.0/10.
5. Playbooks 02 (assert) e 03 (task do config com no_log/diff false, dono medido
   na imagem, ordem, recriar, segredos exigidos, FQDN_NTFY) e a entrega do
   server.yml EXECUTADA com ansible-playbook.
"""
import copy
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import jinja2
import yaml

REPO = Path(__file__).resolve().parents[3]
SWARM_MON = REPO / "docker/monitoring/swarm"
SWARM_TRAEFIK = REPO / "docker/traefik/swarm"
NTFY_TEMPLATE = SWARM_MON / "ntfy-server.yml.j2"
COMPOSE = (SWARM_MON / "compose.yml").read_text(encoding="utf-8")
ROTAS = SWARM_TRAEFIK / "rotas.yml.j2"
PLAYBOOK_02 = REPO / "IaC/ansible/playbooks/02-bootstrap-cluster.yml"
PLAYBOOK_03 = REPO / "IaC/ansible/playbooks/03-stack-monitoring.yml"
ALL_YML = REPO / "IaC/ansible/inventories/_common/all.yml"

CGNAT = ipaddress.ip_network("100.64.0.0/10")
TAG_MINIMA = (2, 38, 3)
USUARIOS = {"alertmanager", "celular", "nut"}
# usuário:tópico:permissão — o desenho: Alertmanager e nut só ESCREVEM, o celular só LÊ.
ACL_ESPERADA = {
    "alertmanager:critico:wo", "alertmanager:aviso:wo",
    "nut:critico:wo", "nut:aviso:wo",
    "celular:critico:ro", "celular:aviso:ro",
}
HASH_SINTETICO = {
    "ntfy_alertmanager_password_hash": "$2b$10$AAAAAAAAAAAAAAAAAAAAAAsintetico1AAAAAAAAAAAAAAAAAAAAAa",
    "ntfy_celular_password_hash": "$2b$10$BBBBBBBBBBBBBBBBBBBBBBsintetico2BBBBBBBBBBBBBBBBBBBBBb",
    "ntfy_nut_password_hash": "$2b$10$CCCCCCCCCCCCCCCCCCCCCCsintetico3CCCCCCCCCCCCCCCCCCCCCc",
}
CIDRS_SINTETICOS = ["192.0.2.0/24", "198.51.100.0/24"]

falhas = []


def checar(ok, msg):
    print(f"  {'OK' if ok else 'FALHOU'} {msg}")
    if not ok:
        falhas.append(msg)


if not NTFY_TEMPLATE.is_file():
    sys.exit(f"✗ ntfy-server.yml.j2 ausente ({NTFY_TEMPLATE.relative_to(REPO)})")


def jinja(pasta):
    return jinja2.Environment(loader=jinja2.FileSystemLoader(str(pasta)), undefined=jinja2.StrictUndefined,
                              trim_blocks=True, keep_trailing_newline=True)


# ---------------------------------------------------------------------------
print("server.yml do ntfy (render com hashes sintéticos):")
# Contexto SÓ com os hashes: se o template pedisse uma senha em claro, o
# StrictUndefined estouraria aqui.
SERVER_TEXTO = jinja(SWARM_MON).get_template("ntfy-server.yml.j2").render(**HASH_SINTETICO)
SERVER = yaml.safe_load(SERVER_TEXTO)
checar(SERVER.get("auth-default-access") == "deny-all", f"auth-default-access deny-all ({SERVER.get('auth-default-access')})")
checar(SERVER.get("behind-proxy") is True, "behind-proxy: true (o Traefik fica na frente)")
checar(SERVER.get("web-root") == "disable", "web-root: disable desativa a interface web")
checar(SERVER.get("cache-duration") == "168h", f"cache-duration 168h ({SERVER.get('cache-duration')})")
checar(str(SERVER.get("cache-file", "")).startswith("/var/lib/ntfy/") and str(SERVER.get("auth-file", "")).startswith("/var/lib/ntfy/"),
       "cache e banco de usuários no volume persistente /var/lib/ntfy")
_usuarios = {}
for _u in SERVER.get("auth-users") or []:
    _p = str(_u).split(":")
    _usuarios[_p[0]] = (_p[1] if len(_p) > 1 else "", _p[2] if len(_p) > 2 else "")
checar(set(_usuarios) == USUARIOS, f"usuários alertmanager, celular e nut ({sorted(_usuarios)})")
for _nome, (_hash, _papel) in _usuarios.items():
    checar(_hash == HASH_SINTETICO[f"ntfy_{_nome}_password_hash"], f"{_nome}: o hash vem da chave do Vault ntfy_{_nome}_password_hash")
    checar(_hash.startswith("$2") and _papel == "user", f"{_nome}: só hash bcrypt ($2), papel user")
checar(set(SERVER.get("auth-access") or []) == ACL_ESPERADA, f"ACL exata: nut/alertmanager escrevem, celular lê ({sorted(SERVER.get('auth-access') or [])})")
checar(not re.search(r"(?i)password\s*[:=]", SERVER_TEXTO.replace("password_hash", "")), "nenhuma chave de senha em claro no render")
checar(not re.search(r"\{\{|\{%", SERVER_TEXTO), "render sem Jinja sobrando")

# ---------------------------------------------------------------------------
print("Serviço ntfy no compose:")
_compose = yaml.safe_load(COMPOSE)
_svc = _compose["services"].get("ntfy") or {}
checar(bool(_svc), "serviço ntfy no compose")
_m = re.fullmatch(r"ghcr\.io/gleitoncampos/ntfy:v(\d+)\.(\d+)\.(\d+)@sha256:[0-9a-f]{64}", _svc.get("image", ""))
checar(_m is not None and tuple(int(x) for x in _m.groups()) >= TAG_MINIMA,
       f"imagem ntfy da fábrica com tag fixa >= v{'.'.join(map(str, TAG_MINIMA))} ({_svc.get('image')})")
checar("ports" not in _svc, "ntfy sem `ports:` (só o Traefik publica 80/443)")
checar("container_name" not in _svc, "ntfy sem container_name (Swarm)")
checar("labels" not in _svc, "nenhuma label fora de deploy.labels (o provider swarm só lê as de serviço)")
checar(_svc.get("command") == ["serve"], f"command serve ({_svc.get('command')})")
checar(set(_svc.get("networks") or []) == {"monitoring", "traefik_public"},
       f"ntfy nas overlays monitoring (Alertmanager) e traefik_public (Traefik) ({_svc.get('networks')})")
_dep = _svc.get("deploy") or {}
checar((_dep.get("placement") or {}).get("constraints") == ["node.role == manager"], "ntfy no manager")
_lim = (_dep.get("resources") or {}).get("limits") or {}
checar(bool(_lim.get("cpus")) and bool(_lim.get("memory")), f"ntfy com limite de cpu e memória ({_lim})")
checar((_dep.get("restart_policy") or {}).get("condition") == "any", "ntfy com restart_policy")
_vol = _svc.get("volumes") or []
checar("/srv/containers/ntfy/server.yml:/etc/ntfy/server.yml:ro" in _vol, "server.yml montado somente-leitura")
checar("/srv/containers/ntfy/data:/var/lib/ntfy" in _vol, "volume de dados (cache e usuários) em /srv/containers/ntfy/data")
checar(all(str(v).startswith("/srv/containers/ntfy/") for v in _vol), "todo volume do ntfy sob /srv/containers/ntfy/")
_env = _svc.get("environment") or {}
checar(_env.get("NTFY_BASE_URL") == "https://${FQDN_NTFY}",
       f"base-url vem da MESMA variável do Traefik (NTFY_BASE_URL=https://${{FQDN_NTFY}}) ({_env.get('NTFY_BASE_URL')})")
_labels = _dep.get("labels") or []


def label(labels, chave):
    return [l.split("=", 1)[1] for l in labels if l.split("=", 1)[0] == chave]


def routers_do_servico(labels):
    """Todo nome de router declarado nas labels (`traefik.http.routers.<nome>.*`), não só o `ntfy`."""
    return sorted({m.group(1) for l in labels if (m := re.match(r"traefik\.http\.routers\.([^.=]+)\.", l))})


def router_restrito(labels):
    """TODO router do serviço só passa com o middleware `rede-ntfy@file` (e só ele); ao menos um router existe."""
    nomes = routers_do_servico(labels)
    return bool(nomes) and all(label(labels, f"traefik.http.routers.{n}.middlewares") == ["rede-ntfy@file"] for n in nomes)


checar(label(_labels, "traefik.enable") == ["true"], "traefik.enable=true em deploy.labels")
checar(label(_labels, "traefik.http.routers.ntfy.rule") == ['Host("${FQDN_NTFY}")'], "rule Host(${FQDN_NTFY})")
checar(label(_labels, "traefik.http.routers.ntfy.entrypoints") == ["websecure"], "entrypoints=websecure")
checar(label(_labels, "traefik.http.routers.ntfy.tls.certresolver") == ["cloudflare"], "tls.certresolver=cloudflare")
checar(label(_labels, "traefik.http.services.ntfy.loadbalancer.server.port") == ["80"], "loadbalancer.server.port=80")
checar(label(_labels, "traefik.http.routers.ntfy.service") == ["ntfy"], "routers.ntfy.service=ntfy")
checar(router_restrito(_labels), "router ntfy com middlewares=rede-ntfy@file (sem ele o ntfy fica aberto a quem alcança o Traefik)")
# Controles negativos da sonda: label ausente ou com nome trocado TEM de reprovar.
checar(not router_restrito([l for l in _labels if ".middlewares=" not in l]), "controle negativo: sem a label middlewares o gate reprova")
checar(not router_restrito([l.replace("rede-ntfy@file", "rede-ntfy") for l in _labels]), "controle negativo: nome sem @file reprova")
checar(not router_restrito([l.replace("rede-ntfy@file", "rede-admin@file") for l in _labels]), "controle negativo: middleware de outro router reprova")
checar(routers_do_servico(_labels) == ["ntfy"], f"o serviço declara só o router ntfy ({routers_do_servico(_labels)})")
checar(not router_restrito(_labels + ['traefik.http.routers.ntfy-web.rule=Host("x.example")']),
       "controle negativo: um segundo router sem middleware reprova")
checar(not router_restrito(_labels + ['traefik.http.routers.ntfy-web.rule=Host("x.example")',
                                      "traefik.http.routers.ntfy-web.middlewares=rede-admin@file"]),
       "controle negativo: um segundo router com o middleware errado reprova")
checar(not router_restrito([l.replace("routers.ntfy.middlewares", "routers.ntfy-velho.middlewares") for l in _labels]),
       "controle negativo: router renomeado com a label de middleware órfã reprova")
checar(not router_restrito([]), "controle negativo: nenhum router reprova")

# ---------------------------------------------------------------------------
print("rotas.yml.j2 (middleware rede-ntfy):")


def mw_ntfy(texto):
    return (((yaml.safe_load(texto).get("http") or {}).get("middlewares") or {}))


def cgnat_em(middlewares):
    """Algum sourceRange de algum middleware contém/intersecta 100.64.0.0/10?"""
    for nome, mw in middlewares.items():
        for c in ((mw.get("ipAllowList") or {}).get("sourceRange") or []):
            if ipaddress.ip_network(c, strict=False).overlaps(CGNAT):
                return nome
    return None


_ctx = {"groups": {}, "hostvars": {}, "homelab_domain": "casa.example", "traefik_certresolver": "cloudflare",
        "traefik_admin_cidrs": ["203.0.113.0/24"], "traefik_ntfy_cidrs": CIDRS_SINTETICOS}
# `groups` vazio: a rede-ntfy tem de existir mesmo sem NENHUMA rota de equipamento.
_mws = mw_ntfy(jinja(SWARM_TRAEFIK).get_template("rotas.yml.j2").render(**_ctx))
checar("rede-ntfy" in _mws, "middleware rede-ntfy existe SEMPRE, mesmo sem nenhuma rota (router com middleware ausente não carrega)")
checar(((_mws.get("rede-ntfy") or {}).get("ipAllowList") or {}).get("sourceRange") == CIDRS_SINTETICOS,
       "rede-ntfy usa a lista de traefik_ntfy_cidrs (e não a de traefik_admin_cidrs)")
checar(((_mws.get("rede-admin") or {}).get("ipAllowList") or {}).get("sourceRange") == ["203.0.113.0/24"], "rede-admin segue com traefik_admin_cidrs")
checar(cgnat_em(_mws) is None, "100.64.0.0/10 não aparece em nenhum middleware")
_com_cgnat = copy.deepcopy(_mws)
_com_cgnat["rede-ntfy"]["ipAllowList"]["sourceRange"].append("100.64.0.0/10")
checar(cgnat_em(_com_cgnat) == "rede-ntfy", "controle negativo: 100.64.0.0/10 numa rede-ntfy é detectado")
_com_cgnat["rede-ntfy"]["ipAllowList"]["sourceRange"] = ["100.100.100.100/32"]
checar(cgnat_em(_com_cgnat) == "rede-ntfy", "controle negativo: um /32 dentro do CGNAT também é detectado")

# ---------------------------------------------------------------------------
print("Inventário (traefik_ntfy_cidrs):")
_inv = yaml.safe_load(ALL_YML.read_text(encoding="utf-8"))
checar(bool(_inv.get("traefik_ntfy_cidrs")), "traefik_ntfy_cidrs definida e não vazia em _common/all.yml")
checar("100.64." not in str(_inv.get("traefik_ntfy_cidrs")), f"o valor versionado não cita 100.64.0.0/10 ({_inv.get('traefik_ntfy_cidrs')})")
checar(_inv.get("fqdn_ntfy") == "ntfy.{{ homelab_domain }}", f"fqdn_ntfy derivado de homelab_domain ({_inv.get('fqdn_ntfy')})")
_sidecars = [e["src"] for e in _inv["monitoring_sidecar_files"]]
checar("ntfy-server.yml.j2" not in _sidecars,
       "server.yml NÃO está no laço genérico de sidecars (task própria, com no_log e diff false: tem hash do Vault)")

if shutil.which("ansible") is None:
    if os.environ.get("CI"):
        sys.exit("✗ ansible ausente no CI — a resolução de traefik_ntfy_cidrs não pode ficar sem execução")
    print("  ! ansible ausente — resolução do tipo não executada (localmente; no CI falha)")
else:
    def resolver(admin):
        """Resolve traefik_ntfy_cidrs no Ansible de verdade, contra um inventário sintético."""
        with tempfile.TemporaryDirectory() as d:
            gv = Path(d) / "inv/group_vars/all"
            gv.mkdir(parents=True)
            shutil.copy(ALL_YML, gv / "00-common.yml")
            (gv / "99-local.yml").write_text(yaml.safe_dump({"homelab_domain": "casa.example", "traefik_admin_cidrs": admin}), encoding="utf-8")
            (Path(d) / "inv/hosts.ini").write_text("[all]\nlocalhost ansible_connection=local\n", encoding="utf-8")
            env = dict(os.environ, ANSIBLE_CONFIG=str(Path(d) / "inexistente.cfg"), ANSIBLE_NOCOLOR="1",
                       ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False")
            r = subprocess.run(["ansible", "-i", str(Path(d) / "inv/hosts.ini"), "localhost", "-m", "ansible.builtin.debug",
                                "-a", "msg={{ traefik_ntfy_cidrs | to_json }}"], capture_output=True, text=True, env=env, cwd=d)
            achou = re.search(r'"msg": (".*")', r.stdout)
            return json.loads(json.loads(achou.group(1))) if achou else (r.stdout + r.stderr)[-600:]

    _res = resolver(CIDRS_SINTETICOS)
    checar(isinstance(_res, list) and _res == CIDRS_SINTETICOS,
           f"no Ansible, traefik_ntfy_cidrs resolve para LISTA igual à de traefik_admin_cidrs ({_res!r})")

# ---------------------------------------------------------------------------
print("Playbook 02 (assert de traefik_ntfy_cidrs):")
_p02 = yaml.safe_load(PLAYBOOK_02.read_text(encoding="utf-8"))
_asserts = [t for pl in _p02 for t in (pl.get("pre_tasks") or []) if "ansible.builtin.assert" in t]
_a_ntfy = [t for t in _asserts if any("traefik_ntfy_cidrs" in str(c) for c in t["ansible.builtin.assert"]["that"])]
checar(len(_a_ntfy) == 1, "um assert sobre traefik_ntfy_cidrs nas pre_tasks do 02")
if len(_a_ntfy) == 1:
    _that = [str(c).strip() for c in _a_ntfy[0]["ansible.builtin.assert"]["that"]]
    checar({"traefik_ntfy_cidrs is defined", "traefik_ntfy_cidrs is not string", "traefik_ntfy_cidrs | length > 0"} <= set(_that),
           "assert: definida, não string, não vazia")
    checar(any("ntfy_cidrs_cgnat" in c for c in _that), "assert: reprova sobreposição com 100.64.0.0/10")

    def assert_02(cidrs):
        """Executa a task REAL do 02 (assert) com ansible-playbook contra a lista sintética; True se passou."""
        with tempfile.TemporaryDirectory() as d:
            jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": [copy.deepcopy(_a_ntfy[0])]}]
            (Path(d) / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
            (Path(d) / "vars.json").write_text(json.dumps({"traefik_ntfy_cidrs": cidrs}), encoding="utf-8")
            env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
                       ANSIBLE_CONFIG=str(Path(d) / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
            return subprocess.run(["ansible-playbook", "-i", "localhost,", "-e", f"@{Path(d) / 'vars.json'}", str(Path(d) / "jogo.yml")],
                                  capture_output=True, text=True, cwd=d, env=env).returncode == 0

    if shutil.which("ansible-playbook") is None:
        if os.environ.get("CI"):
            sys.exit("✗ ansible-playbook ausente no CI — o assert de CGNAT não pode ficar sem execução")
        print("  ! ansible-playbook ausente — assert de CGNAT não executado (localmente; no CI falha)")
    else:
        for _lista in (["192.0.2.0/24", "198.51.100.0/24", "10.0.0.0/8"], ["172.16.0.0/12", "192.168.0.0/16", "100.63.255.255/32", "100.128.0.0/16"]):
            checar(assert_02(_lista), f"assert do 02 aprova lista legítima {_lista}")
        for _lista in (["100.64.0.0/10"], ["192.0.2.0/24", "100.100.0.0/16"], ["100.0.0.0/8"], ["0.0.0.0/0"], ["64.0.0.0/2"],
                       ["100.64.1.5/32"], ["100.127.255.255"], ["100.64.0.0/11"]):
            checar(not assert_02(_lista), f"assert do 02 REPROVA {_lista} (sobrepõe 100.64.0.0/10)")

# ---------------------------------------------------------------------------
print("Playbook 03 (server.yml, dados, segredos, FQDN_NTFY):")
_play = next(p for p in yaml.safe_load(PLAYBOOK_03.read_text(encoding="utf-8")) if p.get("hosts") == "homelab_managers")
_tasks = _play["tasks"]
_nomes = [t.get("name", "") for t in _tasks]
_cfg = [t for t in _tasks if (t.get("ansible.builtin.template") or {}).get("dest") == "/srv/containers/ntfy/server.yml"]
# A task cria o diretório do ntfy e o de dados num laço (`path: "{{ item }}"`).
_dirs = [t for t in _tasks if "ansible.builtin.file" in t and "/srv/containers/ntfy/data" in (t.get("loop") or [])
         and "/srv/containers/ntfy" in (t.get("loop") or [])]
checar(len(_cfg) == 1, "task dedicada que renderiza /srv/containers/ntfy/server.yml")
checar(len(_dirs) == 1, "task que cria /srv/containers/ntfy e /srv/containers/ntfy/data")
_i_deploy = next(i for i, n in enumerate(_nomes) if n.startswith("Deploy da Stack Monitoring"))
_i_recria = next(i for i, n in enumerate(_nomes) if n.startswith("Recriar os serviços"))
if len(_cfg) == 1 and len(_dirs) == 1:
    _tc, _td = _cfg[0], _dirs[0]
    _a, _d = _tc["ansible.builtin.template"], _td["ansible.builtin.file"]
    checar(_tc.get("no_log") is True, "task do server.yml com no_log: true")
    checar(_tc.get("diff") is False, "task do server.yml com diff: false (o diff do template imprime os hashes)")
    checar(_a.get("src", "").endswith("docker/monitoring/swarm/ntfy-server.yml.j2"), "a task renderiza ntfy-server.yml.j2")
    _modo = int(str(_a.get("mode")), 8)
    checar(_modo & 0o037 == 0 and _modo & 0o400, f"modo do server.yml 0640 ou mais estrito ({_a.get('mode')})")
    checar(str(_a.get("owner")) == str(_a.get("group")) == str(_d.get("owner")) == str(_d.get("group")) and _a.get("owner") is not None,
           f"server.yml e diretório de dados com o mesmo dono ({_a.get('owner')}:{_a.get('group')})")
    _i_cfg, _i_dir = _tasks.index(_tc), _tasks.index(_td)
    checar(_i_cfg < _i_deploy and _i_dir < _i_deploy, "config e diretório de dados entregues ANTES do deploy da stack")
    checar(_tc.get("register") is not None and f"{_tc.get('register')}.changed" in str(_tasks[_i_recria].get("loop", "")),
           "server.yml trocado recria o serviço (bind mount de arquivo por inode)")
    checar("'servico': 'ntfy'" in str(_tasks[_i_recria].get("loop", "")), "o recriar mapeia a mudança do server.yml para o serviço ntfy")
_req = []
for _pt in _play.get("pre_tasks", []):
    _req += (_pt.get("vars") or {}).get("required_secrets", [])
for _k in HASH_SINTETICO:
    checar(_k in _req, f"required_secrets do play 03 inclui {_k}")
_env = next(t for t in _tasks if (t.get("ansible.builtin.include_tasks") or "") and "stack_env" in (t.get("vars") or {}))["vars"]["stack_env"]
checar({"name": "FQDN_NTFY", "value": "{{ fqdn_ntfy }}"} in _env, "stack_env tem FQDN_NTFY={{ fqdn_ntfy }}")

# ---------------------------------------------------------------------------
print("server.yml (execução da entrega):")


def entregar(task, pasta, hashes):
    """Roda a task do playbook com ansible-playbook num dest temporário; devolve (bytes, modo, saída)."""
    t = copy.deepcopy(task)
    args = t["ansible.builtin.template"]
    args["dest"] = str(pasta / "server.yml")
    args["src"] = str(NTFY_TEMPLATE)
    args.pop("owner", None)  # chown exige root; o dono é afirmado por parse + medição na imagem abaixo
    args.pop("group", None)
    jogo = [{"hosts": "localhost", "gather_facts": False, "connection": "local", "tasks": [t]}]
    (pasta / "jogo.yml").write_text(yaml.safe_dump(jogo), encoding="utf-8")
    (pasta / "vars.json").write_text(json.dumps(hashes), encoding="utf-8")
    env = dict(os.environ, ANSIBLE_LOCALHOST_WARNING="False", ANSIBLE_INVENTORY_UNPARSED_WARNING="False",
               ANSIBLE_CONFIG=str(pasta / "inexistente.cfg"), ANSIBLE_NOCOLOR="1")
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-e", f"@{pasta / 'vars.json'}", "--diff", str(pasta / "jogo.yml")],
                       capture_output=True, text=True, cwd=pasta, env=env)
    alvo = pasta / "server.yml"
    saida = r.stdout + r.stderr
    if r.returncode != 0 or not alvo.exists():
        return None, None, saida[-800:]
    return alvo.read_bytes(), stat.S_IMODE(alvo.stat().st_mode), saida


if shutil.which("ansible-playbook") is None:
    if os.environ.get("CI"):
        sys.exit("✗ ansible-playbook ausente no CI — a entrega do server.yml não pode ficar sem execução")
    print("  ! ansible-playbook ausente — entrega do server.yml não executada (localmente; no CI falha)")
elif len(_cfg) == 1:
    with tempfile.TemporaryDirectory() as _d:
        _lido, _modo_real, _saida = entregar(_cfg[0], Path(_d), HASH_SINTETICO)
        checar(_lido == SERVER_TEXTO.encode(), "o arquivo entregue tem os hashes `$2b$...` intactos (igual ao render)")
        checar(isinstance(_modo_real, int) and _modo_real & 0o037 == 0, f"modo real do arquivo entregue sem acesso de grupo-escrita nem outros ({oct(_modo_real) if isinstance(_modo_real, int) else _modo_real})")
        checar(all(h not in _saida for h in HASH_SINTETICO.values()), "NENHUM hash aparece na saída do ansible-playbook --diff (no_log e diff: false)")
    # Controle negativo: sem `no_log`/`diff: false` o hash VAZA na saída — a sonda tem de ver isso.
    with tempfile.TemporaryDirectory() as _d:
        _ruim = copy.deepcopy(_cfg[0])
        _ruim.pop("no_log", None)
        _ruim.pop("diff", None)
        _, _, _saida = entregar(_ruim, Path(_d), HASH_SINTETICO)
        checar(any(h in _saida for h in HASH_SINTETICO.values()), "controle negativo: sem no_log/diff false o hash aparece na saída (a sonda enxerga o vazamento)")

if shutil.which("docker") is None:
    if os.environ.get("CI"):
        sys.exit("✗ docker ausente no CI — o usuário da imagem do ntfy não pode ficar sem medição")
    print("  ! docker ausente — usuário da imagem não medido (localmente; no CI falha)")
else:
    _img = _svc.get("image", "")
    _uid = subprocess.run(["docker", "run", "--rm", "--entrypoint", "id", _img, "-u"], capture_output=True, text=True).stdout.strip()
    _gid = subprocess.run(["docker", "run", "--rm", "--entrypoint", "id", _img, "-g"], capture_output=True, text=True).stdout.strip()
    print(f"  . usuário medido na imagem {_img}: uid={_uid} gid={_gid}")
    checar(_uid != "" and _gid != "", "o `id` da imagem respondeu")
    if len(_cfg) == 1 and len(_dirs) == 1 and _uid != "":
        def _dono(v):
            return "0" if str(v) == "root" else str(v)
        checar(_dono(_cfg[0]["ansible.builtin.template"].get("owner")) == _uid and _dono(_cfg[0]["ansible.builtin.template"].get("group")) == _gid,
               f"dono do server.yml no playbook = usuário da imagem ({_uid}:{_gid})")
        checar(_dono(_dirs[0]["ansible.builtin.file"].get("owner")) == _uid and _dono(_dirs[0]["ansible.builtin.file"].get("group")) == _gid,
               f"dono do diretório de dados no playbook = usuário da imagem ({_uid}:{_gid})")

if falhas:
    sys.exit(f"\n✗ gates-notificacao: {len(falhas)} falha(s)")
print("\n✓ gates-notificacao")
