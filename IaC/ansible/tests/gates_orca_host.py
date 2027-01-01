#!/usr/bin/env python3
"""Gate do CT do Orca (CT LXC com o servidor headless do Orca): inventário e defaults.

Trava o que a Tarefa 3 (playbook do Orca) consome: o CT do Orca fica FORA do grupo
`homelab` (01-bootstrap-os e Swarm nunca o tocam) e os defaults `orca_*` existem
sem dado real. `orca_arquivos_locais` lista os arquivos ignorados pelo git que
viram symlink no worktree; os segredos do repo têm de estar nela.
"""
import json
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
checar(re.search(r"^\[orca\]\s*$", exemplo, re.M) is not None, "hosts.ini.example tem o grupo [orca]")
checar(re.search(r"^\[orca\]\n[a-z0-9-]+ ansible_host=<", exemplo, re.M) is not None, "host do Orca declarado no grupo orca (endereço placeholder)")
filhos = re.search(r"^\[homelab:children\]\n((?:[a-z_]+\n)+)", exemplo, re.M)
checar(filhos is not None and "orca" not in filhos.group(1).split(),
       "orca NÃO é filho de homelab (01-bootstrap-os e Swarm nunca tocam o CT do Orca)")

# --- Defaults ---
d = yaml.safe_load(ler("inventories/prod/group_vars/orca/10-defaults.yml")) or {}
# Hostname, usuário e VMID reais só no 99-local.yml (repo público): aqui, TROCAR.
for k in ("orca_usuario", "orca_vmid", "orca_hostname"):
    checar(d.get(k) == "TROCAR", f"{k} é TROCAR (valor real no 99-local.yml)")
checar(d.get("orca_porta") == 6768, "orca_porta: 6768")
checar(isinstance(d.get("orca_versao"), str) and re.fullmatch(r"\d+\.\d+\.\d+", d["orca_versao"]) is not None,
       "orca_versao é string de versão fixa (x.y.z)")
checar(d.get("orca_nas_share") == "TROCAR", "orca_nas_share é TROCAR (caminho real vive no 99-local.yml)")
checar(d.get("orca_nas_mountpoint") == "/mnt/homelab-local", "orca_nas_mountpoint: /mnt/homelab-local")

locais = d.get("orca_arquivos_locais")
checar(isinstance(locais, list) and len(locais) == len(set(locais)), "orca_arquivos_locais é lista sem repetição")
locais = locais if isinstance(locais, list) else []
for item in ("IaC/ansible/.ansible_vault_pass",
             "IaC/terraform/proxmox/terraform.tfstate",
             "IaC/terraform/proxmox/terraform.tfvars",
             "IaC/terraform/proxmox/tokens.auto.tfvars"):
    checar(item in locais, f"orca_arquivos_locais contém {item}")
checar(all(isinstance(i, str) and not i.startswith("/") and ".." not in i.split("/") for i in locais),
       "caminhos relativos ao repo (sem / inicial nem ..)")

# --- Playbook 09-orca-host.yml e unit orca-serve (Tarefa 3) ---
checar(re.fullmatch(r"[0-9a-f]{64}", str(d.get("orca_appimage_sha256", ""))) is not None,
       "orca_appimage_sha256 é um sha256 hex de 64 caracteres")

texto_pb = ler("playbooks/09-orca-host.yml")
unit = ler("templates/orca/orca-serve.service.j2")
# Comentário explica a regra e cita o que ela proíbe: os asserts valem só para o que executa.
unit = "\n".join(l for l in unit.splitlines() if not l.lstrip().startswith("#"))
texto_pb = "\n".join(l for l in texto_pb.splitlines() if not l.lstrip().startswith("#"))
pb = yaml.safe_load(texto_pb) or []
# Três plays (Ruling 17): CT (cria o usuário) -> nó (lê o uid do usuário,
# monta o share, mp0) -> CT (nas). Um único ansible-playbook fecha a reconstrução.
checar(isinstance(pb, list) and [p.get("hosts") for p in pb] == ["orca", "proxmox", "orca"],
       "09 tem três plays: hosts orca, depois proxmox (nó do CT do Orca), depois orca (nas)")
plays_orca = [p for p in pb if isinstance(p, dict) and p.get("hosts") == "orca"]
play_ct = plays_orca[0] if plays_orca else {}
play_ct_nas = plays_orca[-1] if len(plays_orca) > 1 else {}
play_no = next((p for p in pb if isinstance(p, dict) and p.get("hosts") == "proxmox"), {})
# Os asserts por task valem para as tasks dos dois plays do CT, na ordem do arquivo.
play_orca = {"tasks": (play_ct.get("tasks") or []) + (play_ct_nas.get("tasks") or []),
             "handlers": (play_ct.get("handlers") or []) + (play_ct_nas.get("handlers") or []),
             "vars": {**(play_ct.get("vars") or {}), **(play_ct_nas.get("vars") or {})}}
play = play_orca


def achatar(tasks):
    for t in tasks or []:
        if "block" in t:
            yield from achatar(t["block"])
        else:
            yield t


tasks = list(achatar(play.get("tasks")))


def modulo(t, nome):
    return t.get(f"ansible.builtin.{nome}", t.get(nome))


tags = {tag for t in tasks for tag in (t.get("tags") or [])}
checar({"base", "ferramentas", "orca"} <= tags, "tags base, ferramentas e orca presentes")

# unit
checar(re.search(r"^User=\{\{ orca_usuario \}\}\s*$", unit, re.M) is not None, "unit: User={{ orca_usuario }} (não-root)")
checar(re.search(r"^User=root\s*$", unit, re.M) is None, "unit: não roda como root")
checar(re.search(r"^Restart=on-failure\s*$", unit, re.M) is not None, "unit: Restart=on-failure")
checar(re.search(r"^WantedBy=multi-user\.target\s*$", unit, re.M) is not None, "unit: WantedBy=multi-user.target")
checar("--refuse-public" in unit, "unit: --refuse-public")
checar("--allow-public" not in unit, "unit: sem --allow-public")
checar("--port {{ orca_porta }}" in unit, "unit: --port {{ orca_porta }}")
checar("--bind 0.0.0.0" in unit, "unit: --bind 0.0.0.0")
checar(re.search(r"--pairing-address ws://\{\{ ansible_host \}\}:\{\{ orca_porta \}\}", unit) is not None,
       "unit: --pairing-address baseado em ansible_host")
checar("--supervise" not in unit, "unit: sem --supervise (restart é do systemd)")
checar(re.search(r"^Environment=HOME=/home/\{\{ orca_usuario \}\}\s*$", unit, re.M) is not None, "unit: HOME fixo")
checar("XDG_CONFIG_HOME" not in unit, "unit: sem XDG_CONFIG_HOME (o secret store some)")
checar("/opt/orca/atual/squashfs-root/resources/bin/orca-ide serve" in unit, "unit: ExecStart no orca-ide serve do symlink atual")
dep = [l for l in unit.splitlines() if re.match(r"\s*(Requires|After|Wants|BindsTo|Requisite|PartOf)=", l)]
checar(not any("mnt-homelab" in l or ".mount" in l for l in dep), "unit: não depende da montagem do NAS (Orca sobe sem NAS)")
checar("mnt-homelab" not in unit and "RequiresMountsFor" not in unit, "unit: sem referência à montagem do NAS")

# journal (link de pareamento é segredo)
checar(not re.search(r"journalctl|systemctl\s+status|orca-serve.*(log|journal)", texto_pb),
       "nenhuma task lê o journal do orca-serve")

# Claude Code instalado como root (npm global): o autoupdate do usuário falha
# sem escrita em /usr/local. Versão só pelo orca_claude_code_versao.
ms = [t for t in tasks if str((modulo(t, "copy") or {}).get("dest", "")) == "/etc/claude-code/managed-settings.json"]
checar(len(ms) == 1, "managed-settings.json do Claude Code entregue por task copy")
if ms:
    c = modulo(ms[0], "copy")
    cont = c.get("content")
    cont = json.loads(cont) if isinstance(cont, str) else cont
    checar(isinstance(cont, dict) and (cont.get("env") or {}).get("DISABLE_AUTOUPDATER") == "1",
           "managed-settings: env.DISABLE_AUTOUPDATER = \"1\"")
    checar("ferramentas" in (ms[0].get("tags") or []), "managed-settings na tag ferramentas")
    checar(str(c.get("mode", "")) == "0644" and c.get("owner") == "root", "managed-settings root:0644")

# versão fixa e instalação com sha256
checar(re.search(r"\blatest\b", texto_pb) is None, "playbook sem `latest`")
dl = [t for t in tasks if modulo(t, "get_url")]
orca_dl = [t for t in dl if "{{ orca_versao }}" in str(modulo(t, "get_url").get("url", ""))]
checar(len(orca_dl) == 1, "AppImage baixado de URL com {{ orca_versao }}")
if orca_dl:
    g = modulo(orca_dl[0], "get_url")
    checar(str(g.get("checksum", "")) == "sha256:{{ orca_appimage_sha256 }}", "get_url do AppImage com checksum sha256")
    checar(str(g.get("url", "")).startswith("https://github.com/stablyai/orca/releases/download/v{{ orca_versao }}/"),
           "AppImage da origem oficial (stablyai/orca), tag fixa v{{ orca_versao }}")
ext = [t for t in tasks if "--appimage-extract" in str(t.get("ansible.builtin.command", ""))]
checar(len(ext) == 1 and "creates" in str(ext[0]), "extração do AppImage idempotente (creates:)")
checar(any((modulo(t, "file") or {}).get("state") == "link" and str(modulo(t, "file").get("dest", "")).endswith("/atual")
           and str(modulo(t, "file").get("src", "")).endswith("/{{ orca_versao }}") for t in tasks),
       "symlink atual -> versão {{ orca_versao }}")
def notifica(t):
    return "Reiniciar o orca-serve" in str(t.get("notify", ""))


checar(any(notifica(t) for t in tasks if "ansible.builtin.template" in t),
       "mudança da unit notifica o restart do orca-serve")
checar(any(notifica(t) for t in tasks if str((modulo(t, "file") or {}).get("dest", "")).endswith("/atual")),
       "mudança do symlink atual notifica o restart do orca-serve")

# CLIs dos agentes (Ruling 18): npm global, versão fixa por variável; o login é manual.
for var, pacote in (("orca_claude_code_versao", "@anthropic-ai/claude-code"), ("orca_codex_versao", "@openai/codex")):
    checar(isinstance(d.get(var), str) and re.fullmatch(r"\d+\.\d+\.\d+", d[var]) is not None, f"{var} é versão fixa (x.y.z)")
    np = [t for t in tasks if (t.get("community.general.npm") or {}).get("name") == pacote]
    checar(len(np) == 1 and np[0]["community.general.npm"].get("global") is True
           and str(np[0]["community.general.npm"].get("version")) == "{{ " + var + " }}"
           and "ferramentas" in (np[0].get("tags") or []),
           f"{pacote}: npm global com version {{{{ {var} }}}}, tag ferramentas")

# chave SSH
kp = [t for t in tasks if modulo(t, "openssh_keypair") is not None or "community.crypto.openssh_keypair" in t]
kg = [t for t in tasks if "ssh-keygen" in str(modulo(t, "command") or "") and "creates" in str(t)]
checar(len(kp) + len(kg) == 1, "chave SSH gerada com openssh_keypair ou ssh-keygen com creates:")
for t in kp:
    a = t.get("community.crypto.openssh_keypair") or {}
    checar(a.get("force", False) is False and a.get("regenerate", "never") == "never",
           "chave SSH sem sobrescrever (force ausente/false, regenerate ausente/never)")
checar(any(modulo(t, "fetch") and modulo(t, "fetch").get("flat") for t in tasks), "chave pública trazida por fetch flat")

# UFW: regras antes do enable
ufw = [(i, t["community.general.ufw"]) for i, t in enumerate(tasks) if "community.general.ufw" in t]
idx_enable = [i for i, u in ufw if u.get("state") == "enabled"]
checar(len(idx_enable) == 1, "UFW habilitado em uma task")
enable = next((u for i, u in ufw if u.get("state") == "enabled"), {})
checar(enable.get("policy") == "deny" and enable.get("direction") == "incoming", "UFW: default deny incoming")
regras = [(i, u) for i, u in ufw if u.get("rule") == "allow"]


def com_loop(porta):
    # (índice, expressão do loop) de cada task allow da porta
    out = []
    for i, t in enumerate(tasks):
        u = t.get("community.general.ufw")
        if u and u.get("rule") == "allow" and str(u.get("port")) == porta:
            out.append((i, str(u.get("src", "")), str(t.get("loop", ""))))
    return out


r22 = com_loop("22")
r6768 = com_loop(str("{{ orca_porta }}"))
checar(any("traefik_admin_cidrs" in s or "mgmt_allowed_cidrs" in s for _, s, l in r22) or
       any("traefik_admin_cidrs" in l or "mgmt_allowed_cidrs" in l for _, s, l in r22),
       "UFW 22: origens mgmt_allowed_cidrs + MAIN (traefik_admin_cidrs)")
checar(any("192.168.0.0/16" in s + l for _, s, l in r6768), "UFW 6768: origem 192.168.0.0/16")
checar(any("100.64.0.0/10" in s + l for _, s, l in r6768), "UFW 6768: origem 100.64.0.0/10")
if idx_enable:
    checar(r22 and all(i < idx_enable[0] for i, _, _ in r22), "UFW: regra da 22 ANTES do enable")
    checar(r6768 and all(i < idx_enable[0] for i, _, _ in r6768), "UFW: regra da 6768 ANTES do enable")

# --- Acesso de administração do CT do Orca (Tarefa 4) ---
# Chave: todo `authorized_key` dos playbooks autoriza a chave da estação MAIS as
# de `admin_chaves_extras` (lista local, em group_vars/all/*.local.yml). Varre
# os playbooks em vez de listar os sites: um site novo com só a chave da
# estação deixa o CT do Orca sem entrada naquele host, e nada acusa.
CHAVES = "{{ ([ssh_public_key] + admin_chaves_extras | default([])) | join('\n') }}"  # como o YAML entrega: \n já é quebra de linha
LISTA_CHAVES = "{{ [ssh_public_key] + admin_chaves_extras | default([]) }}"


def todas_tasks(itens):
    for t in itens or []:
        if not isinstance(t, dict):
            continue
        for bloco in ("block", "rescue", "always"):
            if bloco in t:
                yield from todas_tasks(t[bloco])
        yield t


sites = []
for arq in sorted((RAIZ / "playbooks").rglob("*.yml")):
    for play in yaml.safe_load(arq.read_text(encoding="utf-8")) or []:
        if not isinstance(play, dict):
            continue
        for secao in ("pre_tasks", "tasks", "post_tasks", "handlers"):
            for t in todas_tasks(play.get(secao)):
                mod = t.get("ansible.posix.authorized_key") or t.get("authorized_key")
                # Exceção única: a chave de serviço do CT da agenda no hulk e no
                # node1 (13-scf-agenda.yml), presa por from= ao IP do CT. Não é
                # acesso de administração; o gate da agenda trava o from=.
                if (mod is not None and arq.name == "13-scf-agenda.yml"
                        and "from=" in str(mod.get("key_options", ""))):
                    continue
                if mod is not None:
                    sites.append((arq.relative_to(RAIZ), t.get("name"), str(mod.get("key", ""))))
checar(len(sites) >= 6, f"varredura achou os sites de authorized_key (veio {len(sites)})")
for arq, nome, chave in sites:
    checar(chave == CHAVES, f"{arq} [{nome}]: key = estação + admin_chaves_extras")

# O 09 roda de DENTRO do CT do Orca contra ele mesmo (ansible_user=root):
# o root do CT tem de autorizar a chave do CT (em admin_chaves_extras), não
# só a da estação que o Terraform pôs na criação.
ak09 = [t for t in todas_tasks(play_ct.get("tasks")) if (t.get("ansible.posix.authorized_key") or {}).get("user") == "root"]
checar(len(ak09) == 1 and "base" in (ak09[0].get("tags") or []), "09: authorized_key do root no 1º play do CT, tag base")
checar(any(str(a).startswith("playbooks/09-orca-host.yml") for a, _, _ in sites), "varredura de authorized_key cobre o 09")

from jinja2 import Environment, StrictUndefined  # noqa: E402

expr = Environment(undefined=StrictUndefined).from_string(CHAVES)
so_estacao = expr.render(ssh_public_key="ssh-ed25519 AAAAestacao")
checar(so_estacao == "ssh-ed25519 AAAAestacao", "sem admin_chaves_extras: só a chave da estação (render idêntico ao antigo)")
com_orca = expr.render(ssh_public_key="ssh-ed25519 AAAAestacao", admin_chaves_extras=["ssh-ed25519 AAAAorca"])
checar(com_orca.splitlines() == ["ssh-ed25519 AAAAestacao", "ssh-ed25519 AAAAorca"],
       "com admin_chaves_extras: uma chave por linha, estação primeiro")

# O dropbear do AP não usa authorized_key (sem Python no AP): laço próprio.
ap = [t for t in todas_tasks((yaml.safe_load(ler("playbooks/network/02-openwrt-setup.yml")) or [{}])[0].get("tasks"))
      if t.get("name") == "Garantir a chave pública do bootstrap no dropbear do OpenWrt"]
checar(len(ap) == 1, "task do dropbear encontrada pelo name")
if ap:
    checar(str(ap[0].get("loop", "")) == LISTA_CHAVES, "dropbear: laço sobre estação + admin_chaves_extras")
    checar("k='{{ item | trim }}'" in str(ap[0].get("ansible.builtin.raw", "")), "dropbear: grava o item do laço")

# Firewall: exceção por host do CT do Orca, renderizada pelo template REAL com a
# fixture do OPNsense e a política da VLAN 20 trocada pela de produção (sem
# `lan` em `alcanca`, `gerencia: false`). A fixture versionada não muda: ela
# alimenta o baseline do render-opnsense. Endereços de documentação.
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402

ORCA_IP = "198.51.100.13"
VIZINHO = "198.51.100.14"   # outro host da VLAN 20: controle negativo
fx = yaml.safe_load(ler("tests/fixtures/opnsense.yml"))
v20 = [v for v in fx["vlans"] if v["tag"] == 20]
checar(len(v20) == 1, "fixture tem a VLAN 20")
v20[0]["politica"] = {"internet": True, "alcanca": [], "gerencia": False,
                      "excecoes": [{"descr": "orca", "origem": ORCA_IP, "alcanca": ["lan", 10]}]}
comum = yaml.safe_load(ler("inventories/_common/opnsense.yml"))
mgmt = [a for a in comum.get("opnsense_aliases", []) if a.get("name") == "Management_Ports"]
portas_mgmt = {p.strip() for p in str(mgmt[0]["content"]).split()} if mgmt else set()
checar({"22", "443"} <= portas_mgmt, "Management_Ports contém 22 e 443")
with tempfile.TemporaryDirectory() as tmp:
    fx_tmp = Path(tmp) / "fixture.yml"
    fx_tmp.write_text(yaml.safe_dump(fx, allow_unicode=True), encoding="utf-8")
    out = Path(tmp) / "config.xml"
    rc = subprocess.run([sys.executable, str(RAIZ / "tests" / "render_opnsense.py"),
                         "--template", str(RAIZ / "templates/network/opnsense/config.xml.j2"),
                         "--common", str(RAIZ / "inventories/_common/opnsense.yml"),
                         "--fixture", str(fx_tmp), "--out", str(out)],
                        capture_output=True, text=True).returncode
    checar(rc == 0 and out.is_file(), "render do OPNsense com a exceção do CT do Orca")
    raiz_xml = ET.parse(out).getroot() if out.is_file() else ET.Element("x")

# Regras de política da VLAN 20 em v4, na ordem do pf (sequence; empate pela
# ordem no arquivo). Todas `quick`: a primeira que casa decide.
regras = sorted(((int(r.findtext("sequence")), i, r) for i, r in enumerate(raiz_xml.iter("rule"))
                 if r.findtext("interface") == "vlan20" and r.findtext("ipprotocol") == "inet"
                 and " > " in (r.findtext("description") or "")), key=lambda x: x[:2])
checar(bool(regras) and all(r.findtext("quick") == "1" for _, _, r in regras), "regras v4 da VLAN 20, todas quick")


def decide(origem, destinos, porta):
    """Ação da primeira regra que casa. `destinos`: as redes/aliases que contêm o alvo."""
    for _, _, r in regras:
        src = r.findtext("source_net")
        if src != "vlan20" and src != origem:
            continue
        if r.findtext("destination_net") not in destinos | {"any"}:
            continue
        p = r.findtext("destination_port") or ""
        if p and not (p == porta or (p == "Management_Ports" and porta in portas_mgmt)):
            continue
        return r.findtext("action")
    return "sem regra"


ALVOS = {
    "SSH no Proxmox (LAN)": ({"lan", "REDES_PRIVADAS"}, "22"),
    "API do Proxmox 8006 (LAN)": ({"lan", "REDES_PRIVADAS"}, "8006"),
    "SSH no firewall (IP da LAN)": ({"lan", "(self)", "REDES_PRIVADAS"}, "22"),
    "GUI/API do firewall (IP da LAN)": ({"lan", "(self)", "REDES_PRIVADAS"}, "443"),
    "SSH em host da VLAN 10": ({"vlan10", "REDES_PRIVADAS"}, "22"),
}
for alvo, (destinos, porta) in ALVOS.items():
    checar(decide(ORCA_IP, destinos, porta) == "pass", f"CT do Orca -> {alvo}: pass")
    checar(decide(VIZINHO, destinos, porta) == "block", f"controle negativo: vizinho da VLAN 20 -> {alvo}: block")

# --- Observabilidade do CT do Orca (Tarefa 5) ---
# node_exporter raspado pelo Prometheus (9100) e syslog para o Alloy (UDP 1514).
checar("observabilidade" in tags, "tag observabilidade presente")
inc = [t for t in tasks if "node_exporter.yml" in str((t.get("ansible.builtin.include_tasks") or t.get("include_tasks") or {}))]
checar(len(inc) == 1, "playbook inclui tasks/node_exporter.yml")
if inc:
    inc_args = inc[0].get("ansible.builtin.include_tasks") or inc[0].get("include_tasks")
    checar("observabilidade" in (inc[0].get("tags") or []), "include do node_exporter com a tag observabilidade")
    checar("observabilidade" in ((inc_args.get("apply") or {}).get("tags") or []) if isinstance(inc_args, dict) else False,
           "include do node_exporter leva a tag para dentro (apply: tags)")
ufw9100 = [(i, t) for i, t in enumerate(tasks)
           if (t.get("community.general.ufw") or {}).get("rule") == "allow"
           and str(t["community.general.ufw"].get("port")) == "9100"]
checar(len(ufw9100) == 1, "UFW: uma task libera a 9100")
if ufw9100:
    t9100 = ufw9100[0][1]
    checar("groups['homelab']" in str(t9100.get("loop")) and "ansible_host" in str(t9100["community.general.ufw"].get("src")),
           "UFW 9100: origem só os nós do Swarm (Prometheus), derivados do inventário")
    checar(not re.search(r"0\.0\.0\.0|192\.168\.0\.0/16", str(t9100)), "UFW 9100: não abre para a LAN inteira nem para qualquer origem")
rs = [t for t in tasks if "50-remote-alloy-syslog.conf" in str((t.get("ansible.builtin.copy") or t.get("copy") or {}).get("dest", ""))]
checar(len(rs) == 1, "playbook escreve /etc/rsyslog.d/50-remote-alloy-syslog.conf")
if rs:
    conteudo = str((rs[0].get("ansible.builtin.copy") or rs[0].get("copy")).get("content", ""))
    checar("*.* @{{ syslog_server_ip }}:{{ syslog_server_port }};RSYSLOG_SyslogProtocol23Format" in conteudo,
           "rsyslog envia ao Alloy em RFC5424 (template RSYSLOG_SyslogProtocol23Format)")
    checar("observabilidade" in (rs[0].get("tags") or []), "task do rsyslog com a tag observabilidade")
checar(any("rsyslog" in str(modulo(t, "apt") or "") for t in tasks), "rsyslog instalado (CT Debian 13 não o traz)")
checar(any((modulo(t, "systemd") or {}).get("name") == "rsyslog" and (modulo(t, "systemd") or {}).get("state") == "restarted"
           for t in play_orca.get("handlers") or []), "handler reinicia o rsyslog")
checar(bool(rs) and "Reiniciar o rsyslog" in str(rs[0].get("notify", "")), "mudança do conf notifica o restart do rsyslog")
# O journald encaminha ao syslog e o 50 manda *.* ao Alloy: o link de pareamento
# (segredo, no stdout do orca-serve) chegaria ao Loki. O filtro vive num .conf
# que o rsyslog lê ANTES do 50 (ordem lexical do /etc/rsyslog.d/*.conf).
filtro = [(i, t) for i, t in enumerate(tasks)
          if str((modulo(t, "copy") or {}).get("dest", "")).startswith("/etc/rsyslog.d/")
          and re.search(r'^:msg,\s*contains,\s*"orca://pair"\s+stop\s*$', str(modulo(t, "copy").get("content", "")), re.M)]
checar(len(filtro) == 1, 'rsyslog: um .conf descarta (stop) a mensagem com "orca://pair"')
if filtro and rs:
    i_f, t_f = filtro[0]
    nome_f = Path(str(modulo(t_f, "copy")["dest"])).name
    nome_50 = Path(str(modulo(rs[0], "copy")["dest"])).name
    checar(nome_f.endswith(".conf") and nome_f < nome_50,
           f"rsyslog: o filtro ({nome_f}) carrega antes do envio ({nome_50})")
    checar(i_f < tasks.index(rs[0]), "rsyslog: a task do filtro vem antes da do envio (falha no meio não deixa o 50 sem filtro)")
    checar("observabilidade" in (t_f.get("tags") or []) and "Reiniciar o rsyslog" in str(t_f.get("notify", "")),
           "rsyslog: filtro com a tag observabilidade e notify do restart")

# --- Fonte de verdade no NAS e Terraform só no CT do Orca (Tarefa 7) ---
# Sem o NAS, o backend `local` trata state ausente como VAZIO (o plan diria
# "parque inteiro a criar") e o Ansible roda com os defaults TROCAR. E o
# Terraform roda dentro do próprio CT do Orca: replace/destroy do orca_node derruba
# o processo no meio do apply. Daí a montagem, o guard e os wrappers.
checar("nas" in tags, "tag nas presente")
nas = [t for t in tasks if "nas" in (t.get("tags") or [])]

# Play do nó: CT não privilegiado não monta CIFS; o nó monta e entrega por mp0.
no_tasks = list(achatar(play_no.get("tasks")))
no_nas = [t for t in no_tasks if "nas" in (t.get("tags") or [])]
checar(bool(no_tasks) and len(no_nas) == len(no_tasks), "play do nó: toda task na tag nas")
checar(not any(t.get("ansible.posix.mount") or "smb-homelab-local" in str(t) or "cifs-utils" in str(modulo(t, "apt") or "")
               for t in tasks), "play do CT não monta CIFS, não guarda credencial SMB nem instala cifs-utils")
checar("hostvars[groups['orca'][0]]" in str((play_no.get("vars") or {}).get("_orca")),
       "play do nó lê orca_* do host do grupo orca (group_vars/orca não vale para o nó)")
fim_host = [i for i, t in enumerate(no_tasks) if (t.get("ansible.builtin.meta") or t.get("meta")) == "end_host"]
stat_conf = [i for i, t in enumerate(no_tasks) if "/etc/pve/lxc/{{ _orca.orca_vmid }}.conf" in str(modulo(t, "stat") or "")]
checar(bool(stat_conf) and bool(fim_host) and stat_conf[0] < fim_host[0] == min(fim_host) and fim_host[0] <= 2,
       "play do nó só segue no nó onde /etc/pve/lxc/<vmid>.conf existe (end_host no início)")
# Duas fontes locais (tfvars e 99-local.yml) para o VMID e o hostname: trava em
# runtime, antes de qualquer mutação no nó.
def e_assert(t):
    return modulo(t, "assert") is not None
existe = [i for i, t in enumerate(no_tasks) if e_assert(t) and t.get("run_once") is True
          and "_orca_ct_conf" in str(modulo(t, "assert").get("that")) and "stat.exists" in str(modulo(t, "assert").get("that"))]
checar(bool(existe) and bool(fim_host) and existe[0] < fim_host[0],
       "play do nó: falha (run_once) se nenhum nó tem o CT orca_vmid, antes do end_host")
hn = [i for i, t in enumerate(no_tasks) if e_assert(t) and "hostname" in str(modulo(t, "assert").get("that"))
      and "_orca.orca_hostname" in str(modulo(t, "assert").get("that")) and "_orca_ct_cfg.stdout" in str(modulo(t, "assert").get("that"))]
MUTA = ("apt", "copy", "file", "template", "systemd")
mut = [i for i, t in enumerate(no_tasks) if any(modulo(t, m) is not None for m in MUTA) or t.get("ansible.posix.mount")
       or (modulo(t, "command") is not None and t.get("changed_when") is not False)]
checar(bool(hn) and bool(mut) and hn[0] < mut[0],
       "play do nó: hostname do CT (pct config) tem de ser orca_hostname, conferido antes de qualquer mutação")
pre_ct = list(achatar(play_ct.get("pre_tasks")))
trocar = [t for t in pre_ct if e_assert(t) and {"orca_usuario != 'TROCAR'", "orca_hostname != 'TROCAR'",
                                                 "orca_vmid | string is match('^[0-9]+$')"} <= set(modulo(t, "assert").get("that") or [])]
checar(len(trocar) == 1 and "always" in (trocar[0].get("tags") or []),
       "1º play: pre_tasks recusa orca_usuario/orca_vmid/orca_hostname TROCAR (tag always)")
tf = (RAIZ.parent / "terraform/proxmox/main.tf").read_text(encoding="utf-8")
orca_tf = tf[tf.find('resource "proxmox_virtual_environment_container" "orca_node"'):]
checar(re.search(r"^\s*vm_id\s*=\s*var\.orca_vm_id\s*$", orca_tf, re.M) is not None
       and re.search(r'^\s*hostname\s*=\s*var\.orca_hostname\s*$', orca_tf, re.M) is not None,
       "main.tf: orca_node com vm_id = var.orca_vm_id e hostname = var.orca_hostname")
vtf = (RAIZ.parent / "terraform/proxmox/variables.tf").read_text(encoding="utf-8")
for v in ("orca_vm_id", "orca_hostname"):
    m = re.search(rf'variable "{v}" \{{(.*?)\n\}}', vtf, re.S)
    checar(m is not None and re.search(r"^\s*default\s*=", m.group(1), re.M) is None
           and "validation" in m.group(1), f"variables.tf: {v} sem default (obrigatória no tfvars local) e com validation")
# Só o bloco do orca_node (orca_tf vai até o fim do arquivo).
m_orca = re.search(r'resource "proxmox_virtual_environment_container" "orca_node" \{(.*?)\n\}', tf, re.S)
orca_bloco = m_orca.group(1) if m_orca else ""
# Em CT não privilegiado o PVE só aceita `nesting` do token: com keyctl a
# criação toma 403. Sem bloco features, como 200/201/210; quem grava
# nesting=1,keyctl=1 é o 00-proxmox-setup (--tags docker_ct), como root.
checar(bool(orca_bloco) and re.search(r"^\s*features\s*\{", orca_bloco, re.M) is None,
       "main.tf: orca_node sem bloco features (o token toma 403 com keyctl)")
ic = re.search(r"ignore_changes\s*=\s*\[([^\]]*)\]", orca_bloco)
checar(ic is not None and {"features", "mount_point", "hook_script_file_id"} <= set(re.findall(r"\w+", ic.group(1))),
       "main.tf: orca_node ignora features, mount_point e hook_script_file_id")
pve = ler("playbooks/00-proxmox-setup.yml")
# O VMID do CT do Orca vem do grupo orca (fonte única); sem o grupo, a lista de antes.
lp = re.search(r'loop: "(\{\{ proxmox_docker_ctids \| default\(.*?\}\})"', pve)
checar(lp is not None, "00-proxmox-setup: loop dos CTs do Docker sobre proxmox_docker_ctids com default")
if lp:
    jt = Environment(undefined=StrictUndefined)
    jt.tests["match"] = lambda v, pat: re.match(pat, str(v)) is not None
    expr_ct = jt.from_string(lp.group(1))
    def ctids_de(**v):
        return expr_ct.render(**v).strip()
    checar(ctids_de(groups={"orca": ["h"]}, hostvars={"h": {"orca_vmid": 321}}) == "[200, 201, 210, 321]",
           "proxmox_docker_ctids: com o grupo orca, acrescenta o orca_vmid dele")
    checar(ctids_de(groups={}, hostvars={}) == "[200, 201, 210]" and ctids_de(groups={"orca": []}, hostvars={}) == "[200, 201, 210]",
           "proxmox_docker_ctids: sem o grupo orca (ou vazio), a lista de antes")
    checar(ctids_de(groups={"orca": ["h"]}, hostvars={"h": {"orca_vmid": "TROCAR"}}) == "[200, 201, 210]",
           "proxmox_docker_ctids: orca_vmid TROCAR não entra")
    checar(ctids_de(groups={"orca": ["h"]}, hostvars={"h": {"orca_vmid": 321}}, proxmox_docker_ctids=[7]) == "[7]",
           "proxmox_docker_ctids definida explicitamente vence")
# Os nós não são cluster: o VMID do CT do Orca pode ser de outro CT em outro nó.
# Antes do `pct set`/`pct reboot`, trava de hostname (como o play do nó no 09).
# Avaliado com o Jinja, como o Ansible avalia `when` e `that`.
pve_tasks = []
for p in yaml.safe_load(pve) or []:
    for sec in ("pre_tasks", "tasks", "post_tasks"):
        pve_tasks += list(achatar(p.get(sec)))
dct = [t for t in pve_tasks if "docker_ct" in str(t.get("tags"))]
ja = Environment(undefined=StrictUndefined)
ja.tests["search"] = lambda v, pat: re.search(pat, str(v)) is not None
ja.tests["match"] = lambda v, pat: re.match(pat, str(v)) is not None
ja.filters["regex_escape"] = re.escape


def avalia(expr, **v):
    return ja.compile_expression(expr)(**v)


i_cfg = next((i for i, t in enumerate(dct) if "pct config" in str(modulo(t, "command") or "")), None)
i_set = next((i for i, t in enumerate(dct) if "pct set" in str(modulo(t, "command") or "")), None)
trava = [(i, t) for i, t in enumerate(dct) if modulo(t, "assert") and "orca_hostname" in str(modulo(t, "assert").get("that"))]
checar(len(trava) == 1 and i_cfg is not None and i_set is not None and i_cfg < trava[0][0] < i_set,
       "00-proxmox-setup docker_ct: trava de hostname do CT do Orca depois do `pct config` e antes do `pct set`")
if trava and i_cfg is not None:
    t_tr = trava[0][1]
    checar(str(t_tr.get("loop")) == "{{ docker_ct_cfg.results }}", "trava docker_ct: confere cada `pct config` já lido")
    v_orca = str((t_tr.get("vars") or {}).get("_orca", "")).strip()
    cond = str(t_tr.get("when", ""))
    that = [str(x) for x in modulo(t_tr, "assert").get("that") or []]

    def trava_de(groups, hostvars, vmid_item, saida):
        ctx = {"groups": groups, "hostvars": hostvars,
               "item": {"item": {"item": vmid_item}, "stdout": saida}}
        ctx["_orca"] = avalia(v_orca[2:-2].strip(), **ctx) if v_orca.startswith("{{") else None
        if not avalia(cond, **ctx):
            return "pula"
        return all(avalia(x, **ctx) for x in that)

    G, H = {"orca": ["h"]}, {"h": {"orca_vmid": 321, "orca_hostname": "ct-orca"}}
    cfg = "arch: amd64\nhostname: {}\nunprivileged: 1"
    checar(trava_de(G, H, 321, cfg.format("ct-orca")) is True, "trava docker_ct: CT do VMID do Orca com o orca_hostname -> passa")
    checar(trava_de(G, H, 321, cfg.format("outro-ct")) is False, "trava docker_ct: VMID do Orca com outro hostname (outro nó) -> falha")
    checar(trava_de(G, H, 321, cfg.format("ct-orca2")) is False, "trava docker_ct: hostname só com o prefixo -> falha (ancorado)")
    checar(trava_de(G, H, "321", cfg.format("outro-ct")) is False, "trava docker_ct: VMID em string (lista local) também é travado")
    checar(trava_de(G, H, 200, cfg.format("outro-ct")) == "pula", "trava docker_ct: CT do Swarm não passa pela trava")
    checar(trava_de({}, {}, 200, cfg.format("x")) == "pula", "trava docker_ct: sem o grupo orca, nada a travar")
    checar(t_tr.get("tags") in ("docker_ct", ["docker_ct"]), "trava docker_ct: com a tag docker_ct (a invocação do guia)")
# Lista local que omite o CT do Orca: ele fica sem nesting+keyctl, em silêncio.
aviso = [(i, t) for i, t in enumerate(dct) if modulo(t, "debug") and "proxmox_docker_ctids is defined" in str(t.get("when"))
         and "orca_vmid" in str(t.get("when"))]
checar(len(aviso) == 1 and i_cfg is not None and aviso[0][0] < i_cfg,
       "00-proxmox-setup docker_ct: AVISO quando proxmox_docker_ctids omite o CT do Orca")
if aviso:
    conds = [str(c) for c in (aviso[0][1].get("when") or [])]

    def avisa(**v):
        return all(avalia(c, **v) for c in conds)  # o Ansible para no primeiro falso

    checar(avisa(groups=G, hostvars=H, proxmox_docker_ctids=[200, 201]) is True, "aviso: lista local sem o VMID do Orca -> avisa")
    checar(not avisa(groups=G, hostvars=H, proxmox_docker_ctids=[200, 321])
           and not avisa(groups=G, hostvars=H, proxmox_docker_ctids=["321"]), "aviso: lista local com o VMID (int ou string) -> quieto")
    checar(not avisa(groups=G, hostvars=H), "aviso: sem lista local (default inclui o Orca) -> quieto")
    checar(not avisa(groups={}, hostvars={}, proxmox_docker_ctids=[200])
           and not avisa(groups=G, hostvars={"h": {"orca_vmid": "TROCAR"}}, proxmox_docker_ctids=[200]),
           "aviso: sem o grupo orca ou com orca_vmid TROCAR -> quieto")
checar(re.search(r"lifecycle\s*\{[^}]*ignore_changes\s*=\s*\[[^\]]*\bmount_point\b", orca_tf) is not None,
       "main.tf: orca_node ignora mount_point (o mp0 é do Ansible)")

# Segredo do vault validado no início da tag nas (apply leva a tag para dentro).
pre = list(achatar(play_no.get("pre_tasks")))
vv = [t for t in pre if "validate_vault.yml" in str(t.get("ansible.builtin.include_tasks") or t.get("include_tasks") or "")]
checar(len(vv) == 1 and "homelab_local_smb_password" in str(vv[0].get("vars", {}).get("required_secrets", [])),
       "play do nó: pre_tasks valida homelab_local_smb_password do vault")
if vv:
    vv_args = vv[0].get("ansible.builtin.include_tasks") or vv[0].get("include_tasks")
    checar(isinstance(vv_args, dict) and "nas" in ((vv_args.get("apply") or {}).get("tags") or [])
           and "nas" in (vv[0].get("tags") or []),
           "validação do vault só na tag nas, com a tag levada para dentro (apply)")
checar(any(modulo(t, "assert") and "TROCAR" in str(modulo(t, "assert").get("that")) for t in no_nas),
       "assert recusa orca_nas_share TROCAR")
exemplo_vault = ler("inventories/vault.yml.example")
checar(re.search(r"^homelab_local_smb_password:", exemplo_vault, re.M) is not None,
       "vault.yml.example declara homelab_local_smb_password")

# Credencial SMB no nó: root, 0600, do vault, sem log.
cred = [t for t in no_nas if "smb-homelab-local" in str((play_no.get("vars") or {}).get("_credencial", ""))
        and str((modulo(t, "copy") or {}).get("dest", "")) == "{{ _credencial }}"]
checar(len(cred) == 1, "credencial SMB do nó em /root/.smb-homelab-local")
if cred:
    c = modulo(cred[0], "copy")
    checar(str(c.get("mode")) == "0600" and c.get("owner") == "root", "credencial SMB: root, 0600")
    checar("{{ homelab_local_smb_password }}" in str(c.get("content", "")), "credencial SMB: senha vem do vault")
    checar(cred[0].get("no_log") is True and cred[0].get("diff") is False, "credencial SMB: no_log e diff: false")

# UID mapeado: lido do CT, CT não privilegiado sem idmap próprio.
checar(any("pct exec {{ _orca.orca_vmid }} -- id {{ item }} {{ _orca.orca_usuario }}" in str(modulo(t, "command") or "")
           for t in no_nas), "uid/gid lidos de dentro do CT (pct exec id)")
checar(any("unprivileged" in str(modulo(t, "assert") or "") and "idmap" in str(modulo(t, "assert") or "")
           for t in no_nas), "assert: CT não privilegiado e sem lxc.idmap próprio (+100000 não é chute)")
# `- x is search('a: b')` sem aspas vira dicionário no YAML e o assert passa a testar outra coisa.
checar(all(isinstance(c, str) for t in no_nas if modulo(t, "assert")
           for c in (modulo(t, "assert").get("that") if isinstance(modulo(t, "assert").get("that"), list)
                     else [modulo(t, "assert").get("that")])),
       "play do nó: toda condição de assert é string (nada de ': ' virando dicionário)")

# Montagem no nó: fstab noauto + nofail, sem automount, unit com retentativa.
mnt = [t for t in no_nas if t.get("ansible.posix.mount")]
checar(len(mnt) == 1, "uma montagem CIFS no play do nó")
if mnt:
    m = mnt[0]["ansible.posix.mount"]
    opts = [o.strip() for o in str(m.get("opts", "")).split(",")]
    checar(m.get("fstype") == "cifs" and m.get("path") == "{{ _orca.orca_pve_nas_dir }}"
           and m.get("src") == "{{ _orca.orca_nas_share }}", "montagem do nó: cifs de orca_nas_share em orca_pve_nas_dir")
    checar("nofail" in opts, "montagem do nó com nofail")
    checar("noauto" in opts and "x-systemd.automount" not in opts,
           "montagem do nó noauto e SEM automount (o bind do CT dispararia o automount no start)")
    checar("credentials={{ _credencial }}" in opts, "montagem lê a credencial do arquivo 0600")
    checar("file_mode=0600" in opts and "dir_mode=0700" in opts,
           "montagem: file_mode=0600 e dir_mode=0700 (sem bit de execução no .ansible_vault_pass)")
    checar("uid={{ _orca_ct_ids.results[0].stdout | int + 100000 }}" in opts
           and "gid={{ _orca_ct_ids.results[1].stdout | int + 100000 }}" in opts,
           "montagem: dono = uid/gid do usuário no CT + 100000")
    checar(m.get("state") == "present", "fstab com state: present (quem monta é a unit com retentativa)")
un = "\n".join(l for l in ler("templates/orca/homelab-local-mount.service.j2").splitlines() if not l.lstrip().startswith("#"))
# NÃO depois do pve-guests: o hookscript do CT espera a montagem DENTRO do
# pve-guests, e a unit esperando o pve-guests seria impasse (5 min por boot).
checar(re.search(r"^(After|Requires|Wants)=.*\bpve-guests\b", un, re.M) is None,
       "unit de montagem: não espera o pve-guests (o hookscript do CT espera por ela)")
checar(re.search(r"^Restart=on-failure\s*$", un, re.M) is not None and re.search(r"^RestartSec=\d+\s*$", un, re.M) is not None,
       "unit de montagem: retentativa (Restart=on-failure)")
checar(re.search(r"^Type=simple\s*$", un, re.M) is not None, "unit de montagem: simple (não segura o multi-user.target)")
checar("ExecCondition=/bin/sh -c '! /usr/bin/findmnt -rn --mountpoint {{ orca_pve_nas_dir }} >/dev/null'" in un, "unit de montagem: não tenta remontar o que já está montado")
# Com `nofail` no fstab, `mount` sai 0 mesmo quando falha (visto no boot: error(115)
# e status=0/SUCCESS); sem conferir o mountpoint, o Restart=on-failure nunca dispara.
checar("ExecStart=/bin/sh -c '/usr/bin/mount {{ orca_pve_nas_dir }}; /usr/bin/findmnt -rn --mountpoint {{ orca_pve_nas_dir }} >/dev/null'" in un,
       "unit de montagem: ExecStart falha se não montou (nofail faz o mount sair 0)")
# findmnt lê só o mountinfo; mountpoint faz stat no diretório e trava num CIFS pendurado.
checar("mountpoint -q" not in un, "unit de montagem: sem mountpoint (stat trava em CIFS pendurado)")
# Retentativa sem limite explícito: um RestartSec menor ou override do nó não a mata calado.
checar(re.search(r"^StartLimitIntervalSec=0\s*$", un, re.M) is not None, "unit de montagem: StartLimitIntervalSec=0")
checar(any((modulo(t, "systemd") or {}).get("name") == "homelab-local-mount.service" and modulo(t, "systemd").get("enabled") is True
           and modulo(t, "systemd").get("daemon_reload") is True for t in no_nas), "unit de montagem habilitada, com daemon_reload")
# Idempotência com o share montado: o CIFS ignora chown/chmod e a unit `simple`
# termina inactive depois de montar; sem a sonda, as duas dão changed a cada rerun.
sonda = [t for t in no_nas if "findmnt -rn --mountpoint {{ _orca.orca_pve_nas_dir }}" in str(modulo(t, "command") or "")]
checar(len(sonda) == 1 and sonda[0].get("register") == "_nas_montado" and str(sonda[0].get("changed_when")) == "False"
       and "not in [0, 1]" in str(sonda[0].get("failed_when", "")),
       "nó: sonda findmnt registrada em _nas_montado, sem changed, falha em rc fora de 0/1")
hab = [t for t in no_nas if (modulo(t, "systemd") or {}).get("daemon_reload") is True]
checar(len(hab) == 1 and "when" not in hab[0], "nó: daemon_reload da unit incondicional (a unit nova chega com o share montado)")
ponto = [t for t in no_nas if (modulo(t, "file") or {}).get("path") == "{{ _orca.orca_pve_nas_dir }}"]
checar(len(ponto) == 1 and "_nas_montado.rc" in str(ponto[0].get("when", "")),
       "nó: ponto de montagem só é ajustado com o share desmontado")
inicio = [t for t in no_nas if (modulo(t, "systemd") or {}).get("name") == "homelab-local-mount.service"
          and (modulo(t, "systemd") or {}).get("state") == "started"]
checar(len(inicio) == 1 and "_nas_montado.rc" in str(inicio[0].get("when", "")),
       "nó: unit de montagem só é iniciada com o share desmontado")

# mp0: só se livre, nunca sobrescreve; nunca reinicia o CT.
mp = [t for t in no_nas if "pct set {{ _orca.orca_vmid }} -mp0 {{ _orca.orca_pve_nas_dir }},mp={{ _orca.orca_nas_mountpoint }}"
      in str(modulo(t, "command") or "")]
checar(len(mp) == 1 and "mp0:" in str(mp[0].get("when", "")) and "not" in str(mp[0].get("when", "")),
       "mp0 gravado por pct set só quando o CT não tem mp0")
checar(any(modulo(t, "assert") and "mp0" in str(modulo(t, "assert").get("that")) for t in no_nas), "mp0 diferente existente -> falha")
checar(not re.search(r"pct (stop|start|shutdown)", "\n".join(str(modulo(t, "command") or modulo(t, "shell") or "") for t in no_tasks)),
       "play do nó não para nem liga o CT")
# Reboot só com o mp0 PENDENTE (config em vigor sem mp0): depois da migração o
# play roda de dentro do CT, e com o mp0 já em vigor o `when` não dispara.
rb = [(i, t) for i, t in enumerate(no_tasks) if "pct reboot" in str(modulo(t, "command") or modulo(t, "shell") or "")]
checar(len(rb) == 1 and str(modulo(rb[0][1], "command") or "").strip() == "pct reboot {{ _orca.orca_vmid }}",
       "play do nó: uma task reinicia o CT (pct reboot)")
if rb:
    w = str(rb[0][1].get("when", ""))
    checar("_orca_ct_atual.stdout" in w and "mp0:" in w and w.lstrip().startswith("not"),
           "reboot só quando o mp0 não está na config em vigor (pct config --current)")
    atual = [i for i, t in enumerate(no_tasks) if "--current" in str(modulo(t, "command") or "")]
    idx_hs_assoc = next((i for i, t in enumerate(no_tasks) if "--hookscript" in str(modulo(t, "command") or "")), 10**6)
    checar(bool(atual) and atual[0] < rb[0][0] and idx_hs_assoc < rb[0][0],
           "reboot depois de ler a config em vigor e de associar o hookscript")
# Play do CT (nas) depois do reboot: espera a conexão antes de qualquer coisa.
ct_nas_tasks = list(achatar(play_ct_nas.get("tasks")))
checar(play_ct_nas.get("gather_facts") is False, "play do CT (nas): gather_facts: false (o setup implícito morreria no reboot)")
checar(bool(ct_nas_tasks) and (modulo(ct_nas_tasks[0], "wait_for_connection") is not None
                               or "ansible.builtin.wait_for_connection" in ct_nas_tasks[0]),
       "play do CT (nas): primeira task é wait_for_connection")
checar(bool(ct_nas_tasks) and all("nas" in (t.get("tags") or []) for t in ct_nas_tasks), "play do CT (nas): toda task na tag nas")
ct_tasks = list(achatar(play_ct.get("tasks")))
checar(all("nas" not in (t.get("tags") or []) or "orca-serve.service.j2" in str(t) for t in ct_tasks),
       "1º play do CT: nenhuma task da tag nas (fora a unit do orca-serve)")
checar(any(modulo(t, "user") and modulo(t, "user").get("name") == "{{ orca_usuario }}" for t in ct_tasks),
       "1º play do CT cria o usuário (o play do nó lê o uid dele)")

# Clone do repo público no home do usuário, sem token e sem atualizar a árvore de trabalho.
cl = [t for t in nas if modulo(t, "git")]
checar(len(cl) == 1, "clone do repo homelab na tag nas")
if cl:
    g = modulo(cl[0], "git")
    checar(g.get("repo") == "{{ github_repo_url }}" and g.get("dest") == "{{ orca_homelab_dir }}",
           "clone: github_repo_url em orca_homelab_dir")
    checar(g.get("update") is False, "clone: update: false (agentes trabalham nessa árvore)")
    checar(cl[0].get("become_user") == "{{ orca_usuario }}", "clone como o usuário do Orca")

# Links dos arquivos locais: sem force sobre arquivo real.
lk = [t for t in nas if (modulo(t, "file") or {}).get("state") == "link" and "orca_arquivos_locais" in str(t.get("loop", ""))]
checar(len(lk) == 1, "uma task de link sobre orca_arquivos_locais")
if lk:
    f = modulo(lk[0], "file")
    checar("force" not in f or f.get("force") is False, "link SEM force (não sobrescreve arquivo real)")
    checar(f.get("src") == "{{ orca_nas_mountpoint }}/{{ item }}" and f.get("dest") == "{{ orca_homelab_dir }}/{{ item }}",
           "link: clone/<item> -> montagem/<item>")
    checar(f.get("follow") is False, "link com follow: false (não mexe no arquivo do NAS)")
    idx_lk = tasks.index(lk[0])
    pais = [i for i, t in enumerate(tasks) if (modulo(t, "file") or {}).get("state") == "directory"
            and "dirname" in str(t.get("loop", "")) and "orca_arquivos_locais" in str(t.get("loop", ""))]
    checar(bool(pais) and pais[0] < idx_lk, "diretórios pais criados antes dos links")

# Guard e wrappers instalados.
instalados = {str((modulo(t, "template") or {}).get("dest", "")): t for t in nas if modulo(t, "template")}
for dest, src in (("{{ orca_guard_bin }}", "homelab-guard.sh.j2"),
                  ("/usr/local/bin/terraform", "terraform-wrapper.sh.j2"),
                  ("/usr/local/bin/ansible-playbook", "ansible-playbook-wrapper.sh.j2"),
                  ("/usr/local/bin/ansible", "ansible-playbook-wrapper.sh.j2")):
    t = instalados.get(dest)
    checar(t is not None and str(modulo(t, "template").get("src", "")).endswith("templates/orca/" + src)
           and str(modulo(t, "template").get("mode")) == "0755", f"{dest} instalado de {src}, 0755")
for dest, real in (("/usr/local/bin/ansible-playbook", "{{ orca_ansible_playbook_real }}"),
                   ("/usr/local/bin/ansible", "{{ orca_ansible_adhoc_real }}")):
    checar(((instalados.get(dest) or {}).get("vars") or {}).get("orca_ansible_real") == real,
           f"{dest}: wrapper chama {real}")
checar(d.get("orca_nas_user") == "homelab-local", "orca_nas_user: homelab-local (usuário SMB próprio)")
vars_pb = play_orca.get("vars") or {}
checar(vars_pb.get("orca_guard_bin") == "/usr/local/bin/homelab-guard", "orca_guard_bin: /usr/local/bin/homelab-guard")
checar(vars_pb.get("orca_terraform_real") == "/usr/bin/terraform" and vars_pb.get("orca_ansible_playbook_real") == "/usr/bin/ansible-playbook",
       "wrappers chamam os binários reais do pacote por caminho absoluto")
checar(vars_pb.get("orca_ansible_adhoc_real") == "/usr/bin/ansible", "orca_ansible_adhoc_real: /usr/bin/ansible")
chaves_geradas = [str(modulo(t, "community.crypto.openssh_keypair").get("path"))
                  for t in tasks if modulo(t, "community.crypto.openssh_keypair")]
checar(bool(vars_pb.get("orca_ansible_chave")) and vars_pb.get("orca_ansible_chave") in chaves_geradas,
       f"orca_ansible_chave é a chave que o playbook gera no CT (veio {vars_pb.get('orca_ansible_chave')})")

# ssh-agent do usuário: socket fixo, linger, AddKeysToAgent, SSH_AUTH_SOCK no orca-serve e no shell.
SOCK = "{{ orca_ssh_auth_sock }}"
unit_task = [t for t in tasks if "orca-serve.service.j2" in str((modulo(t, "template") or {}).get("src", ""))]
checar(len(unit_task) == 1 and "nas" in (unit_task[0].get("tags") or []),
       "unit do orca-serve também na tag nas (o SSH_AUTH_SOCK chega com --tags nas)")
checar(re.search(r"^Environment=SSH_AUTH_SOCK=\{\{ orca_ssh_auth_sock \}\}\s*$", unit, re.M) is not None,
       "unit orca-serve: Environment=SSH_AUTH_SOCK fixo")
agente = "\n".join(l for l in ler("templates/orca/ssh-agent.service.j2").splitlines() if not l.lstrip().startswith("#"))
checar(f"-a {SOCK}" in agente or "-a ${SSH_AUTH_SOCK}" in agente, "ssh-agent.service: socket fixo (-a)")
checar(re.search(r"^ExecStartPost=.*ssh-add .*id_ed25519", agente, re.M) is not None,
       "ssh-agent.service carrega a chave no start (o provider não dispara o AddKeysToAgent)")
checar(re.search(r"^WantedBy=default\.target\s*$", agente, re.M) is not None, "ssh-agent.service: WantedBy=default.target")
checar(any("enable-linger" in str(modulo(t, "command") or "") for t in nas), "loginctl enable-linger (unit de usuário sobe sem login)")
checar(any((modulo(t, "systemd") or {}).get("scope") == "user" and (modulo(t, "systemd") or {}).get("name") == "ssh-agent.service"
           and (modulo(t, "systemd") or {}).get("enabled") is True for t in nas), "ssh-agent.service de usuário habilitado")
checar(any("AddKeysToAgent yes" in str(t) and ".ssh/config" in str(t) for t in nas), "~/.ssh/config com AddKeysToAgent yes")
# Na 1ª execução o user@UID.service ainda está subindo logo depois do linger
# ("Failed to connect to bus"): o start dele (bloqueia até ativo) vem antes.
pos = lambda f: next((i for i, t in enumerate(tasks) if f(t)), None)
i_linger = pos(lambda t: "enable-linger" in str(modulo(t, "command") or ""))
i_user = pos(lambda t: str((modulo(t, "systemd") or {}).get("name", "")) == "user@{{ ansible_facts.getent_passwd[orca_usuario][1] }}.service"
             and (modulo(t, "systemd") or {}).get("state") == "started" and (modulo(t, "systemd") or {}).get("scope") in (None, "system"))
i_agente = pos(lambda t: (modulo(t, "systemd") or {}).get("scope") == "user" and (modulo(t, "systemd") or {}).get("name") == "ssh-agent.service")
checar(None not in (i_linger, i_user, i_agente) and i_linger < i_user < i_agente,
       "linger -> user@<uid>.service iniciado (espera ativo) -> ssh-agent de usuário")

checar(any(f"SSH_AUTH_SOCK={SOCK}" in str(t) and (".bashrc" in str(t) or ".profile" in str(t) or "profile.d" in str(t))
           for t in nas), "SSH_AUTH_SOCK exportado no perfil do shell")

# Share no OMV (00-omv-setup.yml): usuário SMB próprio, privilégio só dele.
omv = (yaml.safe_load(ler("playbooks/00-omv-setup.yml")) or [{}])[0]
omv_tasks = list(achatar(omv.get("tasks")))
checar((omv.get("vars") or {}).get("omv_homelab_local_user") == d.get("orca_nas_user"),
       "OMV: omv_homelab_local_user bate com orca_nas_user")
checar(any("homelab_local_smb_password" in str(t.get("vars", {}).get("required_secrets", []))
           for t in omv.get("pre_tasks") or []), "OMV: exige homelab_local_smb_password do vault")
cria = [t for t in omv_tasks if "setUser" in str(t) and "homelab_local_smb_password" in str(t)]
checar(len(cria) == 1 and cria[0].get("no_log") is True, "OMV: cria o usuário do CT do Orca com a senha do vault, sem log")
# O comment do setUser vira o GECOS do useradd, que recusa ":" ("invalid comment").
gecos = [c for t in omv_tasks if "setUser" in str(t) for c in re.findall(r"'comment': '([^']*)'", str(t))]
checar(bool(gecos) and all(":" not in c for c in gecos), "OMV: comment dos setUser sem ':' (useradd recusa no GECOS)")
priv = [t for t in omv_tasks if "setPrivileges" in str(t) and "omv_homelab_local_user" in str(t)]
checar(len(priv) == 1 and "'privileges': [{'type': 'user', 'name': omv_homelab_local_user, 'perms': 7}]}" in str(priv[0]),
       "OMV: pasta do CT do Orca com privilégio só do usuário próprio (lista de um item)")
checar(any("setShare" in str(t) and "omv_pasta_homelab_local_uuid" in str(t) and "'guest': 'no'" in str(t)
           for t in omv_tasks), "OMV: share SMB do CT do Orca, sem convidado")

# Hookscript do CT: espera o share no pre-start (o bind pega o CIFS já montado).
snip = [t for t in no_nas if str((modulo(t, "template") or {}).get("src", "")).endswith("templates/orca/orca-pre-start.sh.j2")]
checar(len(snip) == 1 and str(modulo(snip[0], "template").get("dest")) == "/var/lib/vz/snippets/orca-pre-start.sh"
       and str(modulo(snip[0], "template").get("mode")) == "0755", "hookscript instalado em /var/lib/vz/snippets (local:snippets), 0755")
# O template não cria pasta: /var/lib/vz/snippets tem de existir antes (nó novo não a tem).
sdir = [i for i, t in enumerate(no_tasks) if (modulo(t, "file") or {}).get("path") == "/var/lib/vz/snippets"
        and (modulo(t, "file") or {}).get("state") == "directory"]
stpl = [i for i, t in enumerate(no_tasks) if "orca-pre-start.sh.j2" in str(modulo(t, "template") or "")]
checar(bool(sdir) and bool(stpl) and sdir[0] < stpl[0], "pasta /var/lib/vz/snippets criada antes do template do hookscript")
HOOK = "local:snippets/orca-pre-start.sh"
hs = [t for t in no_nas if f"pct set {{{{ _orca.orca_vmid }}}} --hookscript {HOOK}" in str(modulo(t, "command") or "")]
checar(len(hs) == 1 and "hookscript:" in str(hs[0].get("when", "")) and "not" in str(hs[0].get("when", "")),
       "hookscript associado por pct set só quando o CT não tem hookscript")
ass = [str(modulo(t, "assert").get("that")).strip() for t in no_nas if modulo(t, "assert") and "hookscript" in str(modulo(t, "assert").get("that"))]
checar(len(ass) == 1 and ass[0].startswith("not (_orca_ct_cfg.stdout is search(") and "or (" in ass[0] and "_hookscript" in ass[0],
       "hookscript diferente existente -> falha (livre ou já o do CT do Orca)")
idx = {n: next((i for i, t in enumerate(no_tasks) if n in str(t)), 10**6)
       for n in ("pvesm set local --content iso,vztmpl,backup,snippets", "--hookscript")}
checar(idx["pvesm set local --content iso,vztmpl,backup,snippets"] < idx["--hookscript"],
       "snippets ligado no storage local antes de associar o hookscript")
stg = ler("templates/proxmox/proxmox_storage.j2")
checar(re.search(r"^dir: local\n\tpath /var/lib/vz\n\tcontent iso,vztmpl,backup,snippets$", stg, re.M) is not None,
       "storage.cfg (dono: 00-proxmox-setup) declara snippets no local, o mesmo valor do pvesm set")
checar(re.search(r"ignore_changes\s*=\s*\[[^\]]*\bhook_script_file_id\b", orca_tf) is not None,
       "main.tf: orca_node ignora hook_script_file_id (o hookscript é do Ansible)")
ordem = lambda nome: re.search(r"startup\s*\{\s*order\s*=\s*(\d+)", tf[tf.find(nome):])
o_omv, o_orca = ordem('"omv_nas"'), ordem('"orca_node"')
checar(bool(o_omv and o_orca) and int(o_omv.group(1)) < int(o_orca.group(1)),
       "startup: VM do OMV sobe antes do CT do Orca (o pre-start espera o share)")

# --- Comportamento do guard e dos wrappers (renderizados com valores de teste) ---
import json  # noqa: E402
import os  # noqa: E402
import stat as st  # noqa: E402

jenv = Environment(undefined=StrictUndefined, keep_trailing_newline=True, trim_blocks=True)  # como o módulo template do Ansible


def render(nome, **v):
    return jenv.from_string(ler(f"templates/orca/{nome}")).render(**v)


def executavel(caminho, conteudo):
    caminho.write_text(conteudo, encoding="utf-8")
    caminho.chmod(caminho.stat().st_mode | st.S_IEXEC)
    return caminho


ORCA = "proxmox_virtual_environment_container"
CHAVE_TESTE = "/home/teste/.ssh/chave-do-ct"


def plano(*mudancas):
    return {"format_version": "1.2", "resource_changes": [
        {"address": f"{tp}.{nm}", "type": tp, "name": nm, "change": {"actions": acts}} for tp, nm, acts in mudancas]}


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    bin_falso = tmp / "bin"
    bin_falso.mkdir()
    # `stat` falso: `stat -f` devolve o tipo gravado num arquivo (o teste troca o
    # "share" de verdade pela pasta vazia do nó); o resto vai ao stat real.
    # Tipo `trava`: o `stat -f` não volta, como num CIFS pendurado (exec: sem
    # neto órfão segurando o pipe do `$(...)`).
    tipo_fs = tmp / "tipo_fs"
    executavel(bin_falso / "stat", f'#!/bin/bash\nif [ "$1" = -f ]; then [ "$(cat {tipo_fs})" = trava ] && exec sleep 60; '
                                   f'cat {tipo_fs}; exit 0; fi\nexec /usr/bin/stat "$@"\n')
    env = {"PATH": f"{bin_falso}:/usr/bin:/bin", "HOME": str(tmp)}

    # --- hookscript pre-start ---
    hook_dir = tmp / "share_no_no"
    hook_dir.mkdir()
    hook = executavel(tmp / "orca-pre-start", render("orca-pre-start.sh.j2", orca_pve_nas_dir=str(hook_dir),
                                                        orca_hook_espera_s=3))
    import time  # noqa: E402

    def roda_hook(fase, virar_smb2_em=None, tipo="btrfs"):
        tipo_fs.write_text(tipo)
        t0 = time.monotonic()
        pr = subprocess.Popen([str(hook), "999", fase], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                              start_new_session=True)
        if virar_smb2_em is not None:
            time.sleep(virar_smb2_em)
            tipo_fs.write_text("smb2")
        try:
            out, err = pr.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            os.killpg(pr.pid, 9)
            pr.communicate()
            return None, time.monotonic() - t0, "pendurou"
        return pr.returncode, time.monotonic() - t0, err

    rc, dur, err = roda_hook("pre-start", virar_smb2_em=1.2)
    checar(rc == 0 and 1.0 <= dur < 2.9 and "não montou" not in err,
           f"hookscript: espera o share virar smb2 e libera o start (rc {rc}, {dur:.1f}s)")
    rc, dur, err = roda_hook("pre-start")
    checar(rc == 0 and dur >= 2.9 and "não montou" in err,
           f"hookscript: estourou a espera -> NÃO falha o start (rc 0) e avisa (rc {rc}, {dur:.1f}s)")
    rc, dur, _ = roda_hook("post-start")
    checar(rc == 0 and dur < 1, "hookscript: outras fases saem na hora")
    # CIFS pendurado: cada `stat -f` tem timeout curto, e a espera total segue
    # valendo (fail-open, Ruling 15) em vez de segurar o start do CT.
    rc, dur, err = roda_hook("pre-start", tipo="trava")
    checar(rc == 0 and "não montou" in err and dur < 3 + 5 + 3,
           f"hookscript: stat -f pendurado -> timeout por tentativa, fail-open e avisa (rc {rc}, {dur:.1f}s)")
    tipo_fs.write_text("smb2")

    # --- homelab-guard ---
    mnt, clone = tmp / "mnt", tmp / "clone"
    itens = ["IaC/terraform/proxmox/terraform.tfstate", "IaC/ansible/inventories/prod/group_vars/all/vault.yml"]
    guard = executavel(tmp / "homelab-guard", render("homelab-guard.sh.j2", orca_nas_mountpoint=str(mnt),
                                                     orca_homelab_dir=str(clone), orca_arquivos_locais=itens))
    for i in itens:
        (mnt / i).parent.mkdir(parents=True, exist_ok=True)
        (mnt / i).write_text("x")
        (clone / i).parent.mkdir(parents=True, exist_ok=True)
        (clone / i).symlink_to(mnt / i)

    solto = tmp / "solto"  # fora de qualquer repo git: o guard confere o clone
    solto.mkdir()

    def roda_guard(*args, cwd=solto):
        return subprocess.run([str(guard), *args], capture_output=True, text=True, env=env, cwd=cwd)

    tipo_fs.write_text("smb2")
    r = roda_guard()
    checar(r.returncode == 0, f"guard: share smb2 e links ok -> rc 0 (veio {r.returncode}: {r.stderr.strip()})")
    for tipo in ("ext2/ext3", "btrfs", "zfs", ""):
        tipo_fs.write_text(tipo)
        r = roda_guard()
        checar(r.returncode != 0 and "não é o share" in r.stderr,
               f"guard: bind mount com tipo '{tipo}' (share desmontado no nó; links ainda resolvem) -> recusa")
    tipo_fs.write_text("smb2")
    (mnt / itens[0]).unlink()
    r = roda_guard()
    checar(r.returncode != 0 and itens[0] in r.stderr, "guard: item sem destino no NAS -> recusa citando o item")
    (mnt / itens[0]).write_text("x")
    (clone / itens[1]).unlink()
    (clone / itens[1]).write_text("arquivo real")
    r = roda_guard()
    checar(r.returncode != 0 and itens[1] in r.stderr, "guard: arquivo real no lugar do link -> recusa")
    (clone / itens[1]).unlink()
    (clone / itens[1]).symlink_to(mnt / itens[1])
    checar(roda_guard().returncode == 0, "guard: restaurado -> rc 0")

    # Diretório EFETIVO (worktree do Orca): o guard confere os links da raiz do
    # repo git do $PWD (ou do diretório passado), não do clone fixo.
    def git(*a, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                       cwd=cwd, env=env, check=True, capture_output=True)

    repo = tmp / "repo_git"
    (repo / "IaC/ansible").mkdir(parents=True)
    (repo / "IaC/ansible/ansible.cfg").write_text("[defaults]\n")
    git("init", "-q", "-b", "main", ".", cwd=repo)
    git("add", ".", cwd=repo)
    git("commit", "-q", "-m", "x", cwd=repo)
    for i in itens:
        (repo / i).parent.mkdir(parents=True, exist_ok=True)
        (repo / i).symlink_to(mnt / i)
    wt_ok, wt_parcial = tmp / "wt_ok", tmp / "wt_parcial"
    git("worktree", "add", "-q", str(wt_ok), cwd=repo)
    git("worktree", "add", "-q", str(wt_parcial), cwd=repo)
    # wt_ok: links encadeados pelo repo principal (worktree -> repo -> share).
    for i in itens:
        (wt_ok / i).parent.mkdir(parents=True, exist_ok=True)
        (wt_ok / i).symlink_to(repo / i)
    # wt_parcial: o state ligado, o vault (o "99-local.yml" do caso) ausente.
    (wt_parcial / itens[0]).parent.mkdir(parents=True, exist_ok=True)
    (wt_parcial / itens[0]).symlink_to(mnt / itens[0])
    r = roda_guard(cwd=wt_ok / "IaC/ansible")
    checar(r.returncode == 0, f"guard: worktree com links (encadeados pelo repo) -> rc 0 (veio {r.returncode}: {r.stderr.strip()})")
    r = roda_guard(cwd=wt_parcial / "IaC/ansible")
    checar(r.returncode != 0 and str(wt_parcial / itens[1]) in r.stderr,
           "guard: worktree parcial (um item sem link) -> recusa citando o item da worktree")
    r = roda_guard(str(wt_parcial / "IaC"), cwd=wt_ok)
    checar(r.returncode != 0 and str(wt_parcial / itens[1]) in r.stderr,
           "guard <dir>: confere o diretório passado (o -chdir), não o $PWD")
    outro_repo = tmp / "outro_repo"
    outro_repo.mkdir()
    git("init", "-q", ".", cwd=outro_repo)
    r = roda_guard(cwd=outro_repo)
    checar(r.returncode != 0 and "homelab" in r.stderr, "guard: repo git que não é o do homelab -> recusa")
    r = roda_guard(cwd=solto)
    checar(r.returncode == 0, "guard: fora de repo git -> confere o clone (links ok -> rc 0)")

    # --- wrappers, com guard e terraform falsos ---
    rc_guard = tmp / "rc_guard"
    guard_falso = executavel(tmp / "guard-falso", f'#!/bin/bash\necho "guard: recusado" >&2\nexit "$(cat {rc_guard})"\n')
    log = tmp / "chamadas.log"
    # terraform falso: registra o argv; `show -json <plano>` devolve o arquivo,
    # resolvido a partir do -chdir como o terraform real faz.
    tf_falso = executavel(tmp / "terraform-real", f"""#!/bin/bash
printf '%s\\n' "$*" >> {log}
dir=.
[[ "$1" == -chdir=* ]] && {{ dir="${{1#-chdir=}}"; shift; }}
if [ "$1" = show ] && [ "$2" = -json ]; then cd "$dir" && cat -- "$3"; exit $?; fi
exit 0
""")
    ap_falso = executavel(tmp / "ansible-playbook-real", f"#!/bin/bash\nprintf 'AP %s\\n' \"$*\" >> {log}\nexit 0\n")
    tfw = executavel(tmp / "terraform", render("terraform-wrapper.sh.j2", orca_guard_bin=str(guard_falso),
                                                orca_terraform_real=str(tf_falso), orca_nas_mountpoint=str(mnt)))
    apw = executavel(tmp / "ansible-playbook", render("ansible-playbook-wrapper.sh.j2", orca_guard_bin=str(guard_falso),
                                                       orca_ansible_real=str(ap_falso), orca_ansible_chave=CHAVE_TESTE))
    stack = tmp / "stack"
    stack.mkdir()
    # Diretório de trabalho certo: terraform.tfstate é link que resolve no share.
    (stack / "terraform.tfstate").symlink_to(mnt / "IaC/terraform/proxmox/terraform.tfstate")
    fixtures = {
        "ok.json": plano((ORCA, "orca_node", ["update"]), (ORCA, "outro_ct", ["delete"]), ("x_vm", "orca_node", ["delete"])),
        "delete.json": plano((ORCA, "orca_node", ["delete"])),
        "replace.json": plano((ORCA, "orca_node", ["delete", "create"])),
        "replace_cbd.json": plano((ORCA, "orca_node", ["create", "delete"])),
    }
    for nome, conteudo in fixtures.items():
        (stack / nome).write_text(json.dumps(conteudo))
    (stack / "lixo.json").write_text("isto não é json")

    def roda(wrapper, *args, guard_rc=0):
        rc_guard.write_text(str(guard_rc))
        log.write_text("")
        r = subprocess.run([str(wrapper), *args], capture_output=True, text=True, env=env, cwd=stack)
        return r.returncode, log.read_text().splitlines(), r.stderr

    def aplicou(chamadas):
        return [c for c in chamadas if re.match(r"^(-chdir=\S+ )?(apply|destroy)\b", c)]

    for args in (["apply"], ["apply", "-auto-approve"], ["destroy"], ["destroy", "-auto-approve"],
                 ["apply", "-destroy", "-auto-approve"], ["-chdir=.", "apply", "-auto-approve"]):
        rc, ch, _ = roda(tfw, *args)
        checar(rc != 0 and not aplicou(ch), f"terraform {' '.join(args)}: recusado sem chamar o binário real")
    rc, ch, _ = roda(tfw, "apply", "ok.json")
    checar(rc == 0 and ch == ["show -json ok.json", "apply ok.json"],
           f"terraform apply <plano sem delete do orca_node>: passa com os mesmos args (veio {rc}, {ch})")
    rc, ch, _ = roda(tfw, f"-chdir={stack}", "apply", "ok.json")
    checar(rc == 0 and ch == [f"-chdir={stack} show -json ok.json", f"-chdir={stack} apply ok.json"],
           "terraform -chdir=... apply <plano>: show e apply com o mesmo -chdir")
    for nome in ("delete.json", "replace.json", "replace_cbd.json"):
        rc, ch, err = roda(tfw, "apply", nome)
        checar(rc != 0 and not aplicou(ch) and "orca_node" in err, f"terraform apply {nome}: recusado (orca_node com delete)")
    for args in (["apply", "-auto-approve", "-backup", "ok.json"], ["apply", "-state", "ok.json"]):
        rc, ch, _ = roda(tfw, *args)
        checar(rc != 0 and not aplicou(ch), f"terraform {' '.join(args)}: plano consumido como valor de opção -> recusa")
    rc, ch, _ = roda(tfw, "apply", "-auto-approve", "-input=false", "ok.json")
    checar(rc == 0 and ch[-1:] == ["apply -auto-approve -input=false ok.json"],
           "terraform apply -auto-approve -input=false <plano>: opções booleanas/=valor passam")
    rc, ch, _ = roda(tfw, f"-chdir={stack}", "apply", "-auto-approve", "replace.json")
    checar(rc != 0 and not aplicou(ch), "terraform -chdir=... apply -auto-approve <replace>: recusado")
    for nome in ("lixo.json", "nao-existe.plan"):
        rc, ch, _ = roda(tfw, "apply", nome)
        checar(rc != 0 and not aplicou(ch), f"terraform apply {nome}: show falha ou JSON inválido -> recusa (fail closed)")
    rc, ch, _ = roda(tfw, "plan", "-out=p", guard_rc=1)
    checar(rc != 0 and ch == [], "terraform plan sem NAS: recusado pelo guard antes do binário real")
    rc, ch, _ = roda(tfw, "apply", "ok.json", guard_rc=1)
    checar(rc != 0 and ch == [], "terraform apply sem NAS: recusado pelo guard")
    rc, ch, _ = roda(tfw, "state", "list", guard_rc=1)
    checar(rc != 0 and ch == [], "terraform state (subcomando não isento): recusado sem NAS")
    for args in (["version"], ["-version"], ["fmt", "-check"], ["validate"], [f"-chdir={stack}", "validate"]):
        rc, ch, _ = roda(tfw, *args, guard_rc=1)
        checar(rc == 0 and ch == [" ".join(args)], f"terraform {' '.join(args)}: isento do guard (não toca state)")
    # State do diretório EFETIVO (worktree do Orca, -chdir): link para o share ou recusa.
    wt_sem, wt_fora, wt_real = tmp / "wt_sem", tmp / "wt_fora", tmp / "wt_real"
    for w in (wt_sem, wt_fora, wt_real):
        w.mkdir()
    (tmp / "outro").mkdir()
    (tmp / "outro" / "terraform.tfstate").write_text("{}")
    (wt_fora / "terraform.tfstate").symlink_to(tmp / "outro" / "terraform.tfstate")
    (wt_real / "terraform.tfstate").write_text("{}")

    def roda_em(cwd, *args):
        rc_guard.write_text("0")
        log.write_text("")
        r = subprocess.run([str(tfw), *args], capture_output=True, text=True, env=env, cwd=cwd)
        return r.returncode, log.read_text().splitlines(), r.stderr

    wt_no_share = mnt / "wt_real_no_share"
    wt_no_share.mkdir()
    (wt_no_share / "terraform.tfstate").write_text("{}")
    rc, ch, err = roda_em(wt_no_share, "plan", "-out=p")
    checar(rc != 0 and ch == [], "worktree com arquivo REAL (mesmo dentro do share): só link vale -> recusado")
    for w, caso in ((wt_sem, "sem o link"), (wt_fora, "link para fora do share"), (wt_real, "arquivo real")):
        for args in (["plan", "-out=p"], ["state", "list"], ["apply", "ok.json"]):
            rc, ch, err = roda_em(w, *args)
            checar(rc != 0 and ch == [] and "terraform.tfstate" in err,
                   f"worktree {caso}: terraform {args[0]} recusado (state seria VAZIO)")
    rc, ch, err = roda_em(stack, f"-chdir={wt_sem}", "plan")
    checar(rc != 0 and ch == [], "-chdir=<worktree sem link>: recusado mesmo com o $PWD certo (vale o diretório efetivo)")
    rc, ch, _ = roda_em(wt_sem, f"-chdir={stack}", "plan")
    checar(rc == 0 and ch == [f"-chdir={stack} plan"], "-chdir=<diretório com link certo>: passa mesmo com o $PWD sem link")
    rc, ch, _ = roda_em(stack, "plan", "-out=p")
    checar(rc == 0 and ch == ["plan -out=p"], "diretório com link certo: plan passa")
    rc, ch, _ = roda_em(wt_sem, "init")
    checar(rc == 0 and ch == ["init"], "init numa worktree nova (sem link ainda): passa (backend local, não lê state)")

    # Wrapper com o guard REAL: o diretório efetivo (-chdir) chega ao guard.
    tfw_g = executavel(tmp / "terraform-guard-real", render("terraform-wrapper.sh.j2", orca_guard_bin=str(guard),
                                                             orca_terraform_real=str(tf_falso), orca_nas_mountpoint=str(mnt)))
    tf_dir = "IaC/terraform/proxmox"
    log.write_text("")
    r = subprocess.run([str(tfw_g), f"-chdir={wt_parcial / tf_dir}", "plan"], capture_output=True, text=True, env=env, cwd=wt_ok)
    checar(r.returncode != 0 and log.read_text() == "" and "homelab-guard" in r.stderr,
           "terraform -chdir=<worktree parcial> a partir de worktree ok: o guard confere o -chdir e recusa")
    log.write_text("")
    r = subprocess.run([str(tfw_g), f"-chdir={wt_ok / tf_dir}", "plan"], capture_output=True, text=True, env=env, cwd=wt_parcial)
    checar(r.returncode == 0 and log.read_text().splitlines() == [f"-chdir={wt_ok / tf_dir} plan"],
           f"terraform -chdir=<worktree ok> a partir de worktree parcial: passa (veio {r.returncode}: {r.stderr.strip()})")
    apw_g = executavel(tmp / "ansible-playbook-guard-real", render("ansible-playbook-wrapper.sh.j2", orca_guard_bin=str(guard),
                                                                    orca_ansible_real=str(ap_falso), orca_ansible_chave=CHAVE_TESTE))
    log.write_text("")
    r = subprocess.run([str(apw_g), "playbooks/x.yml"], capture_output=True, text=True, env=env, cwd=wt_parcial / "IaC/ansible")
    checar(r.returncode != 0 and log.read_text() == "", "ansible-playbook numa worktree parcial: recusado pelo guard")

    rc, ch, _ = roda(apw, "playbooks/x.yml", "--check", guard_rc=1)
    checar(rc != 0 and ch == [], "ansible-playbook sem NAS: recusado pelo guard")
    rc, ch, _ = roda(apw, "playbooks/x.yml", "--check")
    checar(rc == 0 and ch == [f"AP -e ansible_ssh_private_key_file={CHAVE_TESTE} playbooks/x.yml --check"],
           f"ansible-playbook com NAS: chama o real com a chave do CT e os mesmos args depois (veio {ch})")

# --- DOCKER-USER no CT do Orca (porta publicada pelo Docker passa por fora do UFW) ---
# Template próprio (o do Swarm fica intocado). Render real + avaliação da chain
# na ordem: a primeira regra que casa decide; fim da chain devolve (RETURN).
import ipaddress  # noqa: E402

du_tpl = "templates/orca/ufw-docker-user.rules.j2"
ORIGENS = ["198.51.100.0/24", "203.0.113.0/25"]
du = render("ufw-docker-user.rules.j2", traefik_admin_cidrs=ORIGENS, orca_if_externa="eth9") if (RAIZ / du_tpl).is_file() else ""
checar(bool(du), f"existe {du_tpl}")
du_linhas = [l.strip() for l in du.splitlines() if l.strip() and not l.strip().startswith("#")]
checar(du_linhas[:2] == ["*filter", ":DOCKER-USER - [0:0]"] and du_linhas[-1:] == ["COMMIT"],
       "DOCKER-USER: bloco *filter que declara a chain (ufw reload a reconstrói, sem duplicar) e fecha com COMMIT")
du_regras = [l for l in du_linhas if l.startswith("-A DOCKER-USER")]
checar(bool(du_regras) and du_regras[-1] == "-A DOCKER-USER -j RETURN", "DOCKER-USER: a chain termina em RETURN")


def du_decide(origem, iface, estado):
    for r in du_regras:
        tk = r.split()
        def opt(o):
            return tk[tk.index(o) + 1] if o in tk else None
        st = opt("--ctstate")
        if st and estado not in st.split(","):
            continue
        i = opt("-i")
        if i and not (iface == i or (i.endswith("+") and iface.startswith(i[:-1]))):
            continue
        src = opt("-s")
        if src and ipaddress.ip_address(origem) not in ipaddress.ip_network(src):
            continue
        return opt("-j")
    return "RETURN"


CASOS_DU = (
    ("conexão estabelecida de fora (resposta)", ("192.0.2.77", "eth9", "ESTABLISHED"), "RETURN"),
    ("relacionada de fora", ("192.0.2.77", "eth9", "RELATED"), "RETURN"),
    ("nova de origem autorizada (1ª faixa)", ("198.51.100.20", "eth9", "NEW"), "RETURN"),
    ("nova de origem autorizada (2ª faixa)", ("203.0.113.5", "eth9", "NEW"), "RETURN"),
    ("nova de fora da allowlist pela interface externa", ("203.0.113.200", "eth9", "NEW"), "DROP"),
    ("nova vinda do docker0", ("198.51.100.2", "docker0", "NEW"), "RETURN"),
    ("nova vinda de bridge do compose (br-+)", ("198.51.100.3", "br-1a2b3c", "NEW"), "RETURN"),
)
for nome, args, esperado in CASOS_DU:
    veio = du_decide(*args) if du_regras else None
    checar(veio == esperado, f"DOCKER-USER: {nome} -> {esperado} (veio {veio})")
drops = [r for r in du_regras if r.endswith("-j DROP")]
checar(len(drops) == 1 and "-i eth9" in drops[0], "DOCKER-USER: um DROP, só para o que entra pela interface externa")
du_t = [t for t in play_ct.get("tasks") or [] if "ufw-docker-user.rules.j2" in str(t)]
checar(len(du_t) == 1 and str((du_t[0].get("ansible.builtin.blockinfile") or {}).get("path")) == "/etc/ufw/after.rules",
       "09: DOCKER-USER do CT gravado no /etc/ufw/after.rules (persiste no boot, antes do dockerd)")
if du_t:
    mk = str(du_t[0]["ansible.builtin.blockinfile"].get("marker", ""))
    checar("{mark}" in mk and "orca" in mk.lower() and "tasks/docker_user_rules.yml" not in mk,
           "09: marcador próprio do CT do Orca (não colide com o bloco do Swarm)")
    checar(str((du_t[0].get("vars") or {}).get("orca_if_externa")) == "{{ ansible_facts.default_ipv4.interface }}",
           "09: interface externa = a da rota padrão (fato)")
    i_du = [i for i, t in enumerate(tasks) if t is du_t[0]][0]
    checar(bool(idx_enable) and idx_enable[0] < i_du, "09: DOCKER-USER depois do UFW habilitado")
checar(any("iptables -S DOCKER-USER" in str(modulo(t, "command") or "") for t in tasks)
       and any(modulo(t, "assert") and "ESTABLISHED" in str(modulo(t, "assert").get("that")) for t in tasks),
       "09: confere a chain CARREGADA (ufw reload sai 0 mesmo recusando o bloco)")
# Chain certa e nunca percorrida não fecha nada: confere o salto da FORWARD.
fw = [t for t in tasks if str(modulo(t, "command") or "").strip() == "iptables -S FORWARD"]
checar(len(fw) == 1 and fw[0].get("changed_when") is False and fw[0].get("check_mode") is False
       and "ferramentas" in (fw[0].get("tags") or []), "09: lê a FORWARD carregada (sem mudança, roda no --check, tag ferramentas)")
if fw:
    reg = fw[0].get("register")
    salto = [str(x) for t in tasks if modulo(t, "assert") for x in (modulo(t, "assert").get("that") or [])
             if "FORWARD" in str(x) and str(reg) in str(x)]

    def com_forward(linhas):
        return len(salto) == 1 and bool(avalia(salto[0], **{reg: {"stdout_lines": linhas}}))

    checar(com_forward(["-P FORWARD DROP", "-A FORWARD -j DOCKER-USER", "-A FORWARD -j DOCKER-FORWARD"])
           and not com_forward(["-P FORWARD DROP", "-A FORWARD -j DOCKER-FORWARD"])
           and not com_forward(["-A FORWARD -i eth9 -j DOCKER-USER"]),
           "09: assert exige o salto `-A FORWARD -j DOCKER-USER` (sem ele, ou só condicional, falha)")

# --- Repo público: nenhum hostname, usuário ou VMID real do CT do Orca ---
# Os valores reais vivem em arquivo local (terraform.tfvars, group_vars/orca/
# 99-local.yml). Varre os arquivos rastreados e os novos não ignorados, nome e
# conteúdo. Os padrões e as isenções vêm de .githooks/literais-orca.local.txt
# (gitignorado, mesmo molde do secret-patterns.local.txt): no repo não fica
# valor, fragmento nem lista de onde ele aparece. Formato no .example ao lado.
LITERAIS_LOCAIS = ".githooks/literais-orca.local.txt"
# Rótulo VMID: o número só conta em linha que fala de CT (número solto é ruído).
CONTEXTO_VMID = re.compile(r"(?i)vm_?id|ctids?\b|\bct\b|\bpct\b|\blxc\b|container|\b210\b")


def ler_literais(caminho):
    """`rótulo %% regex %% caminhos-isentos` por linha; None sem o arquivo."""
    if not caminho.is_file():
        return None
    padroes = []
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        if not linha.strip() or linha.lstrip().startswith("#"):
            continue
        rot, rx, isentos = ([c.strip() for c in linha.split("%%", 2)] + ["", ""])[:3]
        padroes.append((rot, re.compile(rx), re.compile(isentos) if isentos else None))
    return padroes


def varrer_literais(raiz_repo, padroes):
    achados = []
    nomes = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=raiz_repo,
                           capture_output=True, check=True).stdout.decode().split("\0")
    for rel in filter(None, nomes):
        caminho = raiz_repo / rel
        if not caminho.exists() and not caminho.is_symlink():
            continue  # rastreado mas apagado na árvore (renomeado): sai no commit
        valem = [(rot, rx, rot.upper().startswith("VMID")) for rot, rx, isento in padroes
                 if not (isento and isento.search(rel))]
        for rot, rx, vmid in valem:
            if not vmid and rx.search(rel):
                achados.append(f"{rel}: {rot} no nome do arquivo")
        if caminho.is_symlink() or not caminho.is_file():
            continue  # links locais apontam para dado real: nunca lidos
        texto = caminho.read_bytes().decode("utf-8", "ignore")
        for n, linha in enumerate(texto.splitlines(), 1):
            for rot, rx, vmid in valem:
                if rx.search(linha) and (not vmid or CONTEXTO_VMID.search(linha)):
                    achados.append(f"{rel}:{n}: {rot}")
    return achados


# A lógica, com termos sintéticos num repo temporário (roda também na CI).
with tempfile.TemporaryDirectory() as tmp:
    rp = Path(tmp)
    (rp / ".githooks").mkdir()
    (rp / "docs").mkdir()
    (rp / "docs/a.md").write_text("texto com Zefiro-Teste no meio\n", encoding="utf-8")
    (rp / "docs/isento.md").write_text("zefiro-teste aqui é permitido\n", encoding="utf-8")
    (rp / "docs/vmid.md").write_text("tamanho 987\nvm_id = 987\n", encoding="utf-8")
    (rp / "docs/zefiro-teste.txt").write_text("nada\n", encoding="utf-8")
    (rp / "docs/limpo.md").write_text("usuario-ficticioX e nada mais\n", encoding="utf-8")
    (rp / ".gitignore").write_text(LITERAIS_LOCAIS + "\n", encoding="utf-8")
    git("init", "-q", "-b", "main", ".", cwd=rp)
    git("add", ".", cwd=rp)
    git("commit", "-q", "-m", "x", cwd=rp)
    checar(ler_literais(rp / LITERAIS_LOCAIS) is None, "literais: sem o arquivo local, nada a varrer (None)")
    (rp / LITERAIS_LOCAIS).write_text(
        "# comentário\n\nhostname%%(?i)zefiro-teste%%^docs/isento\\.md$\n"
        "usuário%%(?i)\\busuario-ficticio\\b%%\nVMID%%\\b987\\b%%\n", encoding="utf-8")
    sint = sorted(varrer_literais(rp, ler_literais(rp / LITERAIS_LOCAIS)))
    checar(sint == ["docs/a.md:1: hostname", "docs/vmid.md:2: VMID", "docs/zefiro-teste.txt: hostname no nome do arquivo"],
           f"literais (sintético): acha termo em arquivo rastreado e no nome; isenção por caminho; VMID só com contexto; \\b respeitado (veio {sint})")

checar(subprocess.run(["git", "check-ignore", "-q", LITERAIS_LOCAIS], cwd=RAIZ.parents[1]).returncode == 0,
       f"{LITERAIS_LOCAIS} é ignorado pelo git (os padrões SÃO os valores reais)")
checar((RAIZ.parents[1] / f"{LITERAIS_LOCAIS}.example").is_file(), f"existe {LITERAIS_LOCAIS}.example (formato, sem valor real)")
padroes = ler_literais(RAIZ.parents[1] / LITERAIS_LOCAIS)
if padroes is None:
    print(f"  AVISO repo público: sem {LITERAIS_LOCAIS} — hostname/usuário/VMID real do CT do Orca NÃO verificado"
          f" (formato em {LITERAIS_LOCAIS}.example)")
else:
    achados = varrer_literais(RAIZ.parents[1], padroes)
    checar(not achados, "repo público: sem hostname/usuário/VMID real do CT do Orca fora das isenções locais"
           + ("" if not achados else " -> " + "; ".join(achados[:15]) + (f" (+{len(achados) - 15})" if len(achados) > 15 else "")))

sys.exit(1 if falhas else 0)
