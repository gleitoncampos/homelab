#!/usr/bin/env python3
"""Gate do CT da agenda do segundo-cerebro-feeder (13-scf-agenda.yml).

Trava: CT sem privilégio da imagem OCI com digest, no nó secundário, com
`ignore_changes` do que o Ansible grava como root (mpN, hookscript, features);
grupo `scf_agenda` fora do `homelab`; defaults TROCAR sem dado real; shares NEW
(mp0) e gdrive (mp1) montados no nó com uid 101000 e credencial em `no_log`;
recusa da janela 23:00-06:00; Drive do OMV pelo rclone sem ler o rclone.conf.
"""
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
TF = RAIZ.parent / "terraform" / "proxmox"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def ler(caminho):
    checar(caminho.is_file(), f"existe {caminho.relative_to(RAIZ.parent.parent)}")
    return caminho.read_text(encoding="utf-8") if caminho.is_file() else ""


def bloco(texto, cabecalho):
    """Corpo de um bloco HCL de nível superior (até a `}` na coluna 0)."""
    m = re.search(rf"^{re.escape(cabecalho)} \{{\n(.*?)^\}}", texto, re.M | re.S)
    return m.group(1) if m else ""


def achatar(tasks):
    for t in tasks or []:
        yield t
        for k in ("block", "rescue", "always"):
            yield from achatar(t.get(k))


# --- Terraform ---
main = ler(TF / "main.tf")
ct = bloco(main, 'resource "proxmox_virtual_environment_container" "scf_agenda"')
oci = bloco(main, 'resource "proxmox_oci_image" "scf_agenda"')
checar(bool(ct) and bool(oci), "main.tf: CT e oci_image da agenda")
checar("provider     = proxmox.secondary" in oci or re.search(r"provider\s*=\s*proxmox\.secondary", oci) is not None,
       "oci_image no nó secundário")
checar(re.search(r"reference\s*=\s*var\.scf_agenda_imagem", oci) is not None, "oci_image da var com digest")
checar(re.search(r"provider\s*=\s*proxmox\.secondary", ct) is not None
       and re.search(r"node_name\s*=\s*var\.proxmox_node_secondary", ct) is not None, "CT no nó secundário")
checar(re.search(r"unprivileged\s*=\s*true", ct) is not None, "CT sem privilégio")
checar(re.search(r"template_file_id\s*=\s*proxmox_oci_image\.scf_agenda\.id", ct) is not None,
       "CT nasce da oci_image")
checar(re.search(r"^\s*features\s*\{", ct, re.M) is None, "CT sem bloco features (nesting/keyctl são do 00 docker_ct)")
ign = re.search(r"ignore_changes\s*=\s*\[([^\]]*)\]", ct)
checar(ign is not None and {"mount_point", "hook_script_file_id", "features"} <= set(re.findall(r"\w+", ign.group(1))),
       "ignore_changes: mount_point, hook_script_file_id, features")

var = ler(TF / "variables.tf")
for v in ("scf_agenda_vm_id", "scf_agenda_hostname", "scf_agenda_node_ip", "scf_agenda_imagem"):
    corpo = bloco(var, f'variable "{v}"')
    checar(bool(corpo) and re.search(r"^\s*default\s*=", corpo, re.M) is None, f"{v} sem default")
checar("@sha256:[0-9a-f]{64}$" in bloco(var, 'variable "scf_agenda_imagem"'), "scf_agenda_imagem exige digest")
ex = ler(TF / "terraform.tfvars.example")
checar(re.search(r"^scf_agenda_vm_id\s*=\s*0 # TROCAR", ex, re.M) is not None, "tfvars.example: VMID 0 # TROCAR")

# --- Inventário e defaults ---
hosts = ler(RAIZ / "inventories/prod/hosts.ini.example")
checar(re.search(r"^\[scf_agenda\]\n[a-z0-9-]+ ansible_host=<", hosts, re.M) is not None, "grupo scf_agenda (placeholder)")
filhos = re.search(r"^\[homelab:children\]\n((?:[a-z_]+\n)+)", hosts, re.M)
checar(filhos is not None and "scf_agenda" not in filhos.group(1).split(), "scf_agenda NÃO é filho de homelab")

d = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/scf_agenda/10-defaults.yml")) or {}
for k in ("scf_agenda_hostname", "scf_agenda_vmid", "scf_agenda_commit", "scf_agenda_resumo",
          "scf_agenda_vault", "scf_agenda_vault_origem"):
    checar(d.get(k) == "TROCAR", f"{k} é TROCAR")
checar(d.get("scf_agenda_uid_no_no") == 101000, "uid do scf no nó: 101000")
checar(d.get("scf_agenda_ligada") is False, "agenda nasce desligada")
checar(re.fullmatch(r"\d+\.\d+\.\d+", str(d.get("scf_agenda_claude_versao", ""))) is not None, "versão do Claude fixa")

px = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
sh = {s["share"]: s for s in px.get("scf_agenda_nas_shares", [])}
checar(set(sh) == {"NEW", "gdrive"}, "shares da agenda: NEW e gdrive")
checar(sh.get("NEW", {}).get("mp") == "mp0" and sh.get("NEW", {}).get("destino") == "/mnt/kamartaj", "NEW: mp0 em /mnt/kamartaj")
checar(sh.get("gdrive", {}).get("mp") == "mp1" and sh.get("gdrive", {}).get("destino") == "/mnt/gdrive-meu",
       "gdrive: mp1 em /mnt/gdrive-meu")
checar(sh.get("gdrive", {}).get("segredo") == "scf_agenda_smb_password", "gdrive com usuário próprio (scf_agenda_smb_password)")
checar(all(s.get("origem", "").startswith("/mnt/nas-") for s in sh.values()), "origens sob /mnt/nas-* (o hookscript espera essas)")

vault = ler(RAIZ / "inventories/vault.yml.example")
checar(re.search(r"^scf_agenda_smb_password:", vault, re.M) is not None, "vault.yml.example declara scf_agenda_smb_password")
orca = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/orca/10-defaults.yml")) or {}
checar("IaC/ansible/inventories/prod/group_vars/scf_agenda/99-local.yml" in orca.get("orca_arquivos_locais", []),
       "99-local da agenda visível no clone do Orca")

# --- Playbook 13 ---
plays = yaml.safe_load(ler(RAIZ / "playbooks/13-scf-agenda.yml")) or []
texto = yaml.safe_dump(plays, allow_unicode=True, width=100000)
no = next((p for p in plays if p.get("hosts") == "proxmox" and "nas" in p.get("tags", [])), {})
checar(no.get("serial") == 1 and "nas" in no.get("tags", []), "play do nó: serial 1, tag nas")
tasks_no = list(achatar(no.get("pre_tasks"))) + list(achatar(no.get("tasks")))
cred = [t for t in tasks_no if "/root/.smb-" in str(t.get("ansible.builtin.copy", {}).get("dest", ""))]
checar(len(cred) == 1 and cred[0].get("no_log") is True and cred[0].get("diff") is False, "credencial SMB com no_log e diff: false")
fstab = [t for t in tasks_no if "ansible.posix.mount" in t]
opts = str(fstab[0]["ansible.posix.mount"].get("opts", "")) if fstab else ""
checar("scf_agenda_uid_no_no" in opts and "dir_mode=02775" in opts and "noauto" in opts, "fstab: uid do scf, dir_mode=02775, noauto")
no_no = ler(RAIZ / "tasks/scf_agenda_ct_no_no.yml")
checar("unprivileged" in no_no and "end_host" in no_no, "task do nó: encerra sem o CT, exige hostname e CT sem privilégio")
for p in plays:
    if p.get("hosts") == "proxmox":
        primeira = (list(achatar(p.get("pre_tasks"))) + list(achatar(p.get("tasks"))))[0]
        checar("scf_agenda_ct_no_no.yml" in str(primeira.get("ansible.builtin.import_tasks", "")),
               f"play de nó '{p.get('tags')}' confere o CT antes de mutar")
checar(any("Exigir cada mpN livre" in t.get("name", "") for t in tasks_no), "mpN só se livre")
reboot = next((t for t in no.get("tasks") or [] if "pct reboot" in str(t)), {})
checar("scf_agenda_fora_da_janela.yml" in str(reboot.get("block", ""))
       and str(reboot.get("block", "")).index("fora_da_janela") < str(reboot.get("block", "")).index("pct reboot"),
       "reboot do CT recusa a janela antes de reiniciar")
for p in plays:
    # O play do ssh config (sem fatos) roda no mesmo run, depois do da chave.
    if p.get("hosts") != "scf_agenda" or p.get("gather_facts") is False:
        continue
    tudo = list(achatar(p.get("pre_tasks"))) + list(achatar(p.get("tasks")))
    checar(any("scf_agenda_fora_da_janela.yml" in str(t.get("ansible.builtin.import_tasks", "")) for t in tudo),
           f"play '{p.get('name', '')[:40]}' recusa a janela")
janela = yaml.safe_load(ler(RAIZ / "tasks/scf_agenda_fora_da_janela.yml")) or [{}]
checar("always" in janela[0].get("tags", []) and ">= 6" in str(janela[0]) and "< 23" in str(janela[0]),
       "task da janela: always, 06h a 23h")
aut = [t for p in plays for t in achatar(p.get("tasks")) if "ansible.posix.authorized_key" in t]
checar(len(aut) == 1 and "from=" in str(aut[0]["ansible.posix.authorized_key"].get("key_options", "")),
       "chave do CT autorizada com from=")
checar("crontab" in texto and "scf_agenda_ligada" in texto, "cron segue scf_agenda_ligada")

# --- OMV: share gdrive e rclone ---
omv_txt = ler(RAIZ / "playbooks/00-omv-setup.yml")
checar("scf_agenda_smb_password" in omv_txt and "omv_gdrive_share: gdrive" in omv_txt, "OMV cria o share gdrive e o usuário")
checar(re.search(r"rclone listremotes", omv_txt) is not None, "OMV confere o remote só pelo nome (listremotes)")
checar(re.search(r"(cat|slurp|lookup\('file').{0,80}rclone\.conf|rclone config (show|dump)", omv_txt) is None,
       "OMV nunca lê o rclone.conf")
unit = ler(RAIZ / "templates/omv/rclone-gdrive.service.j2")
checar("--allow-other" in unit and "Type=notify" in unit, "unit do rclone: notify e allow-other (Samba lê)")

print()
if falhas:
    print(f"✗ {len(falhas)} falha(s) no gate da agenda")
    sys.exit(1)
print("✓ gate da agenda")
