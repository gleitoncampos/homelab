#!/usr/bin/env python3
"""Gate do CT da agenda do segundo-cerebro-feeder (13-scf-agenda.yml).

Trava: CT sem privilégio da imagem OCI com digest, no nó secundário, com
`ignore_changes` do que o Ansible grava como root (mpN, hookscript, features);
grupo `scf_agenda` fora do `homelab`; defaults TROCAR sem dado real; shares NEW
(mp0), gdrive (mp1) e darkhold (mp2) montados no nó com uid 101000 e credencial
em `no_log`; cofre sem git (SCF_DARKHOLD no destino do darkhold, sem clone) e a
chave da API do Syncthing em 0600 com `no_log`;
recusa da janela 23:00-06:00; Drive do OMV pelo rclone sem ler o rclone.conf;
chave do CT no hulk/node1 só no usuário scf-agenda, presa ao wrapper (from=,
restrict, command=), com o wrapper provado por comportamento.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import jinja2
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
# O provider só aceita `<repo>:<tag>` em `reference`: o digest sai antes, e quem
# confere é o terraform_data, de que o CT depende. O plan offline que prova o
# provider aceitando é o test-scf-agenda-oci.sh.
checar(re.search(r'reference\s*=\s*replace\(var\.scf_agenda_imagem,\s*"/@sha256:\[0-9a-f\]\{64\}\$/",\s*""\)',
                 oci) is not None, "oci_image recebe só a tag (digest tirado da var)")
dig = bloco(main, 'resource "terraform_data" "scf_agenda_digest"')
checar("conferir-digest-oci.sh" in dig and "var.scf_agenda_imagem" in dig,
       "terraform_data confere o digest da var depois do pull")
checar(re.search(r"depends_on\s*=\s*\[terraform_data\.scf_agenda_digest\]", ct) is not None,
       "CT só nasce depois da conferência do digest")
checar(re.search(r"provider\s*=\s*proxmox\.secondary", ct) is not None
       and re.search(r"node_name\s*=\s*var\.proxmox_node_secondary", ct) is not None, "CT no nó secundário")
checar(re.search(r"unprivileged\s*=\s*true", ct) is not None, "CT sem privilégio")
checar(re.search(r"template_file_id\s*=\s*proxmox_oci_image\.scf_agenda\.id", ct) is not None,
       "CT nasce da oci_image")
checar(re.search(r"^\s*features\s*\{", ct, re.M) is None, "CT sem bloco features (nesting/keyctl são do 00 docker_ct)")
ign = re.search(r"ignore_changes\s*=\s*\[([^\]]*)\]", ct)
checar(ign is not None and {"mount_point", "hook_script_file_id", "features"} <= set(re.findall(r"\w+", ign.group(1))),
       "ignore_changes: mount_point, hook_script_file_id, features")
checar(ign is not None and "environment_variables" in re.findall(r"\w+", ign.group(1)),
       "ignore_changes: environment_variables (ENV que o PVE copia da imagem OCI)")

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
          "scf_agenda_vault"):
    checar(d.get(k) == "TROCAR", f"{k} é TROCAR")
checar(d.get("scf_agenda_uid_no_no") == 101000, "uid do scf no nó: 101000")
checar(set(d.get("scf_agenda_containers", [])) == {"curador", "ordenador", "bibliotecario", "copista", "peregrino",
                                                     "explorador", "redator"},
       "imagens do feeder: as 7 do containers/compose.yaml (bibliotecario roda o exportar)")
checar(d.get("scf_agenda_ligada") is False, "agenda nasce desligada")
checar(re.fullmatch(r"\d+\.\d+\.\d+", str(d.get("scf_agenda_claude_versao", ""))) is not None, "versão do Claude fixa")

px = yaml.safe_load(ler(RAIZ / "inventories/prod/group_vars/proxmox/10-defaults.yml")) or {}
sh = {s["share"]: s for s in px.get("scf_agenda_nas_shares", [])}
checar(set(sh) == {"NEW", "gdrive", "darkhold"}, "shares da agenda: NEW, gdrive e darkhold")
checar(sh.get("darkhold", {}).get("mp") == "mp2" and sh.get("darkhold", {}).get("destino") == "/mnt/darkhold"
       and sh.get("darkhold", {}).get("segredo") == "darkhold_smb_password"
       and sh.get("darkhold", {}).get("user") == "darkhold",
       "darkhold: mp2 em /mnt/darkhold (VAULT_MNT), usuário darkhold")
checar(len({s.get("mp") for s in sh.values()}) == len(sh), "um mpN por share")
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
checar("scf_agenda_uid_no_no" in opts and "noauto" in opts, "fstab: uid do scf, noauto")
_j = jinja2.Environment(undefined=jinja2.StrictUndefined)
def modos(item):
    o = _j.from_string(opts).render(item=item, metube_nas_host="h", _scf={"scf_agenda_uid_no_no": 101000})
    return re.search(r"file_mode=(\S+?),dir_mode=(\S+?),", o).groups()
checar(all(modos(s) == (("0600", "0700") if n == "darkhold" else ("0664", "02775")) for n, s in sh.items()) and len(sh) == 3,
       "fstab: darkhold 0600/0700 (cofre pessoal), os demais 0664/02775 com o 0 na frente")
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
checar("always" in janela[-1].get("tags", []) and ">= 6" in str(janela[-1]) and "< 23" in str(janela[-1]),
       "task da janela: always, 06h a 23h")
# Com tag de fora do play, a coleta de fatos é pulada e o `always` roda sem a hora.
hora = janela[0] if len(janela) > 1 else {}
checar("ansible.builtin.setup" in hora and "always" in hora.get("tags", [])
       and "date_time is not defined" in str(hora.get("when", "")),
       "janela lê a hora antes do assert quando o play não coletou fatos")
# O bloco do reboot tem o `always` da janela; sem o pct config (outra tag), o when não pode quebrar.
checar(str(reboot.get("when", "")).strip().startswith("_atual.stdout is defined"),
       "bloco do reboot exige _atual antes de lê-lo")
ct_play = next((p for p in plays if "feeder, Claude e cron" in p.get("name", "")), {})
ct_tasks = list(achatar(ct_play.get("tasks")))
# apt-get por command: o módulo apt exige python3-apt, que o CT não tem.
pac = next((i for i, t in enumerate(ct_tasks) if "ansible.builtin.command" in t
            and "apt-get install" in str(t["ansible.builtin.command"])
            and "docker-buildx-plugin" in str(t["ansible.builtin.command"])
            and "python3-jsonschema" in str(t["ansible.builtin.command"])
            and "python3-yaml" in str(t["ansible.builtin.command"])), None)
build = next((i for i, t in enumerate(ct_tasks) if "Construir as imagens do feeder" in t.get("name", "")), None)
checar(pac is not None and build is not None and pac < build and "feeder" in ct_tasks[pac].get("tags", []),
       "CT instala buildx, python3-jsonschema e python3-yaml (apt-get, tag feeder) antes do build")
# O when do apt-get conta os pacotes do dpkg-query: lista e número têm de andar juntos.
ver = next((t for t in ct_tasks if "ansible.builtin.command" in t
            and "dpkg-query" in str(t["ansible.builtin.command"])), {})
lista = ver.get("ansible.builtin.command", {}).get("argv", [])[4:]
checar(lista and pac is not None and all(x in str(ct_tasks[pac]["ansible.builtin.command"]) for x in lista)
       and re.search(rf"!= {len(lista)}\b", str(ct_tasks[pac].get("when", ""))),
       "dpkg-query confere os mesmos pacotes do apt-get e o when conta todos")
checar(not any("ansible.builtin.apt" in t and "feeder" in t.get("tags", []) for t in ct_tasks),
       "tag feeder sem o módulo apt (CT sem python3-apt)")
aut = [t for p in plays for t in achatar(p.get("tasks")) if "ansible.posix.authorized_key" in t]
ak = aut[0]["ansible.posix.authorized_key"] if len(aut) == 1 else {}
opc = str(ak.get("key_options", ""))
checar(len(aut) == 1 and "from=" in opc and "restrict" in opc.split(",")
       and 'command="/usr/local/sbin/scf-agenda-ssh"' in opc, "chave do CT com from=, restrict e command= do wrapper")
checar(ak.get("user") == "{{ _scf_usuario }}" and ak.get("exclusive") is True,
       "chave do CT só no usuário scf-agenda (exclusive), nunca no ansible_user")
hn = next((p for p in plays if str(p.get("hosts", "")).startswith("gpu[0]:")), {})
hn_tasks = list(achatar(hn.get("tasks")))
limpa = [i for i, t in enumerate(hn_tasks) if "ansible.builtin.lineinfile" in t
         and "ansible_user" in str(t["ansible.builtin.lineinfile"].get("path", ""))]
nova = [i for i, t in enumerate(hn_tasks) if "ansible.posix.authorized_key" in t]
checar(len(limpa) == 1 and hn_tasks[limpa[0]]["ansible.builtin.lineinfile"].get("state") == "absent"
       and str(hn_tasks[limpa[0]]["ansible.builtin.lineinfile"].get("regexp")).endswith("scf-agenda$")
       and nova and limpa[0] < nova[0], "chave do CT sai do ansible_user antes de entrar no scf-agenda")
checar(sum("ansible_user" in str(t) for t in hn_tasks) == 1, "play do hulk/node1 só toca o ansible_user para remover a chave")
checar("_scf_papel != 'hulk' or gpu_dir | default('') == '/srv/containers/gpu'" in str(hn_tasks[0]),
       "hulk exige gpu_dir = /srv/containers/gpu (fixo no feeder)")
checar("export ESCRIBA_IMAGEM={{ scf_agenda_escriba_imagem }}" in texto, "maquina.conf leva a mesma imagem do wrapper")
checar("export SCF_CLAUDE_BIN={{ _home }}/.local/bin/claude" in texto, "maquina.conf leva SCF_CLAUDE_BIN (muse_pos exige)")
# Cofre sem git: SCF_DARKHOLD sai do destino do share e avaliado tem de dar VAULT_MNT.
mq = next((t for t in ct_tasks if t.get("name") == "Gravar o maquina.conf"), {})
mq_c = str(mq.get("ansible.builtin.copy", {}).get("content", ""))
linha_dh = next((x for x in mq_c.splitlines() if x.startswith("export SCF_DARKHOLD=")), "")
def dh(shares):
    return jinja2.Template(linha_dh).render(scf_agenda_nas_shares=shares)
checar(dh(list(sh.values())) == "export SCF_DARKHOLD=/mnt/darkhold", "maquina.conf: SCF_DARKHOLD=/mnt/darkhold (do share)")
outro = [dict(s, destino="/mnt/outro") if s["share"] == "darkhold" else s for s in sh.values()]
checar(dh(outro) == "export SCF_DARKHOLD=/mnt/outro", "controle negativo: SCF_DARKHOLD segue o destino do share")
checar("export SCF_SYNCTHING_URL=https://{{ fqdn_syncthing_darkhold }}" in mq_c
       and "export SCF_SYNCTHING_API={{ _conf_dir }}/syncthing-api" in mq_c, "maquina.conf: URL e caminho da chave do Syncthing")
checar("DarkHold" not in texto, "sem clone do DarkHold (cofre sem git)")
api = [t for t in ct_tasks if str(t.get("ansible.builtin.copy", {}).get("dest", "")) == "{{ _conf_dir }}/syncthing-api"]
api_c = api[0]["ansible.builtin.copy"] if len(api) == 1 else {}
checar(len(api) == 1 and api_c.get("mode") == "0600" and api_c.get("owner") == "{{ scf_agenda_usuario }}"
       and "syncthing_darkhold_api_key" in str(api_c.get("content")) and api[0].get("no_log") is True
       and api[0].get("diff") is False and "feeder" in api[0].get("tags", []),
       "chave da API: scf, 0600, no_log, diff: false, tag feeder")
vv = [t for t in achatar(ct_play.get("pre_tasks")) if "validate_vault" in str(t)]
checar(len(vv) == 1 and {"syncthing_darkhold_api_key", "homelab_domain"} <= set(vv[0].get("vars", {}).get("required_secrets", []))
       and "feeder" in vv[0].get("tags", []), "play do CT valida syncthing_darkhold_api_key e homelab_domain")
vn = [t for t in achatar(no.get("pre_tasks")) if "validate_vault" in str(t)]
checar(bool(vn) and "darkhold_smb_password" in vn[0].get("vars", {}).get("required_secrets", []),
       "play do nó valida darkhold_smb_password")
checar("vault_origem" not in texto and "VAULT_ORIGEM" not in texto, "sem vault_origem (feeder bfaccfe removeu)")
checar(d.get("scf_agenda_ssh_usuario") == "scf-agenda", "usuário dos hosts: scf-agenda")
checar("User {{ scf_agenda_ssh_usuario }}" in texto, "ssh config do CT entra como scf-agenda")
sudo = [t for p in plays for t in achatar(p.get("tasks"))
        if str(t.get("ansible.builtin.copy", {}).get("dest", "")) == "/etc/sudoers.d/scf-agenda"]
sudo_c = sudo[0]["ansible.builtin.copy"] if sudo else {}
checar(bool(sudo) and sudo_c.get("validate") == "visudo -cf %s" and sudo[0].get("when") == "_scf_papel == 'hulk'"
       and jinja2.Template(str(sudo_c.get("content", ""))).render(_scf_usuario="scf-agenda").strip().splitlines() == [
           "Cmnd_Alias SCF_AGENDA = /usr/bin/touch /run/hulk-keepalive.escriba, /usr/bin/rm -f /run/hulk-keepalive.escriba",
           "scf-agenda ALL=(root) NOPASSWD: SCF_AGENDA"],
       "sudo do scf-agenda: só touch/rm do keepalive, no hulk, validado por visudo")
usr = [t for p in plays for t in achatar(p.get("tasks")) if "ansible.builtin.user" in t]
checar(len(usr) == 1 and "docker" in str(usr[0]["ansible.builtin.user"].get("groups"))
       and "hulk" in str(usr[0]["ansible.builtin.user"].get("groups")), "grupo docker só no hulk")

# Wrapper por COMPORTAMENTO: renderiza, troca o PATH por stubs que gravam o argv
# e confere o que passa (argv exato) e o que é negado (126, nada executado).
R, GPU = "/mnt/kamartaj/vibe", "/srv/containers/gpu"
wrap = ler(RAIZ / "templates/scf_agenda/scf-agenda-ssh.sh.j2")


def rodar_wrapper(papel, pedido, raiz=R):
    with tempfile.TemporaryDirectory() as tmp:
        stub = Path(tmp) / "bin"
        stub.mkdir()
        log = Path(tmp) / "argv.log"
        for b in ("docker", "nvidia-smi", "sudo", "hulk-wake"):
            (stub / b).write_text('#!/bin/sh\necho "%s $*" >> "%s"\n' % (b, log))
            (stub / b).chmod(0o755)
        (stub / "logger").write_text("#!/bin/sh\nexit 0\n")
        (stub / "logger").chmod(0o755)
        txt = jinja2.Environment(keep_trailing_newline=True).from_string(wrap).render(
            scf_ssh_papel=papel, scf_ssh_root=raiz, scf_ssh_imagem="escriba:local", scf_ssh_gpu_dir=GPU)
        txt = re.sub(r"^PATH=.*$", f"PATH={stub}:/usr/bin:/bin", txt, count=1, flags=re.M)
        txt = txt.replace("exec /usr/local/bin/hulk-wake", "exec hulk-wake")
        sh = Path(tmp) / "scf-agenda-ssh"
        sh.write_text(txt)
        env = {"PATH": "/usr/bin:/bin"}
        if pedido is not None:
            env["SSH_ORIGINAL_COMMAND"] = pedido
        r = subprocess.run(["bash", str(sh)], env=env, capture_output=True, text=True, timeout=30, cwd=tmp,
                           stdin=subprocess.DEVNULL)
        if shutil.which("shellcheck") and papel == "hulk" and pedido == "docker info":
            sc = subprocess.run(["shellcheck", "-S", "warning", str(sh)], capture_output=True, text=True)
            checar(sc.returncode == 0, f"shellcheck do wrapper renderizado ({sc.stdout.strip()[:200]})")
        return r.returncode, (log.read_text().strip() if log.exists() else "")


RUN_ID = "2026-12-31_230000-hulk"
RUN_ANTES = ("docker run -d --rm --gpus all --name escriba --hostname escriba "
             f"-e ESCRIBA_ROOT={R} -e ESCRIBA_RODADA_ID=")
RUN_DEPOIS = f" -v {R}:{R} -v {R}/app:/feeder:ro -v {GPU}/whispercpp/modelos:/models:ro -v /tmp/escriba escriba:local"
permitidos = {
    "hulk": [
        "docker info",
        "docker ps -a --filter name=^escriba$ --format '{{.Names}}'",
        "docker inspect -f '{{.State.Health.Status}}' escriba",
        "docker stop -t 30 escriba",
        "docker rm -f escriba",
        "sudo touch /run/hulk-keepalive.escriba",
        "sudo rm -f /run/hulk-keepalive.escriba",
        "nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits",
        "nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv",
        RUN_ANTES + RUN_ID + RUN_DEPOIS,
    ],
    "node1": ["/usr/local/bin/hulk-wake"],
}
esperado = {
    "docker ps -a --filter name=^escriba$ --format '{{.Names}}'": "docker ps -a --filter name=^escriba$ --format {{.Names}}",
    "docker inspect -f '{{.State.Health.Status}}' escriba": "docker inspect -f {{.State.Health.Status}} escriba",
    "sudo touch /run/hulk-keepalive.escriba": "sudo -n /usr/bin/touch /run/hulk-keepalive.escriba",
    "sudo rm -f /run/hulk-keepalive.escriba": "sudo -n /usr/bin/rm -f /run/hulk-keepalive.escriba",
    "/usr/local/bin/hulk-wake": "hulk-wake",
}
for papel, lista in permitidos.items():
    for ped in lista:
        rc, argv = rodar_wrapper(papel, ped)
        checar(rc == 0 and argv == esperado.get(ped, ped), f"{papel} permite: {ped[:70]} (rc={rc}, argv={argv[:80]!r})")
# A pasta do compose não existe aqui: o cd falha e nada roda; o que importa é não negar (126).
for t in ("speaches", "whisperasr", "whispercpp"):
    for sub in ("ps -q", "down"):
        rc, argv = rodar_wrapper("hulk", f"cd {GPU}/{t} && docker compose {sub}")
        checar(rc not in (0, 126) and argv == "", f"hulk: compose {sub} de {t} reconhecido (cd falha no teste, rc={rc})")
with tempfile.TemporaryDirectory() as raiz:
    rc1, _ = rodar_wrapper("hulk", f"test -f {raiz}/.vibe-root", raiz)
    Path(raiz, ".vibe-root").touch()
    rc0, argv = rodar_wrapper("hulk", f"test -f {raiz}/.vibe-root", raiz)
    checar((rc0, rc1) == (0, 1) and argv == "", f"hulk: test -f da .vibe-root executado de verdade (rc com/sem: {rc0}/{rc1})")
negados = {
    "hulk": [
        None, "", "bash", "id", "docker info; id", "docker info && id", "docker ps -a",
        "docker run -d --rm --privileged -v /:/h escriba:local",
        RUN_ANTES + "x;id" + RUN_DEPOIS,
        RUN_ANTES + "2026-12-31_230000-hulk -v /:/host" + RUN_DEPOIS,
        RUN_ANTES + RUN_ID + RUN_DEPOIS.replace("escriba:local", "alpine"),
        RUN_ANTES + RUN_ID + RUN_DEPOIS + " sh",
        "sudo touch /etc/sudoers.d/x", "sudo -i", "sudo rm -rf /run/hulk-keepalive.escriba",
        f"cd {GPU}/ollama && docker compose down", f"cd {GPU}/speaches && docker compose up -d",
        f"cd {GPU}/speaches && docker compose down; id", "docker exec escriba sh",
        "/usr/local/bin/hulk-wake", "test -f /etc/shadow",
    ],
    "node1": [None, "", "id", "docker info", "/usr/local/bin/hulk-wake; id", "/usr/local/bin/hulk-wake x",
              "sudo touch /run/hulk-keepalive.escriba"],
}
with tempfile.TemporaryDirectory() as tmp:
    rodado = jinja2.Environment(keep_trailing_newline=True).from_string(wrap).render(
        scf_ssh_papel="node1", scf_ssh_root=R, scf_ssh_imagem="escriba:local", scf_ssh_gpu_dir=GPU)
    stub = Path(tmp, "bin")
    stub.mkdir()
    Path(stub, "logger").write_text('#!/bin/sh\nprintf "%%s|" "$@" >> "%s"\n' % Path(tmp, "log"))
    Path(stub, "logger").chmod(0o755)
    Path(tmp, "w").write_text(re.sub(r"^PATH=.*$", f"PATH={stub}:/usr/bin:/bin", rodado, count=1, flags=re.M))
    subprocess.run(["bash", str(Path(tmp, "w"))], env={"SSH_ORIGINAL_COMMAND": "id\nforjada"},
                   capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    linha = Path(tmp, "log").read_text() if Path(tmp, "log").exists() else ""
    checar("negado: id?forjada" in linha and "\n" not in linha, f"syslog do negado sem quebra de linha ({linha!r})")
for papel, lista in negados.items():
    for ped in lista:
        rc, argv = rodar_wrapper(papel, ped)
        checar(rc == 126 and argv == "", f"{papel} nega: {ped!r:.70} (rc={rc}, argv={argv[:60]!r})")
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
