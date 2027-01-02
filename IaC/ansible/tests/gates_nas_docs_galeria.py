#!/usr/bin/env python3
"""Gate do 12-nas-documentos-galeria.yml: shares paperless, galeria e triagem montados no nó, entregues aos CTs por mpN.

Trava o que, se mudar, quebra em silêncio:
- o `ignore_changes` do docker_swarm_node01 sem `mount_point`/`hook_script_file_id`
  faz o próximo `terraform apply` tirar o mp0 e o hookscript, sem erro;
- VMID/hostname de nas_docs_cts têm de ser os do main.tf;
- o mpN do CT 201 não pode ser o mp0 do MeTube (11), nem repetir entre shares;
- a triagem é só leitura no CIFS (`ro`) e no mpN (`ro=1`), com o usuário triagem-ro;
- o hookscript do CT 201 é o mesmo arquivo e o mesmo template/teto do 11: os
  dois plays gravam o mesmo conteúdo, e o rerun de um não desfaz o outro;
- o hookscript espera toda origem de mpN sob /mnt/nas- (inclusive pendente);
- credencial 0600 com `no_log`; mpN e hookscript só gravados se livres; reboot
  só com mpN pendente, um nó por vez (serial: 1).
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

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


def modulo(t, nome):
    return t.get(f"ansible.builtin.{nome}", t.get(nome))


# --- Terraform ---
tf = (RAIZ.parent / "terraform/proxmox/main.tf").read_text(encoding="utf-8")
literais = {}
for rec in ("docker_swarm_node01", "docker_swarm_node02"):
    m = re.search(r'resource "proxmox_virtual_environment_container" "' + rec + r'" \{(.*?)\n\}', tf, re.S)
    corpo = m.group(1) if m else ""
    checar(bool(corpo), f"main.tf tem o {rec}")
    ic = re.search(r"ignore_changes\s*=\s*\[([^\]]*)\]", corpo)
    checar(ic is not None and {"mount_point", "hook_script_file_id"} <= set(re.findall(r"\w+", ic.group(1))),
           f"main.tf: {rec} ignora mount_point e hook_script_file_id")
    checar(re.search(r"^\s*unprivileged\s*=\s*false\b", corpo, re.M) is not None, f"main.tf: {rec} privilegiado")
    vm = re.search(r"^\s*vm_id\s*=\s*(\d+)\s*$", corpo, re.M)
    hn = re.search(r'^\s*hostname\s*=\s*"([^"]+)"', corpo, re.M)
    if vm and hn:
        literais[int(vm.group(1))] = hn.group(1)

# --- Defaults ---
d = yaml.safe_load(ler("inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
checar(d.get("nas_docs_host") == "{{ metube_nas_host }}", "nas_docs_host = metube_nas_host (endereço real só no 99-local)")
cts = d.get("nas_docs_cts") or []
por_vmid = {c.get("vmid"): c for c in cts}
checar(set(por_vmid) == {200, 201}, "nas_docs_cts: CTs 200 e 201")
for v, c in por_vmid.items():
    checar(literais.get(v) == c.get("hostname"), f"CT {v}: hostname = o do main.tf")
shares = {s["share"]: (c["vmid"], s) for c in cts for s in c.get("shares", [])}
checar(set(shares) == {"paperless", "galeria", "triagem", "homelab-local", "vision-midia", "darkhold"},
       "shares: paperless, galeria, triagem, homelab-local, vision-midia, darkhold")
checar(shares.get("paperless", (0,))[0] == 200, "paperless vai ao CT 200")
checar(shares.get("galeria", (0,))[0] == 201 and shares.get("triagem", (0,))[0] == 201, "galeria e triagem vão ao CT 201")
# Stack vision (plano de 25/12/2026): o Orca no Swarm lê e grava no mesmo share do
# CT do Orca, no mesmo caminho (orca_nas_mountpoint), com o usuário do 00-omv-setup.
hl = shares.get("homelab-local", (0, {}))
checar(hl[0] == 201 and hl[1].get("user") == "homelab-local" and hl[1].get("segredo") == "homelab_local_smb_password"
       and hl[1].get("destino") == "/mnt/homelab-local", "homelab-local: CT 201, usuário do 00-omv-setup, em /mnt/homelab-local")
# Sem leitura para outros uids do CT (como o 09): só o dono, uid padrão 1000.
checar(hl[1].get("file_mode") == "0600" and hl[1].get("dir_mode") == "0700" and "uid" not in hl[1],
       "homelab-local: uid 1000, 0600/0700")
vm = shares.get("vision-midia", (0, {}))
checar(vm[0] == 201 and vm[1].get("user") == "vision-midia" and vm[1].get("segredo") == "vision_midia_smb_password"
       and vm[1].get("destino") == "/mnt/vision-midia" and vm[1].get("uid") == 10001
       and vm[1].get("file_mode") == "0600" and vm[1].get("dir_mode") == "0700",
       "vision-midia: CT 201, usuário próprio, uid do Muse (10001), 0600/0700, em /mnt/vision-midia")
omv = ler("playbooks/00-omv-setup.yml")
checar(re.search(r"- name: vision-midia\n\s+comment: .*\n\s+user: vision-midia\n", omv) is not None
       and re.search(r"- name: vision-midia\n\s+segredo: vision_midia_smb_password\n", omv) is not None,
       "00-omv-setup: share vision-midia só do usuário vision-midia")
# Cofre do Obsidian: o Syncthing do CT 200 o sincroniza com o PC. Só o uid dele (1000).
dk = shares.get("darkhold", (0, {}))
checar(dk[0] == 200 and dk[1].get("user") == "darkhold" and dk[1].get("segredo") == "darkhold_smb_password"
       and dk[1].get("destino") == "/mnt/darkhold" and dk[1].get("ro") is False and "uid" not in dk[1]
       and dk[1].get("file_mode") == "0600" and dk[1].get("dir_mode") == "0700",
       "darkhold: CT 200, usuário próprio, uid 1000, 0600/0700, em /mnt/darkhold, leitura e escrita")
checar(re.search(r"- name: darkhold\n\s+comment: .*\n\s+user: darkhold\n", omv) is not None
       and re.search(r"- name: darkhold\n\s+segredo: darkhold_smb_password\n", omv) is not None,
       "00-omv-setup: share darkhold só do usuário darkhold")
tri = shares.get("triagem", (0, {}))[1]
checar(tri.get("ro") is True and tri.get("user") == "triagem-ro" and tri.get("segredo") == "triagem_ro_smb_password",
       "triagem: ro, usuário triagem-ro")
checar(all(s.get("ro") is False for n, (_, s) in shares.items() if n != "triagem"), "paperless e galeria: leitura e escrita")
for v, c in por_vmid.items():
    mps = [s["mp"] for s in c.get("shares", [])]
    checar(len(mps) == len(set(mps)) and all(re.fullmatch(r"mp\d+", m) for m in mps), f"CT {v}: mpN distintos")
checar("mp0" not in [s["mp"] for s in por_vmid.get(201, {}).get("shares", [])], "CT 201: não usa o mp0 (fila do MeTube, 11)")
checar(por_vmid.get(201, {}).get("hookscript") == "metube-pre-start.sh", "CT 201: hookscript é o do 11 (um CT tem um só)")

# --- Playbook 12 ---
plays = yaml.safe_load(ler("playbooks/12-nas-documentos-galeria.yml")) or []
checar(len(plays) == 1 and plays[0].get("hosts") == "proxmox" and plays[0].get("serial") == 1,
       "12 tem um play, no grupo proxmox, serial: 1 (um nó por vez)")
play = plays[0] if plays else {}
pv = play.get("vars") or {}
tasks = play.get("tasks") or []
pre = play.get("pre_tasks") or []
vv = [t for t in pre if "validate_vault.yml" in str(modulo(t, "include_tasks") or "")]
checar(len(vv) == 1 and sorted((vv[0].get("vars") or {}).get("required_secrets") or [])
       == sorted(s["segredo"] for _, s in shares.values()), "pre_tasks valida as senhas de nas_docs_cts")


def idx(pred):
    return [i for i, t in enumerate(tasks) if pred(t)]


fim = idx(lambda t: modulo(t, "meta") == "end_host")
MUTA = ("apt", "copy", "file", "template", "systemd")
mut = idx(lambda t: any(modulo(t, x) is not None for x in MUTA) or t.get("ansible.posix.mount")
          or (modulo(t, "command") is not None and t.get("changed_when") is not False))
hn = idx(lambda t: modulo(t, "assert") and "item.item.hostname" in str(modulo(t, "assert").get("that"))
         and "unprivileged" in str(modulo(t, "assert").get("that")))
checar(bool(fim) and bool(mut) and fim[0] < mut[0], "end_host nos nós sem CT antes de qualquer mutação")
checar(bool(hn) and bool(mut) and hn[0] < mut[0], "hostname e CT privilegiado conferidos antes de qualquer mutação")

cred = [t for t in tasks if "/root/.smb-" in str((modulo(t, "copy") or {}).get("dest", ""))]
checar(len(cred) == 1, "uma tarefa de credencial")
if cred:
    c = modulo(cred[0], "copy")
    checar(str(c.get("mode")) == "0600" and c.get("owner") == "root", "credencial: root, 0600")
    checar(cred[0].get("no_log") is True and cred[0].get("diff") is False, "credencial: no_log e diff: false")

mnt = [t for t in tasks if t.get("ansible.posix.mount")]
checar(len(mnt) == 1, "uma entrada de fstab (por share)")
if mnt:
    mm = mnt[0]["ansible.posix.mount"]
    checar(str(mm.get("opts", "")).strip() ==
           "{{ 'ro,' if item.1.ro else '' }}credentials=/root/.smb-{{ item.1.user }},"
           "uid={{ item.1.uid | default(1000) }},gid={{ item.1.uid | default(1000) }},"
           "file_mode={{ item.1.file_mode | default('0664') }},dir_mode={{ item.1.dir_mode | default('02775') }},"
           "iocharset=utf8,vers=3.0,noauto,nofail,_netdev",
           "fstab: opções exatas (ro no share só leitura, uid/gid 1000 ou do share, modos do share ou 0664/02775, noauto, nofail, sem senha)")
    checar(mm.get("state") == "present" and mm.get("fstype") == "cifs"
           and mm.get("path") == "/mnt/nas-{{ item.1.share }}" and mm.get("src") == "//{{ nas_docs_host }}/{{ item.1.share }}",
           "fstab: cifs //host/<share> em /mnt/nas-<share>, só declarado")
    checar("register" not in mnt[0], "fstab: sem register (o umount decide pelo que está montado)")

# Opção nova num share montado: desmonta, a unit remonta e o CT reinicia. A
# decisão vem do que está montado (host e CT), não do fstab ter mudado: uma
# rodada que cai no meio converge na seguinte.
QUER = ("['ro' if _s.ro else 'rw', 'uid=' ~ (_s.uid | default(1000)), 'file_mode=' ~ (_s.file_mode | default('0664')), "
        "'dir_mode=' ~ (_s.dir_mode | default('02775'))]")
sonda = idx(lambda t: t.get("register") == "_montado")
checar(len(sonda) == 1 and "findmnt -rn -o OPTIONS --mountpoint /mnt/nas-{{ item.1.share }}" in str(modulo(tasks[sonda[0]], "command")),
       "sonda do host lê as opções do mount")
um = idx(lambda t: "umount" in str(modulo(t, "command") or ""))
if len(um) == 1:
    tu = tasks[um[0]]
    checar((modulo(tu, "command") or {}).get("argv") == ["timeout", "-k", "5", "30", "umount", "/mnt/nas-{{ item.item.1.share }}"],
           "umount com teto (timeout -k 5 30)")
    checar(bool(mnt) and tasks.index(mnt[0]) < um[0] and tu.get("loop") == "{{ _montado.results }}"
           and tu.get("register") == "_desmontado" and QUER in str((tu.get("vars") or {}).get("_quer"))
           and "item.rc == 0" in str(tu.get("when"))
           and "_quer | difference((item.stdout | trim).split(',')) | length > 0" in str(tu.get("when")),
           "desmonta o share montado com opções diferentes das declaradas")
else:
    checar(False, "uma task de umount")
noct = idx(lambda t: t.get("register") == "_no_ct")
acc = idx(lambda t: "_remontados + [item.item.0.vmid]" in str((modulo(t, "set_fact") or {}).get("_remontados")))
checar(len(noct) == 1 and "findmnt" in str(modulo(tasks[noct[0]], "command")) and "pct" in str(modulo(tasks[noct[0]], "command"))
       and "{{ item.1.destino }}" in str(modulo(tasks[noct[0]], "command")), "lê as opções do share de dentro do CT")
checar(len(acc) == 1 and bool(noct) and noct[0] < acc[0] and QUER in str((tasks[acc[0]].get("vars") or {}).get("_quer"))
       and "item.rc == 0" in str(tasks[acc[0]].get("when")), "CT que ainda vê opção antiga entra em _remontados")
ini = idx(lambda t: (modulo(t, "systemd") or {}).get("state") == "started")
checar(len(ini) == 1 and bool(um) and um[0] < ini[0] and "_desmontado.results[_i].changed" in str(tasks[ini[0]].get("when")),
       "a unit monta de novo o share desmontado")

imut = [t for t in tasks if (modulo(t, "file") or {}).get("attributes")]
checar(len(imut) == 1 and "+i" in str(modulo(imut[0], "file")["attributes"]) and "item.rc != 0" in str(imut[0].get("when")),
       "ponto de montagem +i, só desmontado")

MP = "/mnt/nas-{{ item.1.share }},mp={{ item.1.destino }}{{ ',ro=1' if item.1.ro else '' }}"
set_mp = idx(lambda t: "pct set {{ item.0.vmid }} -{{ item.1.mp }}" in str(modulo(t, "command") or ""))
ass_mp = idx(lambda t: modulo(t, "assert") and "item.1.mp" in str(modulo(t, "assert").get("that")))
espera = idx(lambda t: t.get("register") == "_agora")
checar(len(set_mp) == 1 and " ".join(str(modulo(tasks[set_mp[0]], "command")).split()).endswith(MP),
       "mpN: origem /mnt/nas-<share>, ro=1 no só leitura")
checar(len(ass_mp) == 1 and bool(set_mp) and ass_mp[0] < set_mp[0]
       and (tasks[ass_mp[0]].get("vars") or {}).get("_mp") == MP, "mpN: assert livre-ou-igual (mesmo valor) antes do pct set")
checar(bool(espera) and bool(set_mp) and espera[0] < set_mp[0], "mpN: espera pelo share montado antes do pct set")

# Asserts avaliados como o Ansible avalia `that`.
ja = Environment(undefined=StrictUndefined)
ja.tests["search"] = lambda v, pat: re.search(pat, str(v)) is not None
ja.filters["regex_escape"] = re.escape
if ass_mp:
    expr = ja.compile_expression(str(modulo(tasks[ass_mp[0]], "assert")["that"]).strip())
    item = [{"vmid": 201}, {"mp": "mp2"}]
    val = "/mnt/nas-triagem,mp=/mnt/triagem,ro=1"

    def ok(cfg):
        return bool(expr(_cfg_vmid={201: cfg}, item=item, _mp=val))

    checar(ok("mp0: /mnt/nas-vibe-fila,mp=/mnt/vibe-fila\n"), "mpN assert: mp2 livre -> passa")
    checar(ok(f"mp2: {val}\n"), "mpN assert: mp2 igual -> passa")
    checar(not ok("mp2: /outro,mp=/y\n"), "mpN assert: outro mp2 -> falha")

tpl_hk = [t for t in tasks if "/var/lib/vz/snippets/" in str((modulo(t, "template") or {}).get("dest", ""))]
checar(len(tpl_hk) == 1 and str(modulo(tpl_hk[0], "template").get("src", "")).endswith("templates/nas/nas-pre-start.sh.j2")
       and str(modulo(tpl_hk[0], "template").get("mode")) == "0755", "hookscript: template nas/nas-pre-start.sh.j2, 0755")
p11 = (yaml.safe_load(ler("playbooks/11-metube-nas.yml")) or [{}])[0]
checar(pv.get("_hook_espera_s") == (p11.get("vars") or {}).get("_hook_espera_s"),
       "hookscript: mesmo teto do 11 (conteúdo idêntico no CT 201)")
set_hk = idx(lambda t: "--hookscript" in str(modulo(t, "command") or ""))
ass_hk = idx(lambda t: modulo(t, "assert") and "^hookscript:" in str(modulo(t, "assert").get("that")))
checar(len(set_hk) == 1 and bool(ass_hk) and ass_hk[0] < set_hk[0], "hookscript: assert livre-ou-igual antes do pct set")

cur = idx(lambda t: "--current" in str(modulo(t, "command") or ""))
rb = idx(lambda t: "pct reboot" in str(modulo(t, "command") or ""))
checar(len(rb) == 1 and bool(cur) and cur[0] < rb[0], "reboot só depois de ler o --current")
checar(len(rb) == 1 and "item.item.vmid in _remontados" in str(tasks[rb[0]].get("when"))
       and bool(acc) and acc[0] < rb[0], "reboot também do CT com share remontado")
sw = idx(lambda t: "Swarm.LocalNodeState" in str(modulo(t, "command") or ""))
checar(bool(sw) and bool(rb) and rb[0] < sw[0], "espera o Swarm ativo no CT reiniciado antes do próximo nó")

# --- Templates ---
hook = ler("templates/nas/nas-pre-start.sh.j2")
unit = ler("templates/nas/nas-share-mount.service.j2")
checar(re.search(r"\bexit\s+[1-9]", hook) is None, "hookscript nunca sai com erro")
checar(re.search(r"^After=.*pve-guests", unit, re.M) is None, "unit sem After=pve-guests (impasse com o hookscript)")
checar(re.search(r"^Restart=on-failure\s*$", unit, re.M) is not None and re.search(r"^StartLimitIntervalSec=0\s*$", unit, re.M) is not None,
       "unit com retentativa sem limite")
render = Environment(undefined=StrictUndefined, keep_trailing_newline=True).from_string(hook).render(nas_hook_espera_s=300)
checar(subprocess.run(["bash", "-n"], input=render, text=True).returncode == 0, "hookscript renderizado passa em bash -n")

# A extração dos mpN, rodada numa conf de exemplo (pendente inclusa, rootfs e
# mp fora de /mnt/nas- fora).
sed = re.search(r"DIRS=\$\((sed .*?) \"/etc/pve/lxc/\$1\.conf\"", hook)
checar(sed is not None, "hookscript extrai os mpN com sed do /etc/pve/lxc/<vmid>.conf")
if sed:
    conf = ("hostname: docker-swarm-node02\nrootfs: local-lvm:vm-201-disk-0,size=40G\n"
            "mp0: /mnt/nas-vibe-fila,mp=/mnt/vibe-fila\nmp1: /mnt/nas-galeria,mp=/mnt/galeria\n"
            "mp3: /srv/outro,mp=/x\n[pve:pending]\nmp2: /mnt/nas-triagem,mp=/mnt/triagem,ro=1\n")
    with tempfile.NamedTemporaryFile("w", suffix=".conf") as f:
        f.write(conf)
        f.flush()
        out = subprocess.run(["bash", "-c", sed.group(1) + ' "$1" | sort -u', "_", f.name],
                             text=True, capture_output=True).stdout.split()
    checar(out == ["/mnt/nas-galeria", "/mnt/nas-triagem", "/mnt/nas-vibe-fila"],
           "hookscript: espera fila, galeria e triagem (pendente inclusa), ignora o resto")

# --- Vault ---
ex = ler("inventories/vault.yml.example")
for _, s in shares.values():
    checar(re.search(r"^" + s["segredo"] + r":", ex, re.M) is not None, f"vault.yml.example declara {s['segredo']}")

sys.exit(1 if falhas else 0)
