"""Confere que o destino syslog remoto do OPNsense encaminha o log de SSH ao Loki.

O OPNsense 26.x roda o sshd por privilege separation: a tentativa de login aparece
com o programa `sshd-session` (o `sshd` fica com o processo pai). Sem os dois na
lista de programas do destino remoto, a falha de login por SSH nunca chega ao Loki
e o alerta `LoginRajada` fica cego para ela.

Os filtros do destino são combinados com E. A facilidade tem de seguir VAZIA: o
`sshd` loga em `authpriv`, e uma lista de facilidades sem ele descartaria a linha
mesmo com o programa listado.

Cada checagem tem controle negativo dentro do gate: a lista sabotada (sem
`sshd-session`, sem `sshd`, sem um programa antigo) tem de reprovar.
"""
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
ANTIGOS = ["audit", "configd.py", "dhcpd", "filterlog", "firewall", "dpinger", "kernel", "ppp", "unbound", "suricata"]
NOVOS = ["sshd", "sshd-session"]
falhas = []


def checar(ok, msg):
    print(f"  {'OK' if ok else 'FALHOU'} {msg}")
    if not ok:
        falhas.append(msg)


def avaliar(programas):
    """Devolve a lista de motivos de reprovação de uma lista de programas."""
    motivos = []
    for p in NOVOS + ANTIGOS:
        if p not in programas:
            motivos.append(f"falta {p}")
    return motivos


with tempfile.TemporaryDirectory() as tmp:
    saida = Path(tmp) / "config.xml"
    r = subprocess.run(
        [sys.executable, str(RAIZ / "tests" / "render_opnsense.py"),
         "--template", str(RAIZ / "templates/network/opnsense/config.xml.j2"),
         "--common", str(RAIZ / "inventories/_common/opnsense.yml"),
         "--fixture", str(RAIZ / "tests/fixtures/opnsense.yml"),
         "--out", str(saida)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        sys.exit(f"✗ render falhou: {r.stderr.strip()}")
    destinos = ET.parse(saida).getroot().findall(".//destinations/destination")

remotos = [d for d in destinos if "filterlog" in (d.findtext("program") or "")]
checar(len(remotos) == 1, f"um destino syslog remoto com filterlog ({len(remotos)})")
if len(remotos) == 1:
    d = remotos[0]
    programas = [p.strip() for p in (d.findtext("program") or "").split(",") if p.strip()]
    checar(avaliar(programas) == [], f"programas encaminhados incluem sshd e sshd-session e os antigos (faltam {avaliar(programas)})")
    checar((d.findtext("facility") or "").strip() == "",
           "facilidade vazia (o sshd loga em authpriv; lista de facilidades descartaria a linha)")
    checar(d.findtext("enabled") == "1", "destino habilitado")

    # Controles negativos: cada sabotagem da lista tem de reprovar.
    for sab, lista in (
            ("sem sshd-session", [p for p in programas if p != "sshd-session"]),
            ("sem sshd", [p for p in programas if p != "sshd"]),
            ("sem filterlog", [p for p in programas if p != "filterlog"]),
            ("lista antiga", ANTIGOS)):
        checar(avaliar(lista) != [], f"controle negativo: lista {sab} reprova")

# O `rc.reload_all` não regenera o syslog-ng a partir do config.xml: sem a task que
# recarrega o template `OPNsense/Syslog`, a lista acima nunca chega ao firewall
# (07/12/2026: config.xml com sshd, syslog-ng com o arquivo antigo).
PLAYBOOK = (RAIZ / "playbooks/network/01-opnsense-setup.yml").read_text(encoding="utf-8")
checar("configctl template reload OPNsense/Syslog && configctl syslog restart" in PLAYBOOK,
       "o 01 regenera o template do syslog e reinicia o syslog-ng")

print()
if falhas:
    sys.exit(f"✗ render-opnsense-syslog: {len(falhas)} falha(s)")
print("  TODOS OS GATES DO SYSLOG DO FIREWALL PASSARAM")
