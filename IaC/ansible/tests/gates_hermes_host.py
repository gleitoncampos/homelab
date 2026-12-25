#!/usr/bin/env python3
"""Gate do CT do Hermes (CT LXC com o Hermes Agent): inventário, defaults e playbook.

Trava o que o playbook do Hermes consome: o CT do Hermes fica FORA do grupo
`homelab` (01-bootstrap-os e Swarm nunca o tocam), os defaults `hermes_*` existem
sem dado real e sem segredo, e o `99-local.yml` dele aparece no clone do Orca.
No playbook 10: usuário sem privilégio, instalador com sha256, segredos só no
`.env`, Webapp aberto só aos nós do Swarm e a mesma observabilidade do 09.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(rel):
    caminho = RAIZ / rel
    checar(caminho.is_file(), f"existe {rel}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


# --- Inventário ---
exemplo = ler("inventories/prod/hosts.ini.example")
checar(re.search(r"^\[hermes\]\n[a-z0-9-]+ ansible_host=<", exemplo, re.M) is not None,
       "host do Hermes no grupo hermes (placeholder)")
filhos = re.search(r"^\[homelab:children\]\n((?:[a-z_]+\n)+)", exemplo, re.M)
checar(filhos is not None and "hermes" not in filhos.group(1).split(), "hermes NÃO é filho de homelab")

# --- Defaults ---
d = yaml.safe_load(ler("inventories/prod/group_vars/hermes/10-defaults.yml")) or {}
for k in ("hermes_hostname", "hermes_vmid", "hermes_modelo", "hermes_webapp_usuario"):
    checar(d.get(k) == "TROCAR", f"{k} é TROCAR")
checar(d.get("hermes_usuario") == "hermes", "hermes_usuario: hermes")
checar(re.fullmatch(r"[0-9a-f]{64}", str(d.get("hermes_instalador_sha256", ""))) is not None,
       "sha256 do instalador fixo")
segredos = ("hermes_api_key", "hermes_webapp_senha_hash", "hermes_webapp_segredo")
checar(not any(k in d for k in segredos), "segredos fora dos defaults (só no vault)")
exemplo_vault = ler("inventories/vault.yml.example")
for k in segredos:
    checar(re.search(rf"^{k}:", exemplo_vault, re.M) is not None, f"vault.yml.example declara {k}")

comum = yaml.safe_load(ler("inventories/_common/all.yml")) or {}
checar(comum.get("hermes_porta") == 9120, "hermes_porta: 9120 em _common/all.yml")
orca = yaml.safe_load(ler("inventories/prod/group_vars/orca/10-defaults.yml")) or {}
checar("IaC/ansible/inventories/prod/group_vars/hermes/99-local.yml" in orca.get("orca_arquivos_locais", []),
       "99-local do Hermes visível no clone do Orca")

# --- Playbook ---
def carregar(rel):
    texto = ler(rel)
    return yaml.safe_load(texto) if texto else None


plays = carregar("playbooks/10-hermes-host.yml") or [{}]
play = plays[0]
# YAML reserializado: os asserts de texto não enxergam comentário.
texto_pb = yaml.safe_dump(plays, allow_unicode=True, width=100000)
checar(len(plays) == 1 and play.get("hosts") == "hermes" and play.get("become") is True,
       "um play, hosts: hermes, become")


def achatar(tasks):
    for t in tasks or []:
        if "block" in t:
            yield from achatar(t["block"])
        else:
            yield t


pre = list(achatar(play.get("pre_tasks")))
tasks = list(achatar(play.get("tasks")))


def modulo(t, nome):
    return t.get(f"ansible.builtin.{nome}", t.get(nome))


tags = {tag for t in tasks for tag in (t.get("tags") or [])}
checar({"base", "hermes", "observabilidade"} <= tags, "tags base, hermes e observabilidade presentes")

trocar = [t for t in pre if modulo(t, "assert")
          and {"hermes_hostname != 'TROCAR'", "hermes_vmid | string is match('^[0-9]+$')",
               "hermes_modelo != 'TROCAR'", "hermes_webapp_usuario != 'TROCAR'"}
          <= set(modulo(t, "assert").get("that") or [])]
checar(len(trocar) == 1 and "always" in (trocar[0].get("tags") or []),
       "pre_tasks recusa hermes_hostname/vmid/modelo/webapp_usuario TROCAR (tag always)")
vault = [t for t in pre if "validate_vault.yml" in str(modulo(t, "include_tasks"))]
checar(len(vault) == 1 and set((vault[0].get("vars") or {}).get("required_secrets") or []) == set(segredos),
       "pre_tasks: validate_vault.yml exige os três segredos do Hermes")
checar(bool(vault) and "hermes" in (vault[0].get("tags") or [])
       and "hermes" in ((modulo(vault[0], "include_tasks").get("apply") or {}).get("tags") or []),
       "validate_vault na tag hermes, com apply.tags")

usuarios = [modulo(t, "user") for t in tasks if modulo(t, "user")]
checar(len(usuarios) == 1 and usuarios[0].get("name") == "{{ hermes_usuario }}", "usuário {{ hermes_usuario }}")
checar(bool(usuarios) and not re.search(r"sudo|docker", str(usuarios[0].get("groups", ""))),
       "usuário sem grupo sudo nem docker")
destinos = [str(a.get(k, "")) for t in tasks for a in t.values() if isinstance(a, dict) for k in ("dest", "path")]
checar(not any(d_.startswith("/etc/sudoers") for d_ in destinos), "nenhuma task escreve em /etc/sudoers*")

# Acesso de administração: o 10 roda de DENTRO do CT do Orca, cuja chave entra por
# admin_chaves_extras (mesma expressão de todo site, ver gates_orca_host.py).
CHAVES = "{{ ([ssh_public_key] + admin_chaves_extras | default([])) | join('\n') }}"  # como o YAML entrega: \n já é quebra de linha
ak = [t for t in tasks if (t.get("ansible.posix.authorized_key") or {}).get("user") == "root"]
checar(len(ak) == 1 and ak[0]["ansible.posix.authorized_key"].get("key") == CHAVES and "base" in (ak[0].get("tags") or []),
       "authorized_key do root: estação + admin_chaves_extras, tag base")

# UFW: regras antes do enable
ufw = [(i, t) for i, t in enumerate(tasks) if "community.general.ufw" in t]
enable = [(i, t["community.general.ufw"]) for i, t in ufw if t["community.general.ufw"].get("state") == "enabled"]
checar(len(enable) == 1 and enable[0][1].get("policy") == "deny" and enable[0][1].get("direction") == "incoming",
       "UFW habilitado com default deny incoming")


def regras(porta):
    return [(i, t) for i, t in ufw if t["community.general.ufw"].get("rule") == "allow"
            and str(t["community.general.ufw"].get("port")) == porta]


r22 = regras("22")
checar(len(r22) == 1 and r22[0][1].get("loop") == "{{ traefik_admin_cidrs }}"
       and r22[0][1]["community.general.ufw"].get("src") == "{{ item }}",
       "UFW 22: origens gerência + MAIN (traefik_admin_cidrs)")
checar(bool(r22) and bool(enable) and r22[0][0] < enable[0][0], "UFW: regra da 22 ANTES do enable")
r_web = regras("{{ hermes_porta }}")
checar(len(r_web) == 1 and r_web[0][1].get("loop") == "{{ groups['homelab'] }}"
       and r_web[0][1]["community.general.ufw"].get("src") == "{{ hostvars[item].ansible_host }}",
       "UFW da porta do Webapp: só os nós do Swarm (src = ansible_host)")
checar(bool(r_web) and not re.search(r"0\.0\.0\.0|\bany\b", str(r_web)), "UFW do Webapp: nada de 0.0.0.0 nem any")
checar({str(t["community.general.ufw"].get("port")) for _, t in ufw if t["community.general.ufw"].get("rule") == "allow"}
       == {"22", "{{ hermes_porta }}", "9100"}, "UFW: só 22, porta do Webapp e 9100")

# Instalador com sha256, nunca curl | bash
inst = [modulo(t, "get_url") for t in tasks
        if str((modulo(t, "get_url") or {}).get("url", "")) == "{{ hermes_instalador_url }}"]
checar(len(inst) == 1 and inst[0].get("checksum") == "sha256:{{ hermes_instalador_sha256 }}",
       "instalador baixado com checksum sha256")


def textos(no):
    if isinstance(no, str):
        yield no
    elif isinstance(no, dict):
        for x in no.values():
            yield from textos(x)
    elif isinstance(no, list):
        for x in no:
            yield from textos(x)


checar(not any("curl" in s and re.search(r"\|\s*(ba)?sh\b", s) for s in textos(plays)), "nenhum curl | bash")
run = [t for t in tasks if "install.sh" in str(modulo(t, "command"))]
checar(len(run) == 1 and run[0].get("become_user") == "{{ hermes_usuario }}", "instalador roda como o usuário do Hermes")
if run:
    cmd = modulo(run[0], "command")
    checar("--commit {{ hermes_versao }} --non-interactive --skip-browser --skip-computer-use --no-gateway-service"
           in str(cmd.get("cmd", "")), "instalador com o commit fixo e as flags")
    checar(str(cmd.get("creates", "")).endswith("/.local/bin/hermes"), "instalador idempotente (creates: launcher)")

# .env
env = [t for t in tasks if str((modulo(t, "copy") or {}).get("dest", "")).endswith("/.hermes/.env")]
checar(len(env) == 1, "uma task grava o .env")
if env:
    c = modulo(env[0], "copy")
    checar(c.get("mode") == "0600" and c.get("owner") == "{{ hermes_usuario }}", ".env 0600 do usuário do Hermes")
    checar(env[0].get("no_log") is True, ".env com no_log")
    checar(str(c.get("content", "")).splitlines() == [
        "OPENROUTER_API_KEY={{ hermes_api_key }}",
        "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH='{{ hermes_webapp_senha_hash }}'",
        "HERMES_DASHBOARD_BASIC_AUTH_SECRET='{{ hermes_webapp_segredo }}'"],
        ".env: chave do provedor, hash (aspas simples) e segredo de sessão")
for t in tasks:
    if any(k in str(t) for k in segredos):
        checar(t.get("no_log") is True, f"task com segredo tem no_log: {t.get('name')}")

# Handler: .env, config e unit reiniciam o Hermes
checar(any(h.get("name") == "Reiniciar o hermes" and (modulo(h, "systemd") or {}).get("state") == "restarted"
           for h in play.get("handlers") or []), "handler Reiniciar o hermes")
cfg = [t for t in tasks if "config.yaml.j2" in str((modulo(t, "template") or {}).get("src", ""))]
checar(len(cfg) == 1, "template do config.yaml.j2")
uni = [t for t in tasks if "hermes.service.j2" in str((modulo(t, "template") or {}).get("src", ""))]
checar(len(uni) == 1, "template do hermes.service.j2")
for t in env + cfg + uni:
    checar(t.get("notify") == "Reiniciar o hermes", f"notifica o restart: {t.get('name')}")

# config.yaml renderizado
from jinja2 import Environment, StrictUndefined  # noqa: E402

fx = {
    "ansible_host": "192.0.2.50",
    "groups": {"homelab": ["no-um", "no-dois"]},
    "hostvars": {"no-um": {"ansible_host": "192.0.2.10"}, "no-dois": {"ansible_host": "192.0.2.11"}},
    "hermes_porta": comum.get("hermes_porta"),
    "hermes_hostname": "hermes-um",
    "homelab_domain": "homelab.example",
    "hermes_provedor": d.get("hermes_provedor"),
    "hermes_modelo": "fornecedor/modelo",
    "hermes_webapp_usuario": "operador",
    **{k: f"valor-secreto-{k}" for k in segredos},
}
tpl = ler("templates/hermes/config.yaml.j2")
saida = Environment(undefined=StrictUndefined, trim_blocks=True).from_string(tpl).render(**fx) if tpl else ""
conf = yaml.safe_load(saida) or {}
web = conf.get("webapp") or {}
dash = conf.get("dashboard") or {}
checar(web.get("enabled") is True and (web.get("host"), web.get("port")) == ("192.0.2.50", 9120),
       "config: Webapp em 192.0.2.50:9120")
checar(dash.get("trusted_proxies") == ["192.0.2.10", "192.0.2.11"], "config: trusted_proxies = nós do Swarm")
checar(web.get("public_url") == "https://hermes-um.homelab.example", "config: public_url")
checar(dash.get("basic_auth") == {"username": "operador"}, "config: basic_auth só com o username")
checar(conf.get("model") == {"provider": "openrouter", "default": "fornecedor/modelo"}, "config: provedor e modelo")
checar((conf.get("terminal") or {}).get("backend") == "local"
       and (conf.get("approvals") or {}).get("mode") == "smart", "config: terminal local e approvals smart")
checar((conf.get("plugins") or {}).get("auto_apply") is False, "config: plugins sem atualização automática")
checar(bool(saida) and "valor-secreto" not in saida, "config: nenhum segredo no texto renderizado")

# Unit
unit = ler("templates/hermes/hermes.service.j2")
for linha in ("User={{ hermes_usuario }}", "Restart=always", "WantedBy=multi-user.target",
              "After=network-online.target", "Wants=network-online.target",
              "WorkingDirectory={{ hermes_home }}", "Environment=HERMES_HOME={{ hermes_home }}/.hermes",
              "Environment=HERMES_SUPERVISED_CHILD=1", "RestartForceExitStatus=75", "SuccessExitStatus=75",
              "RestartPreventExitStatus=78", "KillMode=mixed",
              "ExecStart={{ hermes_home }}/.local/bin/hermes gateway run -v"):
    checar(re.search(rf"^{re.escape(linha)}\s*$", unit, re.M) is not None, f"unit: {linha}")
# O log chega ao Loki por journald -> rsyslog: stdout em arquivo o tiraria de lá.
checar(bool(unit) and "StandardOutput=file" not in unit, "unit: sem StandardOutput=file")

# Observabilidade (a mesma do 09)
inc = [t for t in tasks if "node_exporter.yml" in str(modulo(t, "include_tasks"))]
checar(len(inc) == 1 and "observabilidade" in (inc[0].get("tags") or [])
       and "observabilidade" in ((modulo(inc[0], "include_tasks").get("apply") or {}).get("tags") or []),
       "include do node_exporter com a tag e apply.tags")
r9100 = regras("9100")
checar(len(r9100) == 1 and r9100[0][1].get("loop") == "{{ groups['homelab'] }}"
       and r9100[0][1]["community.general.ufw"].get("src") == "{{ hostvars[item].ansible_host }}",
       "UFW 9100: só os nós do Swarm")
rs = [t for t in tasks if str((modulo(t, "copy") or {}).get("dest", "")) == "/etc/rsyslog.d/50-remote-alloy-syslog.conf"]
checar(len(rs) == 1 and "*.* @{{ syslog_server_ip }}:{{ syslog_server_port }};RSYSLOG_SyslogProtocol23Format"
       in str(modulo(rs[0], "copy").get("content", "")) and rs[0].get("notify") == "Reiniciar o rsyslog",
       "rsyslog envia ao Alloy em RFC5424 e reinicia")
checar(any("rsyslog" in str(modulo(t, "apt") or "") for t in tasks), "rsyslog instalado")
checar(any(h.get("name") == "Reiniciar o rsyslog" for h in play.get("handlers") or []), "handler reinicia o rsyslog")

sys.exit(1 if falhas else 0)
