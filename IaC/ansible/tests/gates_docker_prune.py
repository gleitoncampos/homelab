#!/usr/bin/env python3
"""Gate da limpeza agendada do Docker nos nós do Swarm (01-bootstrap-os.yml).

Em 31/12/2026 build cache e imagens de teste num nó encheram o thin pool do
hipervisor. A limpeza diária tem escopo fechado, e é isso que este gate prende:

  - o serviço roda EXATAMENTE dois comandos: `docker builder prune --all
    --force --filter until=<idade>` e `docker image prune --force --filter
    until=<idade>` (sem `-a`: só dangling);
  - nenhum ExecStart toca volume, container, rede ou o sistema inteiro
    (`system prune`, `--volumes`, `volume`/`container`/`network prune`);
  - a idade mínima é uma duração do Go de pelo menos 1 h (protege o build em
    andamento) e é a mesma nos dois comandos;
  - o serviço não sobe o Docker sozinho (`Requisite=`, não `Requires=`);
  - timer diário, persistente, e ativado fora do --check;
  - o play roda nos nós do Swarm (`hosts: homelab`) com `become`.

Semântica, quando há docker/systemd-analyze no host (pula avisando se não há;
no CI falha): as flags usadas existem no `--help` do CLI do Docker, e as units
renderizadas passam no `systemd-analyze verify`.
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import jinja2
import yaml

RAIZ = Path(__file__).resolve().parents[2]
PB = yaml.safe_load((RAIZ / "ansible" / "playbooks" / "01-bootstrap-os.yml").read_text(encoding="utf-8"))
PLAY = PB[0]
TASKS = [t for play in PB for t in play.get("tasks", [])]
NOMES = [t.get("name") for t in TASKS]
CI = bool(os.environ.get("CI"))
falhas = []


def checar(condicao, msg):
    print(f"  {'OK' if condicao else 'FALHOU'} {msg}")
    if not condicao:
        falhas.append(msg)


def pular(msg):
    if CI:
        checar(False, f"{msg} (no CI não pode pular)")
    else:
        print(f"  PULADO {msg}")


def task(nome):
    achadas = [t for t in TASKS if t.get("name") == nome]
    checar(len(achadas) == 1, f"task '{nome}' existe uma vez")
    return achadas[0] if achadas else {}


def render(texto, **extra):
    return jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(texto).render(**extra)


def duracao_go(valor):
    """Segundos de uma duração do Go (`24h`, `90m`, `1h30m`); None se não for uma."""
    partes = re.findall(r"(\d+(?:\.\d+)?)(h|m|s)", valor)
    if not partes or "".join(n + u for n, u in partes) != valor:
        return None
    return sum(float(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in partes)


def diretivas(unit, chave):
    return [l.split("=", 1)[1] for l in unit.splitlines() if l.startswith(chave + "=")]


print("Limpeza agendada do Docker (01-bootstrap-os.yml)")
checar(PLAY.get("hosts") == "homelab", f"play nos nós do Swarm, hosts: homelab (achado: {PLAY.get('hosts')!r})")
checar(PLAY.get("become") is True, "play com become: true")

svc_t = task("Instalar o serviço de limpeza do Docker (build cache e imagens dangling)")
tim_t = task("Agendar a limpeza do Docker (diária)")
ati_t = task("Ativar o timer de limpeza do Docker")
svc_c = svc_t.get("ansible.builtin.copy") or {}
tim_c = tim_t.get("ansible.builtin.copy") or {}
checar(svc_c.get("dest") == "/etc/systemd/system/docker-prune.service", "serviço em /etc/systemd/system/docker-prune.service")
checar(tim_c.get("dest") == "/etc/systemd/system/docker-prune.timer", "timer em /etc/systemd/system/docker-prune.timer")

# Renderiza com o default do play e com um valor do inventário: os dois caminhos.
UNITS = {}
for rotulo, extra in (("default", {}), ("inventário 48h", {"docker_prune_idade_minima": "48h"})):
    try:
        UNITS[rotulo] = (render(svc_c.get("content", ""), **extra), render(tim_c.get("content", ""), **extra))
    except jinja2.UndefinedError as e:
        checar(False, f"units renderizam ({rotulo}): {e}")

PERMITIDOS = [
    ["/usr/bin/docker", "builder", "prune", "--all", "--force", "--filter", "until=<IDADE>"],
    ["/usr/bin/docker", "image", "prune", "--force", "--filter", "until=<IDADE>"],
]
PROIBIDOS = re.compile(r"\b(system|volume|container|network)\s+prune\b|--volumes\b|\bprune\b.*\s(-a)\b|\brm\b|\brmi\b")

for rotulo, (svc, tim) in UNITS.items():
    execs = diretivas(svc, "ExecStart")
    argvs = [shlex.split(e) for e in execs]
    idades = [a[-1].split("=", 1)[1] for a in argvs if a and a[-1].startswith("until=")]
    normal = [a[:-1] + ["until=<IDADE>"] if a and a[-1].startswith("until=") else a for a in argvs]
    checar(normal == PERMITIDOS, f"[{rotulo}] ExecStart = exatamente builder prune --all e image prune sem -a, com until (achado: {execs})")
    checar(not any(PROIBIDOS.search(e) for e in execs), f"[{rotulo}] nenhum ExecStart toca volume, container, rede, sistema ou imagem com tag")
    checar(len(set(idades)) == 1, f"[{rotulo}] mesma idade mínima nos dois comandos (achado: {idades})")
    segs = [duracao_go(i) for i in idades]
    checar(len(segs) == 2 and all(x is not None and x >= 3600 for x in segs),
           f"[{rotulo}] idade mínima é duração do Go >= 1h nos dois comandos (achado: {idades})")
    checar(diretivas(svc, "Type") == ["oneshot"], f"[{rotulo}] Type=oneshot")
    checar(diretivas(svc, "Requisite") == ["docker.service"] and not diretivas(svc, "Requires"),
           f"[{rotulo}] Requisite=docker.service (não sobe o Docker de um nó parado de propósito)")
    checar(diretivas(tim, "OnCalendar") == ["daily"], f"[{rotulo}] timer OnCalendar=daily")
    checar(diretivas(tim, "Persistent") == ["true"], f"[{rotulo}] timer Persistent=true (roda no boot se perdeu a hora)")
    checar(diretivas(tim, "WantedBy") == ["timers.target"], f"[{rotulo}] timer WantedBy=timers.target")
checar(UNITS.get("inventário 48h", ("", ""))[0].count("until=48h") == 2, "a idade mínima vem da variável docker_prune_idade_minima")

# O gate só vê o default e o valor de teste; o override local (99-local.yml) só o
# assert do playbook vê, na hora do run. Confere que ele existe e recusa o que deve.
ass_t = task("Conferir a idade mínima da limpeza do Docker (horas inteiras, pelo menos 1h)")
that = (ass_t.get("ansible.builtin.assert") or {}).get("that") or []
m = re.fullmatch(r"docker_prune_idade_minima \| default\('24h'\) is match\('(.+)'\)", that[0]) if len(that) == 1 else None
checar(m is not None, f"assert da idade usa a mesma variável e o mesmo default das units (achado: {that})")
if m:
    aceita = {v: re.match(m.group(1), v) is not None for v in ("24h", "48h", "1h", "30m", "0h", "90m", "1d", "24h; rm")}
    checar(aceita == {"24h": True, "48h": True, "1h": True, "30m": False, "0h": False, "90m": False, "1d": False, "24h; rm": False},
           f"assert aceita 1h/24h/48h e recusa 30m, 0h, 90m, 1d e lixo (achado: {aceita})")
checar(ass_t.get("name") in NOMES and svc_t.get("name") in NOMES and NOMES.index(ass_t["name"]) < NOMES.index(svc_t["name"]),
       "assert da idade roda antes de instalar o serviço")

sd = ati_t.get("ansible.builtin.systemd") or {}
checar(sd.get("name") == "docker-prune.timer" and sd.get("state") == "started" and sd.get("enabled") is True
       and sd.get("daemon_reload") is True, "timer ativado e habilitado, com daemon_reload")
checar(ati_t.get("when") == "not ansible_check_mode", "ativação fora do --check (unit simulada não existe)")
ordem = [n in NOMES and NOMES.index(n) for n in (svc_t.get("name"), tim_t.get("name"), ati_t.get("name"))]
checar(all(isinstance(i, int) for i in ordem) and ordem == sorted(ordem), "ordem: serviço, timer, ativação")
ligar_docker = "Garantir que o serviço do Docker esteja ativo e no boot"
checar(ligar_docker in NOMES and all(isinstance(i, int) and i > NOMES.index(ligar_docker) for i in ordem),
       "limpeza instalada depois do Docker estar instalado e ativo")
# `--tags docker_prune` aplica só a limpeza, sem o resto do bootstrap.
checar(all(t.get("tags") == ["docker_prune"] for t in (ass_t, svc_t, tim_t, ati_t)),
       "as 4 tasks da limpeza têm tags: [docker_prune]")

# Semântica: flags no CLI real e units no systemd real.
print("Semântica")
if shutil.which("docker"):
    for sub in (["builder", "prune"], ["image", "prune"]):
        ajuda = subprocess.run(["docker", *sub, "--help"], capture_output=True, text=True).stdout
        usadas = {t for p in PERMITIDOS if p[1:3] == sub for t in p if t.startswith("--")}
        faltam = sorted(f for f in usadas if not re.search(rf"(^|\s){re.escape(f)}(\s|$)", ajuda, re.M))
        checar(bool(ajuda) and not faltam, f"docker {' '.join(sub)} aceita {sorted(usadas)} (faltam: {faltam})")
else:
    pular("docker ausente: flags não conferidas no CLI")

if shutil.which("systemd-analyze") and "default" in UNITS:
    with tempfile.TemporaryDirectory() as d:
        svc, tim = UNITS["default"]
        # O binário do ExecStart precisa existir para o verify; fora do nó ele pode não estar em /usr/bin.
        docker_bin = shutil.which("docker")
        if docker_bin and docker_bin != "/usr/bin/docker":
            svc = svc.replace("/usr/bin/docker", docker_bin)
        (Path(d) / "docker-prune.service").write_text(svc)
        (Path(d) / "docker-prune.timer").write_text(tim)
        r = subprocess.run(["systemd-analyze", "verify", "--man=no", str(Path(d) / "docker-prune.timer"),
                            str(Path(d) / "docker-prune.service")], capture_output=True, text=True)
        # Só o que é das nossas units conta; aviso de unit alheia do host não.
        nossos = [l for l in (r.stdout + r.stderr).splitlines() if "docker-prune" in l]
        checar(not nossos, f"systemd-analyze verify limpo nas units (achado: {nossos[:3]})")
else:
    pular("systemd-analyze ausente: units não verificadas")

if falhas:
    sys.exit(f"\n✗ gates-docker-prune: {len(falhas)} falha(s)")
print("\n✓ gates-docker-prune")
