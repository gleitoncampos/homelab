#!/usr/bin/env python3
"""Gate do backup C1 na nuvem (restic no Google Drive, playbook 11-backup-nuvem).

1. COMPORTAMENTO do `files/backup-nuvem/backup-nuvem.sh`, EXECUTADO com `restic`,
   `docker` e `mountpoint` falsos no PATH:
   - pool do NAS desmontado: sai com 2 sem chamar o restic (senão grava um
     `homelab-local` vazio e o `forget` apaga os bons com o tempo);
   - Securo: o dump vai por `--stdin-from-command`, e não por pipe. Com pipe, um
     `pg_dump` quebrado no meio grava snapshot truncado e renova a métrica;
   - só o NAS faz `unlock` e `forget`, com a retenção 7/4/6 por host;
   - a métrica sai uma linha por host, com o epoch do snapshot mais novo.
2. FORMA do playbook (lida por parse): segredo só com `no_log`, arquivos 0600
   root, `validate_vault.yml` com os dois segredos, horários e `Persistent=true`,
   chaves no `vault.yml.example`, sem IP nem e-mail literal.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
SCRIPT = RAIZ / "files" / "backup-nuvem" / "backup-nuvem.sh"
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


FALSO_RESTIC = r"""#!/bin/bash
echo "restic $*" >> "$LOG"
case " $* " in
  *" snapshots "*) printf '%s' "$FAKE_SNAPSHOTS"; exit 0 ;;
  *" --stdin-from-command "*)
    while [ "$1" != "--" ]; do shift; done; shift
    "$@" > /dev/null || exit 1
    echo snapshot-gravado >> "$LOG"; exit 0 ;;
  *" --stdin "*) cat > /dev/null; echo snapshot-gravado >> "$LOG"; exit 0 ;;
  *" backup "*) echo snapshot-gravado >> "$LOG"; exit 0 ;;
esac
exit 0
"""
FALSO_DOCKER = r"""#!/bin/bash
echo "docker $*" >> "$LOG"
case "$1" in
  ps) [ -n "$FAKE_DOCKER_ID" ] && echo "$FAKE_DOCKER_ID"; exit 0 ;;
  exec) echo dump; exit "${FAKE_DUMP_RC:-0}" ;;
esac
"""
FALSO_MOUNTPOINT = '#!/bin/bash\nexit "${FAKE_MOUNT_RC:-0}"\n'

SNAPSHOTS = json.dumps([
    {"hostname": "omv", "time": "2026-12-27T03:30:00.5-03:00"},
    {"hostname": "omv", "time": "2026-12-28T03:30:12.123456789-03:00"},
    {"hostname": "node1", "time": "2026-12-28T02:30:00Z"},
])


def rodar(modo, script=SCRIPT, **env_extra):
    """Roda o script num tmp com os falsos; devolve (rc, stderr, linhas do log, texto do .prom)."""
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        bin_ = d / "bin"
        bin_.mkdir()
        for nome, corpo in (("restic", FALSO_RESTIC), ("docker", FALSO_DOCKER), ("mountpoint", FALSO_MOUNTPOINT)):
            p = bin_ / nome
            p.write_text(corpo)
            p.chmod(p.stat().st_mode | stat.S_IEXEC)
        (d / "origem").mkdir()
        prom = d / "backup_nuvem.prom"
        envf = d / "env"
        envf.write_text(
            f"RESTIC_REPOSITORY=rclone:teste:repo\nRESTIC_PASSWORD_FILE={d}/senha\nRCLONE_CONFIG={d}/rclone.conf\n"
            f"BACKUP_HOST={'omv' if modo == 'arquivos' else 'node1'}\n"
            f"BACKUP_ORIGEM={d / 'origem' if modo == 'arquivos' else 'securo_db'}\n"
            f"BACKUP_MOUNTPOINT={d}\nBACKUP_TEXTFILE={prom}\n")
        log = d / "chamadas.log"
        log.touch()
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "LOG": str(log), "BACKUP_ENV": str(envf),
               "FAKE_SNAPSHOTS": SNAPSHOTS, "FAKE_DOCKER_ID": "abc123", **env_extra}
        r = subprocess.run(["bash", str(script), modo], env=env, capture_output=True, text=True, timeout=60)
        texto_prom = prom.read_text() if prom.exists() else ""
        return r.returncode, r.stderr, log.read_text().splitlines(), texto_prom


def subcomandos(linhas):
    return [l.split()[1] for l in linhas if l.startswith("restic ") and len(l.split()) > 1]


print("comportamento do script:")
if not SCRIPT.exists():
    checar(False, f"script existe em {SCRIPT.relative_to(RAIZ)}")
else:
    rc, err, log, _ = rodar("arquivos", FAKE_MOUNT_RC="1")
    checar(rc == 2 and not any(l.startswith("restic") for l in log),
           f"test_nas_sem_mountpoint_aborta (rc={rc}, restic chamado={any(l.startswith('restic') for l in log)})")

    rc, err, log, prom = rodar("arquivos")
    checar(rc == 0 and subcomandos(log) == ["backup", "unlock", "forget", "snapshots"],
           f"test_nas_unlock_antes_do_forget (rc={rc}, ordem={subcomandos(log)}, stderr={err.strip()[-200:]})")
    forget = [l for l in log if l.startswith("restic forget")]
    checar(bool(forget) and "--keep-daily 7 --keep-weekly 4 --keep-monthly 6 --group-by host --prune" in forget[0],
           f"test_nas_retencao ({forget[:1]})")
    linhas_prom = [l for l in prom.splitlines() if l and not l.startswith("#")]
    esperado = {'homelab_backup_nuvem_ultimo_snapshot_timestamp{host="omv"} 1798439412',
                'homelab_backup_nuvem_ultimo_snapshot_timestamp{host="node1"} 1798425000'}
    checar(set(linhas_prom) == esperado, f"test_nas_metrica_por_host ({linhas_prom})")
    # Mesma imagem do Prometheus que o compose fixa (uma fonte, dois consumidores).
    _img = re.search(r"quay\.io/prometheus/prometheus:v[0-9.]+",
                     (RAIZ.parent.parent / "docker/monitoring/swarm/compose.yml").read_text(encoding="utf-8"))
    if shutil.which("docker") and _img:
        r = subprocess.run(["docker", "run", "--rm", "-i", "--entrypoint", "promtool", _img.group(0),
                            "check", "metrics"], input=prom, capture_output=True, text=True)
        checar(r.returncode == 0, f"promtool check metrics no .prom ({(r.stdout + r.stderr).strip()[-300:]})")
    elif os.environ.get("CI"):
        checar(False, "docker e imagem do Prometheus no CI para o promtool check metrics")
    else:
        print("  ! docker ausente — promtool check metrics pulado (localmente; no CI falha)")

    rc, err, log, _ = rodar("securo")
    restic_l = [l for l in log if l.startswith("restic backup")]
    checar(rc == 0 and bool(restic_l)
           and "--stdin-from-command" in restic_l[0] and "--stdin-filename securo.dump" in restic_l[0]
           and "--host node1" in restic_l[0]
           and any(l.startswith("docker exec") and "abc123" in l and "pg_dump -Fc" in l for l in log)
           and "snapshot-gravado" in log,
           f"test_securo_comando (rc={rc}, {restic_l[:1]}, stderr={err.strip()[-200:]})")
    checar(not any(l.startswith(("restic forget", "restic unlock")) for l in log), "test_securo_nao_faz_forget")

    rc, err, log, _ = rodar("securo", FAKE_DUMP_RC="1")
    checar(rc != 0 and "snapshot-gravado" not in log, f"test_securo_pg_dump_falha_rc (rc={rc})")

    rc, err, log, _ = rodar("securo", FAKE_DOCKER_ID="")
    checar(rc == 2 and not any(l.startswith("restic") for l in log) and "securo_db" in err,
           f"test_securo_sem_container_aborta (rc={rc}, stderr={err.strip()[-200:]})")

    # Controle negativo: com pipe no lugar do --stdin-from-command, o snapshot
    # truncado passa e o teste acima tem de pegar.
    texto = SCRIPT.read_text()
    m = re.search(r"^.*--stdin-from-command.*$", texto, re.M)
    with tempfile.TemporaryDirectory() as d:
        sabotado = Path(d) / "sabotado.sh"
        sabotado.write_text(texto.replace(
            m.group(0),
            'docker exec "$id" pg_dump -Fc -U postgres securo | restic backup --stdin '
            '--stdin-filename securo.dump --host "$BACKUP_HOST"') if m else texto)
        rc, _, log, _ = rodar("securo", script=sabotado, FAKE_DUMP_RC="1")
    checar(m is not None and "snapshot-gravado" in log,
           "controle negativo: com pipe, o falso grava snapshot truncado (a sonda enxerga o defeito)")

# ------------------------------------------------------------------ forma --
print("forma do playbook:")
PLAY = RAIZ / "playbooks" / "11-backup-nuvem.yml"
TASKS = RAIZ / "tasks" / "backup_nuvem.yml"
TPL = RAIZ / "templates" / "backup-nuvem"
SEGREDOS = {"backup_nuvem_rclone_conf", "backup_nuvem_restic_password"}

if not (PLAY.exists() and TASKS.exists() and TPL.is_dir()):
    checar(False, "playbook, tasks e templates do backup-nuvem existem")
else:
    plays = yaml.safe_load(PLAY.read_text(encoding="utf-8"))
    tarefas = yaml.safe_load(TASKS.read_text(encoding="utf-8"))

    def achatar(lista):
        for t in lista or []:
            yield t
            for chave in ("block", "rescue", "always"):
                yield from achatar(t.get(chave))

    todas = list(achatar(tarefas)) + [t for p in plays for t in achatar(p.get("tasks", []) + p.get("pre_tasks", []))]
    com_segredo = [t for t in todas if any(s in json.dumps(t, default=str) for s in SEGREDOS)
                   and "validate_vault" not in json.dumps(t, default=str)]
    checar(bool(com_segredo) and all(t.get("no_log") is True for t in com_segredo),
           f"toda task com segredo tem no_log: true ({[t.get('name') for t in com_segredo if t.get('no_log') is not True]})")

    em_etc = [t for t in todas for m in ("ansible.builtin.copy", "ansible.builtin.template")
              if m in t and str(t[m].get("dest", "")).startswith("/etc/backup-nuvem/")]
    checar(bool(em_etc) and all(str(t[m]["mode"]) == "0600" and t[m].get("owner") == "root"
                                for t in em_etc for m in ("ansible.builtin.copy", "ansible.builtin.template") if m in t),
           f"arquivos de /etc/backup-nuvem/ com 0600 e root ({len(em_etc)} tasks)")

    for p in plays:
        pre = json.dumps(p.get("pre_tasks", []))
        vv = [t for t in p.get("pre_tasks", []) if "validate_vault" in json.dumps(t)]
        checar(bool(vv) and set(vv[0].get("vars", {}).get("required_secrets", [])) == SEGREDOS,
               f"play {p.get('hosts')}: validate_vault com os dois segredos")

    horarios = {p.get("hosts"): p.get("vars", {}).get("backup_nuvem_horario") for p in plays}
    checar(horarios == {"omv": "03:30", "homelab_managers": "02:30"}, f"horários dos plays ({horarios})")
    timer = (TPL / "backup-nuvem.timer.j2").read_text()
    checar("Persistent=true" in timer and "RandomizedDelaySec=10min" in timer, "timer com Persistent e atraso de 10 min")

    exemplo = (RAIZ / "inventories" / "vault.yml.example").read_text(encoding="utf-8")
    checar(all(re.search(rf"^{s}:", exemplo, re.M) for s in SEGREDOS), "vault.yml.example tem as duas chaves")

    ip = re.compile(r"\b(?!192\.0\.2\.|198\.51\.100\.|203\.0\.113\.|127\.)\d{1,3}(\.\d{1,3}){3}\b")
    email = re.compile(r"\S+@\S+\.\w+")
    for arq in [PLAY, TASKS, SCRIPT, *TPL.iterdir()]:
        texto = arq.read_text(encoding="utf-8")
        checar(not ip.search(texto) and not email.search(texto), f"sem IP nem e-mail literal em {arq.name}")

if falhas:
    sys.exit(f"\n✗ gates-backup-nuvem: {len(falhas)} falha(s)")
print("\n✓ gates-backup-nuvem")
