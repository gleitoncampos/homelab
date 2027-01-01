#!/usr/bin/env python3
"""Gate do 11-metube-nas.yml: fila do share NEW montada no nó, entregue ao CT do node02 por mp0.

Trava o que, se mudar, quebra em silêncio:
- o `ignore_changes` do docker_swarm_node02 sem `mount_point`/`hook_script_file_id`
  faz o próximo `terraform apply` tirar o mp0 e o hookscript, sem erro;
- a origem do mp0 é o próprio ponto de montagem da fila (prefixpath do cifs),
  não um subdiretório dele: sem NAS ele existe vazio e o worker do Swarm sobe;
- o ponto de montagem fica imutável (+i) desmontado: gravação sem NAS falha;
- uid/gid do mount sem deslocamento só valem para CT privilegiado;
- VMID/hostname dos defaults têm de ser os do main.tf;
- credencial 0600 com `no_log`, senha reaproveitada de `kamartaj_smb_password`;
- mp0 e hookscript só gravados se livres (assert antes do `pct set`), reboot só
  com o mp0 pendente.
Os asserts são avaliados com o Jinja, como o Ansible avalia `that`.
"""
import re
import subprocess
import sys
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


def achatar(tasks):
    for t in tasks or []:
        if "block" in t:
            yield from achatar(t["block"])
        else:
            yield t


def modulo(t, nome):
    return t.get(f"ansible.builtin.{nome}", t.get(nome))


# --- Terraform: docker_swarm_node02 ---
tf = (RAIZ.parent / "terraform/proxmox/main.tf").read_text(encoding="utf-8")
m = re.search(r'resource "proxmox_virtual_environment_container" "docker_swarm_node02" \{(.*?)\n\}', tf, re.S)
no2 = m.group(1) if m else ""
checar(bool(no2), "main.tf tem o docker_swarm_node02")
ic = re.search(r"ignore_changes\s*=\s*\[([^\]]*)\]", no2)
checar(ic is not None and {"operating_system", "features", "mount_point", "hook_script_file_id"}
       <= set(re.findall(r"\w+", ic.group(1))),
       "main.tf: docker_swarm_node02 ignora operating_system, features, mount_point e hook_script_file_id")
checar(re.search(r"^\s*prevent_destroy\s*=\s*true\b", no2, re.M) is not None, "main.tf: docker_swarm_node02 mantém prevent_destroy")
checar(re.search(r"^\s*unprivileged\s*=\s*false\b", no2, re.M) is not None,
       "main.tf: docker_swarm_node02 privilegiado (uid/gid do mount sem +100000)")
vm_tf = re.search(r"^\s*vm_id\s*=\s*(\d+)\s*$", no2, re.M)
hn_tf = re.search(r'^\s*hostname\s*=\s*"([^"]+)"', no2, re.M)

# --- Defaults ---
d = yaml.safe_load(ler("inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
checar(vm_tf is not None and d.get("metube_vmid") == int(vm_tf.group(1)), "metube_vmid = vm_id do docker_swarm_node02")
checar(hn_tf is not None and d.get("metube_hostname") == hn_tf.group(1), "metube_hostname = hostname do docker_swarm_node02")
for k in ("metube_nas_host", "metube_nas_user"):
    checar(d.get(k) == "TROCAR", f"{k} é TROCAR (valor real no 99-local.yml)")
checar(d.get("metube_nas_share") == "NEW", "metube_nas_share: NEW")
checar(d.get("metube_pve_fila_dir") == "/mnt/nas-vibe-fila", "metube_pve_fila_dir: /mnt/nas-vibe-fila")
checar(d.get("metube_fila_subdir") == "vibe/fila", "metube_fila_subdir: vibe/fila (só a fila é montada)")
checar(d.get("metube_fila_mountpoint") == "/mnt/vibe-fila", "metube_fila_mountpoint: /mnt/vibe-fila")

# --- Playbook ---
plays = yaml.safe_load(ler("playbooks/11-metube-nas.yml")) or []
checar(len(plays) == 2 and plays[0].get("hosts") == "proxmox" and plays[1].get("hosts") == "omv",
       "11 tem dois plays: nó (proxmox) e NAS (omv)")
play = plays[0] if plays else {}
pv = play.get("vars") or {}
tasks = list(achatar(play.get("tasks")))

pre = list(achatar(play.get("pre_tasks")))
vv = [t for t in pre if "validate_vault.yml" in str(modulo(t, "include_tasks") or "")]
checar(len(vv) == 1 and (vv[0].get("vars") or {}).get("required_secrets") == ["kamartaj_smb_password"],
       "pre_tasks valida só kamartaj_smb_password do vault (sem variável nova)")


def idx(pred):
    return [i for i, t in enumerate(tasks) if pred(t)]


def that_de(t):
    a = modulo(t, "assert") or {}
    v = a.get("that")
    return v if isinstance(v, list) else [v] if v else []


stat_conf = idx(lambda t: "/etc/pve/lxc/{{ metube_vmid }}.conf" in str(modulo(t, "stat") or ""))
fim_host = idx(lambda t: modulo(t, "meta") == "end_host")
checar(bool(stat_conf) and bool(fim_host) and stat_conf[0] < fim_host[0] <= 2,
       "só segue no nó onde /etc/pve/lxc/<vmid>.conf existe (end_host no início)")
existe = idx(lambda t: modulo(t, "assert") and t.get("run_once") is True and "_metube_ct_conf" in str(that_de(t)))
checar(bool(existe) and bool(fim_host) and existe[0] < fim_host[0],
       "falha (run_once) se nenhum nó tem o CT, antes do end_host")
checar(bool(idx(lambda t: modulo(t, "assert") and {"metube_nas_host != 'TROCAR'", "metube_nas_user != 'TROCAR'"}
                <= set(map(str, that_de(t))))), "assert recusa metube_nas_host/metube_nas_user TROCAR")

MUTA = ("apt", "copy", "file", "template", "systemd")
mut = idx(lambda t: any(modulo(t, x) is not None for x in MUTA) or t.get("ansible.posix.mount")
          or (modulo(t, "command") is not None and t.get("changed_when") is not False))
hn = idx(lambda t: modulo(t, "assert") and "metube_hostname" in str(that_de(t)) and "_metube_ct_cfg.stdout" in str(that_de(t)))
priv = idx(lambda t: modulo(t, "assert") and "unprivileged" in str(that_de(t)))
checar(bool(hn) and bool(mut) and hn[0] < mut[0], "hostname do CT conferido antes de qualquer mutação")
checar(bool(priv) and bool(mut) and priv[0] < mut[0], "CT privilegiado conferido antes de qualquer mutação")

ja = Environment(undefined=StrictUndefined)
ja.tests["search"] = lambda v, pat: re.search(pat, str(v)) is not None
ja.filters["regex_escape"] = re.escape


def avalia(expr, **v):
    return bool(ja.compile_expression(str(expr).strip())(**v))


if priv:
    t_p = tasks[priv[0]]
    cfg = "arch: amd64\nhostname: docker-swarm-node02\n"
    checar(all(avalia(x, _metube_ct_cfg={"stdout": cfg}) for x in that_de(t_p)), "privilegiado: CT sem `unprivileged` -> passa")
    checar(not all(avalia(x, _metube_ct_cfg={"stdout": cfg + "unprivileged: 1"}) for x in that_de(t_p)),
           "privilegiado: CT com `unprivileged: 1` -> falha")

cred = [t for t in tasks if str((modulo(t, "copy") or {}).get("dest", "")) == "{{ _credencial }}"]
checar(pv.get("_credencial") == "/root/.smb-metube" and len(cred) == 1, "credencial em /root/.smb-metube")
if cred:
    c = modulo(cred[0], "copy")
    checar(str(c.get("mode")) == "0600" and c.get("owner") == "root", "credencial: root, 0600")
    checar("{{ kamartaj_smb_password }}" in str(c.get("content", "")), "credencial: senha de kamartaj_smb_password")
    checar(cred[0].get("no_log") is True and cred[0].get("diff") is False, "credencial: no_log e diff: false")

mnt = [t for t in tasks if t.get("ansible.posix.mount")]
checar(len(mnt) == 1, "uma entrada de fstab")
if mnt:
    mm = mnt[0]["ansible.posix.mount"]
    opts = str(mm.get("opts", "")).strip()
    checar(opts == "credentials={{ _credencial }},uid=1001,gid=100,file_mode=0664,dir_mode=02775,iocharset=utf8,vers=3.0,noauto,nofail,_netdev",
           "fstab: opções exatas (uid 1001/gid 100 sem +100000, dir_mode octal com 0, noauto, nofail, sem senha)")
    checar(mm.get("state") == "present" and mm.get("fstype") == "cifs"
           and mm.get("path") == "{{ metube_pve_fila_dir }}"
           and mm.get("src") == "//{{ metube_nas_host }}/{{ metube_nas_share }}/{{ metube_fila_subdir }}",
           "fstab: cifs //host/share/<fila> (prefixpath) em metube_pve_fila_dir, só declarado (quem monta é a unit)")

# Ponto de montagem imutável, só desmontado (montado, o chattr iria no CIFS).
imut = [t for t in tasks if str((modulo(t, "file") or {}).get("path", "")) == "{{ metube_pve_fila_dir }}"]
checar(len(imut) == 1 and "+i" in str(modulo(imut[0], "file").get("attributes", ""))
       and modulo(imut[0], "file").get("state") == "directory",
       "ponto de montagem criado com attributes +i (gravação sem NAS falha)")
checar(len(imut) == 1 and "_nas_montado.rc != 0" in str(imut[0].get("when")), "+i só com a fila desmontada")

# mp0: origem é o PRÓPRIO ponto de montagem (existe vazio sem NAS), assert de
# livre-ou-igual e fila montada antes do pct set.
ORIGEM = "{{ metube_pve_fila_dir }},mp={{ metube_fila_mountpoint }}"
cmd_mp = [str(modulo(t, "command") or "") for t in tasks if " -mp0 " in str(modulo(t, "command") or "")]
checar(cmd_mp == ["pct set {{ metube_vmid }} -mp0 " + ORIGEM],
       "mp0: origem é metube_pve_fila_dir (o ponto de montagem), não um subdiretório")
set_mp = idx(lambda t: " -mp0 " in str(modulo(t, "command") or ""))
ass_mp = idx(lambda t: modulo(t, "assert") and "^mp0: " in str(that_de(t)))
espera = idx(lambda t: "findmnt -rn --mountpoint {{ metube_pve_fila_dir }}" in str(modulo(t, "command") or "")
             and t.get("register") == "_nas_agora")
ass_fila = idx(lambda t: modulo(t, "assert") and "_nas_agora.rc == 0" in map(str, that_de(t)))
checar(len(set_mp) == 1 and bool(ass_mp) and ass_mp[0] < set_mp[0], "mp0: assert livre-ou-igual antes do pct set")
checar(bool(espera) and bool(ass_fila) and bool(set_mp) and espera[0] < ass_fila[0] < set_mp[0],
       "mp0: espera e assert da fila montada (findmnt no ponto novo) antes do pct set")
if ass_mp and set_mp:
    t_a = tasks[ass_mp[0]]
    mp0 = "/mnt/nas-vibe-fila,mp=/mnt/vibe-fila"
    ctx = {"_mp0": mp0}

    def mp_ok(saida):
        return all(avalia(x, _metube_ct_cfg={"stdout": saida}, **ctx) for x in that_de(t_a))

    checar(mp_ok("hostname: x\n"), "mp0 assert: sem mp0 -> passa")
    checar(mp_ok(f"hostname: x\nmp0: {mp0}\n"), "mp0 assert: mp0 igual -> passa")
    checar(not mp_ok("hostname: x\nmp0: /outro,mp=/y\n"), "mp0 assert: outro mp0 -> falha")
    checar(str((t_a.get("vars") or {}).get("_mp0")) == ORIGEM,
           "mp0 assert compara com o mesmo valor do pct set")
    checar("^mp0:" in str(tasks[set_mp[0]].get("when")), "pct set mp0 só sem mp0")

# Hookscript próprio, assert antes do pct set.
checar(pv.get("_hookscript") == "local:snippets/metube-pre-start.sh", "_hookscript: local:snippets/metube-pre-start.sh")
checar(isinstance(pv.get("_hook_espera_s"), int) and 0 < pv["_hook_espera_s"] <= 300, "teto de espera do hookscript (≤ 300 s, como no 09)")
set_hk = idx(lambda t: "pct set {{ metube_vmid }} --hookscript {{ _hookscript }}" in str(modulo(t, "command") or ""))
ass_hk = idx(lambda t: modulo(t, "assert") and "^hookscript:" in str(that_de(t)))
checar(len(set_hk) == 1 and bool(ass_hk) and ass_hk[0] < set_hk[0], "hookscript: assert livre-ou-igual antes do pct set")
tpl_hk = [t for t in tasks if str((modulo(t, "template") or {}).get("dest", "")) == "/var/lib/vz/snippets/metube-pre-start.sh"]
checar(len(tpl_hk) == 1 and str(modulo(tpl_hk[0], "template").get("mode")) == "0755", "hookscript instalado em snippets, 0755")

# Reboot só com o mp0 pendente (lido com --current).
cur = idx(lambda t: "pct config {{ metube_vmid }} --current" in str(modulo(t, "command") or ""))
rb = idx(lambda t: "pct reboot {{ metube_vmid }}" in str(modulo(t, "command") or ""))
checar(len(rb) == 1 and bool(cur) and cur[0] < rb[0] and "_metube_ct_atual" in str(tasks[rb[0]].get("when"))
       and "^mp0:" in str(tasks[rb[0]].get("when")), "reboot do CT só se o mp0 não está em vigor (--current)")

# --- 2º play: fila e .tmp com 02775 em cada disco do pool (sem UUID no repo) ---
nas = plays[1] if len(plays) > 1 else {}
nv = nas.get("vars") or {}
nt = list(achatar(nas.get("tasks")))
br = [t for t in nt if "user.mergerfs.branches" in str(modulo(t, "command") or "")]
checar(len(br) == 1 and br[0].get("changed_when") is False and br[0].get("check_mode") is False,
       "NAS: discos lidos do xattr do mergerfs (leitura, roda no check)")
checar("dev-disk-by-uuid-" not in yaml.safe_dump(nas).replace("^/srv/dev-disk-by-uuid-[^/]+$", ""),
       "NAS: nenhum disco literal no play (só o padrão do assert)")
checar(nv.get("_fila_dirs") == ["", ".tmp"], "NAS: fila e .tmp (TEMP_DIR do MeTube)")
pai = [t for t in nt if "_fila_pai.results" in str(that_de(t))]
fs = [t for t in nt if modulo(t, "file")]
checar(len(fs) == 1 and bool(pai) and nt.index(pai[0]) < nt.index(fs[0]),
       "NAS: exige o pai da fila em cada disco antes de criar")
if fs:
    f = modulo(fs[0], "file")
    checar(f.get("state") == "directory" and str(f.get("mode")) == "02775"
           and str(f.get("owner")) == "1001" and str(f.get("group")) == "100" and "recurse" not in f,
           "NAS: directory 1001:100 02775, sem recurse")
    checar("product(_fila_dirs)" in str(fs[0].get("loop")), "NAS: cada disco × cada pasta")

# --- Templates ---
hook = ler("templates/nas/nas-pre-start.sh.j2")
unit = ler("templates/metube/nas-vibe-fila-mount.service.j2")
checar(re.search(r"\bexit\s+[1-9]", hook) is None, "hookscript nunca sai com erro (rc != 0 aborta o start)")
checar("smb2" in hook and '"/etc/pve/lxc/$1.conf"' in hook and "/mnt/nas-" in hook,
       "hookscript espera o tipo smb2 em cada origem de mpN sob /mnt/nas- (a fila inclusa)")
checar(pv.get("_hook_espera_s") is not None and "{{ nas_hook_espera_s }}" in hook
       and (tpl_hk and (tpl_hk[0].get("vars") or {}).get("nas_hook_espera_s") == "{{ _hook_espera_s }}"),
       "hookscript: template nas/nas-pre-start.sh.j2 com o teto do play")
checar("--mountpoint {{ metube_pve_fila_dir }}" in unit and "metube_pve_nas_dir" not in unit, "unit monta metube_pve_fila_dir")
checar(re.search(r"^After=.*pve-guests", unit, re.M) is None, "unit sem After=pve-guests (impasse com o hookscript)")
checar(re.search(r"^Restart=on-failure\s*$", unit, re.M) is not None and re.search(r"^StartLimitIntervalSec=0\s*$", unit, re.M) is not None,
       "unit com retentativa sem limite")
render = Environment(undefined=StrictUndefined, keep_trailing_newline=True).from_string(hook).render(
    nas_hook_espera_s=300)
checar(subprocess.run(["bash", "-n"], input=render, text=True).returncode == 0, "hookscript renderizado passa em bash -n")
r = subprocess.run(["bash", "-s", "201", "post-stop"], input=render, text=True, capture_output=True)
checar(r.returncode == 0 and not r.stderr, "hookscript: fase diferente de pre-start sai 0 sem esperar")

# --- Vault ---
checar(re.search(r"^kamartaj_smb_password:", ler("inventories/vault.yml.example"), re.M) is not None,
       "vault.yml.example declara kamartaj_smb_password")

sys.exit(1 if falhas else 0)
