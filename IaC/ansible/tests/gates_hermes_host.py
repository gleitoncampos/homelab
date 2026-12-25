#!/usr/bin/env python3
"""Gate do CT do Hermes (CT LXC com o Hermes Agent): inventário, defaults e playbook.

Trava o que o playbook do Hermes consome: o CT do Hermes fica FORA do grupo
`homelab` (01-bootstrap-os e Swarm nunca o tocam), os defaults `hermes_*` existem
sem dado real e sem segredo, e o `99-local.yml` dele aparece no clone do Orca.
No playbook 10: usuário sem privilégio, instalador com sha256, segredos só no
`.env`, Webapp aberto só aos managers do Swarm (onde roda o Traefik) e a mesma observabilidade do 09.
CLI do Orca: só cliente, na versão do grupo `orca`, com a skill do Hermes sem
pareamento nem dado real.
"""
import re
import subprocess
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
checar(bool(d.get("hermes_versao")) and str(d.get("hermes_versao")) in str(d.get("hermes_instalador_url", "")),
       "URL do instalador aponta para o commit fixado (hermes_versao)")
checar("hermes_webapp_senha" not in d, "defaults sem hermes_webapp_senha em claro")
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
checar(len(r_web) == 1 and r_web[0][1].get("loop") == "{{ groups['homelab_managers'] }}"
       and r_web[0][1]["community.general.ufw"].get("src") == "{{ hostvars[item].ansible_host }}",
       "UFW da porta do Webapp: só os managers do Swarm (src = ansible_host)")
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

# A versão fixada é conferida contra o checkout real, não só contra o marcador.
rp = [t for t in tasks if "rev-parse HEAD" in str(modulo(t, "command"))]
checar(len(rp) == 1 and modulo(rp[0], "command").get("cmd") == "git -C {{ hermes_home }}/.hermes/hermes-agent rev-parse HEAD"
       and rp[0].get("become_user") == "{{ hermes_usuario }}" and rp[0].get("changed_when") is False
       and rp[0].get("check_mode") is False and "hermes" in (rp[0].get("tags") or []),
       "HEAD do checkout lido como o usuário do Hermes (só leitura)")
rm = [(i, t) for i, t in enumerate(tasks) if (modulo(t, "file") or {}).get("state") == "absent"
      and str(modulo(t, "file").get("path", "")).endswith("/.local/bin/hermes")]
registro = rp[0].get("register") if len(rp) == 1 else None
checar(len(rm) == 1 and bool(registro)
       and f"{registro}.stdout | default('') != hermes_versao" in str(rm[0][1].get("when", ""))
       and tasks.index(rp[0]) < rm[0][0],
       "remoção do launcher compara o HEAD real com hermes_versao")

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
    "groups": {"homelab": ["no-um", "no-dois"], "homelab_managers": ["no-um"]},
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
checar(dash.get("trusted_proxies") == ["192.0.2.10"], "config: trusted_proxies = managers do Swarm")
checar(web.get("public_url") == "https://hermes-um.homelab.example", "config: public_url")
checar(dash.get("basic_auth") == {"username": "operador"}, "config: basic_auth só com o username")
checar(conf.get("model") == {"provider": "openrouter", "default": "fornecedor/modelo"}, "config: provedor e modelo")
checar((conf.get("terminal") or {}).get("backend") == "local"
       and (conf.get("approvals") or {}).get("mode") == "smart", "config: terminal local e approvals smart")
checar((conf.get("plugins") or {}).get("auto_apply") is False, "config: plugins sem atualização automática")
checar(re.search(r"^_default_plugins_installed:$", tpl, re.M) is not None,
       "config: marca _default_plugins_installed que o Hermes grava ao iniciar")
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

# --- CLI do Orca (só cliente) e skill do Hermes ---
checar(orca.get("orca_dir") == "/opt/orca" and "libnss3" in (orca.get("orca_pacotes_sistema") or []),
       "orca_dir e orca_pacotes_sistema nos defaults do grupo orca")
plays09 = carregar("playbooks/09-orca-host.yml") or [{}]
checar(not {"orca_dir", "orca_pacotes_sistema"} & set(plays09[0].get("vars") or {}),
       "09 não redefine orca_dir nem orca_pacotes_sistema em vars")
tasks09 = list(achatar(plays09[0].get("tasks")))

grupo = [t for t in pre if "groups['orca'] | default([]) | length > 0" in ((modulo(t, "assert") or {}).get("that") or [])]
checar(len(grupo) == 1 and "always" in (grupo[0].get("tags") or [])
       and "o 10 lê a versão do Orca do grupo orca" in str(modulo(grupo[0], "assert").get("fail_msg", "")),
       "pre_tasks exige o grupo orca (tag always)")
checar((play.get("vars") or {}).get("_orca") == "{{ hostvars[groups['orca'][0]] }}",
       "_orca = hostvars do host do grupo orca")


def por_nome(lista, nome):
    return next((t for t in lista if t.get("name") == nome), {})


# As mesmas tasks do 09, lendo as variáveis do host do grupo orca e sem notify.
NOMES_ORCA = ["Instalar as libs de sistema do Orca", "Criar a pasta da versão do Orca",
              "Baixar o AppImage do Orca (versão e sha256 fixos)", "Extrair o AppImage (sem FUSE)",
              "Apontar o symlink atual para a versão"]
for nome in NOMES_ORCA:
    origem = {k: v for k, v in por_nome(tasks09, nome).items() if k not in ("notify", "tags")}
    esperado = yaml.safe_load(yaml.safe_dump(origem, allow_unicode=True, width=100000)
                              .replace("{{ orca_", "{{ _orca.orca_"))
    t = por_nome(tasks, nome)
    checar(bool(origem) and {k: v for k, v in t.items() if k != "tags"} == esperado and t.get("tags") == ["orca_cli"],
           f"CLI do Orca, igual ao 09: {nome}")
pos = [i for i, t in enumerate(tasks) if t.get("name") in NOMES_ORCA]
checar([tasks[i].get("name") for i in pos] == NOMES_ORCA, "CLI do Orca: tasks na ordem do 09")

dl = [modulo(t, "get_url") for t in tasks if "orca-linux.AppImage" in str((modulo(t, "get_url") or {}).get("url", ""))]
checar(len(dl) == 1 and dl[0].get("checksum") == "sha256:{{ _orca.orca_appimage_sha256 }}",
       "AppImage com checksum vindo do grupo orca")
bruto10 = ler("playbooks/10-hermes-host.yml")
checar(str(orca.get("orca_versao")) not in bruto10 and not re.search(r"[0-9a-f]{64}", bruto10),
       "10 sem literal de versão nem sha256 do Orca")

wr = [t for t in tasks if str((modulo(t, "copy") or {}).get("dest", "")) == "/usr/local/bin/orca"]
checar(len(wr) == 1 and modulo(wr[0], "copy").get("content")
       == '#!/bin/sh\nexec {{ _orca.orca_dir }}/atual/squashfs-root/resources/bin/orca-ide "$@"\n'
       and modulo(wr[0], "copy").get("owner") == "root" and modulo(wr[0], "copy").get("mode") == "0755"
       and "orca_cli" in (wr[0].get("tags") or []), "wrapper /usr/local/bin/orca (root, 0755)")

checar(not re.search(r"orca-serve|orca(-ide)? serve", texto_pb), "CT do Hermes é só cliente: sem orca serve")
FILTRO = "/etc/rsyslog.d/40-orca-sem-pareamento.conf"


def filtro(lista):
    return [t for t in lista if str((modulo(t, "copy") or {}).get("dest", "")) == FILTRO]


f10, f09 = filtro(tasks), filtro(tasks09)
checar(len(f10) == 1 and len(f09) == 1 and modulo(f10[0], "copy") == modulo(f09[0], "copy")
       and f10[0].get("notify") == "Reiniciar o rsyslog", "rsyslog descarta o link de pareamento (igual ao 09)")
resto = yaml.safe_dump([t for t in pre + tasks + list(play.get("handlers") or []) if t not in f10],
                       allow_unicode=True, width=100000)
checar(not re.search(r"pairing-code|environment add|orca://pair", resto), "10 não gera nem recebe pareamento")

pasta = [t for t in tasks if (modulo(t, "file") or {}).get("path") == "{{ hermes_home }}/.hermes/skills/orca"]
checar(len(pasta) == 1 and modulo(pasta[0], "file").get("owner") == "{{ hermes_usuario }}", "pasta da skill do usuário do Hermes")
sk = [t for t in tasks if "files/hermes/skills/orca/" in str((modulo(t, "copy") or {}).get("src", ""))]
checar(len(sk) == 1 and modulo(sk[0], "copy").get("dest") == "{{ hermes_home }}/.hermes/skills/orca/"
       and modulo(sk[0], "copy").get("owner") == "{{ hermes_usuario }}" and "orca_cli" in (sk[0].get("tags") or []),
       "skill copiada para ~hermes/.hermes/skills/orca/")

# O home é do agente: como root, um symlink plantado num diretório pai entregaria o alvo.
em_home = [t for t in pre + tasks + list(play.get("handlers") or [])
           if any(str(a.get(k, "")).startswith("{{ hermes_home }}") for a in t.values() if isinstance(a, dict)
                  for k in ("path", "dest", "creates"))]
como_root = [t.get("name") for t in em_home if t.get("become_user") != "{{ hermes_usuario }}"]
checar(len(em_home) >= 6 and not como_root,
       f"tasks sob hermes_home rodam como o usuário do Hermes (become_user); como root: {como_root}")

skill = ler("files/hermes/skills/orca/SKILL.md")
partes = skill.split("---\n", 2)
fm = (yaml.safe_load(partes[1]) if len(partes) == 3 else None) or {}
checar(fm.get("name") == "orca" and 0 < len(str(fm.get("description", ""))) <= 60,
       "skill: name orca e description de até 60 caracteres")
checar(len(partes) == 3 and bool(partes[2].strip()), "skill: corpo não vazio")
for trecho in ("--environment orca", "worktree create", "--repo", "--agent", "--prompt", "orca skills get orca-cli"):
    checar(trecho in skill, f"skill: contém {trecho}")
checar(any("worktree rm" in l and "pedido explícito no app" in l for l in skill.splitlines()),
       "skill: worktree rm só com pedido explícito no app")
checar(bool(skill) and "TROCAR" not in skill and "pair" not in skill.lower(), "skill: sem TROCAR nem pareamento")
checar(bool(skill) and not re.search(r"\b(\d{1,3}\.){3}\d{1,3}\b", skill), "skill: sem IP")
locais = RAIZ.parents[1] / ".githooks/secret-patterns.local.txt"
if locais.is_file():
    # grep -E, o mesmo motor do pre-commit; só o rótulo sai na tela.
    for linha in locais.read_text(encoding="utf-8").splitlines():
        campos = linha.split("%%")
        if linha.startswith("#") or len(campos) < 2:
            continue
        rc = subprocess.run(["grep", "-qiE", "-e", campos[1]], input=skill, text=True).returncode
        checar(rc == 1, f"skill: sem {campos[0]} (padrão local)")
else:
    print("  AVISO secret-patterns.local.txt ausente: skill não conferida contra os padrões locais")

sys.exit(1 if falhas else 0)
